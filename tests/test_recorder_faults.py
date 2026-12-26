"""Deterministic recorder transitions without a real camera or elapsed retries."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens_recorder import record_loop
from camera_context import CameraContext
from camera_recovery import Recovery


def exited(*errors, frames=()):
    proc = Mock(stderr=errors, stdout=frames, returncode=1)
    proc.poll.return_value = 1
    return proc


class RecorderFaults(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = CameraContext("camera-1", "unreachable.invalid", disk_min_free_gb=1)
        self.stop = threading.Event()
        self.report = Mock()
        self.launch = self.enterContext(patch("subprocess.Popen"))
        self.disk = self.enterContext(patch("shutil.disk_usage", return_value=SimpleNamespace(free=2**40)))
        self.enterContext(patch.dict(os.environ, RECORDER_SOURCE_CLOCK=self.ctx.name))
        self.waits = []

        def wait(seconds):
            self.waits.append(seconds)
            if len(self.waits) >= self.limit:
                self.stop.set()
            return self.stop.is_set()

        self.stop.wait = wait

    def record(self, *processes, limit=1, video=None):
        self.limit = limit
        self.launch.side_effect = processes
        record_loop(self.ctx, self.root, 5, self.stop, self.report, video)

    def test_disk_pressure_during_reconnect_blocks_launch_until_space_returns(self):
        # Start, exit status, two low-space checks, retry, exit status.
        self.disk.side_effect = [SimpleNamespace(free=gb * 1024**3) for gb in (2, 2, 0, 1, 2, 2)]
        self.record(exited("Connection refused"), exited("timed out"), limit=4)
        self.assertEqual(self.waits, [10, 30, 30, 20])
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.report.call_args_list, [call("waiting"), call("waiting"),
                         call("disk_low"), call("disk_low"), call("waiting"), call("waiting")])

    def test_stop_interrupts_endpoint_retry_before_probe(self):
        from dataclasses import replace
        self.ctx = replace(self.ctx, recovery=Recovery())
        with patch("camera_recovery.probe") as probe:
            self.record(exited("Connection reset"))
        probe.assert_not_called()
        self.assertEqual(self.launch.call_count, 1)
        self.assertTrue(3 <= self.waits[0] <= 4)

    def test_disconnect_with_and_without_video_selects_next_clock(self):
        for warning, frames, expected in [
            ("timestamps are unset", (), "1"),
            ("timestamps are unset", ("frame=3",), "0"),
            ("non-monotonous DTS", ("frame=3",), "1"),
        ]:
            with self.subTest(warning=warning, frames=frames):
                self.stop.clear()
                self.waits.clear()
                first = exited(warning, "Connection reset", frames=frames)
                self.record(first, exited(), limit=2, video=Mock())
                command = self.launch.call_args.args[0]
                self.assertEqual(command[command.index("-use_wallclock_as_timestamps") + 1], expected)
                first.terminate.assert_not_called()

    def test_stop_kills_and_reaps_unresponsive_process(self):
        proc = exited()
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 10), -9]
        self.record(proc)
        self.assertEqual(self.waits, [2])
        self.assertEqual(proc.method_calls[-4:], [call.terminate(), call.wait(timeout=10),
                                                  call.kill(), call.wait()])

    def test_watchdog_then_long_run_resets_retry_delay(self):
        now = 1000
        waits = []

        def wait(delay):
            nonlocal now
            waits.append(delay)
            now += delay
            if len(waits) > 46:
                self.stop.set()

        first = exited()
        first.poll.return_value = None
        second = exited()

        def after_long_run():
            nonlocal now
            now += 301
            return 1

        second.poll.side_effect = after_long_run
        self.stop.wait = wait
        with patch("time.monotonic", lambda: now):
            self.record(first, second)
        self.assertEqual(waits, [2] * 45 + [10, 5])
        first.terminate.assert_called_once()
        second.terminate.assert_not_called()
