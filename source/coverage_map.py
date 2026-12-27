"""Common wall-time / media-time mapping for archive, integrity and export."""
from mp4_coverage import GAP_TOLERANCE

# Segment-list timestamps have six decimals, and track timescales differ.
# Permit at most one millisecond of rescaling noise on measured boundaries.
TICK = .001


def tolerance(meta):
    return TICK if meta.get('clock') in ('receive', 'rtp') else GAP_TOLERANCE


def estimated_clock(meta):
    """Only local receive timestamps anchor segments to the recorder clock."""
    return meta.get('clock') != 'receive'


def source_spans(meta, seconds):
    """Keep each source anchor. Missing files consume no playback time.
    An internal fragment hole, by contrast, also advances the MP4 clock.
    """
    estimated = estimated_clock(meta)
    offset = 0.
    skips = dict(meta.get('skips', ()))
    for i, (at, length) in enumerate(meta.get('segments', ())):
        offset += skips.get(i, 0)
        length = min(length, seconds-offset)
        if length <= 0:
            break
        yield at, length, offset, estimated, meta.get('motion')
        offset += length


def groups(meta, seconds):
    """Return wall start/end, playback start/end, and original mappings."""
    result = []
    for at, length, offset, *_ in source_spans(meta, seconds):
        if (not result or at-result[-1][1] > tolerance(meta)
                or offset-result[-1][3] > TICK):
            result.append([at, at+length, offset, offset+length, []])
        else:
            result[-1][1] = max(result[-1][1], at+length)
            result[-1][3] = offset+length
        result[-1][4].append((at, length, offset))
    return result


def align_rotation_edges(events):
    """Only reconcile sub-tick residuals on consecutive, measured episode parts.

    Never shift either MP4's media offsets or stitch independently triggered clips.
    """
    last = {}
    for event in events:
        episode = event.get('episode')
        if not episode or event.get('clock') not in ('receive', 'rtp'):
            continue
        previous = last.get(episode)
        if (previous and previous['part']+1 == event['part']
                and event['clock'] == previous['clock']
                and not (previous.get('interrupted') or event.get('interrupted'))
                and abs(event['start']-previous['end']) <= TICK):
            previous['end'] = event['start']
        last[episode] = event


def media_position(mapping, wall):
    """Clamp an uncertain legacy join to the preceding media boundary."""
    for at, length, offset in mapping:
        if wall < at+length:
            return offset + max(0., wall-at)
    _, length, offset = mapping[-1]
    return offset+length
