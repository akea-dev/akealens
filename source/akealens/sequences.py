"""Presentation policy only. Keep evidence, deletion and retention per original file/episode."""
from hashlib import sha256
import json

from .export_core import compatible_h264_parameters

JOIN_US = 150_000


def adjacent(end, start):
    return abs(round(start * 1_000_000) - round(end * 1_000_000)) <= JOIN_US


def playback_groups(mapped):
    """Coalesce only wall-clock jitter. Never jump across missing MP4 media."""
    result = []
    for left, right, begin, stop, points in mapped:
        if result and adjacent(result[-1][1], left) and abs(result[-1][3]-begin) <= .001:
            result[-1][1] = max(result[-1][1], right)
            result[-1][3] = stop
            result[-1][4].extend(points)
        else:
            result.append([left, right, begin, stop, list(points)])
    return result


def compatible(left, right):
    # Consult the existing index only. Export validates unknown formats on demand.
    if left == right or not left or not right or '[]' in (left, right):
        return True
    try:
        a, b = (tuple(map(tuple, json.loads(value))) for value in (left, right))
        return compatible_h264_parameters(a, b)
    except (TypeError, ValueError, IndexError):
        return False


def shared_prefix(a, b):
    # Wall overlap alone cannot distinguish repeated packets from clock drift.
    # Require consecutive segment identities within the same capture run.
    left, right = a.get('_segments'), b.get('_segments')
    head, other = a.get('_head'), b.get('_head')
    if (not left or not right or not head or not other or head[0] != other[0]
            or a.get('offset', 0) or b.get('offset', 0)
            or not a['closed'] or not b['closed'] or a['episode'] == b['episode']):
        return 0
    index = other[1] - head[1]
    if not 0 <= index < len(left):
        return 0
    count = min(len(left)-index, len(right))
    if left[index:index+count] != right[:count]:
        return 0
    if (count == len(right)) != (b['end'] <= a['end']):
        return 0
    return count


def follows(a, b, shared=0):
    if not a or (not shared and (not adjacent(a['end'], b['start']) or b['end'] <= a['end'])):
        return False
    for item in (a, b):
        if (not item.get('episode') or item.get('deleted') or item.get('interrupted')
                or item.get('gapped') or item.get('outage')):
            return False
    if not compatible(a.get('_signature'), b.get('_signature')):
        return False
    if a['episode'] == b['episode']:
        return b['part'] == a['part'] + 1 and not a['final']
    return a['final'] and b['part'] == 0


def annotate(events):
    """One camera/day, sorted by wall time. Stable first key for growing playback.
    The download token covers every visible member, so stale selections fail closed.
    """
    events.sort(key=lambda e: (e['start'], e['end'], e.get('id', '')))
    run = []
    edge = None

    def finish():
        if not run:
            return
        token = (sha256(''.join(e['identity'] for e in run).encode()).hexdigest()
                 if len(run) > 1 else run[0]['identity'])
        for e in run:
            e.update(sequence=run[0]['identity'], sequence_token=token,
                     sequence_closed=all_closed, sequence_size=len(run))

    all_closed = True
    for e in events:
        for key in ('sequence_skip', 'sequence_duplicate', 'sequence_start'):
            e.pop(key, None)
        count = shared_prefix(edge, e) if edge and e.get('episode') and e['start'] < edge['end'] else 0
        if not follows(edge, e, count):
            finish()
            run = []
            edge = None
            all_closed = True
        elif count:
            segments = e['_segments']
            e['sequence_skip'] = sum(length for _, length in segments[:count])
            if count == len(segments):
                e['sequence_duplicate'] = True
            else:
                e['sequence_start'] = segments[count][0]
        if e.get('episode') and not e.get('deleted'):
            if edge is None or e['end'] > edge['end']:
                edge = e
            run.append(e)
            all_closed &= e['closed']
    finish()

    # Preserve whole-episode downloads across midnight unless the visible day
    # actually splits that episode at a discontinuity.
    first = {}
    split = set()
    for e in events:
        e.pop('_signature', None)
        e.pop('_segments', None)
        e.pop('_head', None)
        if 'sequence' in e:
            if first.setdefault(e['episode'], e['sequence']) != e['sequence']:
                split.add(e['episode'])
    for e in events:
        if e.get('episode') in split:
            e['split_episode'] = True
