"""Local archive: bounded background duration indexing and authenticated previews."""
from .runtime_settings import env_default
from collections import OrderedDict
import uuid
import logging
import itertools
import math
import os
import queue
import re
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from flask import abort, jsonify, request, Response, url_for
from .sequences import annotate, playback_groups, adjacent
from coverage_map import align_rotation_edges, estimated_clock, groups, media_position
from akealens_storage.base import VIDEO_SUFFIXES
from timeline_metadata import metadata_path, archive_stat, archive_exists, file_key, read_metadata
from timeline_index import (INVALID_RETRY_SECONDS, connect_index, current_key, indexed_media,
                            store_duration, validation_lock)
from recording_activity import recording_id
from recording_validation import media_identity, plausible_duration, validated_media
from .cameras import camera_data_dir
from .media import NAME_RE
from .storage import build, resolve
from .recordings import deletion_rows, is_deleted, recording_identity

log = logging.getLogger('akealens.timeline')
DETECTION_GAP_SECONDS = 30
EVENT = re.compile(r'\bevent (\d{2})-(\d{2})-(\d{2})(?:_(\d{1,18}))?\.(?:mp4|mov)$')


def archive_zone():
    return os.getenv('TZ') or str(Path('/etc/localtime').resolve()).partition('/zoneinfo/')[2] or 'UTC'


def day_bounds(day):
    day = date.fromisoformat(day)
    return (datetime.combine(day, datetime.min.time()).timestamp(),
            datetime.combine(day + timedelta(days=1), datetime.min.time()).timestamp())


def clock_epoch(day, hours, minutes, seconds=0):
    return datetime.fromisoformat(f'{day}T{int(hours):02}:{int(minutes):02}:{int(seconds):02}').timestamp()


def intervals(path, day, seconds, pre):
    """Return (wall start, duration, offset in MP4, approximate, motion)."""
    return _intervals(path, day, seconds, pre, read_metadata(path))


def _intervals(path, day, seconds, pre, meta):
    if meta and meta.get('segments'):
        return [[left, right-left, offset, estimated_clock(meta), meta['motion']]
                for left,right,offset,_,_ in groups(meta, seconds)]
    if meta:
        return [(meta['start'], seconds, 0, False, meta['motion'])]
    m = EVENT.search(path.name)
    if m:
        motion = int(m[4]) / 1_000_000 if m[4] else clock_epoch(day, *m.groups()[:3])
        return [(motion - pre, seconds, 0, True, motion)]
    # Keep unrecognized files available without inventing a time range.
    return []


def marker_kinds(record):
    """Use only the mode evidenced by the recording, never the current policy."""
    if record.get('continuous'):
        return ('motion', 'person')
    if record.get('recording_mode') == 'motion':
        return ('person',)
    return ()


def visible_detections(events, detections, *, until=math.inf):
    """Project one camera's receipts onto its ordered, visible recordings.

    Ranges use elapsed seconds, even across a clock change. Each kind starts a
    new group after a coverage break or more than 30 seconds of quiet. A quiet
    interval extends the display only once another actual detection arrives.
    """
    ranges = {'motion': [], 'person': []}
    for event in events:
        if event.get('deleted') or event.get('sequence_duplicate'):
            continue
        left, right = event['start'], min(event['end'], until)
        if left >= right:
            continue
        for kind in marker_kinds(event):
            coverage = ranges[kind]
            if coverage and left <= coverage[-1][1]:
                coverage[-1][1] = max(right, coverage[-1][1])
            else:
                coverage.append([left, right])

    result = []
    for kind, coverage in ranges.items():
        if not coverage:
            continue
        cursor = 0
        group = None
        for start, end in sorted((a, b) for a, b, k in detections if k == kind):
            if end <= start:
                continue
            while cursor < len(coverage) and coverage[cursor][1] <= start:
                cursor += 1
            for index in range(cursor, len(coverage)):
                left, right = coverage[index]
                if left >= end:
                    break
                a, b = max(start, left), min(end, right)
                if group is None or group[0] < left or a > group[1] + DETECTION_GAP_SECONDS:
                    group = [a, b, kind]
                    result.append(group)
                else:
                    group[1] = max(group[1], b)
                if b == right:
                    # Later rows start no earlier and cannot extend this range.
                    cursor = index + 1
    return sorted(result)


