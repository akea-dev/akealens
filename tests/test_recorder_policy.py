"""Retry decisions independent of processes and timers."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from recorder.contracts import RecordingResult, StopReason
from recorder.recovery import RecoveryPolicy


class RetryPolicyTests(unittest.TestCase):
    def test_delay_cap_and_strict_reset_threshold(self):
        policy = RecoveryPolicy()
        for seconds, expected in zip([1] * 6 + [300, 301], [10, 20, 40, 80, 160, 300, 300, 5]):
            policy.evaluate(RecordingResult(StopReason.EXIT, 1, seconds, False, 0, {}, False), Mock())
            self.assertEqual(policy.delay, expected)

    def test_reconnect_requires_video_on_immediately_preceding_attempt(self):
        emit = Mock()
        policy = RecoveryPolicy()
        policy.launch(emit)
        for frames in (4, 0):
            result = RecordingResult(StopReason.EXIT, 1, 30, bool(frames), frames, {}, False)
            policy.evaluate(result, emit)
            policy.launch(emit)
        self.assertEqual(emit.call_args_list, [call("launch", "initial", 1),
                         call("launch", "reconnect", 2), call("launch", "retry", 3)])
