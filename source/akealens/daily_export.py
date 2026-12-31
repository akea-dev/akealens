"""On-demand local range and episode MP4 export. Never replaces, deletes or modifies archived clips."""
from contextlib import closing
from dataclasses import dataclass, replace
import logging
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from flask import abort, jsonify, request, session, url_for

from .cameras import camera_data_dir
from .compatible_playback import Playback
from .media import video_response, NAME_RE
from .storage import build, resolve
from .archive_time import recording_intervals
from coverage_map import TICK, tolerance
from join_evidence import JoinEvidence
from .export_range import candidates, check_window, window, trim, source_ranges, report_coverage
from .i18n import t
from .recordings import deletion_rows, is_deleted, episode_files, recording_identity
from recording_validation import media_identity, validated_media
from timeline_index import connect_index, current_key, indexed_media, store_duration, validation_lock
from timeline_metadata import archive_stat, file_key, read_metadata

from .export_core import ExportError, concat_files, GB, JOB_NAME, MAX_FILES, MAX_SECONDS

log = logging.getLogger("akealens.export")


@dataclass(frozen=True)
class Recording:
    path: Path
    key: str
    identity: tuple
    metadata: dict | None
    requested: tuple | None = None
    whole_event: bool = False
    sequence_skip: float = 0
    sequence_duplicate: bool = False

    @classmethod
    def select(cls, path):
        key = current_key(path)
        stat = archive_stat(path)
        if file_key(path, stat) != key:
            raise ValueError('recording changed before export')
        return cls(path, key, media_identity(stat), read_metadata(path))

    def matches(self):
        try:
            return (current_key(self.path) == self.key
                    and media_identity(archive_stat(self.path)) == self.identity and read_metadata(self.path) == self.metadata)
        except OSError:
            return False


