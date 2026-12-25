"""RTSP segment recorder used by the local NVR."""
from akealens.runtime_settings import FACTORY
from akealens.live_source import RecorderFeed
from akealens.application_log import history
import logging
import os
import shutil
import subprocess
import threading
import time



from recording_buffer import FILE_RE
from mp4_coverage import segment_profile
from segment_clock import SegmentClock

log = logging.getLogger("akealens")


# ---------- recording ----------

def source_clock(ctx):
    # Only opt in cameras whose RTP clock is known to advance reliably.
    names = os.environ.get("RECORDER_SOURCE_CLOCK", "").split(",")
    return getattr(ctx, 'name', None) in {n.strip() for n in names if n.strip()}


def ffmpeg_cmd(ctx, out_dir, segment_seconds, segment_url=None):
    return [
        # "warning" would log a timestamp complaint every second; real failures are errors
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        # Keep the receive clock for devices without usable RTP timestamps.
        "-use_wallclock_as_timestamps", "0" if source_clock(ctx) else "1", "-fflags", "+genpts",
        "-rtsp_transport", "tcp", "-timeout", "15000000", "-i", ctx.rtsp_url(),
        "-c:v", "copy", "-c:a", "aac", "-b:a", "64k", "-ar", "16000", "-ac", "1",
        "-f", "segment", "-segment_time", str(segment_seconds),
        "-segment_atclocktime", "1", "-reset_timestamps", "1",
        # fragmented mp4 stays playable if ffmpeg is killed (restart, reboot): a plain mp4
        # without its final moov atom is unreadable
        "-segment_format", "mp4",
        "-segment_format_options", "movflags=+frag_keyframe+empty_moov+default_base_moof",
        "-strftime", "1",
        segment_url or str(out_dir / "%Y%m%d_%H%M%SZ.mp4"),
    ]


def can_publish_copy(command):
    # The live output maps the input packets, not the encoder of output zero.
    # A transcode from raw frames has no encoded video to publish. FFmpeg 7
    # can crash inside the RTP muxer before a tee bitstream filter rejects it.
    return any(a == '-c:v' and b == 'copy' for a,b in zip(command,command[1:]))


def classify_error(line):
    text = line.lower()
    for phrase, category in (('timed out', 'timeout'), ('timeout', 'timeout'),
                             ('end of file', 'eof'), ('connection refused', 'refused'),
                             ('connection reset', 'reset'), ('unauthorized', 'auth'),
                             ('no space left', 'storage'), ('broken pipe', 'pipe'),
                             ('timestamps are unset', 'unset_pts'),
                             ('non-monoton', 'timestamps'), ('timestamp', 'timestamps'),
                             ('missed', 'packet_loss'), ('invalid data', 'invalid')):
        if phrase in text:
            return category
    return 'unknown'


def pump_stderr(ctx, proc, errors=None, diagnostics=None, clock=None, warnings=False, feed=None):
    for line in proc.stderr:
        if feed and (any(tag in line for tag in ('[tee @', '[fifo @'))
                     or 'tcp://127.0.0.1:8554?' in line or feed.url() in line):
            feed.observe(line)
            continue
        if clock:
            clock.header(line)
            # level+info exposes the input origin. Discard informational lines
            # and never persist raw URLs, including the local receiver token.
            if not any(tag in line for tag in ('[error]', '[fatal]', '[panic]')) and not (
                    warnings and '[warning]' in line):
                continue
        category = classify_error(line)
        if errors is None:
            log.warning("ffmpeg: %s", ctx.scrub(line.rstrip()))
            continue
        errors[category] = errors.get(category, 0) + 1
        if errors[category] == 1:
            log.warning("ffmpeg: %s", category)
        if diagnostics and diagnostics.extended() and errors[category] & (errors[category]-1) == 0:
            diagnostics.evidence('warning', category, errors[category])


