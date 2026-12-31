"""Audit received detections and reconcile them against validated archive coverage."""
from .runtime_settings import BY_KEY, INTEGRITY_DEFAULT
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
import logging
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time

from akealens_storage.base import VIDEO_SUFFIXES
from event_receipt import Receipt, local_receipt
from recording_validation import media_identity
from timeline_index import current_key, indexed_media
from timeline_metadata import archive_stat, file_key, metadata_path, read_metadata

from .cameras import camera_data_dir
from coverage_map import source_spans, TICK
from join_evidence import JoinEvidence, partition
from .integrity_rules import HELD, derive, encode, relevant, settle, snapshot, load_observation

log = logging.getLogger(__name__)
DAY = 86400
PRECISION = 1.05  # Recorder segment start filenames have whole-second resolution.
BATCH = 160
SIDECAR_LIMIT = 32
NAS_SUFFIXES = tuple(suffix + '.nas' for suffix in VIDEO_SUFFIXES)
BACKOFF = (.05, .1, .2, .4, .8, 1., 1.)
STATUSES = ('covered', 'partial', 'missing', 'pending', 'unknown', 'ignored')


def retryable(error):
    return (getattr(error, 'safe_retry', False) and
            getattr(error, 'sqlite_errorcode', 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))


def measure(start, end, intervals, precision=PRECISION):
    """Union valid footage and report gaps without erasing internal holes."""
    covered = []
    for a, b in sorted(intervals):
        a, b = max(a, start), min(b, end)
        if a >= b:
            continue
        if covered and a <= covered[-1][1]:
            covered[-1][1] = max(covered[-1][1], b)
        else:
            covered.append([a, b])
    gaps = []
    previous = start
    for a, b in covered:
        if a - previous > precision:
            gaps.append([previous, a])
        previous = b
    if end - previous > precision:
        gaps.append([previous, end])
    return covered, gaps


def validated_ranges(metadata, seconds):
    """Map actual video duration back to wall clock, preserving missing segments."""
    return [(at, at+duration) for at,duration,*_ in source_spans(metadata, seconds)]


def clip_metadata(path, inventory):
    """Reuse parsed sidecars only within this reconciliation. Never cache an index verdict."""
    cache = inventory.setdefault('sidecars', {})
    sidecar = metadata_path(path)

    def stamp():
        info = sidecar.lstat()
        return media_identity(info), info.st_ctime_ns

    try:
        before = stamp()
    except OSError:
        cache.pop(path, None)
        return read_metadata(path)
    hit = cache.get(path)
    if hit and hit[0] == before:
        return hit[1]
    cache.pop(path, None)
    metadata = read_metadata(path)
    if metadata is not None:
        if before != stamp():
            raise OSError('recording metadata changed while verifying')
        if len(cache) >= SIDECAR_LIMIT:
            cache.pop(next(iter(cache)))
        cache[path] = before, metadata
    return metadata


def clip_proof(db, path, key, metadata):
    info = archive_stat(path)
    if file_key(path, info) != key:
        raise OSError('recording changed while verifying')
    return indexed_media(db, key, media_identity(info), metadata)


