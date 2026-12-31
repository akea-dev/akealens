"""Read video timing from closed MP4 segments, without reading the sample payloads."""
from bisect import bisect_right
from collections import OrderedDict
from threading import Lock
from stat import S_ISREG
import os
import struct
from typing import NamedTuple


MAX_BOXES = 4096
MAX_SAMPLES = 32768
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_SEGMENT_SECONDS = 360
MAX_COVERAGE_RANGES = 1200
GAP_TOLERANCE = 1  # Whole-second segment filename anchors.


class Box(NamedTuple):
    tag: bytes
    start: int
    payload: int
    end: int


class Reader:
    def __init__(self, stream):
        self.stream = stream
        self.boxes_left = MAX_BOXES
        self.bytes_left = MAX_METADATA_BYTES
        self.samples_left = MAX_SAMPLES
        self.longest = 0
        self.first_sample = self.last_sample = None
        self.reordered = False
        self.details = None

    def read(self, at, size):
        self.bytes_left -= size
        if size < 0 or self.bytes_left < 0:
            raise ValueError('MP4 timing metadata exceeds the read budget')
        self.stream.seek(at)
        result = self.stream.read(size)
        if len(result) != size:
            raise ValueError('truncated MP4 metadata')
        return result

    def boxes(self, start, end):
        while start < end:
            self.boxes_left -= 1
            if self.boxes_left < 0 or end - start < 8:
                raise ValueError('invalid MP4 box list')
            size, tag = struct.unpack('>I4s', self.read(start, 8))
            payload = start + 8
            if size == 1:
                if end - payload < 8:
                    raise ValueError('truncated extended MP4 box')
                size, = struct.unpack('>Q', self.read(payload, 8))
                payload += 8
            last = start + size if size else end
            if not payload <= last <= end:
                raise ValueError('truncated or invalid MP4 box')
            yield Box(tag, start, payload, last)
            start = last

    def fields(self, box, size=None):
        available = box.end - box.payload
        if size is None:
            size = available
        if size > available:
            raise ValueError('incomplete MP4 box fields')
        return self.read(box.payload, size)

    def children(self, parent, *tags):
        result = {}
        for box in self.boxes(parent.payload, parent.end):
            if box.tag in tags:
                if box.tag in result:
                    raise ValueError('duplicate MP4 box')
                result[box.tag] = box
        return result


def clock_fields(reader, box, offsets):
    data = reader.fields(box, min(32, box.end - box.payload))
    version = data[0] if data else None
    if version not in (0, 1) or (box.tag == b'tfdt' and data[1:4] != b'\0\0\0'):
        raise ValueError('unsupported MP4 clock header')
    offset, format_ = offsets[version]
    return struct.unpack_from(format_, data, offset)


def video_clock(reader, movie, fragmented):
    found = None
    defaults = None
    has_audio = False
    for child in reader.boxes(movie.payload, movie.end):
        if child.tag == b'mvex':
            if defaults is not None:
                raise ValueError('duplicate fragment defaults')
            defaults = child
        if child.tag != b'trak':
            continue
        track = reader.children(child, b'tkhd', b'mdia', b'edts')
        media = reader.children(track[b'mdia'], b'hdlr', b'mdhd', b'minf')
        handler = reader.fields(media[b'hdlr'], 12)[8:]
        if handler == b'soun':
            has_audio = True
        if handler != b'vide':
            continue
        if found is not None:
            raise ValueError('ambiguous video track')
        scale, duration = clock_fields(reader, media[b'mdhd'], ((12, '>II'), (20, '>IQ')))
        if not scale:
            raise ValueError('invalid video timescale')
        ident, = clock_fields(reader, track[b'tkhd'], ((12, '>I'), (20, '>I')))
        if not ident:
            raise ValueError('invalid video track ID')
        if fragmented:
            if b'edts' in track:
                raise ValueError('fragmented video edit lists are unsupported')
            # A hybrid file may contain an initial, non-fragmented sample table.
            # Recorder files have an empty table and their timing is in the runs.
            media_info = reader.children(media[b'minf'], b'stbl')
            tables = reader.children(media_info[b'stbl'], b'stsz', b'stz2')
            for table in tables.values():
                if struct.unpack_from('>I', reader.fields(table, 12), 8)[0]:
                    raise ValueError('hybrid video timing is unsupported')
        else:
            # Legacy non-fragmented segments have a sample count in stsz
            # or stz2 instead of the fragment runs.
            table = reader.children(media[b'minf'], b'stbl')[b'stbl']
            sizes, = reader.children(table, b'stsz', b'stz2').values()
            count, = struct.unpack_from('>I', reader.fields(sizes, 12), 8)
            if not 0 < count <= reader.samples_left:
                raise ValueError('invalid video sample count')
            reader.samples_left -= count
        found = ident, scale, duration
    if found is None:
        raise ValueError('missing video track')
    ident, scale, duration = found
    default_duration = default_size = 0
    if fragmented and defaults is not None:
        seen = False
        for box in reader.boxes(defaults.payload, defaults.end):
            if box.tag != b'trex':
                continue
            version_flags, track, _, ticks, size, _ = struct.unpack('>6I', reader.fields(box, 24))
            if version_flags or (track == ident and seen):
                raise ValueError('invalid fragment defaults')
            if track == ident:
                seen = True
                default_duration, default_size = ticks, size
    return ident, scale, duration, has_audio, default_duration, default_size


