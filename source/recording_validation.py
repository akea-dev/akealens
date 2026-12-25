"""Bounded validation of finalized local media; never modifies the recording."""
import json
import math
import subprocess
import time
from dataclasses import dataclass
from functools import lru_cache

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


def validated_media(path, metadata):
    if path.is_symlink() or not path.is_file():
        raise ValueError('not a regular recording')
    identity = media_identity(path.stat())
    try:
        result = _probe(path, identity, int(time.monotonic() // 600))
    except (OSError, subprocess.SubprocessError):
        # Timeouts and execution failures are transient. Do not persist a negative
        # result or let the in-memory LRU postpone the next attempt.
        return Media(None, (), cacheable=False)
    if path.is_symlink() or media_identity(path.stat()) != identity:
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