def pump_video_progress(proc, report, observe=None, clock=None):
    """FFmpeg reports cumulative output video frames, not just audio/file growth."""
    last_frame = 0
    for line in proc.stdout:
        if clock and '.mp4,' in line:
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


def completed_video(segment, out_dir, started):
    """Video-only fallback for stream-copy builds that omit frame= in progress."""
    path, at, closed = segment
    if closed < started or not 0 <= time.monotonic()-closed <= 15 or not 0 <= time.time()-at <= 15:
        return None
    # The motion controller may already have persisted this RAM file.
    info = segment_profile(path)
    if info is None and path.parent != out_dir and not path.exists():
        info = segment_profile(out_dir / path.name)
    return at if info and info.samples else None


def record_loop(ctx, out_dir, segment_seconds, stop, report=lambda state, modified=None: None,
                video_report=None):
    backoff = 5
    stall_seconds = 90

    default = float(os.getenv("DISK_MIN_FREE_GB") or FACTORY["disk_min_free_gb"]) if ctx.disk_min_free_gb is None else ctx.disk_min_free_gb

    def has_space():
        return shutil.disk_usage(out_dir).free > ctx.reserve_bytes(default)

    spool = ctx.segment_spool
    diagnostics = getattr(spool, 'diagnostics', None)
    emit = getattr(diagnostics, 'evidence', lambda *args: None)
    fallback = False
    attempt = 0
    previous_frames = False
    while not stop.is_set():

        if not has_space():
            emit('disk_low')
            report("disk_low")
            history.event('storage','Recording paused, low space',ctx,40)
            log.error("recording paused: disk space below reserve")
            stop.wait(30)
            continue

        run_start = time.time()
        started = time.monotonic()
        history.event('recorder','FFmpeg starting',ctx)
        log.info("ffmpeg start")

        report("waiting")
        if video_report:
            video_report(None)
        command = ffmpeg_cmd(ctx, out_dir, segment_seconds, ctx.segment_url)
        if video_report:
            command[1:1] = ['-progress', 'pipe:1', '-nostats']
        native_clock = source_clock(ctx) and not fallback
        if fallback:
            command[command.index("-use_wallclock_as_timestamps")+1] = "1"
        if (native_clock or (diagnostics and diagnostics.extended())) and '-loglevel' in command:
            command[command.index("-loglevel") + 1] = "warning"
        clock = None
        if video_report and hasattr(spool, 'clocks') and '-segment_time' in command:
            clock = SegmentClock(spool, run_start, native_clock)
            command[command.index('-loglevel')+1] = 'level+info'
            command[-1:-1] = ['-segment_list_type', 'csv', '-segment_list', 'pipe:1']
        # The segment command and its clock stay intact as output zero.
        feed = None
        if getattr(ctx, 'recorder_copy', False) and '-segment_time' in command and can_publish_copy(command):
            try:
                feed = RecorderFeed.reserve(ctx)
                command.extend(feed.output())
            except OSError:
                log.warning("Local live copy unavailable")
        errors = {}
        reason = 'process_exit'
        emit('clock', 'rtp' if native_clock else 'receive')
        attempt += 1
        emit('launch', 'initial' if attempt == 1 else 'reconnect' if previous_frames else 'retry', attempt)
        try:
            proc = subprocess.Popen(
                command, stdin=subprocess.DEVNULL,
                **({'stdout': subprocess.PIPE} if video_report else {}),
                env={**os.environ, "TZ": "UTC", "no_proxy": "127.0.0.1"},
                stderr=subprocess.PIPE, text=True, errors="replace")

        except OSError as exc:
            if feed:
                feed.retire(ctx)
            emit('launch_failed', exc.errno)
            raise

        if feed:
            feed.publish(ctx)
        observe = getattr(spool, 'observe', None)
        if observe:
            observe('start')
        progress_thread = None
        native = threading.Event()
        checked = None
        verified_video = False

        def progress(kind, frame):
            if observe:
                observe(kind, frame)
            incidents = getattr(diagnostics, 'incidents', None)
            enabled = getattr(incidents, 'enabled', True)
            if frame == progress.last and enabled:
                emit('counter_idle', frame)
            if frame > progress.last:
                if enabled:
                    emit('progress', frame, frame-progress.last)
                progress.last = frame

        progress.last = 0

        def native_frame(at):
            native.set()
            video_report(at)

        try:
            if video_report:
                progress_thread = threading.Thread(target=pump_video_progress,
                                                   args=(proc, native_frame, progress, clock), daemon=True)
                progress_thread.start()
            warnings = native_clock or bool(diagnostics and diagnostics.extended())
            stderr_thread = threading.Thread(target=pump_stderr,
                                             args=(ctx, proc, errors, diagnostics, clock, warnings, feed), daemon=True)
            stderr_thread.start()

            last_signature = None
            last_progress = time.monotonic()

            while proc.poll() is None and not stop.is_set():

                if not has_space():
                    reason = 'disk_low'
                    report("disk_low")
                    log.error(
                        "recording paused: disk space below reserve"
                    )
                    break

                signature = None

                if spool:
                    segment = getattr(spool, 'latest_segment', None)
                    if video_report and segment and segment is not checked and not native.is_set():
                        checked = segment
                        try:
                            at = completed_video(segment, out_dir, started)
                        except Exception:
                            at = None  # Optional telemetry cannot restart the recorder.
                        if at is not None and not native.is_set():
                            verified_video = True
                            emit('progress', 'verified_segment', at)
                            video_report(at)
                    modified = spool.last_write
                    if modified is not None:
                        signature = (int(modified * 1_000_000_000), "", 1)
                else:
                    for path in out_dir.glob("*.mp4"):
                        try:
                            stat = path.stat()
                        except FileNotFoundError:
                            continue

                        candidate = (
                            stat.st_mtime_ns,
                            path.name,
                            stat.st_size
                        )

                        if signature is None or candidate[0] > signature[0]:
                            signature = candidate

                now = time.monotonic()

                if signature and signature != last_signature and signature[2] > 0:
                    modified = signature[0] / 1_000_000_000
                    if modified >= run_start:
                        report("recording", modified)
                    last_signature = signature
                    last_progress = now

                elif now - last_progress >= stall_seconds:
                    reason = 'watchdog'
                    history.event('recorder','Stream stalled, restarting',ctx,30)
                    log.warning("ffmpeg stream stalled; restarting")
                    break

                stop.wait(2)

        finally:
            if feed:
                feed.retire(ctx)
            if proc.poll() is None:
                proc.terminate()

                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if progress_thread:
                progress_thread.join(timeout=2)
            if video_report:
                video_report(None)

        stderr_thread.join(timeout=.2)
        previous_frames = native.is_set() or verified_video
        # Some builds warn once for the initial RTP packet even with stable
        # subsequent timing. Treat missing startup PTS as a failure only if
        # the process actually failed to establish video.
        startup_failure = proc.returncode and not previous_frames
        if native_clock and (errors.get('timestamps') or
                             (startup_failure and (errors.get('invalid') or errors.get('unset_pts')))):
            # Never terminate a working input merely to change timestamp mode.
            fallback = True
            emit('clock_fallback')
        if stop.is_set():
            emit('stop', proc.returncode)
            return
        emit('exit' if reason == 'process_exit' else reason, reason, proc.returncode,
             round(time.monotonic()-started, 3), errors.copy(), progress.last)
        report("waiting" if has_space() else "disk_low")

        backoff = (
            5 if time.monotonic() - started > 300
            else min(backoff * 2, 300)
        )

        log.warning(
            "ffmpeg exited (%s), retry within %ss",
            proc.returncode, backoff
        )

        waiting = time.monotonic()
        emit('backoff', backoff)
        if ctx.recovery:
            ctx.recovery.wait("rtsp", (ctx.host, ctx.port), stop, backoff, observe=emit)
        else:
            stop.wait(backoff)
        emit('waited', round(time.monotonic()-waiting, 3))