def fragment_header(data, moof, defaults):
    flags, _ = struct.unpack_from('>II', data)
    if flags & ~0x03003b or flags & 0x020001 == 0x020001:
        raise ValueError('unsupported track fragment header')
    duration, size = defaults
    base = moof.start if flags & 0x020000 else None
    offset = 8
    if flags & 1:
        base, = struct.unpack_from('>Q', data, offset)
        offset += 8
    # Skip the sample description and sample flags. They don't affect timing.
    offset += 4 if flags & 2 else 0
    if flags & 8:
        duration, = struct.unpack_from('>I', data, offset)
        offset += 4
    if flags & 16:
        size, = struct.unpack_from('>I', data, offset)
        offset += 4
    offset += 4 if flags & 32 else 0
    if offset != len(data):
        raise ValueError('invalid track fragment header size')
    return base, duration, size, bool(flags & 0x010000)


def run_timing(reader, box, base, previous_data_end, decode, duration, size, spans):
    body = reader.fields(box)
    full, count = struct.unpack_from('>II', body)
    version, flags = full >> 24, full & 0xffffff
    reader.samples_left -= count
    if version not in (0, 1) or flags & ~0x000f05 or flags & 0x404 == 0x404 or not count or reader.samples_left < 0:
        raise ValueError('unsupported or oversized sample run')
    header = 8
    data_at = previous_data_end if previous_data_end is not None else base
    if flags & 1:
        data_at = base + struct.unpack_from('>i', body, header)[0]
        header += 4
    if flags & 4:
        header += 4
    fields = [flag for flag in (0x100, 0x200, 0x400, 0x800) if flags & flag]
    if len(body) != header + 4 * len(fields) * count:
        raise ValueError('invalid sample run size')
    if (not flags & 0x100 and not duration) or (not flags & 0x200 and not size):
        raise ValueError('missing sample duration or size')

    # Constant-duration runs need no per-frame objects, even when sizes and flags vary.
    first = decode
    if flags & 0x800:
        reader.reordered = True
    if not flags & 0xb00:
        decode += count * duration
        reader.longest = max(reader.longest, duration)
        reader.first_sample = reader.first_sample or duration
        reader.last_sample = duration
        data_end = data_at + count * size
        if reader.details is not None:
            for i in range(count):
                reader.details(first+i*duration, duration, size, reader.scale, None)
    else:
        data_end = data_at
        layout = struct.Struct('>' + ''.join('i' if flag == 0x800 and version else 'I' for flag in fields))
        duration_col = fields.index(0x100) if flags & 0x100 else None
        size_col = fields.index(0x200) if flags & 0x200 else None
        # Read only the run edges for cadence evidence. Reuse the bounded
        # metadata block and never allocate per-frame objects for this check.
        if reader.first_sample is None:
            reader.first_sample = (layout.unpack_from(body, header)[duration_col]
                                   if duration_col is not None else duration)
        reader.last_sample = (layout.unpack_from(body, header+(count-1)*layout.size)[duration_col]
                              if duration_col is not None else duration)
        for sample in layout.iter_unpack(memoryview(body)[header:]):
            length = sample[duration_col] if duration_col is not None else duration
            if length > reader.longest:
                reader.longest = length
            sample_size = sample[size_col] if size_col is not None else size
            if not length or not sample_size:
                raise ValueError('empty video sample')
            if flags & 0x800 and spans is not None:
                start = decode + sample[-1]
                spans.append((start, start + length))
            if reader.details is not None:
                sync = None
                if flags & 0x400:
                    sync = not (sample[fields.index(0x400)] & 0x10000)
                elif flags & 4 and decode == first:
                    sync = not (struct.unpack_from('>I',body,header-4)[0] & 0x10000)
                reader.details(decode,length,sample_size,reader.scale,sync)
            decode += length
            data_end += sample_size
    if not flags & 0x800 and spans is not None:
        spans.append((first, decode))
    return decode, data_at, data_end