class Indexer:
    """One bounded media worker. New publication retries outrank lazy/recovery work."""
    def __init__(self, lifecycle_lock, on_validation=None):
        self.on_validation = on_validation
        self.discover = None
        self.jobs = queue.PriorityQueue(maxsize=128)
        self.pending = set()
        self.sequence = itertools.count()
        self.lock = threading.Lock()
        self.lifecycle_lock = lifecycle_lock
        self.preview_lock = threading.Lock()
        self.recovery = None
        self.stop = threading.Event()
        self.heartbeat = time.time()
        self.thread = threading.Thread(target=self.run, daemon=True, name='timeline-index')
        self.thread.start()

    def start_recovery(self, batches):
        self.recovery = batches

    def close(self):
        self.stop.set()

    def enqueue(self, index, path, key, *, priority=1, proof=None):
        marker = (index, key)
        with self.lock:
            if marker in self.pending or (priority and self.jobs.qsize() >= 112):
                return
            try:
                self.jobs.put_nowait((priority, next(self.sequence), index, path, key, proof))
                self.pending.add(marker)
            except queue.Full:
                # The next recovery sweep or timeline request will retry.
                pass

    def process(self, index, path, key, proof):
        try:
            if current_key(path) != key:
                return
            metadata = read_metadata(path)
            identity = media_identity(archive_stat(path))
            with validation_lock:
                with self.lifecycle_lock, closing(connect_index(index, timeout=.1)) as db:
                    if current_key(path) != key:
                        return
                    if indexed_media(db, key, identity, metadata) is not None:
                        return
                if not path.is_file():
                    from timeline_metadata import receipt
                    from recording_validation import Media
                    saved = receipt(path)
                    media = Media(saved['seconds'], tuple(map(tuple, saved['signature'])))
                elif proof is not None and proof[1:] == (metadata, identity):
                    media = proof[0]
                else:
                    media = validated_media(path, metadata)
                    if media.seconds is None:
                        log.warning('Invalid recording excluded from timeline: %s', path.name)
                # Never block the recorder on media probing, or recreate deleted directories.
                with self.lifecycle_lock:
                    if store_duration(index, path, key, media, metadata, identity) and self.on_validation:
                        self.on_validation(path)
        except (OSError, ValueError, sqlite3.Error):
            log.debug('timeline indexing deferred for %s', path.name)

    def reconcile_batch(self, index, paths):
        keys = {}
        for path in paths:
            try:
                keys[current_key(path)] = path
            except OSError:
                continue
        if not keys:
            return
        try:
            with self.lifecycle_lock:
                # Do not recreate a camera directory after deletion.
                if not index.parent.is_dir():
                    return
                with closing(connect_index(index, timeout=.1)) as db:
                    marks = ','.join('?' for _ in keys)
                    # Legacy duration-only rows remain valid for the timeline.
                    # Fill their signatures on demand so upgrading cannot reprobe the entire archive.
                    hits = {row[0] for row in db.execute(
                        f'''SELECT key FROM durations
                            WHERE key IN ({marks}) AND (value IS NOT NULL OR checked > ?)''',
                        (*keys, time.time() - INVALID_RETRY_SECONDS))}
            for key, path in keys.items():
                if key not in hits:
                    self.enqueue(index, path, key, priority=2)
                elif self.discover:
                    self.discover(path)
        except (OSError, sqlite3.Error):
            log.debug('timeline recovery deferred')

    def run(self):
        batches = None
        next_sweep = 0
        while not self.stop.is_set():
            self.heartbeat = time.time()
            try:
                _, _, index, path, key, proof = self.jobs.get(timeout=.25)
            except queue.Empty:
                if self.recovery is None or time.monotonic() < next_sweep:
                    continue
                try:
                    if batches is None:
                        batches = iter(self.recovery())
                    self.reconcile_batch(*next(batches))
                except StopIteration:
                    batches = None
                    next_sweep = time.monotonic() + 300
                except Exception:
                    log.warning('timeline recovery sweep failed', exc_info=True)
                    batches = None
                    next_sweep = time.monotonic() + 300
                # Bound directory/index scanning even when everything is cached.
                self.stop.wait(.25)
                continue
            try:
                self.process(index, path, key, proof)
            except Exception:
                log.warning('timeline indexing failed', exc_info=True)
            finally:
                with self.lock:
                    self.pending.discard((index, key))
                    self.jobs.task_done()

    def preview(self, index, path, offset):
        key = f'{file_key(path)}|{offset}'
        with closing(connect_index(index)) as db:
            hit = db.execute('SELECT jpeg FROM previews WHERE key=?', (key,)).fetchone()
        if hit:
            return hit[0]
        if not path.is_file() or not self.preview_lock.acquire(blocking=False):
            return None
        try:
            cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file', '-ss', str(offset),
                   '-threads', '1', '-i', str(path), '-an', '-vf', 'scale=320:-2', '-frames:v', '1',
                   '-threads', '1', '-f', 'image2pipe', '-vcodec', 'mjpeg', 'pipe:1']
            jpg = subprocess.run(cmd, capture_output=True, check=True, timeout=5).stdout
            if not jpg.startswith(b'\xff\xd8') or len(jpg) > 512000:
                return None
            with closing(connect_index(index)) as db, db:
                db.execute('INSERT OR REPLACE INTO previews VALUES (?, ?, ?)', (key, jpg, time.time()))
                db.execute('DELETE FROM previews WHERE key IN (SELECT key FROM previews ORDER BY checked DESC LIMIT -1 OFFSET 300)')
            return jpg
        finally:
            self.preview_lock.release()


