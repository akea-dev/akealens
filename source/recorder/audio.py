"""Per-recorder audio evidence from closed files, independent of diagnostics."""
import os
from pathlib import Path
import struct

from mp4_coverage import Reader, clock_fields, fragmented_spans


def recorded_audio(path: Path) -> str:
    """Verify non-empty, timed runs pointing into actual media bytes.

    FFmpeg writes default sample sizes and durations in tfhd. A track in
    moov alone (e.g. camera advertised a microphone but sent no packets)
    does not count. Use the segment parser's read, box and sample limits.
    """
    with path.open('rb', buffering=0) as stream:
        reader = Reader(stream)
        boxes = list(reader.boxes(0, os.fstat(stream.fileno()).st_size))
        movie, = [b for b in boxes if b.tag == b'moov']
        fragments = [b for b in boxes if b.tag == b'moof']
        payloads = [b for b in boxes if b.tag == b'mdat']
        if not fragments or not payloads:
            raise ValueError('incomplete segment')
        for track in reader.boxes(movie.payload, movie.end):
            if track.tag != b'trak':
                continue
            fields = reader.children(track, b'tkhd', b'mdia')
            media = reader.children(fields[b'mdia'], b'hdlr', b'mdhd', b'minf')
            if reader.fields(media[b'hdlr'], 12)[8:] != b'soun':
                continue
            ident, = clock_fields(reader, fields[b'tkhd'], ((12, '>I'), (20, '>I')))
            scale, = clock_fields(reader, media[b'mdhd'], ((12, '>I'), (20, '>I')))
            table = reader.children(media[b'minf'], b'stbl')[b'stbl']
            entry = reader.children(table, b'stsd')[b'stsd']
            codec = reader.fields(entry, 16)[12:16]
            try:
                spans = fragmented_spans(reader, fragments, payloads, ident, (0, 0))
            except (ValueError, struct.error):
                return 'invalid'
            if not spans:
                return 'missing'
            if codec == b'alaw' and scale == 8000:
                return 'native'
            if codec == b'mp4a' and scale == 16000:
                return 'aac'
            return 'invalid'
        return 'missing'


class RecordingAudio:
    """Single writer in the recorder loop. A new camera worker resets the latch."""

    def __init__(self):
        self.force_aac = False
        self.begin(False, '')

    def begin(self, native: bool, reason: str):
        self.native = native
        self.reason = reason
        self.result = 'pending', reason
        self.next_check = 0.0
        self.invalid = 0

    def snapshot(self):
        actual, reason = self.result
        return {'format': actual, 'reason': reason}

    def check(self, segment, directory: Path, started: float) -> bool:
        """True requests one switch to AAC. Missing audio never stops video."""
        if not segment or segment[2] < max(started, self.next_check):
            return False
        path, _, closed = segment
        self.next_check = closed + 0.001
        try:
            try:
                actual = recorded_audio(path)
            except FileNotFoundError:
                # The controller can persist RAM segments before we inspect them.
                actual = recorded_audio(directory / path.name)
        except (OSError, KeyError, ValueError, struct.error):
            # No evidence about audio from a moved, expired or incomplete file.
            return False
        if actual == 'missing':
            self.result = 'missing', self.reason
            self.invalid = 0
            self.next_check = closed + 10
        elif actual != ('native' if self.native else 'aac'):
            self.invalid += 1
            self.result = 'pending', self.reason
            if self.native and self.invalid >= 2 and not self.force_aac:
                self.force_aac = True
                return True
        else:
            self.invalid = 0
            self.result = actual, self.reason
            self.next_check = closed + 60
        return False
