"""Marker projection from recorded evidence, without running the web application."""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.archive_detections import visible_detections


class ContinuousDetections(unittest.TestCase):
    def test_motion_bursts_in_the_detection_list(self):
        # Seconds since 01:26:00, newest first, across continuous files.
        parts = [dict(start=t, end=t+30, continuous=True) for t in range(0, 240, 30)]
        rows = [[t, t+duration, 'motion'] for t, duration in
                [(211, 2), (204, 3), (198, 1), (31, 2), (27, 3), (22, 2), (20, 1)]]
        self.assertEqual(visible_detections(parts, rows), [[20, 33, 'motion'], [198, 213, 'motion']])

    def test_each_kind_restarts_its_own_window_at_the_last_real_stop(self):
        parts = [dict(start=t, end=t+30, continuous=True) for t in range(0, 150, 30)]
        for kind in ('motion', 'person'):
            with self.subTest(kind=kind):
                rows = [[a, b, kind] for a, b in [(35, 45), (0, 5), (40, 42), (75, 81),
                                                   (35, 45), (111.001, 115), (112, 120)]]
                markers = visible_detections(parts, rows)
                self.assertEqual(markers, [[0, 81, kind], [111.001, 120, kind]])
                self.assertEqual(visible_detections(parts, markers), markers)

    def test_subsecond_person_and_motion_remain_independent(self):
        # Seconds since 02:26:00. The first detection displays as zero seconds.
        from timeline_metadata import valid_detections
        self.assertFalse(valid_detections([[42, 42, 'person']]))
        rows = [[42, 42.1, 'person'], [44, 45, 'person'], [49, 71, 'person'],
                [39, 40, 'motion'], [72, 74, 'motion']]
        self.assertTrue(valid_detections(rows))
        parts = [dict(start=0, end=100, continuous=True)]
        self.assertEqual(visible_detections(parts, rows),
                         [[39, 40, 'motion'], [42, 71, 'person'], [72, 74, 'motion']])

    def test_detections_cannot_fill_a_gap_or_reveal_deleted_video(self):
        parts = [dict(start=a, end=a+5, continuous=True, deleted=a==5) for a in (0,5,12)]
        self.assertEqual(visible_detections(parts, [[-1, 20, 'motion'], [6, 9, 'person']]),
                         [[0, 5, 'motion'], [12, 17, 'motion']])
        parts = [dict(start=0, end=5, continuous=True), dict(start=4, end=12),
                 dict(start=5.001, end=11, continuous=True)]
        rows = [[2, 4, 'motion'], [6, 8, 'motion'], [1, 10, 'person']]
        self.assertEqual(visible_detections(parts, rows),
                         [[1, 5, 'person'], [2, 4, 'motion'], [5.001, 10, 'person'], [6, 8, 'motion']])

    def test_repeated_and_skipped_clock_hours_use_elapsed_time(self):
        from zoneinfo import ZoneInfo
        zone = ZoneInfo('Europe/Zurich')
        for day, hour in [('2024-03-31', 1), ('2024-10-27', 2)]:
            start = datetime.fromisoformat(day + f'T0{hour}:59:55').replace(tzinfo=zone).timestamp()
            parts = [dict(start=start, end=start+120, continuous=True)]
            rows = [[start, start+2, 'person'], [start+32, start+33, 'person']]
            self.assertEqual(visible_detections(parts, rows), [[start, start+33, 'person']])

    def test_nested_detections_with_a_gap_do_not_revisit_the_previous_range(self):
        parts = [dict(start=0, end=10, continuous=True), dict(start=12, end=100, continuous=True)]
        rows = [[1, 25, 'person'], [3, 5, 'person'], [6, 19, 'person'], [9, 35, 'person'],
                [50, 52, 'person'], [83, 84, 'person']]
        self.assertEqual(visible_detections(parts, rows),
                         [[1, 10, 'person'], [12, 52, 'person'], [83, 84, 'person']])

    def test_only_markers_supported_by_the_recorded_mode_cross_file_edges(self):
        parts = [dict(start=0, end=10, continuous=True),
                 dict(start=10, end=20, recording_mode='motion'),
                 dict(start=20, end=30, recording_mode='person'),
                 dict(start=30, end=40),  # Legacy event clip, mode unknown.
                 dict(start=40, end=50, recording_mode='motion'),
                 dict(start=50, end=60, continuous=True)]
        rows = [[0, 60, 'motion'], [0, 60, 'person']]
        self.assertEqual(visible_detections(parts, rows),
                         [[0, 10, 'motion'], [0, 20, 'person'], [40, 60, 'person'], [50, 60, 'motion']])
        parts[1]['deleted'] = True
        self.assertEqual(visible_detections(parts, [[10, 20, 'person']]), [])

    def test_deleted_and_duplicate_parts_cannot_bridge_visible_coverage(self):
        parts = [dict(start=0, end=10, continuous=True),
                 dict(start=10, end=20, continuous=True, deleted=True),
                 dict(start=20, end=30, continuous=True, sequence_duplicate=True),
                 dict(start=30, end=40, continuous=True),
                 dict(start=40, end=50, recording_mode='motion')]
        rows = [[0, 50, 'person'], [0, 50, 'motion']]
        self.assertEqual(visible_detections(parts, rows, until=42),
                         [[0, 10, 'motion'], [0, 10, 'person'], [30, 40, 'motion'], [30, 42, 'person']])
