"""Deterministic recorder transitions without a real camera or elapsed retries."""
from dataclasses import replace
import os
from io import StringIO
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
from recorder.audio import RecordingAudio


def exited(*errors, frames=()):
    proc = Mock(stderr=StringIO("\n".join(errors)), stdout=StringIO("\n".join(frames)), returncode=1)
    proc.poll.return_value = 1
    return proc


class RecorderFaults(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = CameraContext("camera-1", "unreachable.invalid", disk_min_free_gb=1)
        self.stop = threading.Event()
        self.report = Mock()
        self.popen = subprocess.Popen
        self.launch = self.enterContext(patch("subprocess.Popen"))
        # Background workers must not consume the recorder's scripted free-space readings.
        self.disk = self.enterContext(patch("recorder.monitor.shutil")).disk_usage
        self.disk.return_value = SimpleNamespace(free=2**40)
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

    def test_feed_publication_failure_reaps_child(self):
        self.ctx = replace(self.ctx, recorder_copy=True)
        proc = exited()
        proc.poll.return_value = None
        with patch("akealens.live_source.RecorderFeed.reserve") as reserve:
            feed = reserve.return_value
            feed.output.return_value = []
            feed.publish.side_effect = RuntimeError("publish failed")
            with self.assertRaisesRegex(RuntimeError, "publish failed"):
                self.record(proc)
            feed.retire.assert_called_once_with(self.ctx)
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once_with(timeout=10)

    def test_real_pipes_closed_after_startup_exception(self):
        self.ctx = replace(self.ctx, recorder_copy=True)
        child = self.popen([sys.executable, "-c", "import time; time.sleep(30)"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        with patch("akealens.live_source.RecorderFeed.reserve") as reserve:
            reserve.return_value.output.return_value = []
            reserve.return_value.publish.side_effect = RuntimeError("failed")
            with self.assertRaisesRegex(RuntimeError, "failed"):
                self.record(child, video=Mock())
        self.assertIsNotNone(child.returncode)
        self.assertTrue(child.stdout.closed and child.stderr.closed)

    def test_reader_start_failure_preserves_exception_and_reaps_child(self):
        proc = exited()
        proc.poll.return_value = None
        with patch("threading.Thread.start", side_effect=RuntimeError("cannot start")):
            with self.assertRaisesRegex(RuntimeError, "cannot start"):
                self.record(proc, video=Mock())
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once_with(timeout=10)

    def test_feed_retire_failure_cannot_skip_process_cleanup(self):
        self.ctx = replace(self.ctx, recorder_copy=True)
        proc = exited()
        proc.poll.return_value = None
        with patch("akealens.live_source.RecorderFeed.reserve") as reserve:
            feed = reserve.return_value
            feed.output.return_value = []
            feed.retire.side_effect = RuntimeError("retire failed")
            with self.assertRaisesRegex(RuntimeError, "retire failed"):
                self.record(proc)
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once_with(timeout=10)

    def test_incident_failure_does_not_interrupt_progress_or_retry(self):
        from akealens.stream_diagnostics import Stream
        from recording_buffer import SegmentSpool

        incidents = Mock(enabled=True)
        incidents.extended.side_effect = RuntimeError("telemetry unavailable")
        incidents.emit.side_effect = RuntimeError("telemetry unavailable")
        stream = Stream(SimpleNamespace(state={"incidents": incidents}), 1, 5)
        spool = Mock(spec=SegmentSpool, diagnostics=stream, clocks={}, latest_segment=None, audio=RecordingAudio())
        self.ctx = replace(self.ctx, segment_spool=spool)
        video = Mock()
        self.record(exited("[error] Connection reset", frames=("frame=1",)), video=video)
        self.assertEqual(self.waits, [10])
        self.assertGreater(stream.skipped, 0)
        self.assertEqual(len([c for c in video.call_args_list if c.args[0] is not None]), 1)

    def test_verified_segment_prevents_startup_fallback_when_frames_are_missing(self):
        from recording_buffer import SegmentSpool

        spool = Mock(spec=SegmentSpool, diagnostics=None, clocks={}, last_write=None, audio=RecordingAudio(),
                     latest_segment=(self.root / "video.mp4", 100., 100.))
        self.ctx = replace(self.ctx, segment_spool=spool)
        first = exited("[warning] timestamps are unset", "[error] Connection reset")
        first.poll.side_effect = [None, None, 1, 1]
        video = Mock()
        with patch("recorder.monitor.completed_video", return_value=100.) as verify:
            self.record(first, exited(), video=video, limit=4)
        verify.assert_called_once()
        video.assert_any_call(100.)
        command = self.launch.call_args.args[0]
        self.assertEqual(command[command.index("-use_wallclock_as_timestamps") + 1], "0")

    def test_native_mux_failure_falls_back_once_without_a_restart_loop(self):
        from recording_buffer import SegmentSpool

        spool = Mock(spec=SegmentSpool, diagnostics=None, clocks={}, latest_segment=None, audio=RecordingAudio())
        self.ctx = replace(self.ctx, native_audio=True, segment_spool=spool)
        with patch('recorder.command.native_fallback_reason', return_value='') as probe:
            self.record(exited("Could not find tag for codec"), exited("Could not find tag for codec"))
            probe.assert_called_once()
        commands = [c.args[0] for c in self.launch.call_args_list]
        self.assertEqual([cmd[cmd.index('-c:a')+1] for cmd in commands], ['copy', 'aac'])
        self.assertEqual(self.waits, [10])
        self.assertEqual(spool.audio.snapshot()['reason'], 'unreliable')

    def test_disk_pressure_while_running_reaps_before_pause(self):
        self.disk.side_effect = [SimpleNamespace(free=gb * 1024**3) for gb in (2, 0, 0, 0)]
        proc = exited()
        proc.poll.return_value = None
        self.record(proc, limit=2)
        self.assertEqual(self.waits, [10, 30])
        proc.terminate.assert_called_once()
        self.launch.assert_called_once()
        self.report.assert_called_with("disk_low")

    def test_stop_kills_and_reaps_unresponsive_process(self):
        proc = exited()
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 10), -9]
        self.record(proc)
        self.assertEqual(self.waits, [2])
        self.assertEqual(proc.method_calls[-4:], [call.terminate(), call.wait(timeout=10),
                                                  call.kill(), call.wait()])

    def test_startup_watchdog_ignores_stale_output(self):
        first = exited()
        first.poll.return_value = None
        with patch("time.monotonic", lambda: 1000 + sum(self.waits)), \
                patch("recorder.monitor.Storage.signature", return_value=(1, "old.mp4", 999)):
            self.record(first, limit=31)
        self.assertEqual(self.waits, [2] * 30 + [10])
        first.terminate.assert_called_once()
        self.assertNotIn("recording", [event.args[0] for event in self.report.call_args_list])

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
        with patch("time.monotonic", lambda: now), patch("time.time", lambda: now), \
                patch("recorder.monitor.Storage.signature", return_value=(1000_000_000_000, "new.mp4", 999)):
            self.record(first, second)
        self.assertEqual(waits, [2] * 45 + [10, 5])
        first.terminate.assert_called_once()
        second.terminate.assert_not_called()
