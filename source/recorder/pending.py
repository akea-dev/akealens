"""Pending clip order and journal transitions, independent of threads and I/O."""
from typing import NamedTuple

from .journal import event_id

TAIL_GRACE_SECONDS = 30
RETRY_SECONDS = 30
QUARANTINE_AFTER = 3


class _Retry(NamedTuple):
    failures: int
    epoch: float     # Preserve the journal value exactly across checkpoints.
    deadline: float  # Valid only in this worker's monotonic clock domain.


_NO_RETRY = _Retry(0, 0, 0)


class PendingClips:
    """Only the controller mutates this ledger.

    A worker can return a file, request a split, or fail. None of these
    outcomes releases sources. The controller commits the resulting snapshot
    before acknowledging completed files and permitting pruning.
    """

    def __init__(self, clips, retries, now):
        self.clips = clips
        self.retries = {
            key: _Retry(count, epoch, now.monotonic + min(RETRY_SECONDS, max(0, epoch - now.wall)))
            for key, (count, epoch) in retries.items()
        }
        self._uncommitted = []

    def journal_retries(self):
        return {key: (retry.failures, retry.epoch) for key, retry in self.retries.items()}

    def heads(self):
        # A format change in the first part can renumber all successors.
        seen = set()
        for clip in self.clips:
            if clip.episode_id:
                if clip.episode_id in seen:
                    continue
                seen.add(clip.episode_id)
            yield clip

    def ready(self, now, segment, spooled, tail_ready):
        """Pick the first eligible episode head. Leave it protected in flight."""
        if self._uncommitted:
            return None
        for clip in self.heads():
            retry = self.retries.get(event_id(clip), _NO_RETRY)
            closed = spooled and clip.episode_id and not clip.final
            due = 0 if clip.interrupted or closed else clip.end + segment + 3
            # An attempted clip already passed the initial media wait.
            # A clock correction must not reintroduce it during backoff.
            if now.monotonic < retry.deadline or (not retry.failures and now.wall < due):
                continue
            # A late successor can still supply the final GOP. On a sustained
            # outage hand off the available portion after the existing grace.
            if (spooled and clip.final and not clip.interrupted
                    and now.wall < due + TAIL_GRACE_SECONDS and not tail_ready(clip)):
                continue
            return clip, retry.failures
        return None

    def retry(self, clip, now):
        key = event_id(clip)
        attempts = self.retries.get(key, _NO_RETRY).failures
        self.retries[key] = _Retry(attempts + 1, now.wall + RETRY_SECONDS, now.monotonic + RETRY_SECONDS)

    def _reserve(self, clip):
        used = {event_id(item) for item in self.clips if item is not clip}
        while event_id(clip) in used:
            clip.slot += 1

    def rename(self, clip):
        old = event_id(clip)
        clip.slot += 1
        self._reserve(clip)
        if old in self.retries:
            self.retries[event_id(clip)] = self.retries.pop(old)
        return str(old)

    def split(self, clip, parts, successors):
        """Insert both parts in order before any further assembly can start."""
        for other in (*self.clips, *successors):
            if other.episode_id == clip.episode_id and other.part > clip.part:
                other.part += 1
                other.episode_start = parts[0].episode_start
        index = self.clips.index(clip)
        self.clips[index:index + 1] = parts
        self.retries.pop(event_id(clip), None)
        for part in parts:
            self._reserve(part)

    def handoff(self, clip, target):
        """Exclude completed work from the next snapshot, not from protection."""
        self.clips.remove(clip)
        failures = self.retries.pop(event_id(clip), _NO_RETRY).failures
        self._uncommitted.append((clip, target if failures < QUARANTINE_AFTER else None))

    def protected(self):
        if not self._uncommitted:
            return self.clips
        return self.clips + [clip for clip, _ in self._uncommitted]

    def committed(self):
        """Called exclusively after a successful durable journal replacement."""
        completed = [(str(event_id(clip)), target) for clip, target in self._uncommitted]
        self._uncommitted.clear()
        return completed

    def shutdown_tail(self, busy, seconds):
        if self._uncommitted or not self.clips or busy or self.retries or seconds <= 10:
            return None
        last = self.clips[-1]
        return last if any(clip is last for clip in self.heads()) else None
