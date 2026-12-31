"""Recorder regressions using a local FFmpeg sample and a deterministic event clock."""
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from io import StringIO
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens_motion import Event, controller, save_clip, save_pending, segments
from akealens_recorder import record_loop
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from camera_worker import CameraWorker
from event_receipt import Receipt
from timeline_metadata import read_metadata


class RecorderReliability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.storage = LocalStorage(root / 'archive', 'Tapo')
        self.ctx = CameraContext('camera', 'localhost', data_dir=root, segment=5,
                                 pre=0, storage=self.storage)
        self.ctx.ensure_dirs()

    def sample(self):
        if not shutil.which('ffmpeg'):
            self.skipTest('FFmpeg required')
        path = self.ctx.data_dir / 'sample.mp4'
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'color=size=32x32:duration=1', '-c:v', 'mpeg4', str(path)], check=True)
        return path.read_bytes()

    def test_fall_back_and_pending_files_survive_archiving(self):
        old_tz = os.environ.get('TZ')
        def restore():
            if old_tz is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = old_tz
            time.tzset()
        self.addCleanup(restore)
        os.environ['TZ'] = 'Europe/Zurich'
        time.tzset()
        sample = self.sample()
        stamps = []
        for hour in (0, 1):
            utc = datetime(2026, 10, 25, hour, 30, tzinfo=timezone.utc)
            stamps.append(utc.timestamp())
            (self.ctx.buffer_dir / utc.strftime('%Y%m%d_%H%M%SZ.mp4')).write_bytes(sample)
            self.assertTrue(save_clip(self.ctx, Event(stamps[-1], stamps[-1] + 4)))
        legacy = self.ctx.buffer_dir / '20261025_013000.mp4'
        legacy.write_bytes(sample)
        self.assertNotIn(legacy, [path for _, path in segments(self.ctx)])
        self.assertTrue(legacy.exists())
        day = self.ctx.events_dir / '20261025'
        (day / '013000.mp4').write_bytes(sample)
        save_pending(self.ctx)
        archived = list(self.storage.root.rglob('*.mp4'))
        self.assertEqual(len(archived), 3)
        self.assertTrue(any(p.name.endswith('event 01-30-00.mp4') for p in archived))
        repeated = [p for p in archived if '02-30-00_' in p.name]
        self.assertEqual(sorted(read_metadata(p)['motion'] for p in repeated), stamps)
        self.assertFalse(list(day.glob('*.mp4')))

    def test_spool_uses_utc_and_keeps_pending_files_readable(self):
        from recording_buffer import FILE_RE
        from akealens.pending import CLIP_RE
        self.assertIsNone(FILE_RE.fullmatch('20261025_013000.mp4'))
        self.assertTrue(FILE_RE.fullmatch('20261025_013000Z.mp4'))
        self.assertTrue(CLIP_RE.fullmatch('013000.mp4'))
        self.assertTrue(CLIP_RE.fullmatch('013000_1792891800000000.mp4'))

    def test_archive_status_is_independent_of_recorder(self):
        worker = CameraWorker(self.ctx, Mock())
        worker._recording_status('recording', 123)
        worker._report('archive_state', 'error')
        self.assertEqual(worker.archive_state, 'error')
        self.assertEqual(worker.recorder, ('recording', 123))
        worker._report('archive_state', 'ok')
        self.assertEqual(worker.archive_state, 'ok')

    def test_corrupt_event_does_not_block_next_clip_or_pin_ring(self):
        sample = self.sample()
        bad = self.ctx.buffer_dir / '19700101_000140Z.mp4'
        bad.write_bytes(b'invalid video')
        (self.ctx.buffer_dir / '19700101_000320Z.mp4').write_bytes(sample)
        journal = self.ctx.data_dir / 'motion-journal.json'
        journal.write_text(json.dumps({'pending': [{'start': 100, 'end': 104},
                                                  {'start': 200, 'end': 204}]}))
        stop = threading.Event()
        now = [300]
        def tick(timeout):
            now[0] += 1
            if now[0] > 410:
                stop.set()
            raise queue.Empty
        reports = Mock()
        with patch('akealens_motion.time.time', side_effect=lambda: now[0]), \
                patch.object(Receipt, 'now', side_effect=lambda: Receipt(now[0], now[0])):
            controller(self.ctx, Mock(get=tick), stop, reports)
        self.assertEqual(json.loads(journal.read_text())['pending'], [])
        self.assertEqual(len(list(self.ctx.events_dir.rglob('*.mp4'))), 1)
        saved = self.ctx.buffer_dir / 'quarantine' / '100000000'
        self.assertEqual((saved / bad.name).read_bytes(), b'invalid video')
        self.assertEqual(json.loads((saved / 'event.json').read_text())['end'], 104)
        self.assertFalse(list(self.ctx.buffer_dir.glob('*.mp4')))
        self.assertTrue(any('quarantine' in str(call) for call in reports.call_args_list))

    def test_recorder_reports_new_bytes_and_ignores_old_segment(self):
        worker = CameraWorker(self.ctx, Mock())
        segment = self.ctx.buffer_dir / 'old.mp4'
        segment.write_bytes(b'old')
        os.utime(segment, (100, 100))
        stop = threading.Event()
        states = []
        def poll(delay):
            states.append(worker.recorder)
            if len(states) == 1:
                current = self.ctx.buffer_dir / 'new.mp4'
                current.write_bytes(b'new')
                os.utime(current, (201, 201))
            else:
                stop.set()
        proc = Mock(stderr=StringIO())
        proc.poll.return_value = None
        with patch.object(stop, 'wait', side_effect=poll), \
                patch('shutil.disk_usage', return_value=SimpleNamespace(free=2**40)), \
                patch('akealens_recorder.time.time', return_value=200), \
                patch('subprocess.Popen', return_value=proc) as launch:
            record_loop(self.ctx, self.ctx.buffer_dir, 5, stop, worker._recording_status)
        self.assertEqual(states, [('waiting', None), ('recording', 201)])
        self.assertEqual(launch.call_args.kwargs['env']['TZ'], 'UTC')
        self.assertTrue(launch.call_args.args[0][-1].endswith('%H%M%SZ.mp4'))

        self.assertEqual(launch.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertIn('-nostdin', launch.call_args.args[0])

    def test_assembly_leaves_parent_pipe_unread(self):
        self.sample()
        source = self.ctx.data_dir / 'sample.mp4'
        script = """
import sys
from pathlib import Path
from recording_stop import Drain
from akealens_motion import join
source = Path(sys.argv[1])
for n, plan in enumerate((None, Drain())):
    join([source], source.with_name(f'clip{n}.mp4'), plan)
print(sys.stdin.read())
"""
        result = subprocess.run([sys.executable, '-c', script, source], cwd=Path(__file__).resolve().parents[1]/'source',
                                input='qquit', text=True, capture_output=True, timeout=30, check=True)
        self.assertEqual(result.stdout.strip(), 'qquit')

    def test_rtsp_decode_keeps_distinct_subframe_timestamps(self):
        from rtsp.run import check_video_dts, decode
        path = self.ctx.data_dir / 'cadence.mp4'
        subprocess.run([
            'ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            'testsrc2=s=96x64:r=15:d=12', '-vf', r'settb=1/15360,setpts=PTS+if(eq(N\,80)\,535\,0)',
            '-fps_mode:v', 'passthrough', '-enc_time_base:v', '1:15360',
            '-c:v', 'libx264', '-bf', '0', '-g', '15',
            '-video_track_timescale', '15360',
            '-movflags', 'frag_keyframe+empty_moov+default_base_moof', path,
        ], check=True, timeout=20)
        stamps = check_video_dts(path)
        self.assertEqual(len(stamps), 180)
        self.assertEqual(stamps[81] - stamps[80], 1024 - 535)
        decode(path, silent=True)
        for stamps in ([], [0, None], [0, 1, 1], [0, 2, 1]):
            data = json.dumps({'packets': [{'dts': t} if t is not None else {} for t in stamps]})
            with patch('rtsp.run.subprocess.check_output', return_value=data):
                with self.assertRaisesRegex(ValueError, 'video DTS'):
                    check_video_dts(path)

    def test_only_planned_reconnects_and_durable_stops_pass(self):
        from rtsp.run import check_capture
        plan = SimpleNamespace(durable=True, budget=Mock())
        plan.budget.remaining.return_value = 5
        for scenario, count in [('normal', 1), ('rotate', 1), ('during', 2), ('between', 2)]:
            check_capture(scenario, count, plan)
            for wrong in (count - 1, count + 1):
                with self.assertRaises(AssertionError):
                    check_capture(scenario, wrong, plan)
        plan.durable = False
        with self.assertRaises(AssertionError):
            check_capture('normal', 1, plan)
        plan.durable = True
        plan.budget.remaining.return_value = 0
        with self.assertRaises(AssertionError):
            check_capture('normal', 1, plan)

    def test_video_progress_only_reports_increasing_frames(self):
        from recorder.monitor import pump_video_progress
        report = Mock()
        proc = SimpleNamespace(stdout=['frame=0', 'frame=bad', 'frame=3',
                                       'total_size=500', 'frame=3', 'frame=4'])
        with patch('akealens_recorder.time.time', side_effect=[101, 102]):
            pump_video_progress(proc, report)
        self.assertEqual([call.args[0] for call in report.call_args_list], [101, 102])

    def test_disk_pause_reaches_worker_without_camera(self):
        worker = CameraWorker(self.ctx, Mock())
        stop = threading.Event()
        with patch.object(stop, 'wait', side_effect=lambda delay: stop.set()), \
                patch('shutil.disk_usage', return_value=Mock(free=0)):
            record_loop(self.ctx, self.ctx.buffer_dir, 5, stop, worker._recording_status)
        self.assertEqual(worker.recorder, ('disk_low', None))


if __name__ == '__main__':
    unittest.main()