def episode_completion(cache, events):
    """Resolve only visible episodes, including their parts on other days."""
    episodes = list(dict.fromkeys(e['episode'] for e in events if 'episode' in e))
    closed = {}
    for offset in range(0, len(episodes), 500):
        batch = episodes[offset:offset+500]
        marks = ','.join('?' for _ in batch)
        # The same descending part order as the individual completion lookup.
        rows = cache.execute(f"""SELECT episode, final FROM (
            SELECT episode, final, row_number() OVER (PARTITION BY episode ORDER BY part DESC) AS n
            FROM episode_parts WHERE episode IN ({marks})) WHERE n=1""", batch)
        closed.update((episode, bool(final)) for episode, final in rows)
    for event in events:
        if 'episode' in event:
            event['closed'] = closed.get(event['episode'], False)


def sidecar_stamp(path):
    try:
        stat = metadata_path(path).lstat()
        return media_identity(stat), stat.st_ctime_ns
    except OSError:
        return None


def safe_day_files(storage, day):
    folder = storage.root / f'{storage.prefix} {day}'
    if storage.root.is_symlink() or folder.is_symlink() or not folder.is_dir():
        return []
    files = set()
    for path in folder.iterdir():
        if path.suffix in VIDEO_SUFFIXES:
            files.add(path)
        elif path.name.endswith(('.mp4.nas', '.mov.nas')):
            files.add(path.with_suffix(''))
    return sorted((p for p in files if not p.is_symlink() and archive_exists(p)
                   and NAME_RE.fullmatch(p.name)), reverse=True)



@dataclass(frozen=True)
class Snapshot:
    folders: tuple[Path, ...]
    signature: list
    zone: str
    expires: float
    sampled_at: float
    recheck_at: float
    revision: str
    archive: dict


