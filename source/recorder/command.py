"""Segment output first, with optional progress, clock and live outputs."""
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import subprocess

from akealens.live_source import RecorderFeed
from camera_context import CameraContext
from segment_clock import SegmentClock

log = logging.getLogger("akealens")


def source_clock(ctx: CameraContext) -> bool:
    # Only opt in cameras whose RTP clock is known to advance reliably.
    names = os.environ.get("RECORDER_SOURCE_CLOCK", "").split(",")
    return getattr(ctx, 'name', None) in {n.strip() for n in names if n.strip()}


def native_source(ctx: CameraContext) -> bool:
    """Check the RTSP session description only on opt-in startup/reconnect.

    Avoid guessing from a camera model, a previous session or a live substream.
    The probe exits before the recorder connects. Never log its private URL.
    """
    if not getattr(ctx, 'native_audio', False):
        return False
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-rtsp_transport', 'tcp', '-timeout', '2000000',
             '-analyzeduration', '1', '-probesize', '32', '-show_entries',
             'stream=codec_type,codec_name,sample_rate,channels', '-of', 'json', ctx.rtsp_url()],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=3)
        streams = json.loads(result.stdout)['streams']
        videos = [s['codec_name'] for s in streams if s['codec_type'] == 'video']
        audio = [(s['codec_name'], int(s['sample_rate']), s['channels'])
                 for s in streams if s['codec_type'] == 'audio']
        if videos == ['h264'] and audio == [('pcm_alaw', 8000, 1)]:
            return True
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    log.warning("Native audio not confirmed for %s, using compatible recording", ctx.name)
    return False


def ffmpeg_cmd(ctx: CameraContext, out_dir: Path, segment_seconds: int,
               segment_url: str | None = None) -> list[str]:
    native = native_source(ctx)
    container = 'mov' if native else 'mp4'
    audio = ['-c:a', 'copy'] if native else ['-c:a', 'aac', '-b:a', '64k', '-ar', '16000', '-ac', '1']
    target = segment_url or str(out_dir / "%Y%m%d_%H%M%SZ.mp4")
    if target.endswith(('.mp4', '.mov')):
        target = target[:-3] + container
    return [
        # "warning" would log a timestamp complaint every second; real failures are errors
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        # Keep the receive clock for devices without usable RTP timestamps.
        "-use_wallclock_as_timestamps", "0" if source_clock(ctx) else "1", "-fflags", "+genpts",
        "-rtsp_transport", "tcp", "-timeout", "15000000", "-i", ctx.rtsp_url(),
        "-c:v", "copy", *audio,
        "-f", "segment", "-segment_time", str(segment_seconds),
        "-segment_atclocktime", "1", "-reset_timestamps", "1",
        # Fragmented MOV/MP4 keeps complete fragments readable after an interruption.
        "-segment_format", container,
        "-segment_format_options", "movflags=+frag_keyframe+empty_moov+default_base_moof",
        "-strftime", "1",
        target,
    ]


def can_publish_copy(command: list[str]) -> bool:
    # The live output maps the input packets, not the encoder of output zero.
    # A transcode from raw frames has no encoded video to publish. FFmpeg 7
    # can crash inside the RTP muxer before a tee bitstream filter rejects it.
    return any(a == '-c:v' and b == 'copy' for a,b in zip(command,command[1:]))


@dataclass(frozen=True)
class Launch:
    command: list[str] = field(repr=False)  # Includes private URLs.
    native_clock: bool
    warnings: bool
    clock: SegmentClock | None
    feed: RecorderFeed | None


def configure(ctx: CameraContext, command: list[str], launched: float, *,
              progress: bool, fallback: bool) -> Launch:
    spool = ctx.segment_spool
    diagnostics = spool.diagnostics if spool else None
    native = source_clock(ctx) and not fallback
    warnings = native or bool(diagnostics and diagnostics.extended())
    if progress:
        command[1:1] = ["-progress", "pipe:1", "-nostats"]
    if fallback:
        command[command.index("-use_wallclock_as_timestamps") + 1] = "1"
    if warnings and "-loglevel" in command:
        command[command.index("-loglevel") + 1] = "warning"
    clock = None
    if progress and spool and "-segment_time" in command:
        clock = SegmentClock(spool, launched, native)
        command[command.index("-loglevel") + 1] = "level+info"
        command[-1:-1] = ["-segment_list_type", "csv", "-segment_list", "pipe:1"]

    feed = None
    if ctx.recorder_copy and "-segment_time" in command and can_publish_copy(command):
        try:
            feed = RecorderFeed.reserve(ctx)
            command.extend(feed.output())
        except OSError:
            feed = None
            log.warning("Local live copy unavailable")
    return Launch(command, native, warnings, clock, feed)