class RecordingIntegrity:
    def __init__(self, state, clock=time.time):
        self.streams = {}
        self.next_stream_flush = 0
        self.state, self.clock, self.db = state, clock, state['db']
        setting = self.db._one("SELECT value FROM application_meta WHERE key='integrity_enabled'")
        self.enabled = setting['value'] == '1' if setting else INTEGRITY_DEFAULT
        self.ready = False
        self.epoch = None
        self.epoch_started = None
        self.work = threading.RLock()
        self.gate = threading.Lock()  # Ingress never waits for audit I/O or media verification.
        self.ingress = queue.Queue(maxsize=128)
        self.queued_at = None
        self.pending = []
        self.retry_at = self.retry_started = 0
        self.retries = 0
        self.next_warning = {}
        self.opened_mono = time.monotonic()
        self.gaps = {}
        self.dirty_cameras = set()
        self.interruptions = set()
        self.wake = lambda: None
        self.last_audit = None
        self.last_check = self.last_tick = None
        self.heartbeat = 0
        self.last_cleanup = 0
        self.failures = 0
        self.derive_needed = self.derive_failed = self.reconcile_failed = False

    @contextmanager
    def transaction(self):
        if self.db.path == ':memory:':
            with self.db._lock, self.db._conn:
                yield self.db._conn
        else:
            with closing(sqlite3.connect(self.db.path, timeout=.025)) as conn:
                conn.row_factory = sqlite3.Row
                began = False
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    began = True
                    yield conn
                    conn.commit()
                except sqlite3.Error as error:
                    # A busy COMMIT leaves the transaction active. Only retry
                    # after confirmed rollback, or if BEGIN never succeeded.
                    active = conn.in_transaction
                    if active:
                        conn.rollback()
                    error.safe_retry = (active or not began) and not conn.in_transaction
                    raise

    @staticmethod
    def end_epoch(conn, epoch, at):
        conn.execute("UPDATE integrity_periods SET ended=max(started,?) WHERE id=?", (at, epoch))
        conn.execute("""UPDATE detection_windows SET status='unknown', reason='interrupted',
                           end_reason='interrupted', next_check=? WHERE epoch=? AND status='pending' AND interruption IS NULL""",
                     (HELD, epoch))
        conn.execute('DELETE FROM detection_motion_state')

    @staticmethod
    def begin_epoch(conn, now):
        conn.execute("INSERT OR IGNORE INTO application_meta VALUES ('integrity_started', ?)", (str(now),))
        return conn.execute("INSERT INTO integrity_periods(started,observed,kind) VALUES (?,?,'on')",
                            (now, now)).lastrowid

    def start(self):
        with self.work:
            if not self.enabled or self.ready:
                return
            now = self.clock()
            with self.transaction() as conn:
                self.interruptions = {r[0] for r in conn.execute(
                    'SELECT DISTINCT camera FROM integrity_periods WHERE camera IS NOT NULL AND (ended IS NULL OR media_resumed IS NULL)')}
                previous = conn.execute('SELECT * FROM integrity_periods WHERE camera IS NULL ORDER BY id DESC LIMIT 1').fetchone()
                if previous and previous['kind'] == 'on':
                    end = previous['ended']
                    if end is None:
                        end = previous['observed']
                        self.end_epoch(conn, previous['id'], end)
                    if now > end:
                        conn.execute("""INSERT INTO integrity_periods(started,ended,observed,kind)
                                        VALUES (?,?,?,?)""", (end, now, now,
                                         'shutdown' if previous['ended'] is not None else 'interrupted'))
                conn.execute('DELETE FROM detection_motion_state')
                # Existing version-2 verdicts and original audit inputs remain historical.
                epoch = self.begin_epoch(conn, now)
            self.epoch, self.epoch_started, self.ready = epoch, now, True
            self.heartbeat = now

    def set_enabled(self, enabled):
        with self.work:
            if enabled == self.enabled:
                return
            if self.enabled and not self.ready:
                self.start()
            with self.gate:
                cut = self.clock()
                opened_mono = time.monotonic()
                self.enabled = False  # Freeze admissions before draining or switching epochs.
            try:
                if self.ready:
                    self._drain(all_accepted=True, deadline=time.monotonic()+1)
                    self.flush_gaps()
                with self.transaction() as conn:
                    if self.ready:
                        self.end_epoch(conn, self.epoch, cut)
                    conn.execute("UPDATE integrity_periods SET ended=max(started,?) WHERE kind='off' AND ended IS NULL",
                                 (cut,))
                    conn.execute("""INSERT INTO application_meta VALUES ('integrity_enabled',?)
                                    ON CONFLICT(key) DO UPDATE SET value=excluded.value""", ('1' if enabled else '0',))
                    if enabled:
                        epoch = self.begin_epoch(conn, cut)
                    else:
                        conn.execute("INSERT INTO integrity_periods(started,observed,kind) VALUES (?,?,'off')", (cut, cut))
                        epoch = None
            except Exception:
                with self.gate:
                    self.enabled = not enabled
                    self.reconcile_failed = True
                self.wake()
                raise
            for stream in list(self.streams.values()):
                stream.reset()
            self.epoch, self.epoch_started, self.ready = epoch, cut if enabled else None, enabled
            self.heartbeat = cut
            self.last_check = self.last_audit = self.last_tick = None
            self.derive_needed = self.derive_failed = self.reconcile_failed = False
            with self.gate:
                self.opened_mono = opened_mono
                self.dirty_cameras.clear()
                self.enabled = enabled
            if enabled:
                self.wake()

    def interrupt_camera(self, camera, reason, at, deadline=None):
        """Close only this camera's observation, after its ingress gate closed."""
        with self.work:
            if not self.enabled or not self.ready:
                return None
            self._drain(all_accepted=True, deadline=deadline)
            return self._finish(lambda: self._interrupt(camera, reason, at), deadline)

    def _finish(self, action, deadline):
        # Even with an empty receipt queue, a reader can block the final
        # interruption marker or gap commit. Retry only the rolled-back step.
        for attempt, delay in enumerate((0, .05, .1, .2)):
            if deadline is not None and time.monotonic() + delay + .026 >= deadline:
                raise TimeoutError('Integrity finalization incomplete')
            if delay:
                time.sleep(delay)
            try:
                self.flush_gaps()
                return action()
            except sqlite3.Error as error:
                if not retryable(error) or attempt == 3:
                    raise

    def _interrupt(self, camera, reason, at):
        with self.transaction() as conn:
            # The accepted queue is bounded. Derive it before retiring policy
            # state so no receipt can be attributed to the replacement.
            while derive(conn, self.epoch, BATCH * 2):
                pass
            period = conn.execute("""INSERT INTO integrity_periods(started,observed,kind,camera)
                                     VALUES (?,?,?,?)""", (at, at, reason, camera)).lastrowid
            observation = load_observation(conn, camera)
            if observation.span:
                span = observation.span
                if observation.last and at < observation.last[0]:
                    observation.interrupt(conn, camera, self.epoch, 'clock', observation.last[0])
                else:
                    # Preserve a known falling edge and its complete post-roll.
                    # Active receipt evidence supports motion to the observation
                    # cutoff (at most freshness) plus the configured post-roll.
                    end = observation.expected_end()
                    if conn.execute("SELECT 1 FROM cameras WHERE id=? AND manually_disabled=1", (camera,)).fetchone():
                        # Intentional downtime has no post-roll obligation.
                        # Keep all evidence and coverage checks up to the cutoff.
                        end = min(end, at)
                    elif span.stopped is None:
                        end = min(end, at + observation.config['post'])
                    observation.save_window(conn, camera, self.epoch, end, at, final=True)
            conn.execute("DELETE FROM detection_motion_state WHERE camera=?", (camera,))
            conn.execute("""UPDATE detection_windows SET interruption=? WHERE camera=? AND epoch=?
                            AND status='pending' AND interruption IS NULL AND next_check<?""",
                         (period, camera, self.epoch, HELD))
        self.interruptions.add(camera)
        return period

    def checkpoint(self, period):
        self.db._run('UPDATE integrity_periods SET checkpoint=1 WHERE id=?', (period,))

    def resume_camera(self, camera, at, *, media=False):
        if not self.enabled or camera not in self.interruptions:
            return
        column = 'media_resumed' if media else 'ended'
        self.db._run(f"""UPDATE integrity_periods SET {column}=? WHERE camera=?
                         AND started<=? AND {column} IS NULL""", (at, camera, at))
        if not self.db._one("""SELECT 1 FROM integrity_periods WHERE camera=?
                               AND (ended IS NULL OR media_resumed IS NULL)""", (camera,)):
            self.interruptions.discard(camera)

    def close(self, deadline=None):
        with self.work:
            if not self.ready:
                return
            with self.gate:
                self.enabled = False
            self._drain(all_accepted=True, deadline=deadline)

            def finish():
                with self.transaction() as conn:
                    self.end_epoch(conn, self.epoch, self.clock())

            self._finish(finish, deadline)
            self.ready = False

    def submit(self, camera, ctx, at, items, *, camera_enabled=True):
        if not self.enabled:
            return
        items = tuple(item for item in items if relevant(item))
        if not items:
            return
        at = local_receipt(at)
        config = encode(snapshot(ctx, camera_enabled))
        with self.gate:
            if not self.enabled or (self.clock is time.time and at.monotonic is not None and at.monotonic < self.opened_mono):
                return
            try:
                if self.ingress.qsize() + len(self.pending) >= self.ingress.maxsize:
                    raise queue.Full
                first = self.ingress.empty()
                self.ingress.put_nowait((camera, at, items[:256], config))
                if first:
                    self.queued_at = time.monotonic()
                    self.wake()
            except queue.Full:
                self._gap(camera, at.wall)
            else:
                if len(items) > 256 or any(item[0] == '__parse_error__' for item in items):
                    self._gap(camera, at.wall)

    def next_batch(self):
        with self.gate:
            if self.enabled and self.ready and self.pending:
                return self.retry_at
            if self.enabled and self.ready and not self.ingress.empty():
                return self.queued_at + .15
            if self.enabled and self.ready and self.derive_needed and not self.derive_failed:
                return 0
        return float('inf')

    def _gap(self, camera, at):
        lo, hi = self.gaps.get(camera, (at, at))
        self.gaps[camera] = min(lo, at), max(hi, at)
        self.failures += 1

    def _capture(self, batch):
        if not batch:
            return
        try:
            with self.transaction() as conn:
                conn.executemany("""INSERT INTO detection_events
                    (camera,received,receipt_mono,topic,event_type,state,operation,kind,policy,epoch,derived)
                    VALUES (?,?,?,?,?,?,?,'observed',?,?,0)""",
                    ((camera, receipt.wall, receipt.monotonic, topic, name, value, operation, config, self.epoch)
                     for camera, receipt, items, config in batch for name, value, topic, operation in items))
            self.last_audit = batch[-1][1].wall
            self.derive_needed = True
        except (sqlite3.Error, OSError) as error:
            now = time.monotonic()
            if not self.retries:
                self.retry_started = now
            if retryable(error) and self.retries < len(BACKOFF) and now - self.retry_started < 5:
                self.retry_at = now + BACKOFF[self.retries]
                self.retries += 1
                self._warning('delayed', batch, error)
                return False
            with self.gate:
                for camera, receipt, _, _ in batch:
                    self._gap(camera, receipt.wall)
            self._warning('unconfirmed', batch, error)
        else:
            if self.retries:
                self._warning('recovered', batch)
        return True

    def _warning(self, state, batch, error=None):
        now = time.monotonic()
        if now >= self.next_warning.get(state, 0):
            self.next_warning[state] = now + 60
            log.warning('Integrity capture %s: %d notifications from camera %s at %.3f, retries=%d, losses=%d (%s)',
                        state, len(batch), batch[0][0], batch[0][1].wall, self.retries,
                        self.failures, getattr(error, 'sqlite_errorname', type(error).__name__ if error else 'ok'))

    def _derive(self):
        if not self.derive_needed:
            return
        try:
            with self.transaction() as conn:
                count = derive(conn, self.epoch, BATCH * 2)
            self.derive_needed = count == BATCH * 2
            self.derive_failed = False
        except Exception:
            if not self.derive_failed:
                log.warning('Recording integrity could not evaluate captured observations', exc_info=True)
            self.derive_failed = True

    def _drain(self, all_accepted=False, deadline=None):
        # Snapshot the amount of work at cutoff. Other cameras can still submit.
        remaining = len(self.pending) + self.ingress.qsize()
        while remaining:
            if self.pending:
                delay = self.retry_at - time.monotonic()
                if delay > 0:
                    if not all_accepted:
                        return
                    if deadline is not None:
                        delay = min(delay, max(0, deadline - time.monotonic() - .04))
                    time.sleep(delay)
            else:
                with self.gate:
                    self.pending = [self.ingress.get_nowait() for _ in range(min(remaining, 32))]
            if deadline is not None and time.monotonic() + .026 >= deadline:
                raise TimeoutError('Integrity capture deadline reached')
            if self._capture(self.pending):
                remaining -= len(self.pending)
                with self.gate:
                    self.pending = []
                    self.retries = 0
            if not all_accepted:
                break
        if not all_accepted and not self.pending and not self.derive_failed:
            self._derive()

    def drain(self):
        with self.work:
            if self.enabled and self.ready:
                self._drain()

    def observe(self, camera, ctx, at, items):
        """Synchronously feed a fixture through the same bounded ledger as ingress."""
        self.submit(camera, ctx, at, items)
        self.drain()

    def flush_gaps(self):
        with self.gate:
            if not self.gaps:
                return
            saved, self.gaps = self.gaps, {}
        try:
            with self.transaction() as conn:
                conn.executemany("INSERT INTO detection_audit_gaps VALUES (?, ?, ?)",
                                 [(camera, lo, hi) for camera, (lo, hi) in saved.items()])
                conn.executemany("""UPDATE detection_windows SET next_check=0 WHERE epoch=? AND camera=?
                    AND end>=? AND start<=? AND next_check<?""",
                    [(self.epoch, camera, lo, hi, HELD) for camera, (lo, hi) in saved.items()])
        except (sqlite3.Error, OSError):
            with self.gate:
                for camera, (lo, hi) in saved.items():
                    fresh = self.gaps.get(camera, (lo, hi))
                    self.gaps[camera] = (min(lo, fresh[0]), max(hi, fresh[1]))
            raise

    def request_check(self, camera):
        if not self.enabled:
            return
        with self.gate:
            if self.enabled:
                self.dirty_cameras.add(camera)

    def tick(self):
        if not self.enabled:
            return
        try:
            self.start()
            self.reconcile()
        except Exception:
            if not self.reconcile_failed:
                log.warning('Recording integrity reconciliation deferred', exc_info=True)
            self.reconcile_failed = True

    def reconcile(self):
        with self.work:
            if self.enabled and self.ready:
                self._reconcile()

    def _reconcile(self):
        now = self.clock()
        self.flush_gaps()
        if self.pending:
            return  # Never settle motion ahead of delayed receipts.
        self._derive()
        moment = Receipt.now() if self.clock is time.time else Receipt(now)
        previous = self.last_tick
        step = previous is not None and (now < previous.wall or
               abs(moment.wall - previous.wall - moment.elapsed_since(previous)) > 2)
        self.last_tick = moment
        # Leave a small delivery margin for callbacks timestamped just before a deadline.
        due = HELD if step else now - 1
        if (not self.derive_needed and self.ingress.empty() and
                self.db._one('SELECT 1 FROM detection_motion_state WHERE due<? LIMIT 1', (due,))):
            with self.transaction() as conn:
                settle(conn, self.epoch, moment, due, BATCH)
        with self.gate:
            dirty, self.dirty_cameras = self.dirty_cameras, set()
        if dirty:
            with self.transaction() as conn:
                conn.executemany("""UPDATE detection_windows SET next_check=0
                    WHERE (epoch=? OR interruption IS NOT NULL) AND camera=?
                    AND (status IN ('unknown','missing','partial') OR (interruption IS NOT NULL AND status='pending'))
                    AND end>=? AND next_check<?""", [(self.epoch, camera, now-DAY, HELD) for camera in dirty])
        if now - self.last_cleanup >= 3600:
            cutoff = now - 30*DAY
            with self.db._lock, self.db._conn:
                for table, column in [('detection_events', 'received'), ('detection_windows', 'end'),
                                      ('detection_audit_gaps', 'end'), ('recording_removals', 'removed_at'),
                                      ('integrity_periods', 'ended'), ('integrity_acknowledgements','acknowledged')]:
                    self.db._conn.execute(f"DELETE FROM {table} WHERE {column} < ?", (cutoff,))
            self.last_cleanup = now
        windows = self.db._all('''SELECT * FROM detection_windows WHERE epoch=? AND next_check<=?
                               UNION ALL SELECT * FROM detection_windows
                               WHERE interruption IS NOT NULL AND epoch<>? AND next_check<=?
                               ORDER BY next_check,id LIMIT ?''', (self.epoch, now, self.epoch, now, BATCH))
        cameras = {cam['id']: cam for cam in self.db.all_cameras()} if windows else {}
        daily_inventory = {}
        deadline = time.monotonic() + 2
        updates = []
        verification_failed = False
        for window in windows:
            if time.monotonic() > deadline:
                break
            try:
                status, reason, availability, evidence = self.verify(window, cameras.get(window['camera']), now, daily_inventory)
            except Exception:
                if not verification_failed and not self.reconcile_failed:
                    log.warning('Recording integrity could not check an expected interval', exc_info=True)
                verification_failed = True
                status, reason, availability, evidence = 'unknown', 'verification', 'unknown', None
            delay = 60 if status == 'pending' or reason == 'verification' else 300 if now - window['end'] < 3600 else 3600
            if status == 'covered' and availability == 'present':
                delay = 21600
            # Recordings intentionally removed retain their prior reliability verdict.
            removed = availability in ('removed', 'camera_removed')
            original = window['status'] if removed and window['status'] in ('covered','partial','missing') else status
            previous_verdict = window['last_verdict']
            recovered = now if status == 'covered' and previous_verdict in ('missing','partial') else window['recovered']
            last_verdict = status if status in ('covered','partial','missing') else previous_verdict
            updates.append((original, reason, availability,
                            encode(evidence) if evidence is not None else window['evidence'],
                            now, now+delay, recovered, last_verdict, window['id']))
        if updates or now - self.heartbeat >= 300:
            with self.transaction() as conn:
                conn.execute('UPDATE integrity_periods SET observed=max(observed,?) WHERE id=?', (now, self.epoch))
                conn.executemany("""UPDATE detection_windows SET status=?,reason=?,availability=?,evidence=?,
                                 checked=?,next_check=?,recovered=?,last_verdict=? WHERE id=?""", updates)
            self.heartbeat = now
        self.last_check = now
        self.reconcile_failed = verification_failed

    def verify(self, window, camera, now, inventory):
        def unknown(reason, availability='unknown', evidence=None):
            return 'unknown', reason, availability, evidence
        if window['status'] == 'ignored' and window['reason'] == 'no_person':
            return 'ignored', 'no_person', 'unknown', None
        if camera is None:
            return unknown('camera_removed', 'camera_removed')
        start, end, camera_id = window['start'], window['end'], window['camera']
        recovery = window.get('interruption')
        crosses_start = (not recovery and self.epoch_started is not None
                         and start < self.epoch_started <= end)
        if crosses_start:
            start = self.epoch_started
        if self.db._one("SELECT 1 FROM detection_audit_gaps WHERE camera=? AND start<=? AND end>=?",
                        (camera_id, end, start)):
            return unknown('audit_gap')
        if window['end_reason'] in ('clock', 'interrupted'):
            return unknown(window['end_reason'])
        if now < end + max(180, 2*window['segment'] + 125):
            return 'pending', 'waiting', 'unknown', None
        removed = self.db._all("""SELECT reference FROM recording_removals
                                  WHERE camera=? AND start<? AND end>?""", (camera_id, end, start))
        removed = {row['reference'] for row in removed}
        settings = self.state['settings']
        data = camera_data_dir(settings, camera)
        root = Path(settings.local_root)
        archive = root / data.parent.name / data.name
        if (not root.is_dir() or archive.is_symlink() or not os.access(root, os.R_OK | os.X_OK)
                or archive.exists() and (not archive.is_dir() or not os.access(archive, os.R_OK | os.X_OK))):
            return unknown('storage')
        # Rotation can be longer than the initial audit delay. Keep an open
        # or unpublished clip eligible for recovery if the recorder restarts.
        if recovery or window['status'] == 'pending' or window.get('reason') == 'storage':
            journal = data / 'motion-journal.json'
            waiting = unknown('storage') if now >= end + 3600 else ('pending', 'waiting', 'unknown', None)
            try:
                if journal not in inventory:
                    if journal.is_symlink():
                        return unknown('storage')
                    saved = json.loads(journal.read_text()) if journal.exists() else {}
                    clips = list(saved.get('pending', ()))
                    if saved.get('active') is not None:
                        clips.append(saved['active'])
                    inventory[journal] = [(p['start']-(p.get('pre') or 0), p['end']) for p in clips]
                if any((a < end or a == end == start) and b > start for a,b in inventory[journal]):
                    return waiting
                # A journal acknowledgement precedes archive publication.
                # Consult only bounded, camera-local staging evidence, never
                # count it as validated coverage or mask a stalled archive.
                if self.awaiting_archive(data, start, end, inventory):
                    return waiting
            except (ValueError, OSError, TypeError, KeyError, AttributeError):
                return unknown('storage')
        index = data / 'timeline-index.sqlite3'
        if index.is_symlink():
            return unknown('index')
        joins = JoinEvidence()
        precision = TICK
        ranges, refs, uncertain, missing_timing, damaged = [], [], False, False, False
        paths = set()
        try:
            if index.is_file():
                with closing(sqlite3.connect(index.resolve().as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
                    db.execute("PRAGMA query_only=ON")
                    rows = db.execute("""SELECT key FROM coverage_media WHERE end>? AND start<? LIMIT 256""",
                                      (start - PRECISION, end + PRECISION)).fetchall()
                    uncertain = len(rows) >= 256
                    for (key,) in rows:
                        path = Path(key.rsplit('|', 3)[0])
                        if path.parent.parent != archive or not path.name.endswith(VIDEO_SUFFIXES):
                            uncertain = True
                            continue
                        if path in paths:
                            continue
                        paths.add(path)
                        ref = [path.parent.name.removeprefix('Tapo '), path.name]
                        if '/'.join(ref) in removed:
                            continue
                        try:
                            key = current_key(path)
                            metadata = clip_metadata(path, inventory)
                            media = clip_proof(db, path, key, metadata)
                        except FileNotFoundError:
                            uncertain = True
                            continue
                        if media is None:
                            uncertain = True
                        elif media.seconds is None:
                            damaged = True
                        else:
                            if not metadata or not metadata.get('segments'):
                                missing_timing = True
                                continue
                            if not metadata.get('clock'):
                                precision = PRECISION
                            joins.add(metadata)
                            ranges.extend(validated_ranges(metadata, media.seconds))
                            refs.append(ref)
            covered, gaps = measure(start, end, ranges, precision)
            if start == end and any(a-precision <= start <= b+precision for a,b in ranges):
                covered = [[start, end]]
            evidence = {'covered': covered, 'gaps': gaps, 'recordings': refs, 'absence_known': True, 'precision': precision}
            possible = joins.intervals()
            if possible:
                gaps, unresolved = partition(gaps, possible)
                evidence['gaps'] = gaps
                if unresolved:
                    evidence['uncertain_joins'] = unresolved
                if start == end and not covered and any(a <= start < b for a,b in possible):
                    evidence['uncertain_joins'] = [[start,end]]
                if evidence.get('uncertain_joins') and not gaps:
                    evidence['absence_known'] = False
                    return unknown('join_timing', 'present', evidence)
            if not covered or gaps:
                if removed:
                    return unknown('removed', 'removed')
                unverified = ('index' if uncertain else 'segments_unavailable' if missing_timing else
                              'index' if self.unindexed(archive, start, end, paths, inventory, index) else None)
                if unverified:
                    if (recovery and not uncertain and not missing_timing and index.is_file()
                            and now < end + 600):
                        return 'pending', 'waiting', 'unknown', None
                    evidence['absence_known'] = False
                    return unknown(unverified, 'present' if covered else 'unknown', evidence)
        except (OSError, sqlite3.Error, ValueError):
            return unknown('index')
        if not covered and not damaged and window['status'] in ('covered', 'partial'):
            return unknown('unavailable')
        if window['end_reason'] == 'source_conflict':
            return 'unknown', 'source_conflict', 'present', evidence
        if crosses_start and covered and not gaps:
            # Only the pre-observation prefix is uncertain. A proven gap in
            # the observed portion still warrants Partial or Missing.
            return 'unknown', 'interrupted', 'present', evidence
        if not covered:
            return 'missing', 'no_video', 'present', evidence
        if gaps:
            return 'partial', 'video_gap', 'present', evidence
        return 'covered', 'verified_result', 'present', evidence

    @staticmethod
    def awaiting_archive(data, start, end, inventory):
        # New parts are named by motion time, and can cross midnight.
        for day in {datetime.fromtimestamp(t).strftime('%Y%m%d') for t in (start-DAY, start, end, end+DAY)}:
            folder = data / 'events' / day
            if folder not in inventory:
                windows = []
                if folder.is_dir() and not folder.is_symlink():
                    with os.scandir(folder) as entries:
                        for count, item in enumerate(entries):
                            if count >= 512:
                                raise OSError('recording backlog too large to verify')
                            if item.name.endswith(VIDEO_SUFFIXES) and item.is_file(follow_symlinks=False):
                                metadata = read_metadata(Path(item.path))
                                if metadata:
                                    windows.append((metadata['start'], metadata['requested_end']))
                inventory[folder] = windows
            if any(a < end and b > start for a,b in inventory[folder]):
                return True
        return False

    @staticmethod
    def unindexed(archive, start, end, paths, inventory, index):
        """Check only relevant day folders, once per round, with bounded directory work."""
        span = BY_KEY['max_clip_seconds'].high
        before = datetime.fromtimestamp(start - span).date()
        after = datetime.fromtimestamp(end + span).date()
        if (after-before).days > 2:
            return True
        for day in (before + timedelta(days=n) for n in range((after-before).days+1)):
            folder = archive / f'Tapo {day.isoformat()}'
            if folder not in inventory:
                files = []
                if folder.is_dir() and not folder.is_symlink():
                    with os.scandir(folder) as entries:
                        for count, item in enumerate(entries):
                            if count >= 8192:
                                return True
                            if item.name.endswith(VIDEO_SUFFIXES) and item.is_file(follow_symlinks=False):
                                files.append(Path(item.path))
                            elif item.name.endswith(NAS_SUFFIXES) and item.is_file(follow_symlinks=False):
                                files.append(Path(item.path).with_suffix(''))
                inventory[folder] = files
            for path in inventory[folder]:
                if path in paths:
                    continue
                stamp = re.search(r'_(\d{1,18})$', path.stem)
                named = re.fullmatch(r'Tapo (\d{4}-\d{2}-\d{2}) event (\d{2})-(\d{2})-(\d{2})', path.stem)
                receipt = (int(stamp[1])/1e6 if stamp else datetime.fromisoformat(
                    f'{named[1]}T{named[2]}:{named[3]}:{named[4]}').timestamp() if named else None)
                if receipt is None or not start-span <= receipt <= end+span:
                    continue
                key = current_key(path) if index.is_file() else None
                metadata = clip_metadata(path, inventory)
                segments = metadata and metadata.get('segments')
                if not segments or any(at < end + PRECISION and at+seconds > start-PRECISION
                                       for at, seconds in segments):
                    # Only an up-to-date invalid-media result may rule out a
                    # possible witness. It can expire or change between windows.
                    if key is not None:
                        with closing(sqlite3.connect(index.resolve().as_uri()+'?mode=ro', uri=True, timeout=.05)) as db:
                            proof = clip_proof(db, path, key, metadata)
                        if proof is not None and proof.seconds is None:
                            continue
                    return True
        return False

    def health(self):
        now = self.clock()
        if not self.enabled:
            return 'disabled', None
        if (self.gaps or self.reconcile_failed or self.derive_failed
                or len(self.pending) + self.ingress.qsize() >= 96
                or self.retries and time.monotonic() - self.retry_started >= 1):
            return 'degraded', self.last_check
        if self.last_check is None:
            return 'initializing', None
        return ('degraded' if now - self.last_check > 180 else 'healthy'), self.last_check

    def report(self, camera_id, days, offset, anomalies, focus=0, skip=0, *, overview=False):
        now = int(self.clock())
        since = now - days * DAY
        conditions, params = 'e.received>=?', [since]
        if camera_id:
            conditions += ' AND e.camera=?'
            params.append(camera_id)
        joined = ' FROM detection_events e LEFT JOIN detection_windows w ON w.id=e.window '
        overdue = f"""w.status='pending' AND coalesce(w.reason,'')<>'qualifying'
                      AND w.end+max(180,2*w.segment+125)+120<={now}
                      AND (w.checked IS NULL OR w.checked+120<={now})"""
        status = f"""CASE WHEN e.derived=0 OR e.reason='input' OR (w.id IS NULL AND e.reason IS NULL)
                    OR (e.epoch IS NULL AND w.status='pending') OR ({overdue})
                    THEN 'unknown' ELSE coalesce(w.status,'ignored') END"""
        if overview and self.epoch is not None:
            status = f"""CASE WHEN e.derived=0 AND e.epoch={int(self.epoch)} AND e.received>{now-120}
                          THEN 'pending' ELSE {status} END"""
        point_status = f"""CASE WHEN {overdue} THEN 'unknown' WHEN w.status IN ('pending','ignored') THEN w.status
            WHEN w.availability NOT IN ('present','removed') OR w.evidence IS NULL THEN 'unknown'
            WHEN EXISTS (SELECT 1 FROM json_each(w.evidence,'$.covered') AS span
                         WHERE e.received BETWEEN json_extract(span.value,'$[0]')-coalesce(json_extract(w.evidence,'$.precision'),{PRECISION})
                                              AND json_extract(span.value,'$[1]')+coalesce(json_extract(w.evidence,'$.precision'),{PRECISION})) THEN 'covered'
            WHEN EXISTS (SELECT 1 FROM json_each(w.evidence,'$.uncertain_joins') j
                         WHERE e.received BETWEEN json_extract(j.value,'$[0]') AND json_extract(j.value,'$[1]'))
                 THEN 'unknown'
            WHEN NOT coalesce(json_extract(w.evidence,'$.absence_known'),1) THEN 'unknown'
            ELSE 'missing' END"""
        where = ' WHERE ' + conditions
        totals = dict.fromkeys(STATUSES, 0)
        cameras = defaultdict(lambda: dict.fromkeys(STATUSES, 0))
        camera_where = ' AND camera=?' if camera_id else ''
        from .integrity_alerts import Alerts
        alerts = Alerts(self.db,since,camera_id,overdue) if overview else None
        episode_counts = [] if overview else self.db._all(f"""SELECT status,count(*) AS n FROM (
            SELECT CASE WHEN sum(status='partial')>0 OR (sum(status='missing')>0 AND sum(status='covered')>0)
                        THEN 'partial' WHEN sum(status='missing')>0 THEN 'missing'
                        WHEN sum(status='unknown')>0 OR sum({overdue})>0 THEN 'unknown'
                        WHEN sum(status='pending')>0 THEN 'pending'
                        WHEN sum(status='covered')>0 THEN 'covered' ELSE 'ignored' END AS status
              FROM detection_windows w WHERE epoch IS NOT NULL AND end>=?{camera_where}
              GROUP BY camera,epoch,coalesce(episode,-id)) GROUP BY status""", params)
        from .incidents import page, lifecycle
        point_totals = dict.fromkeys(('covered', 'missing', 'pending', 'unknown', 'ignored'), 0)
        offset, cards, rows, more, legacy, removed, missing_points = page(
            self.db, joined, where, params, status, point_status, anomalies, offset, focus, skip,
            overdue, overview, totals, cameras, point_totals, alerts)
        # Severity covers the full filter. A planned interval must contain every
        # confirmed gap and missing instant, not simply intersect one of them.
        loss = {'n':0} if overview else self.db._one("""SELECT count(*) AS n, sum(CASE WHEN
            p.kind IN ('shutdown','reconfigure') AND p.media_resumed IS NOT NULL
            AND json_array_length(w.evidence,'$.gaps')>0
            AND coalesce(json_extract(w.evidence,'$.absence_known'),1)
            AND NOT EXISTS (SELECT 1 FROM json_each(w.evidence,'$.gaps') g
                WHERE json_extract(g.value,'$[0]')<p.started OR json_extract(g.value,'$[1]')>p.media_resumed
                OR json_extract(g.value,'$[0]')>=json_extract(g.value,'$[1]'))
            THEN 1 ELSE 0 END) AS planned FROM detection_windows w
            LEFT JOIN integrity_periods p ON p.id=w.interruption AND p.camera=w.camera
            WHERE w.end>=? AND w.status IN ('missing','partial') AND w.availability='present'
            AND (? IS NULL OR w.camera=?)""", (since,camera_id or None,camera_id))
        planned = (alerts.loss and alerts.planned) if overview else bool(loss['n'] or missing_points['n']) and all(
            x['n'] == (x['planned'] or 0) for x in (loss,missing_points))
        contexts = {}
        for item in rows:
            item['evidence'] = json.loads(item['evidence'] or '{}')
            period = item['interruption']
            if period and item['status'] in ('missing','partial'):
                if period not in contexts:
                    contexts[period] = self.db._one('SELECT * FROM integrity_periods WHERE id=?', (period,))
                context = contexts[period]
                if context and any(b > context['started'] and a < (context['media_resumed'] or now)
                                   for a,b in item['evidence'].get('gaps', ())):
                    item['cause'] = context['kind']
            if item['derived'] == 0:
                item['reason'] = 'verification' if item['epoch'] == self.epoch else 'interrupted'
        gap_where, gap_args = (" AND camera=?", (camera_id,)) if camera_id else ("", ())
        persisted_gaps = self.db._one('SELECT count(*) AS n FROM detection_audit_gaps WHERE end>=?' +
                                      gap_where, (since, *gap_args))['n']
        started = self.db._one("SELECT value FROM application_meta WHERE key='integrity_started'")
        periods = self.db._all("""SELECT started,ended,kind,camera,checkpoint,media_resumed FROM integrity_periods
                                 WHERE kind<>'on' AND (ended IS NULL OR ended>=?) AND
                                 (? IS NULL OR camera IS NULL OR camera=?) ORDER BY id DESC LIMIT 30""",
                               (since, camera_id or None, camera_id))
        for period in periods:
            if period['camera'] is None:
                for key in ('camera', 'checkpoint', 'media_resumed'):
                    del period[key]
        episode_totals = dict.fromkeys(STATUSES, 0)
        episode_totals.update(alerts.episodes if overview else ((row['status'], row['n']) for row in episode_counts))
        removed_episodes = self.db._one(f"""SELECT count(DISTINCT episode) AS n FROM detection_windows
            WHERE epoch IS NOT NULL AND end>=?{camera_where} AND availability IN ('removed','camera_removed')""", params)['n']
        stream_rows = self.db._all("""SELECT * FROM stream_observations
                                   WHERE at BETWEEN ? AND ? AND (? IS NULL OR camera=?)
                                   ORDER BY at DESC,id DESC LIMIT 30""", (since,now+1,camera_id or None,camera_id))
        current = [stream.summary() for cid,stream in list(self.streams.items())
                   if self.enabled and (not camera_id or cid == camera_id)]
        for row in rows:
            row['observations'] = [item for item in stream_rows if item['camera'] == row['camera']
                                   and any(a <= item['at'] <= b for a,b in row['evidence'].get('gaps', ()))]
        for card in cards:
            card['restart'] = any(item['camera'] == card['camera'] and item['stage'] == 'restart'
                                  and any(a <= item['at'] < b for a,b,_ in card.get('spans', ()))
                                  for item in stream_rows)
        return dict(alerts=alerts, offset=offset, lifecycle=lifecycle(periods), cards=cards, incidents=[card["receipts"] for card in cards],
                    planned=planned, confirmed=alerts.loss if overview else loss["n"]+missing_points["n"], focus=focus, stream_rows=stream_rows, streams=current,
                    rows=rows, more=more, totals=totals, cameras=cameras, gaps=persisted_gaps,
                    pending_gaps=len(self.gaps), removed=removed, episodes=episode_totals, points=point_totals,
                    removed_episodes=removed_episodes,
                    enabled=self.enabled, periods=periods, legacy=legacy,
                    started=float(started['value']) if started else None, health=self.health()[0],
                    last_check=self.last_check, last_audit=self.last_audit)


def _audit_enabled(conn):
    row = conn.execute("SELECT value FROM application_meta WHERE key='integrity_enabled'").fetchone()
    return row[0] == '1' if row else INTEGRITY_DEFAULT


def mark_removal(db, camera_id, day, name, metadata, now=None):
    """Optional lifecycle evidence. A journal error cannot stop archive management."""
    if not metadata:
        return
    try:
        start = metadata['start']
        end = max((at + duration for at, duration in metadata.get('segments', ())),
                  default=metadata['requested_end'])
        with db._lock, db._conn:
            if not _audit_enabled(db._conn):
                return
            db._conn.execute("INSERT OR REPLACE INTO recording_removals VALUES (?, ?, ?, ?, ?)",
                             (camera_id, day + '/' + name, start, end, now if now is not None else time.time()))
            db._conn.execute("""UPDATE detection_windows SET next_check=0
                                WHERE camera=? AND start<? AND end>? AND next_check<?""", (camera_id, end, start, HELD))
    except sqlite3.Error:
        log.warning('Recording removal evidence unavailable for camera %s', camera_id)


def restore_removal(db, camera_id, day, name):
    try:
        with db._lock, db._conn:
            if not _audit_enabled(db._conn):
                return
            removal = db._conn.execute("SELECT start,end FROM recording_removals WHERE camera=? AND reference=?",
                                       (camera_id, day + '/' + name)).fetchone()
            if removal:
                db._conn.execute("DELETE FROM recording_removals WHERE camera=? AND reference=?",
                                 (camera_id, day + '/' + name))
                db._conn.execute("""UPDATE detection_windows SET next_check=0
                                    WHERE camera=? AND start<? AND end>? AND next_check<?""",
                                 (camera_id, removal['end'], removal['start'], HELD))
    except sqlite3.Error:
        log.warning('Recording restoration evidence unavailable for camera %s', camera_id)
