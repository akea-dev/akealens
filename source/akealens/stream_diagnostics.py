"""Best-effort stage evidence. No recording or ONVIF decision depends on it."""
from collections import deque
from datetime import datetime, timezone
from contextlib import closing
import sqlite3
import time

from mp4_coverage import GAP_TOLERANCE, segment_profile


class VideoStats:
    """Decode-time one-second bins, anchored to the first video sample."""
    def __init__(self):
        self.origin = self.key = None
        self.total = self.largest = self.peak = self.current = self.count = 0
        self.bucket = 0
        self.gops = []
        self.longest = []

    def __call__(self, tick, duration, size, scale, sync):
        if self.origin is None:
            self.origin = tick
        second = (tick-self.origin)//scale
        if self.bucket != second:
            self.bucket, self.current = second, 0
        self.current += size
        self.total += size
        self.peak = max(self.peak,self.current)
        self.largest = max(self.largest,size)
        if sync:
            if self.key and len(self.gops)<32:
                self.gops.append((self.count-self.key[0],(tick-self.key[1])/scale))
            self.key = self.count,tick
        if len(self.longest)<8 or duration/scale>self.longest[0][0]:
            self.longest.append((duration/scale,self.count,(tick-self.origin)/scale,
                                 self.count-self.key[0] if self.key else None))
            self.longest.sort()
            self.longest = self.longest[-8:]
        self.count += 1

    def report(self, duration):
        return dict(video_bytes=self.total,largest_bytes=self.largest,
                    mean_bps=round(8*self.total/duration),peak_bin_bps=8*self.peak,
                    sync_intervals_frames_s=self.gops or None,longest=self.longest)


