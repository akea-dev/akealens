import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.export_core import ExportError
from akealens.export_range import window, trim
from akealens_motion import join
from recording_fixture import recording_segments


class RangeTests(unittest.TestCase):
    def test_change_reserve_during_remux(self):
        from types import SimpleNamespace
        from akealens.daily_export import Exports
        from akealens.export_core import remux, GB
        job = Exports.__new__(Exports)
        job.settings = SimpleNamespace(disk_min_free_gb=50)
        reserve = job.reserve_bytes
        self.assertEqual(reserve(),50.5*GB)
        job.settings.disk_min_free_gb = 0
        self.assertEqual(reserve(),1.5*GB)
        with patch('shutil.disk_usage',return_value=SimpleNamespace(free=3*GB)) as space:
            def advance():
                if space.call_count:
                    job.settings.disk_min_free_gb = 4
            with self.assertRaisesRegex(ExportError,'Speicher'):
                remux([sys.executable,'-c','import time; time.sleep(5)'], Path.cwd(),
                      reserve, time.monotonic()+3, None, lambda *_:None, advance)
            self.assertGreaterEqual(space.call_count,2)

    @patch.dict(os.environ, TZ='Europe/Zurich')
    def test_server_clock(self):
        def parse(start, end, hours=4):
            return window(dict(start=start,end=end),hours,1800000000)
        a,b=parse('2026-12-01T23:00','2026-12-02T03:00')
        self.assertEqual(b-a,14400)
        with self.assertRaises(ExportError):
            parse('2026-12-01T23:00','2026-12-02T03:00:01')
        with self.assertRaises(ExportError):
            window(dict(day='2026-12-01'),4,1800000000)
        for start, end in [('2026-03-29T02:15','2026-03-29T03:15'),
                           ('2026-10-25T02:30','2026-10-25T03:00'),
                           ('2026-12-02T03:00','2026-12-02T02:00'),
                           ('2026-12-02T03:00','2026-12-02T03:00'),
                           ('2099-12-01T23:00','2099-12-02T01:00'),
                           ('','invalid')]:
            with self.assertRaises(ValueError):
                parse(start,end)
        a,b=parse('2026-03-29T01:30','2026-03-29T04:30')
        self.assertEqual(b-a,7200)

    def test_outward_video_and_audio_packets(self):
        def packets(path):
            return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_packets',
                '-show_data_hash','sha256','-show_entries','packet=flags,pts_time,duration_time,data_hash,stream_index',
                '-of','json',str(path)]))['packets']
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _,parts = recording_segments(root,duration=10,audio=True)
            source,copy = root/'source.mp4',root/'snapshot.mp4'
            join(parts,source)
            os.link(source,copy)
            before = packets(source)
            keys = [float(p['pts_time']) for p in before if p['stream_index']==0 and 'K' in p['flags']]
            for start,end in [(2.2,7.6), (2.2,2.25), (0,.01), (9.9,10.2)]:
                with self.subTest(start=start,end=end):
                    copy.unlink()
                    os.link(source,copy)
                    cut = trim(copy,start,end,0,time.monotonic()+30,lambda:None)
                    after = packets(copy)
                    first = max(t for t in keys if t<=start)
                    last = min((t for t in keys if t>=end),default=float('inf'))
                    self.assertAlmostEqual(cut[0],first,places=5)
                    self.assertAlmostEqual(cut[1] or float('inf'),last,places=5)
                    self.assertEqual(packets(source),before)
                    for stream in (0,1):
                        expected = [p['data_hash'] for p in before if p['stream_index']==stream and
                                    float(p['pts_time'])<last and
                                    float(p['pts_time'])+float(p['duration_time'])>first+.000001]
                        self.assertEqual([p['data_hash'] for p in after if p['stream_index']==stream],expected)

    def test_reordered_whole_clip_and_source_report(self):
        from akealens.export_range import report_coverage
        with tempfile.TemporaryDirectory() as d:
            source,_ = recording_segments(Path(d),duration=5,b_frames=2,audio=True)
            copy=source.with_name('snapshot.mp4')
            os.link(source,copy)
            self.assertIsNone(trim(copy,1.3,2.1,0,time.monotonic()+30,lambda:None))
            self.assertTrue(copy.samefile(source))
        self.assertEqual(report_coverage([(1,5),(4,6),(9,14)],2,12),
                         dict(requested=[2,12],source=[1,14],missing=3))

    def test_exact_boundary_and_internal_join(self):
        with tempfile.TemporaryDirectory() as d:
            source,_ = recording_segments(Path(d),duration=6)
            target=source.with_name('snapshot.mp4')
            os.link(source,target)
            self.assertIsNone(trim(target,1.5,4,0,time.monotonic()+30,lambda:None,exact_left=True))
            self.assertTrue(target.samefile(source))
            cut=trim(target,1,4,0,time.monotonic()+30,lambda:None)
            self.assertEqual(cut[:2],(1,4))
            self.assertAlmostEqual(cut[2].seconds,3)
