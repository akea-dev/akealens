"""Bounded validation of finalized local media; never modifies the recording."""
import json
import math
import subprocess
import time
import stat
import threading
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache

from recorder.changes import CONTENT, MOVE_SELF, Watch
from timeline_metadata import read_metadata

SIGNATURE_FIELDS = ('codec_type', 'codec_name', 'profile', 'width', 'height', 'pix_fmt',
                    'sample_rate', 'channels', 'channel_layout', 'time_base', 'extradata_hash')


@dataclass(frozen=True)
class Media:
    seconds: float | None
    signature: tuple
    cacheable: bool = True


def media_identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def stream_fields(streams):
    relevant = [s for s in streams if s.get('codec_type') in ('video', 'audio')]
    if sum(s.get('codec_type') == 'video' for s in relevant) != 1 or sum(s.get('codec_type') == 'audio' for s in relevant) > 1:
        return ()
    return tuple(tuple(s.get(key) for key in SIGNATURE_FIELDS) for s in relevant)


def wallclock_valid(path, seconds):
    return plausible_duration(read_metadata(path), seconds)


def plausible_duration(metadata, seconds):
    # Segments overlap the requested end and may include a preceding keyframe.
    # Two minutes covers the current 2–30s segment range and legacy GOP jitter.
    return not metadata or seconds <= metadata['requested_end'] - metadata['start'] + 120


@lru_cache(maxsize=256)
def _probe(path, identity, time_bucket):
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-show_streams', '-show_data_hash',
             'sha256', '-show_entries', 'format=duration', '-of', 'json', str(path)],
            capture_output=True, text=True, timeout=8, check=True)
        info = json.loads(result.stdout)
        seconds = float(info['format']['duration'])
        video = next(s for s in info['streams'] if s['codec_type'] == 'video')
        video_seconds = float(video.get('duration', seconds))
        if not all(math.isfinite(n) and n > 0 for n in (seconds, video_seconds)):
            raise ValueError('invalid duration')
        if abs(seconds-video_seconds) > 120:
            raise ValueError('container and video durations disagree')
        # A container can advertise a duration without any decodable video.
        # Sample at both ends, without decoding an entire archive on each scan.
        for offset in sorted({0, max(0, video_seconds - 2)}):
            frame = subprocess.run(
                ['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-protocol_whitelist', 'file',
                 '-ss', str(offset), '-threads', '1', '-i', str(path), '-map', '0:v:0',
                 '-an', '-frames:v', '1', '-vf', 'scale=16:16', '-pix_fmt', 'gray',
                 '-threads', '1', '-f', 'rawvideo', 'pipe:1'],
                capture_output=True, timeout=8, check=True)
            if len(frame.stdout) != 256:
                raise ValueError('no decodable video frame')
        return Media(min(seconds, video_seconds), stream_fields(info['streams']))
    except (ValueError, KeyError, StopIteration, TypeError, subprocess.CalledProcessError):
        return Media(None, ())


def verification_key(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('not a regular recording')
    return (*media_identity(info), info.st_ctime_ns, info.st_nlink)


def validated_media(path, metadata):
    identity = verification_key(path)
    try:
        result = _probe(path, identity, int(time.monotonic() // 600))
    except (OSError, subprocess.SubprocessError):
        # Timeouts and execution failures are transient. Do not persist a negative
        # result or let the in-memory LRU postpone the next attempt.
        return Media(None, (), cacheable=False)
    # An export may add a hard link during background indexing. The pending
    # handoff separately checks ctime and link count on both sides of the probe.
    if verification_key(path)[:4] != identity[:4]:
        raise ValueError('recording changed during verification')
    if result.seconds is not None and not plausible_duration(metadata, result.seconds):
        return Media(None, ())
    return result


def validated_duration(path):
    metadata = read_metadata(path)
    result = validated_media(path, metadata)
    if result.seconds is None or read_metadata(path) != metadata:
        raise ValueError('unreadable or implausible recording')
    return result.seconds


# One process, one rename, one archive attempt. No proof survives recovery.
_handoffs = OrderedDict()
_lock = threading.Lock()


def validate_and_publish(part, target, publish):
    # The sidecar belongs to both suffixes. ctime changes on rename, so also
    # watch the inode through that transition, including writes with restored mtime.
    watch = Watch(part, CONTENT)
    try:
        before = verification_key(part)
        metadata = read_metadata(part)
        media = validated_media(part, metadata)
        if (media.seconds is None or verification_key(part) != before
                or read_metadata(target) != metadata):
            raise ValueError('unreadable, changed or implausible recording')
        publish(part, target)
        after = verification_key(target)
        if (metadata and media.cacheable and media.signature and before[-1] == after[-1] == 1
                and before[:4] == after[:4] and watch.matches(MOVE_SELF)):
            with _lock:
                _handoffs[target] = (time.monotonic(), after, metadata, media)
                _handoffs.move_to_end(target)
                if len(_handoffs) > 32:
                    _handoffs.popitem(last=False)
    finally:
        watch.close()


def _handoff(path, metadata, identity, *, consume):
    with _lock:
        proof = _handoffs.get(path)
        if proof is None:
            return None
        stamp, key, original, media = proof
        valid = (0 <= time.monotonic() - stamp < 30 and identity == key and metadata == original
                 and plausible_duration(metadata, media.seconds))
        if consume or not valid:
            del _handoffs[path]
        if valid:
            return media
    return None


def peek_validation(path, metadata, identity):
    """A matching proof can avoid a probe. It is not permission to publish."""
    return _handoff(path, metadata, identity, consume=False)


def take_validation(path, metadata, identity):
    """Recheck and consume the one-shot proof while holding the publication locks."""
    return _handoff(path, metadata, identity, consume=True)