class Exports:
    def __init__(self, settings, lifecycle_lock, on_validation=None):
        self.settings = settings
        self.lifecycle_lock = lifecycle_lock
        self.on_validation = on_validation
        self.root = Path(settings.local_root) / '.tapo-exports'
        self.lock = threading.RLock()
        self.jobs = {}
        self.playback = Playback(self)
        # Export directories are not archive folders. Only our UUID-named temp directories are removed.
        if self.root.is_dir() and not self.root.is_symlink():
            for p in self.root.iterdir():
                if JOB_NAME.fullmatch(p.name) and p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
        threading.Thread(target=self.sweep, daemon=True, name='daily-export-cleanup').start()

    def sweep(self):
        while True:
            time.sleep(60)
            with self.lock:
                self.prune()

    def retention_seconds(self):
        return self.settings.daily_export_retention_minutes * 60

    def reserve_bytes(self):
        return int((max(1, self.settings.disk_min_free_gb) + .5) * GB)

    def prune(self):
        now = time.time()
        try:
            low_space = shutil.disk_usage(self.root).free < self.reserve_bytes()
        except OSError:
            low_space = False
        self.playback.prune(low_space=low_space)
        for jid, job in list(self.jobs.items()):
            if job['status'] != 'running' and (low_space or now - job['updated'] >= self.retention_seconds()):
                shutil.rmtree(self.root / jid, ignore_errors=True)
                self.jobs.pop(jid, None)

    def invalidate(self, camera_id=None, *, user_id=None):
        # Revoked camera access and recording deletion invalidate running jobs
        # before publication and remove any already prepared downloads.
        with self.lock:
            self.playback.prune(camera_id=camera_id, low_space=camera_id is None)
            for jid, job in list(self.jobs.items()):
                if (camera_id is None or job['cid'] == camera_id) and (user_id is None or job['uid'][0] == user_id):
                    job['invalidated'] = True
                    if job['status'] != 'running':
                        self.jobs.pop(jid, None)
                        shutil.rmtree(self.root / jid, ignore_errors=True)

    def preflight(self, clips):
        if len(clips) > MAX_FILES:
            raise ExportError('export_too_many')
        # Local inputs are linked. Remote inputs need a complete verified copy
        # in addition to the output. Trimming and overlap may reduce the output.
        total = staging = 0
        for clip in clips:
            size = clip.identity[2]
            if size <= 0:
                raise ExportError('recording_export_changed')
            total += size
            if not clip.path.is_file():
                staging += size
        if any(c.path.suffix == '.mov' for c in clips) and any(c.path.suffix != '.mov' for c in clips):
            staging += sum(c.identity[2] for c in clips if c.path.suffix == '.mov')
        needed = staging + total + max(64 * 1024**2, total // 20)
        if shutil.disk_usage(self.root).free < self.reserve_bytes() + needed:
            raise ExportError('export_staging')

    def start(self, uid, cid, day, clips, index):
        with self.lock:
            self.prune()
            for jid, job in self.jobs.items():
                if job['status'] == 'running':
                    if (not job.get('invalidated') and (job['uid'], job['cid'], job['day']) == (uid, cid, day)
                            and job.get('sources') == clips):
                        return jid
                    raise ExportError('Ein anderer Tagesexport läuft bereits. Bitte später erneut versuchen.')
            if self.root.is_symlink():
                raise ExportError('Exportverzeichnis ist ungültig.')
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.preflight(clips)
            if len(self.jobs) >= 3:
                oldest = min(self.jobs, key=lambda j: self.jobs[j]['updated'])
                shutil.rmtree(self.root / oldest, ignore_errors=True)
                self.jobs.pop(oldest, None)
            jid = uuid.uuid4().hex
            work = self.root / jid
            work.mkdir(mode=0o700)
            self.jobs[jid] = {'uid': uid, 'cid': cid, 'day': day, 'status': 'running', 'updated': time.time(), 'count': len(clips), 'sources': clips,
                              'progress': {'phase': 'preparing', 'completed': 0, 'total': len(clips)}}
            threading.Thread(target=self.run, args=(jid, clips, work, index), daemon=True, name='daily-export').start()
            return jid

    def prepare(self, clip, target, day, index, validating, check_cancelled=None):
        try:
            with self.lifecycle_lock:
                if not clip.matches():
                    return None
                remote = not clip.path.is_file()
                if not remote:
                    os.link(clip.path, target, follow_symlinks=False)
                    if target.is_symlink() or media_identity(target.stat()) != clip.identity:
                        return None
            if remote:
                try:
                    self.nas.stage(clip.path, target, self.reserve_bytes, check=check_cancelled)
                except OSError as exc:
                    if str(exc) in ('nas_full', 'nas_offline', 'nas_invalid', 'nas_auth'):
                        code = 'export_staging' if str(exc) == 'nas_full' else str(exc)
                        raise ExportError(code) from exc
                    raise
            identity = media_identity(target.stat()) if remote else clip.identity
            with validation_lock:
                try:
                    with closing(connect_index(index, timeout=.1)) as cache:
                        media = indexed_media(cache, clip.key, clip.identity, clip.metadata)
                except (OSError, sqlite3.Error):
                    media = None
                if media is None:
                    validating()
                    media = validated_media(target, clip.metadata)
                    with self.lifecycle_lock:
                        try:
                            stored = store_duration(index, clip.path, clip.key, media, clip.metadata, clip.identity)
                            if stored and self.on_validation:
                                self.on_validation(clip.path)
                        except (OSError, sqlite3.Error):
                            log.debug('Could not update optional export index')
            with self.lifecycle_lock:
                if not clip.matches() or media_identity(target.stat()) != identity:
                    return None
                if media.seconds is None:
                    raise ValueError('invalid recording')
                ranges = recording_intervals(clip.path, day, media.seconds,
                                             self.settings.legacy_pre_seconds, clip.metadata)
                if any(ts + length > time.time() + 120 for ts, length, *_ in ranges):
                    raise ValueError('recording extends into future')
            return media.signature, identity, media.seconds
        except (ValueError, FileNotFoundError, OverflowError):
            log.warning('Invalid or unavailable recording skipped in daily export: %s', clip.path.name)
            return None

    def run(self, jid, clips, work, index):
        def progress(phase, completed, total):
            with self.lock:
                job = self.jobs[jid]
                if job.get('invalidated'):
                    raise ExportError('recording_export_changed')
                if phase == 'preparing':
                    job['progress'] = {'phase': phase, 'completed': completed, 'total': total,
                                       'validating': job['progress'].get('validating', False)}
                else:
                    percent = min(99, completed * 100 // total) if phase == 'merging' and total else None
                    job['progress'] = {'phase': phase, 'percent': percent}

        def check_cancelled():
            if time.monotonic() >= deadline:
                raise ExportError('Zeitlimit für Tagesexport erreicht.')
            with self.lock:
                if self.jobs[jid].get('invalidated'):
                    raise ExportError('recording_export_changed')

        def validating():
            with self.lock:
                job = self.jobs[jid]
                if job.get('invalidated'):
                    raise ExportError('recording_export_changed')
                job['progress']['validating'] = True

        reserve = self.reserve_bytes
        deadline = time.monotonic() + MAX_SECONDS
        spans = []
        joins = JoinEvidence()
        estimated = overlap = unmapped = False
        previous = ()
        cuts = duplicates = 0
        extra = 0

        def prepare(clip, target):
            nonlocal estimated, previous, overlap, cuts, duplicates, extra, unmapped
            check_cancelled()
            result = self.prepare(clip, target, clip.path.parent.name[-10:], index, validating, check_cancelled)
            # A file that changed after selection cannot silently disappear from the range.
            if not result and (clip.requested or clip.whole_event):
                raise ExportError('recording_export_changed')
            if not result or not clip.requested:
                return result
            start, end = clip.requested
            meta = clip.metadata or {}
            seconds = result[2]
            ranges = source_ranges(clip.path, seconds, self.settings.legacy_pre_seconds, meta)
            segments = meta.get('segments', ())
            estimated |= not segments or meta.get('clock') != 'receive'
            first, last = 0, seconds
            if clip.sequence_duplicate:
                duplicates += 1
                return None
            if clip.sequence_skip:
                if cuts >= 32:
                    raise ExportError('export_boundary')
                cuts += 1
                cut = trim(target, clip.sequence_skip, None, reserve, deadline, check_cancelled,
                           exact_left=True)
                if not cut:
                    raise ExportError('export_boundary')
                first, _, media = cut
                result = media.signature, media_identity(target.stat()), media.seconds
            elif not clip.whole_event:
                # Map wall time through segment anchors. A source can drift
                # relative to the sum of previous durations (whole-second names).
                timed = (segments and not meta.get('gaps')
                         and abs(sum(r[1] for r in ranges)-seconds) < .01)
                selected = [(offset+max(0,start-at), offset+min(n,end-at))
                            for at,n,offset,*_ in ranges if at < end and at+n > start]
                if not selected:
                    raise ExportError('recording_export_changed')
                left = min(a for a,b in selected)
                right = max(b for a,b in selected)
                if right >= seconds-.001:
                    right = None
                # An independent event may repeat the preceding event's pre/post-roll.
                # Match the complete ordered suffix, never just the earlier end time.
                shared = 0
                if timed and previous and segments[0] in previous:
                    suffix = previous[previous.index(segments[0]):]
                    if suffix == segments[:len(suffix)]:
                        shared = sum(n for _,n in suffix)
                if shared and len(suffix) == len(segments):
                    duplicates += 1
                    return None
                internal = shared > left
                if timed and (left or right or shared) and cuts < 32:
                    cuts += 1
                    cut = trim(target, max(left,shared), right, reserve, deadline, check_cancelled,
                               exact_left=internal)
                    if cut:
                        first, stop, media = cut
                        last = stop if stop is not None else seconds
                        if not media.signature or len(media.signature) != len(result[0]):
                            raise ExportError('export_boundary')
                        result = media.signature, media_identity(target.stat()), media.seconds
                # Bound cumulative additional media, including legacy fallbacks.
                extra += max(0, last-first-sum(b-a for a,b in selected))
                if extra > 3600:
                    raise ExportError('export_boundary')
                previous = segments if timed and last == seconds else ()
            joins.add(meta)
            first_span = len(spans)
            mapped = 0
            for at, length, offset, *_ in ranges:
                a, b = max(0,first-offset), min(length,last-offset)
                if b > a:
                    mapped += b-a
                    if spans and at+a < spans[-1][1]-.001:
                        overlap = True
                    # Only tolerate legacy filename rounding inside this clip.
                    slack = tolerance(meta) if len(spans) > first_span and not meta.get('skips') else 0
                    if spans and spans[-1][0] <= at+a <= spans[-1][1]+slack:
                        spans[-1] = spans[-1][0], max(spans[-1][1], at+b)
                    else:
                        spans.append((at+a, at+b))
            # Compare each retained input on its own video clock. A partial
            # sidecar cannot date the rest. Muxing can also pad the output.
            unmapped |= last-first > mapped + TICK
            return result

        try:
            count = concat_files(clips, work, reserve, progress=progress, check_cancelled=check_cancelled,
                                 prepare=prepare)
            check_cancelled()
            output = validated_media(work / 'day.mp4', None)
            if not output.seconds:
                raise ExportError('recording_no_valid_export')
            with self.lock:
                coverage = report_coverage(spans, *clips[0].requested, uncertain=joins.intervals()) if spans else {}
                estimated |= unmapped or bool(coverage.get('uncertain_seconds'))
                self.jobs[jid].update(count=count, skipped=len(clips)-count-duplicates, seconds=round(output.seconds, 3),
                                      coverage=dict(coverage, estimated=estimated, overlap=overlap, unmapped=unmapped))
            status, error = 'ready', None
        except ExportError as exc:
            status, error = 'error', str(exc)
        except Exception as exc:
            log.warning('daily export failed: %s', type(exc).__name__)
            status, error = 'error', 'Tagesexport fehlgeschlagen. Einzelaufnahmen sind unverändert.'
        with self.lock:
            if self.jobs[jid].get('invalidated'):
                self.jobs.pop(jid, None)
                shutil.rmtree(work, ignore_errors=True)
                return
            self.jobs[jid].update(status=status, error=error, updated=time.time())
            if error:
                shutil.rmtree(work, ignore_errors=True)


def register(app):
    state = app.extensions['akealens']
    settings, db, vault = state['settings'], state['db'], state['vault']
    manager = Exports(settings, state.setdefault('archive_lifecycle_lock', threading.RLock()),
                      on_validation=state['invalidate_timeline_recording'])
    state['exports'] = manager

    def camera_for(cid):
        camera = db.camera_for_user(app.current_user()['id'], cid, 'export')
        if camera is None or db.camera_deletion(cid):
            abort(404)
        return camera

    def job_owner():
        # A delegated request has no browser cookies. Its auth_version already
        # binds the originating viewer session and current pairing.
        user = app.current_user()
        return user['id'], user['auth_version'], session.get('sid')

    def owned(jid):
        job = manager.jobs.get(jid) if JOB_NAME.fullmatch(jid) else None
        if not settings.daily_export_enabled or not job or job.get('invalidated') or job['uid'] != job_owner():
            abort(404)
        camera_for(job['cid'])
        return job

    def reply(payload, status=200):
        resp = jsonify(payload)
        resp.headers['Cache-Control'] = 'private, no-store'
        return resp, status

    @app.post('/api/export/<int:camera_id>')
    @app.login_required
    def export_start(camera_id):
        with state['archive_lifecycle_lock']:
            return export_start_locked(camera_id)

    def export_start_locked(camera_id):
        if not settings.daily_export_enabled:
            abort(404)
        camera = camera_for(camera_id)
        raw = request.get_json(silent=True) or {}
        if not isinstance(raw, dict):
            abort(400)
        hours = settings.max_export_hours
        episode = raw.get('episode')
        token = raw.get('sequence')
        members = None
        index = camera_data_dir(settings, camera) / 'timeline-index.sqlite3'
        now = time.time()
        try:
            if token is not None:
                day = raw.get('day')
                if (episode is not None or not isinstance(day, str) or not day
                        or not isinstance(token, str) or not re.fullmatch('[a-f0-9]{64}', token)):
                    raise ValueError()
                # Reuse the same authenticated, camera-scoped snapshot as the player.
                # Never accept paths, member lists or time boundaries from a client.
                events = state['archive_events'](camera_id, day)
                members = [e for e in events if e.get('sequence_token') == token]
                if len(members) > MAX_FILES:
                    return reply({'error':'export_too_many'},400)
                if (not members or
                        any(e['deleted'] or not e['sequence_closed'] for e in members)):
                    return reply({'error':'recording_export_changed'},409)
                if len({e['identity'] for e in members}) != len(members):
                    raise ValueError()
                start, end = members[0]['start'], max(m['end'] for m in members)
                check_window(start, end, hours, now)
            elif episode is None:
                start, end = window(raw, hours, now)
            else:
                if not isinstance(episode, str) or not re.fullmatch('[a-f0-9]{32}', episode):
                    raise ValueError()
                # Check the span using only the two indexed edges before enumeration.
                with closing(connect_index(index)) as cache:
                    def edge(order):
                        return cache.execute(f"""SELECT start, max(end,start+value), final FROM episode_parts
                            JOIN coverage_media USING(key) JOIN durations USING(key)
                            WHERE episode=? ORDER BY part {order} LIMIT 1""", (episode,)).fetchone()
                    if cache.execute('SELECT 1 FROM episode_parts WHERE episode=? LIMIT 1 OFFSET ?',
                                     (episode, MAX_FILES)).fetchone():
                        return reply({'error':'export_too_many'},400)
                    first, last = edge('ASC'), edge('DESC')
                    if not first or not last or not last[2]:
                        raise ValueError()
                    start, end = first[0], last[1]
                    check_window(start, end, hours, now)
        except ExportError:
            return reply({'error': t('export_limit', hours=hours)}, 400)
        except (ValueError, TypeError, OverflowError, sqlite3.Error, OSError, KeyError):
            return reply({'error': 'export_invalid'}, 400)
        storage = build(resolve(settings, db, vault, camera['user_id']), settings,
                        SimpleNamespace(data_dir=camera_data_dir(settings, camera), playlist_prefix='Tapo'))
        markers = deletion_rows(db, camera_id)
        selected = []
        try:
            with closing(connect_index(index)) as cache:
                if members:
                    def sequence_rows():
                        for item in members:
                            path = storage._folder(item['file_day']) / item['title']
                            key = current_key(path)
                            row = cache.execute('''SELECT value, episode, part, final FROM durations
                                JOIN episode_parts USING(key) WHERE key=?''', (key,)).fetchone()
                            if (not row or not row[0] or recording_identity(path, key) != item['identity']
                                    or tuple(row[1:]) != (item['episode'], item['part'], item['final'])):
                                raise ValueError('sequence changed')
                            yield path, key, row[0]
                    rows = sequence_rows()
                elif episode:
                    rows = ((path, key, cache.execute('SELECT value FROM durations WHERE key=?',
                             (key,)).fetchone()[0]) for _, path, key in episode_files(index,storage,episode,MAX_FILES))
                else:
                    rows = candidates(cache, storage, start, end, settings.legacy_pre_seconds)
                for path, key, seconds in rows:
                    if not NAME_RE.fullmatch(path.name) or path.parent != storage._folder(path.parent.name[-10:]):
                        continue
                    if is_deleted(markers, path, key):
                        if episode or members:
                            abort(404)
                        continue
                    try:
                        clip = Recording.select(path)
                    except OSError:
                        return reply({'error':'recording_export_changed'},409)
                    if clip.key != key:
                        # Restoring a copied archive can leave two cached keys for
                        # the same path. Only the current entry can enter the range.
                        if (not members and not episode and cache.execute(
                                'SELECT 1 FROM durations WHERE key=? AND value>0', (clip.key,)).fetchone()):
                            continue
                        return reply({'error':'recording_export_changed'},409)
                    ranges = source_ranges(path, seconds, settings.legacy_pre_seconds, clip.metadata)
                    if not ranges or not any(ts < end and ts+n > start for ts,n,*_ in ranges):
                        continue
                    if members:
                        item = members[len(selected)]
                        clip = replace(clip, sequence_skip=item.get('sequence_skip', 0),
                                       sequence_duplicate=item.get('sequence_duplicate', False))
                        meta = clip.metadata or {}
                        if (meta.get('episode_id'), meta.get('part'), meta.get('final')) != (
                                item['episode'], item['part'], item['final']):
                            raise ValueError('sequence changed')
                    selected.append((ranges[0][0], clip))
                    if len(selected) > MAX_FILES:
                        return reply({'error':'export_too_many'},400)
        except (ValueError, OSError, sqlite3.Error):
            return reply({'error':'recording_export_changed'},409)
        # Legacy align flags are ignored. Only overlapping, authorized files can
        # enter the private snapshot. Preserve indexed part order for whole episodes.
        if members and len(selected) != len(members):
            return reply({'error':'recording_export_changed'},409)
        if not episode and not members:
            selected.sort(key=lambda row:(row[0],row[1].key))
        clips = [replace(clip, requested=(start,end), whole_event=bool(episode or members)) for _,clip in selected]
        if not clips:
            worker = getattr(state.get('supervisor'), 'running', {}).get(camera_id, {}).get('worker')
            activity = getattr(getattr(worker, 'ctx', None), 'recording_activity', None)
            if activity and activity.snapshot(start, end, now, worker.ctx.segment, None, worker.recorder[0]):
                return reply({'error':'timeline_provisional_processing'},409)
            return reply({'error':'recording_no_valid_export'},400)
        label = episode or (token and token[:32]) or f'{int(start)}-{int(end)}'
        try:
            jid = manager.start(job_owner(), camera_id, label, clips, index)
        except (ExportError, OSError) as exc:
            return reply({'error': str(exc) if isinstance(exc, ExportError) else 'Exportverzeichnis nicht verfügbar.'}, 409)
        return reply({'status_url': url_for('export_status', jid=jid)}, 202)

    @app.get('/api/export/status/<jid>')
    @app.login_required
    def export_status(jid):
        with state['archive_lifecycle_lock'], manager.lock:
            manager.prune()
            job = owned(jid)
            return reply({'coverage':job.get('coverage'), 'seconds':job.get('seconds'), 'status': job['status'], 'count': job['count'], 'skipped': job.get('skipped', 0), 'error': job.get('error'),
                          'progress': job.get('progress') if job['status'] == 'running' else None,
                          'download': url_for('export_download', jid=jid) if job['status'] == 'ready' else None,
                          'remaining_minutes': max(0, math.ceil((job['updated'] + manager.retention_seconds() - time.time()) / 60)) if job['status'] == 'ready' else None})

    @app.get('/api/export/download/<jid>')
    @app.login_required
    def export_download(jid):
        with state['archive_lifecycle_lock'], manager.lock:
            manager.prune()
            job = owned(jid)
            if any(not clip.matches() for clip in job.get('sources', ())):
                job['invalidated'] = True
                abort(404)
            path = manager.root / jid / 'day.mp4'
            if job['status'] != 'ready' or not path.is_file() or path.is_symlink():
                abort(404)
            return video_response(path, db=db, user_id=app.current_user()['id'], camera_id=job['cid'],
                                  download_name=f'Akealens-Kamera-{job["cid"]}-{job["day"]}.mp4')