def fragmented_spans(reader, fragments, payloads, ident, defaults, *, collect=True):
    starts = [box.payload for box in payloads]
    spans = [] if collect else None
    last_decode_end = last_payload_end = 0
    for moof in fragments:
        for traf in reader.boxes(moof.payload, moof.end):
            if traf.tag != b'traf':
                continue
            boxes = reader.boxes(traf.payload, traf.end)
            tfhd = next(boxes, None)
            if tfhd is None or tfhd.tag != b'tfhd' or tfhd.end - tfhd.payload > 32:
                raise ValueError('missing or oversized track fragment header')
            data = reader.fields(tfhd)
            # Audio and other tracks have no bearing on video coverage.
            if struct.unpack_from('>I', data, 4)[0] != ident:
                continue
            base, duration, size, empty = fragment_header(data, moof, defaults)
            if empty:
                if any(box.tag == b'trun' for box in boxes):
                    raise ValueError('empty video fragment carries sample runs')
                continue
            if base is None:
                raise ValueError('implicit fragment data offsets are unsupported')
            decode = previous_data_end = None
            for box in boxes:
                if box.tag == b'tfdt':
                    if decode is not None:
                        raise ValueError('duplicate video decode time')
                    decode, = clock_fields(reader, box, ((4, '>I'), (4, '>Q')))
                    if decode < last_decode_end:
                        raise ValueError('overlapping video decode times')
                elif box.tag == b'tfhd':
                    raise ValueError('duplicate track fragment header')
                if box.tag != b'trun':
                    continue
                if decode is None:
                    raise ValueError('missing video decode time')
                decode, at, end = run_timing(reader, box, base, previous_data_end, decode, duration, size, spans)
                index = bisect_right(starts, at) - 1
                if at < max(moof.end, last_payload_end) or index < 0 or end > payloads[index].end:
                    raise ValueError('video run points outside complete media data')
                previous_data_end = last_payload_end = end
            if previous_data_end is None:
                raise ValueError('missing video run')
            last_decode_end = decode
    return spans


def identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class Profile(NamedTuple):
    intervals: tuple
    samples: int | None
    longest: float
    duration: float
    first_sample: float | None = None
    last_sample: float | None = None
    has_audio: bool = False


# Only small successful parses are reusable. A RAM move, replacement, or
# different parser budget must miss. Never hold the cache lock for file I/O.
_profiles = OrderedDict()
_cache_lock = Lock()


def segment_profile(path, *, details=None):
    try:
        stat = path.lstat()
        if not S_ISREG(stat.st_mode):
            return None
        key = identity(stat), MAX_METADATA_BYTES, MAX_BOXES, MAX_SAMPLES, MAX_SEGMENT_SECONDS
        with _cache_lock:
            cached = _profiles.get(key)
        if cached is not None and details is None:
            return cached
        profile = _profile(path, key[0], details) if details is not None else _profile(path,key[0])
        if profile and len(profile.intervals) <= 32:
            with _cache_lock:
                _profiles[key] = profile
                if len(_profiles) > 64:
                    _profiles.popitem(last=False)
        return profile
    except OSError:
        return None


def segment_intervals(path):
    profile = segment_profile(path)
    return list(profile.intervals) if profile else None


def _boxes(reader, size):
    movie = None
    fragments, payloads = [], []
    for box in reader.boxes(0, size):
        if box.tag == b'moov':
            if movie is not None:
                raise ValueError('duplicate movie header')
            movie = box
        elif box.tag == b'moof':
            fragments.append(box)
        elif box.tag == b'mdat' and box.payload < box.end:
            payloads.append(box)
    if movie is None or not payloads:
        raise ValueError('missing MP4 header or media data')
    return movie, fragments, payloads


