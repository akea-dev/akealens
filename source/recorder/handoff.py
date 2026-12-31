"""Recovery-only checks for a damaged journal or unacknowledged rename."""
import re
import subprocess
import tempfile

from akealens.quarantine import LOCK, preserve_recovery
from durable_files import sync_dir
from mp4_coverage import assembled_samples, segment_profile
from recorder.native import layout
from recording_validation import validated_media, verification_key
from timeline_metadata import metadata_path, read_metadata


def isolate(work, target):
    """Remove an untrusted assembly from the publisher's namespace durably."""
    sidecar = metadata_path(target)
    with LOCK:
        preserve_recovery(work, target, [sidecar] if sidecar.exists() else [], 'assembly')
        target.unlink()
        sync_dir(target.parent)


def same_content(parts, target, metadata):
    """Compare actual compressed tracks in order, independently of wall time.

    The MP4 concat demuxer can insert H.264 parameter sets. Normalize both
    sides to Annex B before hashing. No frames are decoded by this comparison.
    The separate ordinary playback check still applies.
    """
    if not parts or any(path.suffix != target.suffix for path in parts):
        return False
    keys = [verification_key(path) for path in [*parts, target]]
    media = validated_media(target, metadata)
    if not media.cacheable:
        raise OSError('Recording recovery validation unavailable')
    if not media.seconds or not media.signature:
        return False
    if target.suffix == '.mov' and metadata.get('native_content') != list(layout(target)[1:]):
        return False  # The archive worker also requires a consistent native receipt.
    if target.suffix == '.mp4':
        # Concat can skip the same input on both attempts, even with -xerror.
        # A matching hash of two prefixes is not proof of complete recovery.
        profiles = [segment_profile(path) for path in parts]
        if not all(profiles) or len(metadata.get('segments', ())) != sum(len(p.intervals) for p in profiles):
            return False
        try:
            if assembled_samples(target) != sum(p.samples for p in profiles):
                return False
        except ValueError:
            return False
    # Restrict manifest entries to the recorder's closed segment basenames.
    # File names come from disk_segments and remain relative to this buffer.
    with tempfile.NamedTemporaryFile(dir=parts[0].parent, mode='w') as manifest:
        for path in parts:
            manifest.write(f"file '{path.name}'\n")
        manifest.flush()
        args = ['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-protocol_whitelist', 'file',
                '-f', 'concat', '-i', manifest.name, '-protocol_whitelist', 'file', '-i', str(target),
                '-map', '0:v:0', '-map', '0:a:0?', '-map', '1:v:0', '-map', '1:a:0?', '-c', 'copy']
        if any(row[:2] == ('video', 'h264') for row in media.signature):
            args += ['-bsf:v', 'h264_mp4toannexb']
        result = subprocess.run([*args, '-f', 'streamhash', '-hash', 'sha256', 'pipe:1'],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=120)
    rows = [line.partition(b',')[2] for line in result.stdout.splitlines()]
    if (len(rows) not in (2, 3, 4) or
            not all(re.fullmatch(rb'[av],SHA256=[0-9a-f]{64}', row) for row in rows)):
        raise ValueError('Unexpected stream verification result')
    if (keys != [verification_key(path) for path in [*parts, target]] or read_metadata(target) != metadata):
        raise OSError('Recording changed during recovery')
    return len(rows) != 3 and rows[:len(rows)//2] == rows[len(rows)//2:]
