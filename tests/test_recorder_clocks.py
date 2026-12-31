"""Run the controller on independent, deterministic wall and elapsed clocks."""
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import akealens_motion as motion
from camera_context import CameraContext
from event_receipt import Receipt
from recorder.journal import Event, snapshot


class RecorderClocks(unittest.TestCase):
    def drive(self, step, mode='quiet', fault=None, *, segments=False):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ctx = CameraContext('test', 'camera.invalid', data_dir=root, pre=0, segment=2, post=30,
                            rotation_default=600,
                            motion_events=frozenset({'continuous' if mode == 'continuous' else 'ismotion'}))
        ctx.ensure_dirs()
        stop = threading.Event()
        base = 1_700_000_000
        current = Receipt(base, 0)
        calls = dict(cleanup=[], journal=[], assembly=[])
        checkpoint = root/'motion-journal.json'
        if fault == 'assembly':
            clip = Event(base-4, base-1, interrupted=True)
            checkpoint.write_text(json.dumps(snapshot(None, [clip], [], {})))

        def tick(timeout):
            nonlocal current
            elapsed = current.monotonic + 1
            if elapsed == 302 and segments:
                calls['retained'] = len(motion.segments(ctx))
            if elapsed == 334:
                stop.set()
            current = Receipt(base + elapsed + (step if elapsed > 1 else 0), elapsed)
            if segments and not elapsed % 2:
                stamp = datetime.fromtimestamp(current.wall - 2, timezone.utc)
                (ctx.buffer_dir/stamp.strftime('%Y%m%d_%H%M%SZ.mp4')).write_bytes(b'closed')
            if mode == 'active' and elapsed == 1:
                return current, motion.EXTERNAL_TRIGGER, 'pulse'
            raise queue.Empty

        def record(action):
            if not stop.is_set():
                calls[action].append(current.monotonic)
                if fault == action and len(calls[action]) == 1:
                    raise OSError('one transient failure')

        real_write, real_prune = motion.write_json, motion.prune_buffer

        def write(path, payload):
            record('journal')
            real_write(path, payload)

        def prune(camera, protected, now):
            self.assertEqual(now, current.wall)
            record('cleanup')
            real_prune(camera, protected, now)

        with patch.object(Receipt, 'now', lambda: current), \
                patch.object(motion, 'time', SimpleNamespace(time=lambda: current.wall,
                                                            monotonic=lambda: current.monotonic)), \
                patch.object(motion, 'write_json', write), patch.object(motion, 'prune_buffer', prune), \
                patch.object(motion, 'save_clip', lambda *_: record('assembly')):
            motion.controller(ctx, SimpleNamespace(get=tick), stop)
        return calls

    def test_periodic_cleanup_and_retries_use_elapsed_time(self):
        for step in (0, -300, 300):
            for mode in ('quiet', 'active', 'continuous'):
                with self.subTest(step=step, mode=mode):
                    ticks = self.drive(step, mode)['cleanup']
                    self.assertEqual(ticks[:2], [1, 12])
                with self.subTest(step=step, mode=mode, fault='journal'):
                    ticks = self.drive(step, mode, 'journal')['journal']
                    self.assertEqual(ticks[:2], [1, 3])
            with self.subTest(step=step, fault='assembly'):
                ticks = self.drive(step, fault='assembly')['assembly']
                self.assertEqual(ticks, [1, 31])

    def test_quiet_disk_spool_remains_bounded_before_shutdown(self):
        for step in (0, -300, 300):
            with self.subTest(step=step):
                self.assertEqual(self.drive(step, segments=True)['retained'], 3)
