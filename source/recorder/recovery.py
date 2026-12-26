"""Per-camera retry decisions. Never change clocks on a running process."""
from dataclasses import dataclass
from threading import Event
import time

from camera_context import CameraContext
from .contracts import Evidence, RecordingResult


@dataclass
class RecoveryPolicy:
    attempts: int = 0
    fallback: bool = False
    previous_video: bool = False
    delay: int = 5

    def launch(self, emit: Evidence) -> None:
        self.attempts += 1
        kind = "initial" if self.attempts == 1 else "reconnect" if self.previous_video else "retry"
        emit("launch", kind, self.attempts)

    def evaluate(self, result: RecordingResult, emit: Evidence) -> None:
        self.previous_video = result.video_detected
        # Unset startup PTS alone can be harmless on a healthy RTP stream.
        failed_start = result.return_code != 0 and not result.video_detected
        errors = result.errors
        if result.native_clock and (errors.get("timestamps") or
                                    (failed_start and (errors.get("invalid") or errors.get("unset_pts")))):
            self.fallback = True
            emit("clock_fallback")
        self.delay = 5 if result.duration > 300 else min(self.delay * 2, 300)

    def wait(self, ctx: CameraContext, stop: Event, emit: Evidence) -> None:
        started = time.monotonic()
        emit("backoff", self.delay)
        if ctx.recovery:
            ctx.recovery.wait("rtsp", (ctx.host, ctx.port), stop, self.delay, observe=emit)
        else:
            stop.wait(self.delay)
        emit("waited", round(time.monotonic() - started, 3))
