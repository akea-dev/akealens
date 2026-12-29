"""Local stream-copy export, independent of the web framework."""
import json
import logging
import math
import os
import re
import selectors
import shutil
import subprocess
import time
import threading
from contextlib import contextmanager, nullcontext

from recorder import finalization
from recording_validation import media_identity, stream_fields

log = logging.getLogger('akealens.export')
GB = 1024 ** 3
MAX_SECONDS = 1800
MAX_FILES = 3000
JOB_NAME = re.compile(r'[0-9a-f]{32}')


# Shared by interactive compatibility playback and background archive exports.
_conversion = threading.Lock()
# Real camera packet arrival times can be just one 8 kHz tick apart.
# Reconcile jitter on the sample clock before encoding fixed-size AAC frames.
# Keep strict FFmpeg error handling and never retime the original or its video.
AAC = ['-af', 'aresample=16000:async=1:first_pts=0', '-c:a', 'aac', '-aac_coder', 'fast',
       '-ar', '16000', '-ac', '1', '-b:a', '64k', '-threads:a', '1']


class ExportError(Exception):
    pass


def reserve_bytes(reserve):
    """Web exports read live limits. Offline callers can pass a fixed byte count."""
    return reserve() if callable(reserve) else reserve


@contextmanager
def conversion_slot(deadline, check_cancelled):
    while not _conversion.acquire(timeout=.25):
        check_cancelled()
        if time.monotonic() >= deadline:
            raise ExportError('Zeitlimit für Tagesexport erreicht.')
    try:
        check_cancelled()
        yield
    finally:
        _conversion.release()


def stream_signature(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-show_streams',
                             '-show_data_hash', 'sha256', '-of', 'json', str(path)],
                            capture_output=True, timeout=15, check=True)
    signature = stream_fields(json.loads(result.stdout)['streams'])
    if not signature:
        raise ExportError('Nicht unterstützte Video- oder Tonspuren.')
    return signature


def compatible_h264_parameters(first, other):
    """Allow only a changed H.264 extradata hash; audio and all other fields must match."""
    if len(first) != len(other):
        return False
    for a, b in zip(first, other):
        if a == b:
            continue
        if (a[:2] != ('video', 'h264') or a[:-1] != b[:-1]
                or not a[-1] or not b[-1]):
            return False
    return True


def prepare_clip(source, target):
    if source.is_symlink() or not source.is_file():
        raise ExportError('Eine Aufnahme ist nicht mehr verfügbar. Bitte erneut versuchen.')
    identity = media_identity(source.stat())
    os.link(source, target, follow_symlinks=False)
    if target.is_symlink() or media_identity(target.stat()) != identity:
        raise ExportError('Ungültige Aufnahmedatei.')
    return stream_signature(target), identity


def remux(command, work, reserve, deadline, duration_us, report, check_cancelled, *, pass_fds=()):
    """Read FFmpeg's machine-readable output without delaying cancellation or disk checks."""
    position = 0
    pending = b''
    report('merging', position, duration_us)
    with selectors.DefaultSelector() as selector, subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=pass_fds) as process:
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            while selector.get_map() or process.poll() is None:
                check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ExportError('Zeitlimit für Tagesexport erreicht.')
                if shutil.disk_usage(work).free < reserve_bytes(reserve):
                    raise ExportError('Tagesexport wegen knappem Speicher abgebrochen.')
                if not selector.get_map():
                    time.sleep(min(.25, remaining))
                    continue
                if not selector.select(min(.25, remaining)):
                    continue
                chunk = os.read(process.stdout.fileno(), 4096)
                if not chunk:
                    selector.unregister(process.stdout)
                    continue
                *lines, pending = (pending + chunk).split(b'\n')
                for line in lines:
                    key, _, value = line.rstrip(b'\r').partition(b'=')
                    if key == b'out_time_us' and duration_us is not None:
                        try:
                            observed = int(value)
                        except ValueError:
                            continue
                        if observed > position:
                            position = observed
                            report('merging', position, duration_us)
                    elif key == b'progress' and value == b'end':
                        report('finishing', None, None)
            check_cancelled()
            return process.returncode
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def compatible_mp4(source, output, reserve, deadline, check_cancelled, *, byte_limit=None, pass_fds=(), for_join=False):
    """Caller owns the conversion slot. Never write to a snapshot or its hard link."""
    command = ['nice', '-n', '12', 'ffmpeg', '-nostdin', '-loglevel', 'error', '-xerror',
               '-progress', 'pipe:1', '-nostats', '-protocol_whitelist', 'file', '-i', str(source),
               '-map', '0:v:0', '-map', '0:a:0?', '-c:v', 'copy', *AAC]
    if for_join:
        # An independent AAC encoder emits a priming frame at -64 ms. Its
        # edit list would be lost when the concat demuxer joins this member,
        # introducing overlapping audio packets at every internal boundary.
        command += ['-bsf:a', "noise=drop='lt(pts,0)'"]
    if byte_limit is not None:
        command += ['-fs', str(byte_limit)]
    command += ['-movflags', '+faststart', '-f', 'mp4', str(output)]
    code = remux(command, output.parent, reserve, deadline, None, lambda *_: None, check_cancelled, pass_fds=pass_fds)
    # FFmpeg can exit successfully after hitting -fs. Reject a partial output.
    if code or not output.is_file() or not output.stat().st_size or (
            byte_limit is not None and output.stat().st_size >= byte_limit):
        raise ExportError('recording_no_valid_export')


