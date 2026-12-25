import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from camera_recovery import Recovery


class RecoveryTest(unittest.TestCase):
    def test_staggered_return_and_stale_samples(self):
        now = 0
        stop = Event()

        def advance(delay):
            nonlocal now
            now += delay
            return False

        stop.wait = advance
        with patch('camera_recovery.time.monotonic', lambda: now), patch(
                'camera_recovery.random.uniform', return_value=4), patch('camera_recovery.probe') as check:
            for camera in range(5):
                recovery = Recovery()
                check.return_value = False
                recovery.wait('rtsp', ('test', 8554), stop, 8)
                self.assertFalse(recovery.offline())
                recovery.wait('onvif', ('test', 8080), stop, 8)
                self.assertTrue(recovery.offline())
                ready = now + 41
                check.side_effect = lambda _: now >= ready
                recovery.wait('rtsp', ('test', 8554), stop, 300)
                self.assertEqual(now - ready, 3)
                self.assertFalse(recovery.offline())
                check.side_effect = None
                check.return_value = None
                start = now
                recovery.wait('onvif', ('test', 8080), stop, 120)
                self.assertEqual(now - start, 120)
                self.assertFalse(recovery.offline())
