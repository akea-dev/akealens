"""Coordinate continuous recording targets without delaying camera startup."""
import math
import threading


class RotationSchedule:
    """One advisory deadline per running continuous controller in this process."""

    def __init__(self):
        self._lock = threading.Lock()
        self._targets = {}

    def plan(self, owner, start, period, segment, *, first):
        """Shorten only the first part, in whole segments, to spread archive work."""
        duration = period
        with self._lock:
            if first:
                peers = [end for key, (end, interval) in self._targets.items()
                         if key is not owner and interval == period]
                if peers:
                    # Keep at least half a period and the usual five-segment floor.
                    # Prefer the longest part when the separation is sufficient.
                    floor = max(period / 2, 5 * segment)

                    def spacing(length):
                        nearest = min(abs(math.remainder(start + length - end, period))
                                      for end in peers)
                        return min(1.5 * segment, nearest)

                    candidates = range(period, math.ceil(floor) - 1, -segment)
                    duration = max(candidates, key=spacing, default=period)
            # Refresh from the real cut, which may be late due to a GOP or reconnect.
            self._targets[owner] = (start + duration, period)
        return duration

    def release(self, owner):
        with self._lock:
            self._targets.pop(owner, None)
