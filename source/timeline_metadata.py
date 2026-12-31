"""Optional wall-clock metadata for local event files. No credentials or paths are stored."""
import json
import math
import re
from pathlib import Path

from durable_files import write_json
from join_evidence import valid_edge
from mp4_coverage import MAX_COVERAGE_RANGES, MAX_SEGMENT_SECONDS


def receipt_path(path):
    return Path(str(path) + '.nas')


def receipt(path):
    marker = receipt_path(path)
    try:
        if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 65536:
            raise ValueError
        info = json.loads(marker.read_bytes())
        device, inode, size, modified = info['identity']
        if not all(type(x) is int for x in (device, inode, size, modified)) or size <= 0:
            raise ValueError
        return info
    except (KeyError, TypeError, ValueError, OSError):
        raise FileNotFoundError(str(path)) from None


def archive_stat(path):
    from types import SimpleNamespace
    try:
        return path.stat()
    except FileNotFoundError:
        device, inode, size, modified = receipt(path)['identity']
        return SimpleNamespace(st_dev=device, st_ino=inode, st_size=size, st_mtime_ns=modified)


def archive_exists(path):
    if path.is_file():
        return True
    if path.exists() or path.is_symlink():
        return False
    try:
        receipt(path)
        return True
    except OSError:
        return False


def file_key(path, stat=None):
    """Stable identity shared by index writers, timeline and storage statistics."""
    stat = archive_stat(path) if stat is None else stat
    return f'{path}|{stat.st_ino}|{stat.st_size}|{stat.st_mtime_ns}'


def metadata_path(path):
    path = Path(path)
    return path.with_suffix('.mov.timeline.json' if path.suffix == '.mov' else '.timeline.json')


def valid_detections(rows):
    return isinstance(rows, list) and all(
        isinstance(row, list) and len(row) == 3 and row[2] in ('motion', 'person')
        and all(type(t) in (int, float) and math.isfinite(t) for t in row[:2])
        and row[0] < row[1] for row in rows)


def valid_people(rows):
    # Optional classifications must never invalidate the measured coverage.
    return (isinstance(rows, list) and len(rows) <= 1024 and all(
        isinstance(row, list) and len(row) == 3 and row[2] == 'person'
        and all(type(t) in (int, float) and 0 <= t < 253402214400 for t in row[:2])
        and row[0] < row[1] for row in rows))


def valid_triggers(rows):
    return isinstance(rows, list) and len(rows) <= 128 and all(
        isinstance(row, list) and len(row) == 2 and type(row[0]) in (int, float)
        and math.isfinite(row[0]) and isinstance(row[1], str)
        and 0 < len(row[1]) <= 64 and row[1].isprintable() for row in rows)


def _metadata_int(text):
    # Version 1 needs at most 64-bit counters and ordinary epoch seconds.
    # Let each field reject larger tokens as non-finite, like 1e999. This
    # avoids both the decoder's integer limit and overflow in math.isfinite
    # without discarding valid evidence alongside a bad optional field.
    return int(text) if len(text.lstrip('-')) <= 19 else math.inf


def read_metadata(path):
    try:
        p = metadata_path(path)
        if p.is_symlink() or p.stat().st_size > 65536:
            return None
        text = p.read_text(encoding='utf-8')
        try:
            raw = json.loads(text, parse_int=_metadata_int)
        except RecursionError:
            return None
        if not isinstance(raw, dict) or raw.get('version') != 1:
            return None
        for key in ('start', 'motion', 'requested_end'):
            if type(raw.get(key)) not in (int, float) or not 0 <= raw[key] < 253402214400:
                return None
        if not raw['start'] <= raw['requested_end'] or not raw['motion'] <= raw['requested_end']:
            return None
        result = {k: raw[k] for k in ('version', 'start', 'motion', 'requested_end')}
        native = raw.get('native_content')
        if (isinstance(native, list) and len(native) == 2
                and all(type(n) is int and 0 < n < 2**63 for n in native)):
            result['native_content'] = native
        if (raw.get('episode_version') == 1 and isinstance(raw.get('episode_id'), str)
                and re.fullmatch('[a-f0-9]{32}', raw['episode_id'])
                and type(raw.get('episode_start')) in (int, float)
                and math.isfinite(raw['episode_start']) and raw['episode_start'] <= raw['motion']
                and type(raw.get('part')) is int and 0 <= raw['part'] < 2**63
                and type(raw.get('final')) is bool):
            result.update({k: raw[k] for k in ('episode_version', 'episode_id', 'episode_start', 'part', 'final')})
        if valid_triggers(raw.get('triggers')):
            result['triggers'] = raw['triggers']
        if raw.get('continuous') is True:
            result['continuous'] = True
            if valid_detections(raw.get('detections')):
                result['detections'] = raw['detections']
        elif raw.get('recording_mode') in ('motion', 'person'):
            result['recording_mode'] = raw['recording_mode']
            if result['recording_mode'] == 'motion' and valid_people(raw.get('detections')):
                result['detections'] = raw['detections']
        if raw.get('stop_reason') in ('shutdown', 'reconfigure'):
            result['stop_reason'] = raw['stop_reason']
        if raw.get('interrupted') is True:
            result['interrupted'] = True
        gaps = raw.get('gaps')
        if isinstance(gaps, list) and all(
            isinstance(gap, list) and len(gap) == 2 and
            all(type(value) in (int, float) and math.isfinite(value) for value in gap)
            and gap[0] < gap[1] for gap in gaps
        ):
            result['gaps'] = gaps
        segments = raw.get('segments')
        if isinstance(segments, list) and 0 < len(segments) <= MAX_COVERAGE_RANGES and all(
            isinstance(segment, list) and len(segment) == 2 and
            all(type(value) in (int, float) and math.isfinite(value) for value in segment) and
            0 < segment[1] <= MAX_SEGMENT_SECONDS and
            result['start'] <= segment[0] and
            segment[0] + segment[1] <= result['requested_end'] + MAX_SEGMENT_SECONDS
            for segment in segments
        ):
            result['segments'] = segments
            if (raw.get('clock') in ('receive', 'rtp') and raw['start'] == segments[0][0]
                    and all(a[0] <= b[0] for a,b in zip(segments, segments[1:]))):
                result['clock'] = raw['clock']
            skips = raw.get('skips')
            if skips is not None:
                if not isinstance(skips, list) or not all(
                    isinstance(row, list) and len(row) == 2 and type(row[0]) is int
                    and 0 < row[0] < len(segments) and type(row[1]) in (int, float)
                    and 0 < row[1] <= MAX_SEGMENT_SECONDS for row in skips
                ) or len(dict(skips)) != len(skips):
                    return None
                result['skips'] = skips
            if result.get('clock') and not result.get('interrupted'):
                for key in ('head_clock', 'tail_clock'):
                    if valid_edge(raw.get(key)):
                        result[key] = raw[key]
                uncertain = raw.get('uncertain_joins')
                holes = dict(result.get('skips', ()))
                if (isinstance(uncertain, list) and 0 < len(uncertain) < len(segments)
                        and all(type(i) is int and 0 < i < len(segments) and i not in holes
                                and 0 < segments[i][0]-sum(segments[i-1]) <= 2 for i in uncertain)
                        and uncertain == sorted(set(uncertain))):
                    result['uncertain_joins'] = uncertain
        return result
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def write_metadata(path, data):
    write_json(metadata_path(path), data)
