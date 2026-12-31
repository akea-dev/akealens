"""Display recorded detections only within visible coverage for their kind."""
import math

DETECTION_GAP_SECONDS = 30


def marker_kinds(record):
    """Use only the mode evidenced by the recording, never the current policy."""
    if record.get('continuous'):
        return ('motion', 'person')
    if record.get('recording_mode') == 'motion':
        return ('person',)
    return ()


def visible_detections(events, detections, *, until=math.inf):
    """Project one camera's receipts onto its ordered, visible recordings.

    Ranges use elapsed seconds, even across a clock change. Each kind starts a
    new group after a coverage break or more than 30 seconds of quiet. A quiet
    interval extends the display only once another actual detection arrives.
    """
    ranges = {'motion': [], 'person': []}
    for event in events:
        if event.get('deleted') or event.get('sequence_duplicate'):
            continue
        left, right = event['start'], min(event['end'], until)
        if left >= right:
            continue
        for kind in marker_kinds(event):
            coverage = ranges[kind]
            if coverage and left <= coverage[-1][1]:
                coverage[-1][1] = max(right, coverage[-1][1])
            else:
                coverage.append([left, right])

    result = []
    for kind, coverage in ranges.items():
        if not coverage:
            continue
        cursor = 0
        group = None
        for start, end in sorted((a, b) for a, b, k in detections if k == kind):
            if end <= start:
                continue
            while cursor < len(coverage) and coverage[cursor][1] <= start:
                cursor += 1
            for index in range(cursor, len(coverage)):
                left, right = coverage[index]
                if left >= end:
                    break
                a, b = max(start, left), min(end, right)
                if group is None or group[0] < left or a > group[1] + DETECTION_GAP_SECONDS:
                    group = [a, b, kind]
                    result.append(group)
                else:
                    group[1] = max(group[1], b)
                if b == right:
                    # Later rows start no earlier and cannot extend this range.
                    cursor = index + 1
    return sorted(result)
