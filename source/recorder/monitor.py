"""Watch storage and write progress separately from video evidence."""
from collections.abc import Callable
import logging
import os
from pathlib import Path
import shutil
from subprocess import Popen
from threading import Event
import time

from akealens.application_log import history
from akealens.runtime_settings import FACTORY
from camera_context import CameraContext
from mp4_coverage import segment_profile
from segment_clock import SegmentClock
from .contracts import Evidence, Report, StopReason, VideoReport

log = logging.getLogger("akealens")
Segment = tuple[Path, float, float]
Signature = tuple[int, str, int]


class Storage:
    def __init__(self, ctx: CameraContext, directory: Path):
        self.ctx = ctx
        self.directory = directory
        self.default = (float(os.getenv("DISK_MIN_FREE_GB") or str(FACTORY["disk_min_free_gb"]))
                        if ctx.disk_min_free_gb is None else ctx.disk_min_free_gb)

    def available(self) -> bool:
        # The configured reserve can change while this worker is running.
        return shutil.disk_usage(self.directory).free > self.ctx.reserve_bytes(self.default)

    def signature(self) -> Signature | None:
        spool = self.ctx.segment_spool
        if spool:
            modified = spool.last_write
            return None if modified is None else (int(modified * 1_000_000_000), "", 1)
        latest = None
        for path in self.directory.glob("*.m??"):
            if path.suffix not in ('.mp4', '.mov'):
                continue
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            if latest is None or stat.st_mtime_ns > latest[0]:
                latest = (stat.st_mtime_ns, path.name, stat.st_size)
        return latest


def pump_video_progress(proc: Popen[str], report: Callable[[float], None],
                        observe: Callable[[str, int], None] | None = None,
                        clock: SegmentClock | None = None) -> None:
    """FFmpeg reports cumulative output video frames, not just audio/file growth."""
    assert proc.stdout is not None
    last_frame = 0
    for line in proc.stdout:
        if clock and ('.mp4,' in line or '.mov,' in line):
            clock.entry(line)
        elif line.startswith('frame='):
            try:
                frame = int(line.split('=', 1)[1])
            except ValueError:
                continue
            if observe:
                observe('frame', frame)
            if frame > last_frame:
                last_frame = frame
                report(time.time())


def completed_video(segment: Segment, out_dir: Path, started: float) -> float | None:
    """Video-only fallback for stream-copy builds that omit frame= in progress."""
    path, at, closed = segment
    if closed < started or not 0 <= time.monotonic()-closed <= 15 or not 0 <= time.time()-at <= 15:
        return None
    # The motion controller may already have persisted this RAM file.
    info = segment_profile(path)
    if info is None and path.parent != out_dir and not path.exists():
        info = segment_profile(out_dir / path.name)
    return at if info and info.samples else None


class VideoProgress:
    """One attempt only. Frame counters reset when FFmpeg reconnects."""

    def __init__(self, ctx: CameraContext, video_report: VideoReport | None, emit: Evidence):
        self.spool = ctx.segment_spool
        self.report = video_report
        self.emit = emit
        self.native = Event()
        self.checked: Segment | None = None
        self.verified = False
        self.last = 0

    def observe(self, kind: str, frame: int) -> None:
        if self.spool:
            self.spool.observe(kind, frame)
        diagnostics = self.spool.diagnostics if self.spool else None
        incidents = diagnostics.incidents if diagnostics else None
        enabled = incidents is None or incidents.enabled
        if frame == self.last and enabled:
            self.emit("counter_idle", frame)
        if frame > self.last:
            if enabled:
                self.emit("progress", frame, frame - self.last)
            self.last = frame

    def frame(self, at: float) -> None:
        self.native.set()
        if self.report:
            self.report(at)

    def check_segment(self, directory: Path, started: float) -> None:
        if not self.report or not self.spool or self.native.is_set():
            return
        segment = self.spool.latest_segment
        if segment is None or segment is self.checked:
            return
        self.checked = segment
        try:
            at = completed_video(segment, directory, started)
        except Exception:
            return  # Optional telemetry cannot restart the recorder.
        if at is not None and not self.native.is_set():
            self.verified = True
            self.emit("progress", "verified_segment", at)
            self.report(at)


def monitor(proc: Popen[str], storage: Storage, video: VideoProgress, stop: Event,
            report: Report, launched: float, started: float) -> StopReason:
    last_signature = None
    last_progress = started
    timeout = 60
    while proc.poll() is None and not stop.is_set():
        if not storage.available():
            report("disk_low")
            log.error("recording paused: disk space below reserve")
            return StopReason.DISK_LOW

        video.check_segment(storage.directory, started)
        spool = storage.ctx.segment_spool
        if spool and spool.audio.check(spool.latest_segment, storage.directory, started):
            return StopReason.AUDIO_FALLBACK
        signature = storage.signature()
        now = time.monotonic()
        if signature and signature != last_signature and signature[2] > 0:
            modified = signature[0] / 1_000_000_000
            if modified >= launched:
                report("recording", modified)
            # Old output can survive a restart. A subsequent change still counts
            # as progress if the wall clock moved backwards during recording.
            if modified >= launched or last_signature is not None:
                last_progress = now
                timeout = 90
            last_signature = signature
        if now - last_progress >= timeout:
            history.event("recorder", "Stream stalled, restarting", storage.ctx, 30)
            log.warning("ffmpeg stream stalled; restarting")
            return StopReason.WATCHDOG
        stop.wait(2)
    return StopReason.STOP if stop.is_set() else StopReason.EXIT