def assembled_samples(path):
    """Count only samples backed by complete mdat ranges, without decoding.

    An output clip can span 30 minutes. Use separate bounded budgets for
    these files and skip allocating presentation intervals per frame.
    """
    limit = 262144
    try:
        with path.open('rb', buffering=0) as stream:
            stat = os.fstat(stream.fileno())
            reader = Reader(stream)
            reader.boxes_left = 131072
            reader.bytes_left = 8 * 1024**2
            reader.samples_left = limit
            movie, fragments, payloads = _boxes(reader, stat.st_size)
            ident, _, _, _, *defaults = video_clock(reader, movie, True)
            fragmented_spans(reader, fragments, payloads, ident, defaults, collect=False)
            if (identity(stat) != identity(os.fstat(stream.fileno()))
                    or identity(stat) != identity(path.lstat()) or reader.samples_left == limit):
                raise ValueError('incomplete or changed MP4 recording')
            return limit - reader.samples_left
    except (KeyError, struct.error) as error:
        raise ValueError('invalid MP4 recording') from error


def _profile(path, expected, details=None):
    """Return presentation-time ranges relative to the first video sample."""
    try:
        with path.open('rb', buffering=0) as stream:
            stat = os.fstat(stream.fileno())
            if identity(stat) != expected:
                return None
            reader = Reader(stream)
            movie, fragments, payloads = _boxes(reader, stat.st_size)
            ident, scale, duration, has_audio, *defaults = video_clock(reader, movie, bool(fragments))
            reader.details, reader.scale = details, scale
            spans = (fragmented_spans(reader, fragments, payloads, ident, defaults)
                     if fragments else [(0, duration)])
            if not spans or identity(stat) != identity(os.fstat(stream.fileno())) or identity(stat) != identity(path.stat()):
                return None
    except (OSError, KeyError, struct.error, ValueError):
        return None

    # Presentation order can differ from decode order. Only union actual
    # sample intervals, and preserve holes between runs or fragments.
    merged = []
    for start, end in sorted(spans):
        if end <= start:
            return None
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    origin = merged[0][0]
    if merged[-1][1] - origin > MAX_SEGMENT_SECONDS * scale:
        return None
    intervals = tuple(((start-origin)/scale, (end-start)/scale) for start,end in merged)
    return Profile(intervals, MAX_SAMPLES - reader.samples_left,
                   reader.longest/scale, (merged[-1][1]-origin)/scale,
                   None if reader.reordered or not reader.first_sample else reader.first_sample/scale,
                   None if reader.reordered or not reader.last_sample else reader.last_sample/scale,
                   has_audio)


def _audio_track(path):
    """Header-only fallback for files without supported video timing."""
    try:
        with path.open('rb', buffering=0) as stream:
            reader = Reader(stream)
            for box in reader.boxes(0, os.fstat(stream.fileno()).st_size):
                if box.tag != b'moov':
                    continue
                for track in reader.boxes(box.payload, box.end):
                    if track.tag != b'trak':
                        continue
                    media = reader.children(track, b'mdia')[b'mdia']
                    handler = reader.children(media, b'hdlr')[b'hdlr']
                    if reader.fields(handler, 12)[8:] == b'soun':
                        return True
                return False
    except (OSError, KeyError, struct.error, ValueError):
        pass
    return None


def audio_boundary(paths, profiles):
    """Find the first track change without opening normally profiled segments again."""
    previous = None
    for index, path in enumerate(paths):
        profile = profiles[index] if index < len(profiles) else None
        present = profile.has_audio if profile else _audio_track(path)
        if present is None:
            continue
        if previous is not None and present != previous:
            return index
        previous = present
    return None


def segment_coverage(excerpts, counts=None, *, skips=None, profiles=None):
    """Anchor each segment at its own recorder timestamp to keep wall-clock gaps."""
    ranges = []
    for start, path in excerpts:
        profile = segment_profile(path)
        intervals = profile.intervals if profile else None
        if profiles is not None:
            profiles.append(profile)
        if counts is not None and profile:
            counts.append(profile.samples)
        if intervals is None or len(ranges) + len(intervals) > MAX_COVERAGE_RANGES:
            return None
        if skips is not None:
            for i in range(1, len(intervals)):
                prev, length = intervals[i-1]
                skips.append([len(ranges)+i, intervals[i][0]-prev-length])
        ranges.extend([start + offset, seconds] for offset, seconds in intervals)
    return ranges
