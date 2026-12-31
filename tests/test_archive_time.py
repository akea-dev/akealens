"""Archive calculations from supplied evidence, without a web application."""
import os
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens import archive_time
from akealens.archive_time import archive_zone, clock_epoch, day_bounds, recording_intervals


class ArchiveTime(unittest.TestCase):
    def test_calculations_do_not_load_routes_or_metadata_io(self):
        # Discovery may already have imported the entire application.
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from akealens.archive_detections import visible_detections
from akealens.archive_time import archive_zone, day_bounds, recording_intervals
archive_zone()
day_bounds('2026-03-29')
recording_intervals(Path('event 00-00-05.mp4'), '2026-03-29', 2, 10, None)
recording_intervals(None, '', 2, 10, dict(segments=[[100, 2]], motion=101))
visible_detections([dict(start=100, end=102, continuous=True)], [[100, 101, 'motion']])
calculations = {'akealens.archive_time', 'akealens.archive_detections'}
for name in sorted(sys.modules):
    if name in ('flask', 'timeline_metadata') or (name.startswith('akealens.') and name not in calculations):
        print(name)
"""
        source = Path(archive_time.__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, '-I', '-S', '-c', code, str(source)],
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [])

    def test_zurich_midnights_follow_the_recorder_clock(self):
        self.addCleanup(time.tzset)
        self.enterContext(patch.dict(os.environ, TZ='Europe/Zurich'))
        time.tzset()
        self.assertEqual(archive_zone(), 'Europe/Zurich')
        for day, hours in [('2026-03-29', 23), ('2026-07-01', 24), ('2026-10-25', 25)]:
            with self.subTest(day=day):
                midnight = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo('Europe/Zurich'))
                start, end = day_bounds(day)
                self.assertEqual((start, end), (midnight.timestamp(), (midnight + timedelta(days=1)).timestamp()))
                self.assertEqual(end - start, hours * 3600)
                self.assertEqual(clock_epoch(day, 23, 59, 59), end - 1)

    def test_missing_sidecar_uses_only_the_historical_pre_roll(self):
        day = '2026-10-25'
        midnight = day_bounds(day)[0]
        path = Path(f'Tapo {day} event 00-00-03.mp4')
        for pre in (0, 180):
            self.assertEqual(recording_intervals(path, day, 10, pre, None),
                             [(midnight+3-pre, 10, 0, True, midnight+3)])
        self.assertEqual(recording_intervals(Path('unknown.mov'), day, 10, 5, None), [])

    def test_microsecond_suffix_distinguishes_the_two_repeated_hours(self):
        day = '2026-10-25'
        local = datetime(2026, 10, 25, 2, 30, 0, 125000, tzinfo=ZoneInfo('Europe/Zurich'))
        for fold in (0, 1):
            motion = local.replace(fold=fold).timestamp()
            path = Path(f'Tapo {day} event 02-30-00_{int(motion*1_000_000)}.mov')
            self.assertEqual(recording_intervals(path, day, 8, 5, None), [(motion-5, 8, 0, True, motion)])
            meta = dict(start=motion-2, motion=motion)
            self.assertEqual(recording_intervals(path, day, 8, 5, meta), [(motion-2, 8, 0, False, motion)])
