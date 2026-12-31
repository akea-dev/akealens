"""Clip ownership within a single, oldest-first snapshot of closed segments."""
from bisect import bisect_left, bisect_right
import math
from operator import itemgetter


_start = itemgetter(0)


def select_segments(available, event, *, pre, segment, intervals=None, receive=None, remember=None):
    """Return owned segments in order. Only assembly checks actual predecessor coverage."""
    pre = pre if event.pre is None else event.pre
    first = event.start - pre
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
        # A filename can round the first selected GOP down across the
        # pre-roll boundary. Check its neighbour even in that case. Keep
        # rotation ownership and the returned keys in filename time.
        at, path = available[left - 1]
        check = left == len(available) or available[left][0] >= first
        overlap = False
        if pre and receive:
            clock = receive(available[left - 1:min(left + 1, right)])
            if clock:
                at = clock[0]
                if clock[1] > first:
                    overlap = True
                    if remember:
                        remember(event, (path.name, at))
            elif event.predecessor and path.name == event.predecessor[0]:
                # A restarted worker has no live CSV clock. Use the saved
                # anchor only to check this file, never to time later GOPs.
                at, overlap = event.predecessor[1], True
        if check or overlap:
            # An unreadable file can still contain requested frames. Leave
            # its preservation to assembly if reception established overlap.
            ranges = intervals(path) if intervals is not None else None
            if (intervals is None or (overlap and ranges is None)
                    or any(at + offset + duration > first for offset, duration in ranges or ())):
                left -= 1
    elif not event.episode_id and event.continuation and left == right:
        # Only old journals without durable part ownership can rescue a
        # late segment spanning the split when no successor is available.
        left = bisect_right(available, event.start, key=lambda pair: pair[0] + segment)
    return available[left:right]