class Stream:
    def __init__(self, monitor, camera, seconds, clocks=None):
        self.monitor, self.camera, self.seconds = monitor, camera, seconds
        self.clocks = clocks
        self.incidents = getattr(monitor, 'state', {}).get('incidents')
        self.reset()
        self.evidence('worker', time.monotonic_ns())

    def evidence(self, kind, *values):
        if self.incidents:
            try:
                self.incidents.emit(self.camera, kind, *values)
            except Exception:
                # Optional evidence must not abort startup or stop draining FFmpeg.
                self.skipped += 1

    def extended(self) -> bool:
        try:
            return bool(self.incidents and self.incidents.extended(self.camera))
        except Exception:
            self.skipped += 1
            return False

    def reset(self):
        self.media_request = None
        self.saved_names = deque(maxlen=256)
        self.queue = deque(maxlen=32)
        self.events = deque(maxlen=32)
        self.last = self.frame = self.closed = None
        self.cadence = 0.5
        self.starts = self.skipped = self.segments = self.samples = self.saved = 0
        self.delta = self.selected = self.output = None
        self.previous = None
        self.last_note = {}

    def note(self, stage, duration=None, at=None):
        now = self.monitor.clock() if at is None else at
        if stage in ('timing', 'hole', 'anchor', 'delay', 'late'):
            self.evidence(stage, duration, now)
        if stage in self.last_note and 0 <= now-self.last_note[stage] < 30:
            return
        self.last_note[stage] = now
        # Context only. A media GET can be buffering or downloading, and
        # does not prove decoding, playback speed, or a causal relationship.
        recent = self.media_request
        if stage != 'media' and recent is not None and 0 <= now-recent <= 15:
            self.note('media', at=recent)
        if len(self.events) == self.events.maxlen:
            self.skipped += 1
        health = getattr(getattr(self.monitor, 'state', {}).get('health'), 'current', {})
        temp = health.get('sensors', {}).get('temperature', {}).get('value')
        self.events.append((now, stage, duration, self.delta, self.segments,
                            self.selected if stage == 'assembly' else None,
                            self.output if stage == 'assembly' else None,
                            health.get('at'), health.get('free'), health.get('queue'), temp))

    def observe(self, kind, *values):
        # Called from independent producers. Never wait for a consumer or perform I/O.
        if self.incidents:
            if kind == 'segment':
                self.evidence('segment', self.segments + 1)
            elif kind in ('receipt', 'collision', 'persistence'):
                self.evidence('write_error', kind)
            elif kind == 'selection' and self.extended():
                self.evidence('selection_count', len(values[1]))
        if kind == 'write_latency':
            if self.extended():
                self.evidence('write_latency', *values)
            return
        if not self.monitor.enabled:
            return
        now = time.monotonic()
        if kind == 'frame':
            frame, = values
            if frame == self.frame:
                return
            if self.frame is not None:
                elapsed = now-self.last
                self.delta = frame-self.frame
                if self.delta < 0:
                    self.note('reset')
                elif elapsed > max(5, 6*self.cadence):
                    self.note('delay', elapsed)
                else:
                    self.cadence = .8*self.cadence + .2*elapsed
            self.frame, self.last = frame, now
        elif kind == 'start':
            if self.starts:
                self.note('restart')
            self.starts += 1
            self.frame = self.last = self.delta = None
        elif kind == 'saved':
            self.saved += 1
            if values and values[0].endswith(('Z.mp4', 'Z.mov')):
                stamp = datetime.strptime(values[0][:-4], '%Y%m%d_%H%M%SZ').replace(tzinfo=timezone.utc)
                self.saved_names.append((stamp.timestamp(), values[0]))
        elif kind == 'selection':
            event, paths, pre = values
            if not event.episode_id or event.interrupted:
                return  # Recovery can deliberately omit invalid parts.
            # Compare only previously persisted nominal candidates from this
            # worker. Exclude predecessor GOPs and earlier rotation ownership.
            names = {path.name for path in paths}
            first = event.start - (pre if event.pre is None else event.pre)
            for stamp, name in self.saved_names.copy():
                if name in names:
                    continue
                if stamp < event.end and (stamp >= event.start if event.continuation else
                                          stamp + (event.nominal or self.seconds) > first):
                    self.note('selection')
                    break
        elif kind in ('segment', 'assembly'):
            if kind == 'segment':
                self.segments += 1
                if self.closed is not None and now-self.closed > max(3*self.seconds, self.seconds+5):
                    self.note('late', now-self.closed)
                self.closed = now
            if len(self.queue) == self.queue.maxlen:
                self.skipped += 1
            self.queue.append((kind, self.monitor.clock(), self.segments, values))
            self.monitor.wake()
        else:
            self.note(kind)

    def inspect(self):
        kind, at, number, values = self.queue.popleft()
        path, *extra = values
        if kind == 'assembly':
            self.selected, self.output = extra[0], None
            info = segment_profile(path)
            if not info or self.selected is None or info.samples is None:
                self.skipped += 1
                return
            self.output = info.samples
            if self.extended():
                self.evidence('assembled', self.selected, self.output)
            if self.selected != self.output:
                self.evidence('assembly_mismatch', self.selected, self.output)
                self.note('assembly', at=at)
            return
        info = self.inspect_video(path, at, number) if self.extended() else segment_profile(path)
        if not info or info.samples is None:
            self.skipped += 1
            self.previous = None
            return
        self.samples += info.samples
        if len(info.intervals) > 1:
            self.note('hole', sum(b[0]-a[0]-a[1] for a,b in zip(info.intervals, info.intervals[1:])), at)
        if info.longest > max(1, 8*info.duration/info.samples):
            self.note('timing', info.longest, at)
        if not path.name.endswith(('Z.mp4', 'Z.mov')):
            self.previous = None
            return
        anchor = datetime.strptime(path.name[:-4], '%Y%m%d_%H%M%SZ').replace(tzinfo=timezone.utc).timestamp()
        if self.previous is not None:
            gap = anchor-self.previous
            # The initial partial GOP does not establish a steady boundary.
            if abs(gap) > GAP_TOLERANCE and number > 2:
                self.note('anchor', abs(gap), at)
        self.previous = anchor+info.duration

    def inspect_video(self, path, at, number):
        details = VideoStats()
        info = segment_profile(path, details=details)
        if info and info.samples and self.extended() and path.name.endswith(('Z.mp4', 'Z.mov')):
            anchor = datetime.strptime(path.name[:-4], '%Y%m%d_%H%M%SZ').replace(tzinfo=timezone.utc).timestamp()
            clock = self.clocks.get(path.name) if self.clocks else None
            try:
                size = path.stat().st_size
            except OSError:
                size = None  # A RAM segment can move after the profile was read.
            stats = dict(details.report(info.duration), closed_epoch_s=at, file_bytes=size,
                         clock=clock[2] if clock else None, sequence=clock[4] if clock else None,
                         start_epoch_s=clock[0] if clock else None)
            self.evidence('video', number, anchor, info.duration, info.samples, info.longest, stats)
        return info

    def summary(self):
        return dict(camera=self.camera, frames=self.frame, delta=self.delta,
                    age=round(time.monotonic()-self.last, 1) if self.last is not None else None,
                    segments=self.segments, samples=self.samples, saved=self.saved,
                    skipped=self.skipped, queued=len(self.queue), selected=self.selected, output=self.output)


def collect(monitor):
    # One bounded turn on the existing health loop, after independent audit work.
    deadline = time.monotonic()+.025
    for stream in list(monitor.streams.values()):
        if stream.queue and time.monotonic() < deadline:
            try:
                stream.inspect()
            except Exception:
                stream.skipped += 1
    if time.monotonic() < monitor.next_stream_flush:
        return
    monitor.next_stream_flush = time.monotonic()+30
    batches = [(s, list(s.events.copy())) for s in list(monitor.streams.values()) if s.events]
    if not batches:
        return
    # A separate zero-wait transaction must never hold the application's DB lock.
    with closing(sqlite3.connect(monitor.db.path, timeout=0)) as conn, conn:
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executemany('''INSERT INTO stream_observations(camera,at,stage,duration,delta,segments,
                            selected,output,sampled,free,backlog,temperature) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                         [(s.camera, *row) for s, rows in batches for row in rows])
        conn.execute('DELETE FROM stream_observations WHERE id <= (SELECT max(id)-2048 FROM stream_observations)')
    for stream, rows in batches:
        for row in rows:
            if stream.events and stream.events[0] == row:
                stream.events.popleft()
