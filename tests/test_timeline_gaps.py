"""Evidence in bounded sidecars must survive omission of redundant gaps."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.timeline import intervals
from akealens.export_range import source_ranges
from akealens_motion import coverage_gaps
from mp4_coverage import MAX_COVERAGE_RANGES
from timeline_metadata import read_metadata, write_metadata


class TimelineGaps(unittest.TestCase):
    def test_annotation_limit(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'event.mp4'
            for count in (600, 601):
                segments = [[100+3*i, 1.5] for i in range(count)]
                gaps = coverage_gaps(segments)
                data = dict(version=1, start=100, motion=101, requested_end=1901, segments=segments)
                if len(gaps) + count <= MAX_COVERAGE_RANGES:
                    data['gaps'] = gaps
                write_metadata(path, data)
                spans = intervals(path, '2026-12-01', count*1.5, 0)
                self.assertEqual(len(spans), count)
                self.assertEqual(spans[1][:3], [103, 1.5, 1.5])
                self.assertEqual([tuple(s) for s in spans],
                                 source_ranges(path, count*1.5, 0, read_metadata(path)))
                self.assertEqual(intervals(path, '2026-12-01', 2, 0)[-1][1], .5)

    def test_segment_clock_precision_matches_export(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'event.mp4'
            for clock in ('rtp', None, 'receive'):
                meta = dict(version=1, start=100, motion=100, requested_end=104,
                            segments=[[100, 2], [102, 2]], clock=clock)
                write_metadata(path, meta)
                for spans in (intervals(path, '', 4, 0), source_ranges(path, 4, 0, read_metadata(path))):
                    self.assertTrue(spans)
                    self.assertEqual({s[3] for s in spans}, {clock != 'receive'})

    def test_midnight_and_jitter(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'event.mp4'
            meta = dict(version=1, start=86396, motion=86397, requested_end=86410)
            write_metadata(path, meta)
            self.assertEqual(intervals(path, '', 5, 0)[0][:3], (86396, 5, 0))
            meta['segments'] = [[86396,1.9],[86398,2],[86403,1.1]]
            write_metadata(path, meta)
            spans = intervals(path, '', 5, 0)
            self.assertEqual(len(spans), 2)
            self.assertEqual(spans[1][0], 86403)
            self.assertAlmostEqual(spans[1][2], 3.9)
