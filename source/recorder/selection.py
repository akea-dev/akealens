"""Clip ownership within a single, oldest-first snapshot of closed segments."""
from bisect import bisect_left, bisect_right
import math
from operator import itemgetter


_start = itemgetter(0)


def select_segments(available, event, *, pre, segment, intervals=None):
    """Return owned segments in order. Only assembly checks actual predecessor coverage."""
    first = event.start - (pre if event.pre is None else event.pre)
    last = event.end
    if event.triggers and event.triggers[-1][0] == last:
        # Zero post-roll can place the trigger exactly on a new GOP.
        last = math.nextafter(last, math.inf)

    if event.continuation:
        # The preceding rotation owns everything starting before this split.
        left = bisect_left(available, event.start, key=_start)
    else:
        nominal = event.nominal or segment
        # Compare the original end times. Subtracting from a floating point
        # boundary can round differently from adding to each segment start.
        left = bisect_right(available, first, key=lambda pair: pair[0] + nominal)
    right = bisect_left(available, last, key=_start)

    if event.episode_id and not event.continuation and left:
        # Protect a long GOP just before pre-roll. If the nominal window
        # already covers it, no extra media read is needed.
        older = bisect_left(available, first, key=_start) - 1
        if 0 <= older < left:
            at, path = available[older]
            if intervals is None or any(at + offset + duration > first
                                        for offset, duration in intervals(path) or ()):
                left = older
    elif not event.episode_id and event.continuation and left == right:
        # Only old journals without durable part ownership can rescue a
        # late segment spanning the split when no successor is available.
        left = bisect_right(available, event.start, key=lambda pair: pair[0] + segment)
    return available[left:right]
