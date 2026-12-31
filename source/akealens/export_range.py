"""Archive-local input, half-open UTC selection and conservative stream-copy cuts."""
import json
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .export_core import ExportError, remux, reserve_bytes
from .archive_time import archive_zone, recording_intervals
from .media import NAME_RE
from recording_validation import validated_media
from coverage_map import source_spans, TICK
from join_evidence import partition


def instant(value, zone):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?', value):
        raise ValueError()
    wall = datetime.fromisoformat(value)
    if not 1970 <= wall.year <= 2100:
        raise ValueError()
    choices = {wall.replace(tzinfo=zone, fold=i).timestamp() for i in (0, 1)}
    if len(choices) != 1 or datetime.fromtimestamp(min(choices), zone).replace(tzinfo=None) != wall:
        raise ValueError()
    return choices.pop()


def window(raw, hours, now):
    zone = ZoneInfo(archive_zone())
    if 'day' in raw:
        if 'start' in raw or 'end' in raw:
            raise ValueError()
        start = instant(raw['day'] + 'T00:00', zone)
        end = instant((datetime.fromisoformat(raw['day']) + timedelta(days=1)).date().isoformat()+'T00:00', zone)
    else:
        start, end = (instant(raw.get(k), zone) for k in ('start', 'end'))
    check_window(start, end, hours, now)
    return start, end


def check_window(start, end, hours, now):
    if end - start > hours * 3600:
        raise ExportError('export_limit')
    if not start < end <= now:
        raise ValueError()


def candidates(cache, storage, start, end, pre):
    """Range lookup for modern media, path-index lookup for older cache rows."""
    rows = cache.execute("""SELECT key,value FROM coverage_media JOIN durations USING(key)
        WHERE start>=? AND start<? AND end>? AND value>0 ORDER BY start""",
        (start-86400, end, start))
    for key, seconds in rows:
        path = Path(key.rsplit('|', 3)[0])
        if NAME_RE.fullmatch(path.name) and path.parent.parent == storage.root:
            yield path, key, seconds
    day = datetime.fromtimestamp(start).date()-timedelta(days=1)
    while day <= datetime.fromtimestamp(end).date()+timedelta(days=1):
        prefix = str(storage._folder(day.isoformat())) + '/'
        for key, seconds in cache.execute("""SELECT key,value FROM durations LEFT JOIN coverage_media USING(key)
                WHERE key>=? AND key<? AND start IS NULL AND value>0""", (prefix, prefix[:-1]+'0')):
            path = Path(key.rsplit('|',3)[0])
            if not NAME_RE.fullmatch(path.name) or path.parent != storage._folder(day.isoformat()):
                continue
            ranges = recording_intervals(path, day.isoformat(), seconds, pre, None)
            if any(t < end and t+n > start for t, n, *_ in ranges):
                yield path, key, seconds
        day += timedelta(days=1)


def trim(target, left, right, reserve, deadline, cancelled, *, exact_left=False):
    """Return the retained [begin,end) on the video clock, or None for whole-file fallback.

    A None end retains the complete tail. Never open the hardlinked snapshot for writing.
    Internal overlap removal requires an exact join, unlike an outer boundary.
    """
    cancelled()
    temp = target.with_suffix('.cut')
    try:
        # Two bounded seeks, independent of the duration between the outer cuts.
        seeks = ','.join(f'{t:.9f}%+#1000' for t in (left, right) if t)
        probe = subprocess.run(['ffprobe','-v','error','-protocol_whitelist','file','-select_streams','v:0',
            '-read_intervals',seeks,'-show_entries',
            'stream=codec_name,has_b_frames,time_base,start_time:packet=pts,flags','-of','json',str(target)],
            capture_output=True, timeout=max(.1,min(10,deadline-time.monotonic())), check=True)
        data = json.loads(probe.stdout)
        video = data['streams'][0]
        if video['codec_name'] != 'h264' or video['has_b_frames'] or float(video['start_time']) != 0:
            return None
        num, den = map(int,video['time_base'].split('/'))
        keys = [int(p['pts']) for p in data['packets'] if 'K' in p['flags'] and 'D' not in p['flags']]
        first = max((k for k in keys if k*num <= left*den), default=0)
        last = min((k for k in keys if k*num >= right*den), default=None) if right else None
        begin, end = first*num/den, last*num/den if last is not None else None
        if exact_left:
            # A summed segment duration may fall just below its integer PTS.
            first = round(left*den/num)
            if first not in keys or abs(first*num/den-left) > 1e-6:
                return None
            begin = first*num/den
        if not first and end is None:
            return None
        if shutil.disk_usage(target.parent).free < reserve_bytes(reserve) + target.stat().st_size*2 + 64*1024**2:
            raise ExportError('Zu wenig freier Speicher für eine zusätzliche MP4-Datei.')
        # Include AAC packets straddling either outer edge. Avoid a floating-point
        # comparison on video PTS, especially at a keyframe exactly on the edge.
        vdrop = f'lt(pts,{first})'
        adrop = f'lte((pts+duration)*tb,{begin})' if first else '0'
        if exact_left and first:
            # An internal cut follows a complete preceding clip which already
            # owns the AAC packet straddling this shared segment boundary.
            adrop = f'lt(pts*tb,{begin})'
        if last is not None:
            vdrop += f'+gte(pts,{last})'
            adrop += f'+gte(pts*tb,{end})'
        command = ['ffmpeg','-nostdin','-v','error','-xerror','-progress','pipe:1','-nostats',
                   '-copyts','-protocol_whitelist','file','-i',str(target),
                   '-map','0:v:0','-map','0:a:0?','-c','copy',
                   '-bsf:v',f"noise=drop='{vdrop}'",'-bsf:a',f"noise=drop='{adrop}'",
                   '-avoid_negative_ts','make_zero','-f','mov' if target.suffix == '.mov' else 'mp4',str(temp)]
        if remux(command,target.parent,reserve,deadline,None,lambda *_:None,cancelled):
            return None
        media = validated_media(temp, None)
        if not media.seconds:
            return None
        temp.replace(target)
        return begin, end, media
    except (KeyError, IndexError, ValueError, ZeroDivisionError, subprocess.SubprocessError):
        return None
    finally:
        temp.unlink(missing_ok=True)


def source_ranges(path, seconds, pre, meta):
    """Map each evidenced wall interval to its offset in the concatenated file."""
    if not meta or not meta.get('segments'):
        return recording_intervals(path, path.parent.name[-10:], seconds, pre, meta)
    return list(source_spans(meta, seconds))


def report_coverage(spans, start, end, uncertain=()):
    """Report source timestamps independently of the output playback clock."""
    cursor = start
    gaps = []
    for a, b in sorted(spans):
        if min(a, end)-cursor > TICK:
            gaps.append([cursor, min(a,end)])
        cursor = max(cursor, b)
    if end-cursor > TICK:
        gaps.append([cursor,end])
    definite, unresolved = partition(gaps, uncertain)
    missing = sum(b-a for a,b in definite)
    return dict(requested=[start, end], source=[min(a for a,b in spans), max(b for a,b in spans)],
                missing=round(missing, 3),
                **({'uncertain_seconds': round(sum(b-a for a,b in unresolved), 6)} if unresolved else {}))
