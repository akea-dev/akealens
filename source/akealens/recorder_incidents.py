"""Recorder evidence. Producers only enqueue typed measurements, never stderr or paths."""
from .runtime_settings import FACTORY
from collections import Counter, deque
from contextlib import closing
from pathlib import Path
import json
import queue
import shutil
import sqlite3
import threading
import time
import uuid
from .application_log import history


TRIGGERS = {'exit', 'watchdog', 'disk_low', 'write_error', 'frame_stall', 'segment_stall',
            'timing', 'hole', 'assembly_mismatch', 'snapshot', 'launch_failed', 'delay'}
MAX_CAMERAS = 64
MAX_BYTES = 16 * 1024**2
RETENTION = 7 * 86400


ROUTINE = {'sample','segment','progress','video','write_latency','selection_count','counter_idle','bucket'}


class EvidenceQueue(queue.Queue):
    """Reserve admission before Trace can classify first and recovery events."""
    def __init__(self):
        super().__init__(4096)
        self.reserved = Counter()
        self.expected = {}
        self.losses = {}

    # Queue invokes both hooks under its own mutex. Never take the checkpoint lock here.
    def _put(self, item):
        camera, (_, _, kind, _) = item
        expected = self.expected.get(camera)
        transition = kind in ('progress', 'segment') and (expected is None or kind in expected)
        routine = kind in ROUTINE and not transition
        # The final 256 slots are independent of each camera's ordinary backlog.
        reserved = self._qsize() >= 3840
        if (routine and self._qsize() >= 3584) or (reserved and self.reserved[camera] >= 4):
            if camera in self.losses or len(self.losses) < MAX_CAMERAS:
                wall = item[1][1]
                stats = self.losses.setdefault(camera, dict(first_epoch_s=wall, routine=0, critical=0))
                stats['last_epoch_s'] = wall
                stats['routine' if routine else 'critical'] += 1
            raise queue.Full('routine' if routine else 'critical')
        if expected is None and len(self.expected) < MAX_CAMERAS:
            expected = self.expected[camera] = {'progress', 'segment'}
        if expected is not None:
            if kind in ('launch', 'worker', 'frame_stall', 'segment_stall', 'watchdog', 'exit', 'disk_low'):
                expected.update(('progress', 'segment'))
            expected.discard(kind)
        if reserved:
            self.reserved[camera] += 1
        super()._put((item, reserved))

    def _get(self):
        item, reserved = super()._get()
        camera = item[0]
        if reserved:
            self.reserved[camera] -= 1
            if not self.reserved[camera]:
                del self.reserved[camera]
        return item

    def dropped(self):
        with self.mutex:
            return {cid: dict(stats) for cid, stats in self.losses.items()}


