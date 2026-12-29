"""Bounded, camera-local lifecycle evidence and archive notifications."""
from collections import OrderedDict
from dataclasses import dataclass, replace
import logging
import re
import threading

log = logging.getLogger('akealens.recording')
LIMIT = 128


def recording_id(filename):
    match = re.search(r'_(\d{1,18})\.(?:mp4|mov)$', filename)
    return match[1] if match else None


@dataclass(frozen=True)
class Activity:
    id: str
    start: float
    end: float
    phase: str
    since: float
    episode: str | None = None
    recording_mode: str | None = None


class RecordingActivity:
    def __init__(self, camera):
        self.camera = camera
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.events = OrderedDict()
        self.work = OrderedDict()
        self.overflow = False
        # One immutable snapshot per camera. No database writes on the
        # recording thread, and no replay of old notifications after restart.
        self.signals = (False, False, 0, 0)
        self.latest = None

    def update_signals(self, motion, person, now, initial):
        before_motion, before_person, motion_at, person_at = self.signals
        if motion and not before_motion and not initial:
            motion_at = now
        if person and not before_person and not initial:
            person_at = now
        self.signals = (motion, person, motion_at, person_at)

    def is_recording(self, now):
        with self.lock:
            return any(item.phase in ('recording', 'postroll') and item.start <= now <= item.end
                       for item in self.events.values())

    def track(self, id_, start, end, phase, now, episode=None, recording_mode=None):
        with self.lock:
            previous = self.events.get(id_)
            since = previous.since if previous and previous.phase == phase else now
            self.events[id_] = Activity(id_, start, end, phase, since, episode, recording_mode)
            self.events.move_to_end(id_)
            if len(self.events) > LIMIT:
                self.events.popitem(last=False)
        if since == now and (previous is None or previous.phase != phase):
            log.info('recording camera=%s event=%s phase=%s at=%.3f end=%.3f',
                     self.camera, id_, phase, now, end)

    def discard(self, id_):
        with self.lock:
            self.events.pop(id_, None)

    def phase(self, id_, phase, now):
        with self.lock:
            previous = self.events.get(id_)
            if previous is None:
                return False
            if previous.phase == phase:
                return True
            self.events[id_] = replace(previous, phase=phase, since=now)
        log.info('recording camera=%s event=%s phase=%s at=%.3f end=%.3f',
                 self.camera, id_, phase, now, previous.end)
        return True

    def awaiting_ack(self, id_):
        with self.lock:
            entry = self.events.get(id_)
            return bool(entry and entry.phase in ('recording', 'postroll', 'pending', 'assembling', 'persistence_error', 'assembly_error'))

    def acknowledge(self, id_, path, now):
        self.phase(id_, 'acknowledged', now)
        with self.lock:
            if len(self.work) >= LIMIT:
                self.overflow = True
            else:
                self.work[path] = None
            self.wake.set()

    def take(self):
        with self.lock:
            batch, overflow = tuple(self.work), self.overflow
            self.work.clear()
            self.overflow = False
            self.wake.clear()
            return batch, overflow

    def backlog(self, now):
        """Closed recordings still due for local publication, excluding the open tail."""
        with self.lock:
            ends = [item.end for item in self.events.values()
                    if item.phase in ('pending', 'assembling', 'acknowledged', 'archiving', 'validated')
                    or item.phase.endswith('_error')]
        return len(ends), max(0, now - min(ends)) if ends else 0

    def snapshot(self, start, end, now, segment, last_segment, recorder):
        with self.lock:
            entries = tuple(self.events.values())
        visible = []
        for item in entries:
            if item.phase == 'indexed' or now - item.since > 86400:
                continue
            stalled = (item.phase in ('recording', 'postroll') and
                       (recorder == 'disk_low' or now - max(item.since, last_segment or 0) > max(30, 3*segment)))
            if item.phase.endswith('_error') or stalled:
                status = 'delayed'
                cutoff = max(item.since, last_segment or 0) if stalled else item.since
            elif item.phase == 'recording':
                status, cutoff = 'recording', now
            else:
                delayed = item.phase in ('pending', 'assembling', 'acknowledged', 'archiving', 'validated', 'indexing') and now - item.since > 90
                status, cutoff = ('delayed' if delayed else 'processing'), now
            left, right = max(start, item.start), min(end, item.end, now, cutoff)
            if left < right:
                row = dict(id=item.id, start=left, end=right, status=status)
                if item.episode:
                    row['episode'] = item.episode
                if item.recording_mode:
                    row['recording_mode'] = item.recording_mode
                visible.append(row)
        return sorted(visible, key=lambda item: item['start'], reverse=True)
