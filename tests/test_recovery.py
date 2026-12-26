import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from camera_recovery import Recovery


class RecoveryTest(unittest.TestCase):
    def test_simultaneous_outages_bound_endpoint_probes(self):
        from concurrent.futures import ThreadPoolExecutor
        from camera_recovery import probe
        from threading import Barrier

        ready = Barrier(5, timeout=5)
        release = Event()

        def blocked(*args, **kwargs):
            ready.wait()
            release.wait(5)
            raise OSError("offline")

        with patch("camera_recovery.socket.create_connection", side_effect=blocked) as connect, \
                ThreadPoolExecutor(max_workers=4) as pool:
            checks = [pool.submit(probe, ("offline", port)) for port in range(4)]
            try:
                ready.wait()
                self.assertIsNone(probe(("offline", 5)))
                self.assertEqual(connect.call_count, 4)
            finally:
                release.set()
            self.assertTrue(all(check.result() is False for check in checks))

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