def aggregate(rows, counts):
    # Summarise only older routine rows. Split at transitions and run changes.
    result = []
    bucket = None
    for row in rows:
        mono, wall, run, kind, data = row
        if kind not in ('progress','sample','counter_idle','segment'):
            bucket = None
            result.append(row)
            continue
        key = run,int(mono//10)
        if bucket != key:
            bucket = key
            stats = dict(n=0,end_s=mono,ranges={})
            result.append((mono,wall,run,'bucket',[stats]))
        else:
            counts['aggregated'] += 1
        stats['n'] += 1
        stats['end_s'] = mono
        if not data:
            continue
        fields = data[0] if kind=='sample' and isinstance(data[0],dict) else {kind:data[0]}
        for name,value in fields.items():
            if type(value) in (float,int):
                lo,hi = stats['ranges'].get(name,(value,value))
                stats['ranges'][name] = min(lo,value),max(hi,value)
    return result


def retain(rows, limit, counts):
    if len(rows) <= limit:
        return rows
    if limit == 1024:
        split = len(rows)-384
        rows = aggregate(rows[:split],counts)+rows[split:]
        if len(rows) <= limit:
            return rows
    critical = [i for i,r in enumerate(rows) if r[3] not in ROUTINE]
    counts['truncated'] += len(rows)-limit
    if len(critical) > limit:
        counts['critical_lost'] += len(critical)-limit
        critical = critical[:limit//2] + critical[-(limit-limit//2):]
    keep = set(critical)
    # Reserve space for context on both sides of a transition.
    for i in reversed(critical):
        for adjacent in (i-1,i+1):
            if 0 <= adjacent < len(rows) and len(keep)<limit:
                keep.add(adjacent)
    for i in reversed(range(len(rows))):
        if len(keep) >= limit:
            break
        keep.add(i)
    lost = [r for i,r in enumerate(rows) if i not in keep]
    if lost:
        counts.setdefault('first_omitted_epoch_s',lost[0][1])
        counts['last_omitted_epoch_s'] = lost[-1][1]
    return [rows[i] for i in sorted(keep)]


class Trace:
    def __init__(self):
        self.history = deque(maxlen=512)
        self.counts = Counter()
        self.prehistory = deque(maxlen=512)
        self.boot = time.monotonic()
        self.active = None
        self.until = self.flush_at = 0
        self.failed = False
        self.launched = self.frame = self.closed = None
        self.run = 0
        self.stalls = set()
        self.extrema = {}
        self.frames = deque(maxlen=256)
        self.report_at = self.spacing = None
        self.idle = 0
        self.last_video = None

    def rates(self, now):
        metrics = {}
        if self.report_at is not None:
            metrics.update(report_age_s=round(now-self.report_at,3), spacing_s=self.spacing,
                           unchanged_reports=self.idle)
        if self.frame is not None:
            metrics['advance_age_s'] = round(now-self.frame,3)
        if not self.frames:
            return metrics
        end, frames = self.frames[-1]
        for window in (1,5,30):
            start, first = next((p for p in reversed(self.frames) if p[0]<=end-window),self.frames[0])
            elapsed = end-start
            # Don't re-report an old rate during an observation outage.
            fps = round((frames-first)/elapsed,3) if elapsed>=window and now-end<=window else None
            metrics[f'fps_{window}s'] = fps
            metrics[f'coverage_{window}s'] = round(elapsed,3)
            if fps is not None:
                lo,hi = self.extrema.get(window,(fps,fps))
                self.extrema[window] = min(lo,fps),max(hi,fps)
                metrics[f'run_range_{window}s'] = self.extrema[window]
        return metrics

    def add(self, row):
        now, wall, kind, data = row
        if kind == 'worker':
            self.boot = now
        if kind == 'launch':
            self.run += 1
            self.launched = now
            self.frame = self.closed = None
            self.stalls.clear()
            self.extrema.clear()
            self.frames.clear()
            self.report_at = self.spacing = None
            self.idle = 0
        elif kind == 'counter_idle':
            self.spacing = None if self.report_at is None else now-self.report_at
            self.report_at = now
            self.idle += 1
            if data and type(data[0]) is int and self.frames and data[0] == self.frames[-1][1]:
                self.frames.append((now,data[0]))
        elif kind == 'progress':
            if self.launched is None:
                self.launched = now
            self.spacing = None if self.report_at is None else now-self.report_at
            self.report_at = now
            if data and type(data[0]) is int:
                if self.frames and data[0] < self.frames[-1][1]:
                    self.frames.clear()
                    self.extrema.clear()
                self.frames.append((now,data[0]))
            if self.frame is None:
                kind = 'first_frame'
            self.frame = now
            self.stalls.discard('frame_stall')
        elif kind == 'segment':
            if self.closed is None:
                kind = 'first_segment'
            self.closed = now
            self.stalls.discard('segment_stall')
        elif kind in ('exit', 'stop', 'disk_low', 'watchdog'):
            self.launched = None
        if kind in ('exit', 'launch_failed', 'watchdog', 'disk_low', 'frame_stall', 'segment_stall'):
            self.failed = True
        elif self.failed and (kind == 'stop' or
                              self.frame and self.closed and not self.stalls and kind in
                              ('segment', 'first_segment', 'first_frame', 'progress')):
            self.failed = False
            self.counts['recoveries'] += 1
            if kind in ROUTINE:
                kind = 'recovery'
            self.until = now + 60
        if kind in TRIGGERS:
            if not self.active:
                self.history = deque((r for r in self.prehistory if r[0] >= now-120), maxlen=512)
                self.counts = Counter(r[3] for r in self.history)
                self.counts.update(r[4][0] for r in self.history if r[3] in ('launch', 'exit'))
                earliest = max(self.boot, self.history[0][0]) if self.history else now
                self.counts['prehistory_seconds'] = int(max(0, min(120, now-earliest)))
                self.active = uuid.uuid4().hex
                self.trigger = kind
                self.started = wall
                self.flush_at = now
            self.until = now + 60
        self.counts[kind] += 1
        if kind in ('exit', 'launch'):
            self.counts[data[0]] += 1
        while self.prehistory and self.prehistory[0][0] < now-120:
            self.prehistory.popleft()
        entry = (now, wall, self.run, kind, data)
        if len(self.prehistory) == self.prehistory.maxlen:
            self.prehistory = deque(retain(list(self.prehistory)+[entry],480,Counter()),maxlen=512)
        else:
            self.prehistory.append(entry)
        if not self.active:
            return
        if len(self.history) == self.history.maxlen:
            self.history = deque(retain(list(self.history)+[entry],512,self.counts),maxlen=512)
        else:
            self.history.append(entry)


class Incidents:
    def __init__(self, state):
        self.state = state
        self.path = state['settings'].data_dir / 'recorder-incidents.sqlite3'
        self.enabled = getattr(state['settings'],'rec_enabled',FACTORY['rec_enabled'])
        self.ready = threading.Event()
        if self.enabled:
            self.ready.set()
        self.events = EvidenceQueue()
        self.traces = {}
        self.mode = (0, ())
        self.errors = 0
        self.overflow = self.critical_overflow = self.write_failures = 0
        self.next_cleanup = 0
        self.lock = threading.Lock()
        self.cpu = None
        self.cleared_at = -1

    def configure(self, enabled):
        with self.lock:
            if self.enabled == enabled:
                return
            self.enabled = False
            self.ready.clear()
            self.mode = (0, ())
            for trace in self.traces.values():
                trace.active = None
            self.traces.clear()
            self.events = EvidenceQueue()
            self.cleared_at = round(time.monotonic(),3)
            if enabled:
                self.enabled = True
                self.ready.set()

    def extended(self, camera):
        expires, scope = self.mode
        return self.enabled and expires > time.time() and (not scope or camera in scope)

    def emit(self, camera, kind, *values):
        if kind in TRIGGERS or kind in ('launch','stop','first_frame','backoff'):
            history.add('recorder', kind, camera, 30 if kind in TRIGGERS - {'snapshot'} else 20)
        elif history.mode == 2 and kind in ('worker','segment','progress'):
            history.add('recorder',kind,camera,10)
        events = self.events
        if not self.enabled or events is not self.events:
            return
        try:
            events.put_nowait((camera, (round(time.monotonic(), 3), round(time.time(), 3), kind, values)))
        except queue.Full as exc:
            self.errors += 1
            self.overflow += 1
            if kind not in ROUTINE or exc.args == ('critical',):
                self.critical_overflow += 1

    def start(self, supervisor):
        threading.Thread(target=self.run, args=(supervisor,), name='recorder-evidence', daemon=True).start()

    def run(self, supervisor):
        tick = 0
        while not supervisor._stop.is_set():
            # Release a detached queue and the last trace before sleeping when disabled.
            events = trace = row = None
            if not self.ready.wait(3600):
                try:
                    self.expire()
                except (sqlite3.Error,OSError):
                    self.errors += 1
                continue
            events = self.events
            try:
                try:
                    cid, row = events.get(timeout=.5)
                except queue.Empty:
                    pass
                else:
                    with self.lock:
                        if not self.enabled or events is not self.events:
                            continue
                        if cid not in self.traces:
                            if len(self.traces) >= MAX_CAMERAS:
                                self.errors += 1
                                continue
                            self.traces[cid] = Trace()
                        # The queue may still contain samples from before Clear.
                        if row[0] > self.cleared_at:
                            self.traces[cid].add(row)
                now = time.monotonic()
                if not self.enabled or events is not self.events:
                    continue
                if now >= tick:
                    tick = now + 1
                    self.sample(supervisor, now)
                for cid, trace in list(self.traces.items()):
                    if trace.active and now >= trace.flush_at:
                        self.flush(cid, trace, now)
            except Exception:
                self.errors += 1

    def resources(self):
        # System-wide Linux CPU busy percentage and available RAM.
        try:
            with Path('/proc/stat').open() as stats:
                ticks = [int(v) for v in stats.readline().split()[1:9]]
            prev = self.cpu
            self.cpu = (sum(ticks), sum(ticks[3:5]))
            busy = None
            if prev and self.cpu[0] > prev[0]:
                busy = round(100*(1-(self.cpu[1]-prev[1])/(self.cpu[0]-prev[0])), 2)
            available = next(int(row.split()[1]) for row in Path('/proc/meminfo').read_text().splitlines()
                             if row.startswith('MemAvailable:'))
            return {'cpu_percent': busy, 'available_kib': available}
        except (OSError, ValueError, IndexError, StopIteration):
            return {}

    def sample(self, supervisor, now):
        health = self.state['health'].current
        ping = self.state['ping_history']
        system = self.resources() if self.mode[0] > time.time() else {}
        for cid, entry in supervisor.running.copy().items():
            trace = self.traces.get(cid)
            if not trace or (trace.launched is None and not trace.active):
                continue
            worker = entry['worker']
            spool = worker.ctx.segment_spool
            if not spool:
                continue
            # With Integrity off there is no metadata consumer. Reuse the
            # latest closed upload on this worker, never the capture thread.
            if self.extended(cid):
                stream = getattr(spool, 'diagnostics', None)
                latest = getattr(spool, 'latest_segment', None)
                if stream and not stream.monitor.enabled and latest and latest is not trace.last_video:
                    trace.last_video = latest
                    try:
                        stream.inspect_video(latest[0], latest[1], spool.completed)
                    except (OSError, ValueError):
                        self.errors += 1
            for kind, last, limit in [('frame_stall', trace.frame, 15),
                                      ('segment_stall', trace.closed, max(15, 3*worker.ctx.segment))]:
                age = now - (last or trace.launched or now)
                if trace.launched is not None and age > limit and kind not in trace.stalls:
                    trace.stalls.add(kind)
                    self.emit(cid, kind, round(age, 2))
            metrics = dict(write=spool.last_write, closed=spool.last_completed,
                           ping=ping.status.get(cid) if ping.enabled else None,
                           onvif=worker.subscription[0], free=health.get('free'))
            metrics.update(trace.rates(now))
            if self.extended(cid):
                manager = self.state.get('live_manager')
                stream = manager.stream_for(cid) if manager else None
                if stream:
                    try:
                        metrics['hls_playlist_updated'] = (stream.directory/'index.m3u8').stat().st_mtime
                    except OSError:
                        pass
                metrics.update(system=system, sensors=health.get('sensors'), sampled=health.get('at'),
                               queue=health.get('queue'), backlog=self.events.qsize())
            self.emit(cid, 'sample', metrics)
        if now >= self.next_cleanup:
            self.next_cleanup = now + 3600
            self.expire()

    def expire(self):
        if self.path.exists():
            with self.lock, closing(sqlite3.connect(self.path, timeout=.2)) as db, db:
                db.execute('DELETE FROM reports WHERE updated < ?', (time.time()-RETENTION,))

    def flush(self, cid, trace, now):
        with self.lock:
            if self.enabled and trace.active and self.traces.get(cid,trace) is trace:
                self._checkpoint(cid, trace, now)

    def _checkpoint(self, cid, trace, now):
        trace.flush_at = now + (60 if trace.failed and time.time()-trace.started > 120 else 10)
        done = not trace.failed and now >= trace.until
        # Checkpoint immediately, then in batches. Keep the first evidence on long outages.
        try:
            settings = self.state['settings']
            if shutil.disk_usage(self.path.parent).free < max(1, settings.disk_min_free_gb)*1024**3 + MAX_BYTES:
                raise OSError('reserve')
            with closing(sqlite3.connect(self.path, timeout=.2)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS reports(
                    id TEXT PRIMARY KEY, camera INTEGER, started REAL, updated REAL,
                    trigger TEXT, complete INTEGER, counts TEXT, payload BLOB)""")
                old = db.execute('SELECT payload FROM reports WHERE id=?', (trace.active,)).fetchone()
                rows = (json.loads(old[0]) if old else []) + list(trace.history)
                if len(rows) > 1024:
                    rows = retain(rows,1024,trace.counts)
                payload = json.dumps(rows, separators=(',', ':')).encode()
                db.execute('INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?,?,?,?)',
                           (trace.active, cid, trace.started, time.time(), trace.trigger, done,
                            json.dumps(trace.counts), payload))
                db.execute("""DELETE FROM reports WHERE id IN (
                    SELECT id FROM (SELECT id, SUM(length(payload)+1024)
                    OVER (ORDER BY updated DESC) AS total FROM reports) WHERE total>?)""", (MAX_BYTES,))
        except (OSError, sqlite3.Error):
            trace.counts['failed_checkpoints'] += 1
            self.write_failures += 1
            self.errors += 1
            return
        if done:
            trace.active = None
        trace.history.clear()

    def progress(self):
        now = time.monotonic()
        return {cid: [trace.active, max(0, int(trace.until-now+1)), trace.failed]
                for cid, trace in self.traces.copy().items() if trace.active}

    def reports(self, export=False, summary=False):
        if not self.path.is_file():
            return []
        try:
            with closing(sqlite3.connect(self.path, timeout=.3)) as db:
                db.row_factory = sqlite3.Row
                fields = 'camera,started,updated,trigger,complete,counts'
                if not summary:
                    fields += ',payload'
                rows = db.execute(f'SELECT {fields} FROM reports WHERE updated>=? ORDER BY updated DESC'
                                  + ('' if export else ' LIMIT 30'), (time.time()-RETENTION,))
                result = []
                for row in rows:
                    item = dict(row)
                    item['counts'] = json.loads(item['counts'])
                    if summary:
                        result.append(item)
                        continue
                    rows_data = json.loads(item.pop('payload'))
                    if export:
                        item['events'] = rows_data
                    else:
                        item['timeline'] = [r for r in rows_data if r[3] in TRIGGERS or r[3] in
                                            ('launch', 'first_frame', 'first_segment', 'waited', 'port_probe')][-24:]
                    result.append(item)
                return result
        except (sqlite3.Error, ValueError):
            self.errors += 1
            return []

    def clear(self):
        with self.lock:
            if self.path.exists():
                with closing(sqlite3.connect(self.path, timeout=.3)) as db, db:
                    db.execute('DELETE FROM reports')
            self.cleared_at = round(time.monotonic(), 3)
            for trace in self.traces.copy().values():
                trace.active = None
                trace.history.clear()
                trace.prehistory.clear()
                trace.counts.clear()
                trace.boot = self.cleared_at
