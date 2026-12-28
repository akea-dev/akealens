"""Coordinate RTSP recording attempts for one camera worker."""
import logging
from pathlib import Path
from threading import Event
import time

from akealens.application_log import history
from camera_context import CameraContext
from recorder.command import configure, ffmpeg_cmd
from recorder.contracts import Evidence, RecordingResult, Report, StopReason, VideoReport
from recorder.errors import pump_stderr
from recorder.monitor import Storage, VideoProgress, monitor, pump_video_progress
from recorder.process import running
from recorder.recovery import RecoveryPolicy

log = logging.getLogger("akealens")


def _attempt(storage: Storage, segment_seconds: int, stop: Event, report: Report,
             video_report: VideoReport | None, policy: RecoveryPolicy, emit: Evidence) -> RecordingResult:
    ctx = storage.ctx
    spool = ctx.segment_spool
    history.event("recorder", "FFmpeg starting", ctx)
    log.info("ffmpeg start")
    report("waiting")
    if video_report:
        video_report(None)

    command = ffmpeg_cmd(ctx, storage.directory, segment_seconds, ctx.segment_url)
    # The optional codec probe can take seconds. Never include that time
    # in the RTP origin or start recording after a stop during the probe.
    if stop.is_set():
        return RecordingResult(StopReason.STOP, 0, 0, False, 0, {}, False)
    launched = time.time()
    started = time.monotonic()
    plan = configure(ctx, command, launched, progress=bool(video_report), fallback=policy.fallback)
    video = VideoProgress(ctx, video_report, emit)
    errors: dict[str, int] = {}
    emit("clock", "rtp" if plan.native_clock else "receive")
    policy.launch(emit)
    with running(ctx, plan.command, plan.feed, video_report, emit) as (proc, readers):
        if spool:
            spool.observe("start")
        if video_report:
            readers.start(pump_video_progress, proc, video.frame, video.observe, plan.clock, timeout=2)
        readers.start(pump_stderr, ctx, proc, errors, spool.diagnostics if spool else None,
                      plan.clock, plan.warnings, plan.feed, timeout=.2)
        reason = monitor(proc, storage, video, stop, report, launched, started)

    return RecordingResult(reason, proc.returncode, time.monotonic() - started,
                           video.native.is_set() or video.verified, video.last,
                           errors.copy(), plan.native_clock)


def record_loop(ctx: CameraContext, out_dir: Path, segment_seconds: int, stop: Event,
                report: Report = lambda state, modified=None: None,
                video_report: VideoReport | None = None) -> None:
    storage = Storage(ctx, out_dir)
    policy = RecoveryPolicy()
    diagnostics = ctx.segment_spool.diagnostics if ctx.segment_spool else None
    emit = diagnostics.evidence if diagnostics else lambda *args: None
    while not stop.is_set():
        if not storage.available():
            emit("disk_low")
            report("disk_low")
            history.event("storage", "Recording paused, low space", ctx, 40)
            log.error("recording paused: disk space below reserve")
            stop.wait(30)
            continue

        result = _attempt(storage, segment_seconds, stop, report, video_report, policy, emit)
        spool = ctx.segment_spool
        if spool and spool.audio.native and not stop.is_set() and (
                result.reason is StopReason.AUDIO_FALLBACK or
                (result.reason is StopReason.EXIT and result.return_code and result.errors.get('mux_codec'))):
            # One immediate retry with conversion. Keep the preference intact
            # and never flip formats repeatedly on a noisy connection.
            spool.audio.force_aac = True
            log.warning("Switching this recorder to AAC after native audio failure")
            continue
        policy.evaluate(result, emit)
        if stop.is_set():
            emit("stop", result.return_code)
            return
        reason = result.reason.value
        emit("exit" if result.reason is StopReason.EXIT else reason, reason, result.return_code,
             round(result.duration, 3), result.errors, result.last_frame)
        report("waiting" if storage.available() else "disk_low")
        log.warning("ffmpeg exited (%s), retry within %ss", result.return_code, policy.delay)
        policy.wait(ctx, stop, emit)