def register(app):
    state = app.extensions['akealens']
    settings, db, vault = state['settings'], state['db'], state['vault']
    lifecycle_lock = state.setdefault('archive_lifecycle_lock', threading.RLock())
    snapshots = OrderedDict()
    snapshot_lock = threading.Lock()
    cache_stats = {'hit': 0, 'miss': 0}
    # Old indexes lack coverage rows. Validate both media and sidecar before
    # reusing a derived range. Never cache permissions, URLs or deletion state.
    neighbour_ranges = OrderedDict()

    def invalidate_recording(path):
        if state.get('nas'):
            state['nas'].notify(path)
        with snapshot_lock:
            for key, entry in list(snapshots.items()):
                if path.parent in entry.folders:
                    snapshots.pop(key)
        if (folder := path.parent.parent.name).startswith('camera-'):
            _, _, camera_id = folder.partition('-')
            if camera_id.isdecimal():
                state['integrity'].request_check(int(camera_id))

    indexer = Indexer(lifecycle_lock, on_validation=invalidate_recording)
    state['timeline_indexer'] = indexer
    state['invalidate_timeline_recording'] = invalidate_recording

    def recovery_batches():
        # Discovery includes disabled cameras and works with no HTTP requests.
        # New clips are indexed at publication; sweep old/missed entries in small batches.
        for camera in db.all_cameras():
            root = camera_data_dir(settings, camera)
            storage = build(resolve(settings, db, vault, camera['user_id']), settings,
                            SimpleNamespace(data_dir=root, playlist_prefix='Tapo'), state['resolver'])
            if not storage.root.is_dir() or storage.root.is_symlink():
                continue
            with lifecycle_lock:
                if not db.camera_by_id(camera['id']) or db.camera_deletion(camera['id']):
                    continue
                root.mkdir(parents=True, exist_ok=True)
            index = root / 'timeline-index.sqlite3'
            for day in storage.days(100000):
                paths = safe_day_files(storage, day)
                for offset in range(0, len(paths), 32):
                    yield index, paths[offset:offset+32]

    state['start_timeline_recovery'] = lambda: indexer.start_recovery(recovery_batches)

    def invalidate(camera_id):
        with snapshot_lock:
            for key in list(snapshots):
                if key[0] == camera_id:
                    snapshots.pop(key, None)
    state['invalidate_archive'] = invalidate

    def local(camera_id, action=None):
        user = app.current_user()
        camera = db.camera_for_user(user['id'], camera_id, action)
        if camera is None or db.camera_deletion(camera_id):
            abort(404)
        resolved = resolve(settings, db, vault, camera['user_id'])
        if resolved.kind != 'local':
            abort(404)
        root = camera_data_dir(settings, camera)
        storage = build(resolved, settings, SimpleNamespace(data_dir=root, playlist_prefix='Tapo'), state['resolver'])
        return camera, storage, root / 'timeline-index.sqlite3'

    def reply(payload):
        response = jsonify(payload)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.get('/api/timeline/<int:camera_id>')
    @app.login_required
    def timeline_data(camera_id):
        with lifecycle_lock:
            return timeline_data_locked(camera_id)

    def timeline_data_locked(camera_id, export_day=None):
        camera, storage, index = local(camera_id, 'export' if export_day is not None else None)
        if 'archive' not in camera['grants']:
            today = date.today().isoformat()
            start, end = day_bounds(today)
            return reply(dict(day=today, today=today, now=time.time(), start=start, end=end,
                              timezone=archive_zone(), events=[], days=[], indexing=0, errors=0,
                              provisional=[], unplaced=[], revision='live-only',
                              remote_access=state['turn_remote'](),
                              camera=dict(id=camera_id, name=camera['name'], status=camera['status'],
                                          enabled=bool(camera['enabled']), grants=camera['grants'], offline_ids=[])))
        try:
            day = date.fromisoformat(export_day or request.args.get('day') or date.today().isoformat())
            if not 1970 <= day.year <= 2100:
                raise ValueError()
            start, end = day_bounds(day.isoformat())
        except ValueError:
            abort(400)
        # Published clips and metadata are installed by rename. Watching these four
        # directories covers calendar changes and clips crossing local midnight.
        folders = [storage.root] + [storage._folder((day + timedelta(days=n)).isoformat())
                                    for n in (-1, 0, 1)]
        signature = []
        for folder in folders:
            try:
                stat = folder.stat()
                signature.append((stat.st_dev, stat.st_ino, stat.st_mtime_ns))
            except FileNotFoundError:
                signature.append(None)
            except OSError:
                signature = None
                break
        admin = app.current_user()['role'] == 'admin'
        cache_key = (camera_id, day, request.script_root, admin, app.current_user()['id'])
        with snapshot_lock:
            previous = entry = snapshots.get(cache_key)
            if (entry and entry.zone == archive_zone() and entry.signature == signature and entry.expires > time.monotonic()
                    and entry.sampled_at <= time.time() < entry.recheck_at):
                snapshots.move_to_end(cache_key)
            else:
                entry = None
        outcome = 'miss' if entry is None else 'hit'
        with snapshot_lock:
            cache_stats[outcome] += 1
            log.debug('timeline cache %s for camera %s day %s (hits=%d misses=%d)',
                      outcome, camera_id, day, cache_stats['hit'], cache_stats['miss'])
        if entry is None:
            try:
                archive, recheck_at, complete = read_archive(camera_id, storage, index, day, start, end, admin)
            except (OSError, sqlite3.Error):
                log.debug('Timeline index temporarily unavailable for camera %s', camera_id)
                archive = dict(days=[], events=[], unplaced=[], indexing=0, errors=1)
                complete = False
            revision = uuid.uuid4().hex
            if complete and signature is not None:
                zone = archive_zone()
                with snapshot_lock:
                    # Expiry requires a rebuild. Retain identity only after comparing
                    # all visible fields, including sequence tokens and deletion state.
                    if (previous and previous is snapshots.get(cache_key)
                            and previous.zone == zone and previous.archive == archive):
                        revision = previous.revision
                    snapshots[cache_key] = Snapshot(tuple(folders[1:]), signature, zone, time.monotonic() + 120,
                                                    time.time(), recheck_at, revision, archive)
                    if len(snapshots) > 16:
                        snapshots.popitem(last=False)
        else:
            revision, archive = entry.revision, entry.archive
        if export_day is not None:
            return archive['events']
        supervisor = state.get('supervisor')
        live = {'id': camera_id, 'name': camera['name'], 'status': camera['status'], 'grants': camera['grants'],
                'enabled': bool(camera['enabled']),
                'recorder': supervisor.recorder_status(camera_id) if supervisor else None,
                'archive_state': getattr(supervisor, 'archive_status', lambda cid: 'waiting')(camera_id),
                'motion_state': supervisor.motion_state(camera_id) if supervisor else 'unknown'}
        controls = state.get('ptz')
        if controls and camera_id in controls.channels:
            live['ptz_marks'] = [at for at in controls.channels[camera_id].history.copy() if start <= at < end]
        offline = getattr(supervisor, 'offline', None)
        live['offline_ids'] = [c['id'] for c in db.cameras_for_user(app.current_user()['id'])
                               if c['enabled'] and offline(c)] if offline else []
        now = time.time()
        # Reapply wall-clock clipping even on warm snapshots and clock corrections.
        # Never send an unchanged revision if any visible range would change.
        if any(e['end'] > now for e in archive['events']):
            def current(e):
                if e['end'] <= now:
                    return e
                duration = (media_position(e['mapping'], now)-e['offset']
                            if e.get('mapping') else now-e['start'])
                return dict(e, end=now, duration=duration)
            archive = dict(archive, events=[current(e) for e in archive['events'] if e['start'] < now])
            revision = uuid.uuid4().hex
        provisional = []
        worker = getattr(supervisor, 'running', {}).get(camera_id, {}).get('worker')
        ctx = getattr(worker, 'ctx', None)
        activity = getattr(ctx, 'recording_activity', None)
        if camera['enabled'] and activity is not None:
            last_segment = getattr(ctx.segment_spool, 'last_completed', None)
            provisional = activity.snapshot(start, end, now, ctx.segment, last_segment, worker.recorder[0])
            if provisional:
                ready = {e.get('recording_id') for e in archive['events']}
                for item in provisional:
                    if item['id'] in ready:
                        activity.phase(item['id'], 'indexed', now)
                provisional = [item for item in provisional if item['id'] not in ready]
                pending_ids = {item['id'] for item in provisional}
                listed = [e for e in archive['unplaced'] if recording_id(e['title']) not in pending_ids]
                if len(listed) != len(archive['unplaced']):
                    archive = dict(archive, unplaced=listed)
                    revision += ':' + str(hash(tuple(sorted(pending_ids))))
        result = {'day': day.isoformat(), 'today': date.today().isoformat(), 'now': now,
                  'camera': live, 'revision': revision, 'provisional': provisional, 'remote_access': state['turn_remote']()}
        if request.args.get('known') != revision:
            result.update(archive, start=start, end=end, timezone=archive_zone())
        return reply(result)

    state['archive_events'] = timeline_data_locked

    def read_archive(camera_id, storage, index, day, start, end, admin):
        days = [d for d in storage.days(100000) if re.fullmatch(r'\d{4}-\d{2}-\d{2}', d)]
        markers = deletion_rows(db, camera_id)
        if markers and not admin:
            marked_days = {Path(p).parent.name for p in markers}
            days = [ds for ds in days if storage._folder(ds).name not in marked_days
                    or any(not is_deleted(markers, p) for p in safe_day_files(storage, ds))]
        events, unplaced, detections = [], [], []
        waiting = errors = 0
        transient_error = False
        observed_at = time.time()
        recheck_at = math.inf
        # Neighbouring days account for pre-roll/post-roll across midnight.
        day_list = [day, day - timedelta(days=1), day + timedelta(days=1)]
        pre = max(0, int(getattr(settings, 'legacy_pre_seconds', env_default('motion_pre_seconds'))))
        if not any(storage._folder(d.isoformat()).is_dir() for d in day_list):
            return dict(days=days, events=[], unplaced=[], indexing=0, errors=0), recheck_at, True
        index.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect_index(index)) as cache:
            for folder_day in day_list:
                ds = folder_day.isoformat()
                files = {}
                for path in safe_day_files(storage, ds):
                    try:
                        key = file_key(path)
                        if admin or not is_deleted(markers, path, key):
                            files[key] = path
                    except OSError:
                        transient_error = True
                        if folder_day == day:
                            errors += 1
                keys = list(files)
                hits = {}
                for offset in range(0, len(keys), 500):
                    batch = keys[offset:offset + 500]
                    marks = ','.join('?' for _ in batch)
                    for key, value, checked, signature in cache.execute(
                            f'''SELECT key, value, checked, signature FROM durations
                                LEFT JOIN export_media USING(key) WHERE key IN ({marks})''', batch):
                        hits[key] = (value, checked, signature)
                for key, path in files.items():
                    try:
                        hit = hits.get(key)
                        stamp = None
                        if folder_day != day and hit and hit[0]:
                            stamp = sidecar_stamp(path)
                            prior = neighbour_ranges.get(key)
                            if stamp and prior and prior[:2] == (stamp, hit[0]):
                                neighbour_ranges.move_to_end(key)
                                if prior[3] <= start or prior[2] >= end:
                                    continue
                        deleted = is_deleted(markers, path, key)
                        action = {'identity': recording_identity(path, key), 'deleted': deleted,
                                  'remote': not path.is_file(),
                                  'action_url': url_for('recording_action', camera_id=camera_id, day=ds, name=path.name)}
                        seconds, checked, signature = hit or (None, 0, None)
                        retry_at = checked + INVALID_RETRY_SECONDS if seconds is None else math.inf
                        if hit is None or retry_at <= observed_at:
                            indexer.enqueue(index, path, key)
                            waiting += 1
                            if admin and folder_day == day:
                                unplaced.append({'title': path.name, 'url': url_for('media', camera_id=camera_id, day=ds, name=path.name),
                                                 'reason': 'recording_check_pending', 'invalid': True, **action})
                            continue
                        ref = url_for('media', camera_id=camera_id, day=ds, name=path.name)
                        recheck_at = min(recheck_at, retry_at)
                        metadata = read_metadata(path) if seconds is not None else None
                        if (seconds is None or not math.isfinite(seconds) or seconds <= 0
                                or not plausible_duration(metadata, seconds)):
                            if folder_day == day:
                                errors += 1
                                unplaced.append({'title': path.name, 'url': ref, 'reason': 'recording_invalid', 'invalid': True, **action})
                            continue
                        if metadata and metadata.get('triggers') and not deleted:
                            action['triggers'] = metadata['triggers']
                        if metadata and metadata.get('episode_id'):
                            episode = metadata['episode_id']
                            action.update(file_day=ds, _signature=signature,
                                          _segments=metadata.get('segments') if not metadata.get('skips') else None,
                                          _head=metadata.get('head_clock'), episode=episode, part=metadata['part'], final=metadata['final'],
                                          gapped=bool(metadata.get("gaps")), interrupted=metadata.get('interrupted', False))
                        mapped = groups(metadata, seconds) if metadata and metadata.get('segments') else []
                        if mapped:
                            if metadata.get('episode_id'):
                                mapped = playback_groups(mapped)
                            ranges = [(left, right-left, offset, estimated_clock(metadata), metadata['motion'])
                                      for left,right,offset,_,_ in mapped]
                            action.update(clock=metadata.get('clock', 'estimated'),
                                          gapped=len(mapped) > 1 or any(not adjacent(a, b) for a, b in metadata.get('gaps', ())))
                        else:
                            ranges = _intervals(path, ds, seconds, pre, metadata)
                        newest_end = max((ts + length for ts, length, *_ in ranges), default=observed_at)
                        if newest_end > observed_at + 120:
                            recheck_at = min(recheck_at, newest_end - 120)
                            if folder_day == day:
                                errors += 1
                                unplaced.append({'title': path.name, 'url': ref, 'reason': 'recording_invalid', 'invalid': True, **action})
                            continue
                        if stamp and ranges and metadata and stamp == sidecar_stamp(path):
                            # Markers can cross a clip boundary. Include them in the
                            # exclusion bounds even if this clip itself cannot play today.
                            receipts = metadata.get('detections', ())
                            left = min([ts for ts, *_ in ranges] + [r[0] for r in receipts])
                            right = max([newest_end] + [r[1] for r in receipts])
                            neighbour_ranges[key] = (stamp, seconds, left, right)
                            if len(neighbour_ranges) > 4096:
                                neighbour_ranges.popitem(last=False)
                        if not ranges and folder_day == day:
                            unplaced.append({'title': path.name, 'url': ref, 'reason': 'Keine eindeutigen Kapitelzeiten', **action})
                        if metadata:
                            if metadata.get('continuous'):
                                action['continuous'] = True
                            elif metadata.get('recording_mode') in ('motion', 'person'):
                                action['recording_mode'] = metadata['recording_mode']
                            if not deleted:
                                kinds = marker_kinds(action)
                                detections.extend(r for r in metadata.get('detections', ()) if r[2] in kinds)
                        for group_index, (ts, length, offset, approx, motion) in enumerate(ranges):
                            if length <= 0 or ts >= end or ts + length <= start:
                                continue
                            visible_start, visible_end = max(start, ts), min(end, ts + length)
                            visible_offset = offset + (visible_start - ts)
                            playback = visible_end-visible_start
                            mapping = None
                            if mapped:
                                _, _, begin, finish, points = mapped[group_index]
                                visible_offset = begin if visible_start == ts else media_position(points, visible_start)
                                stop = finish if visible_end == ts+length else media_position(points, visible_end)
                                playback = stop-visible_offset
                                if playback <= 0:
                                    continue
                                if len(points) > 1 and any(abs(at-ts-(pos-begin)) > .001 for at,_,pos in points):
                                    mapping = points
                            events.append({'id': f'{ds}/{path.name}/{offset}', 'start': visible_start, 'end': visible_end,
                                           'motion': motion, 'offset': visible_offset, 'duration': playback, 'approx': approx, 'mapping': mapping,
                                           'url': ref, 'title': path.name, 'recording_id': recording_id(path.name), **action,
                                           'preview': url_for('timeline_preview', camera_id=camera_id, day=ds,
                                                              name=path.name, offset=max(0, int(visible_offset)))})
                    except (OSError, ValueError, OverflowError):
                        transient_error = True
                        if folder_day == day:
                            errors += 1
            episode_completion(cache, events)
        events.sort(key=lambda e: (e['start'], e['end'], e['id']))
        align_rotation_edges(events)
        annotate(events)
        for item in unplaced:
            item.pop('_signature', None)
            item.pop('_segments', None)
            item.pop('_head', None)
        archive = dict(days=days, events=events, unplaced=unplaced, indexing=waiting, errors=errors)
        if detections:
            # Project before grouping. Clipping a finished group during a pause
            # would make a future detection appear to have already extended it.
            archive['detections'] = visible_detections(events, detections, until=observed_at)
            if end > observed_at and any(b > observed_at for _, b, _ in detections):
                recheck_at = min(recheck_at, observed_at)
        if waiting:
            # Index completion invalidates this snapshot directly. Keep a
            # shorter fallback for queues that could not accept all the work.
            recheck_at = min(recheck_at, observed_at + 20)
        return archive, recheck_at, not transient_error

    @app.get('/api/timeline/<int:camera_id>/preview/<day>/<name>')
    @app.login_required
    def timeline_preview(camera_id, day, name):
        with lifecycle_lock:
            return timeline_preview_locked(camera_id, day, name)

    def timeline_preview_locked(camera_id, day, name):
        _, storage, index = local(camera_id, 'archive')
        try:
            if date.fromisoformat(day).isoformat() != day or not NAME_RE.fullmatch(name):
                abort(404)
            offset = int(request.args.get('offset', '0'))
            if not 0 <= offset <= 86400 * 2:
                abort(400)
            path = next((p for p in safe_day_files(storage, day) if p.name == name), None)
            if path is None:
                abort(404)
            if app.current_user()['role'] != 'admin' and is_deleted(deletion_rows(db, camera_id), path):
                abort(404)
            jpg = indexer.preview(index, path, offset)
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
            abort(404)
        if jpg is None:
            return Response(status=503, headers={'Cache-Control': 'no-store'})
        return Response(jpg, mimetype='image/jpeg', headers={'Cache-Control': 'private, no-store'})
