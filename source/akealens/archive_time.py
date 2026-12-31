"""Recorder-local calendar and recording times from already available evidence."""
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from coverage_map import estimated_clock, groups

EVENT = re.compile(r'\bevent (\d{2})-(\d{2})-(\d{2})(?:_(\d{1,18}))?\.(?:mp4|mov)$')


def archive_zone():
    return os.getenv('TZ') or str(Path('/etc/localtime').resolve()).partition('/zoneinfo/')[2] or 'UTC'


def day_bounds(day):
    """Use consecutive local midnights, including on days with a clock change."""
    day = date.fromisoformat(day)
    return (datetime.combine(day, datetime.min.time()).timestamp(),
            datetime.combine(day + timedelta(days=1), datetime.min.time()).timestamp())


def clock_epoch(day, hours, minutes, seconds=0):
    return datetime.fromisoformat(f'{day}T{int(hours):02}:{int(minutes):02}:{int(seconds):02}').timestamp()


def group_intervals(meta, mapped):
    """Reuse the caller's mapping, which can include playback-only joins."""
    return [[left, right-left, offset, estimated_clock(meta), meta['motion']]
            for left, right, offset, _, _ in mapped]


def recording_intervals(path, day, seconds, pre, meta):
    """Return wall start, duration, media offset, clock uncertainty and motion.

    A missing sidecar uses the historical pre-roll estimate. Never read the
    file here or substitute playback groups for individual export segments.
    """
    if meta and meta.get('segments'):
        return group_intervals(meta, groups(meta, seconds))
    if meta:
        return [(meta['start'], seconds, 0, False, meta['motion'])]
    m = EVENT.search(path.name)
    if m:
        motion = int(m[4]) / 1_000_000 if m[4] else clock_epoch(day, *m.groups()[:3])
        return [(motion - pre, seconds, 0, True, motion)]
    # Keep unrecognized files available without inventing a time range.
    return []