def concat_files(paths, work, reserve, timeout=MAX_SECONDS, progress=None, prepare=prepare_clip, check_cancelled=lambda: None):
    """Prepare a private snapshot. Always copy video, convert only native audio.

    prepare returns (stream signature, media identity[, duration in seconds])
    or None to skip a clip. Remux progress uses FFmpeg's output timestamps.
    """
    if not paths or len(paths) > MAX_FILES:
        raise ExportError('Keine Aufnahmen oder zu viele Dateien für einen Tagesexport.')
    started = time.monotonic()
    links = {}
    prepared = {}
    converted = []
    deadline = started + timeout
    report = progress if progress is not None else lambda phase, completed, total: None
    try:
        sig = None
        mixed_h264 = False
        total = 0
        duration = 0.0
        report('preparing', 0, len(paths))
        # Yield before snapshots, media probes and conversion locks. Use one
        # budget for the entire job regardless of the number of input files.
        finalization.yield_to_recorders(deadline, check_cancelled)
        for i, source in enumerate(paths, 1):
            if time.monotonic() >= deadline:
                raise ExportError('Zeitlimit für Tagesexport erreicht.')
            suffix = '.mov' if getattr(source, 'path', source).suffix == '.mov' else '.mp4'
            target = work / f'clip-{i:05d}{suffix}'
            links[target] = None  # Also clean up a partially prepared link on error.
            clip = prepare(source, target)
            if clip is None:
                target.unlink(missing_ok=True)
            else:
                current, identity, *measurement = clip
                seconds = measurement[0] if measurement else None
                if duration is not None:
                    duration = duration + seconds if seconds and math.isfinite(seconds) and seconds > 0 else None
                links[target] = identity
                if not current:
                    raise ExportError('Nicht unterstützte Video- oder Tonspuren.')
                total += identity[2]
                prepared[target] = current, seconds
            report('preparing', i, len(paths))
        links = {target: identity for target, identity in links.items() if identity is not None}
        if not links:
            raise ExportError('recording_no_valid_export')
        native = {p for p, (streams, _) in prepared.items()
                  if any(s[:2] in (('audio', 'pcm_alaw'), ('audio', 'pcm_mulaw')) for s in streams)}
        all_native = len(native) == len(links)
        staging = 0 if all_native else sum(links[p][2] for p in native)
        if shutil.disk_usage(work).free < reserve_bytes(reserve) + staging + total + max(64 * 1024 ** 2, total // 20):
            raise ExportError('Zu wenig freier Speicher für eine zusätzliche MP4-Datei.')
        if time.monotonic() - started >= timeout:
            raise ExportError('Zeitlimit für Tagesexport erreicht.')
        # The concat demuxer assumes the first track's codec applies to every
        # file. Convert native members before joining a mixed archive. For an
        # entirely native day one encoder can do the job in the final pass.
        rows = []
        for i, (target, (current, seconds)) in enumerate(prepared.items()):
            check_cancelled()
            if target in native and not all_native:
                output = work / f'aac-{i:05d}.mp4'
                converted.append(output)
                with conversion_slot(deadline, check_cancelled):
                    compatible_mp4(target, output, reserve, deadline, check_cancelled, for_join=True)
                target = output
                current = stream_signature(output)
            if sig is None:
                sig = current
            elif current != sig:
                if not compatible_h264_parameters(sig, current):
                    raise ExportError('Die Aufnahmen haben unterschiedliche Video-/Tonformate. Bitte einzeln herunterladen.')
                mixed_h264 = True
            rows.append(f"file '{target.name}'\n")
            if native and seconds and math.isfinite(seconds) and seconds > 0:
                # Keep an AAC priming frame or PCMA audio tail from shifting
                # every subsequent video boundary.
                rows.append(f'duration {seconds:.9f}\n')
        manifest = work / 'clips.txt'
        manifest.write_text(''.join(rows), encoding='utf-8')
        out = work / 'day.mp4.part'
        command = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
                   '-progress', 'pipe:1', '-nostats', '-protocol_whitelist', 'file',
                   '-f', 'concat', '-safe', '1', '-auto_convert', '0' if native and not mixed_h264 else '1',
                   '-i', str(manifest), '-map', '0:v:0', '-map', '0:a:0?', '-c:v', 'copy']
        if all_native:
            command = ['nice', '-n', '12', *command, '-xerror', *AAC]
        else:
            command += ['-c:a', 'copy']
        # The concat demuxer injects each MP4's SPS/PPS before IDR packets. avc3
        # signals that these parameter sets may change in-band; avc1 does not.
        if mixed_h264:
            command += ['-tag:v', 'avc3']
            log.info('daily export: H.264 parameter-set changes, using avc3 stream copy')
        command += ['-movflags', '+faststart', '-f', 'mp4', str(out)]
        duration_us = round(duration * 1_000_000) if duration and math.isfinite(duration) else None
        with conversion_slot(deadline, check_cancelled) if all_native else nullcontext():
            code = remux(command, work, reserve, deadline, duration_us or None, report, check_cancelled)
        if code != 0 or not out.is_file() or not out.stat().st_size:
            raise ExportError('FFmpeg konnte die Aufnahmen nicht zusammenfügen.')
        # A rename/unlink of an archive path cannot change an already linked
        # snapshot. A write through another link must never publish an export.
        if any(target.is_symlink() or media_identity(target.stat()) != identity for target, identity in links.items()):
            raise ExportError('recording_export_changed')
        out.replace(work / 'day.mp4')
        return len(links)
    finally:
        for p in converted:
            p.unlink(missing_ok=True)
        for p in links:
            p.unlink(missing_ok=True)
        (work / 'clips.txt').unlink(missing_ok=True)
        (work / 'day.mp4.part').unlink(missing_ok=True)


