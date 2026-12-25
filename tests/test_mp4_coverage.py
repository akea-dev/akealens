import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))

from mp4_coverage import Reader, segment_intervals
from recording_fixture import recording_segments


def box(tag, data):
    return struct.pack('>I4s', len(data) + 8, tag) + data


def full(tag, flags, *fields):
    return box(tag, struct.pack('>' + 'I'*(1 + len(fields)), flags, *fields))


def headers():
    track = full(b'tkhd', 0, 0, 0, 1, 0, 0)
    media = full(b'mdhd', 0, 0, 0, 1000, 0) + full(b'hdlr', 0, 0, int.from_bytes(b'vide', 'big'))
    table = box(b'minf', box(b'stbl', full(b'stsz', 0, 0, 0)))
    defaults = box(b'mvex', full(b'trex', 0, 1, 1, 1000, 4, 0))
    return box(b'moov', box(b'trak', track + box(b'mdia', media + table)) + defaults)


def fragment(decode, *, composition=False):
    hdr = full(b'tfhd', 0x020000, 1)
    clock = box(b'tfdt', struct.pack('>IQ', 0x01000000, decode))
    def make(offset):
        if composition:
            # Two samples presented in reverse decode order, then a variable
            # duration run that starts immediately after those samples.
            return (full(b'trun', 0x01000801, 2, offset, 1000, 2**32-1000) +
                    full(b'trun', 0x100, 1, 2500))
        return full(b'trun', 1, 2, offset)
    offset = len(box(b'moof', box(b'traf', hdr + clock + make(0)))) + 8
    return box(b'moof', box(b'traf', hdr + clock + make(offset))) + box(b'mdat', b'x'*(12 if composition else 8))


class FragmentTimingTests(unittest.TestCase):
    def test_copy_progress_requires_recent_complete_video(self):
        from akealens_recorder import completed_video
        from mp4_coverage import segment_profile
        with TemporaryDirectory() as folder, patch('akealens_recorder.time.time', return_value=100), \
                patch('akealens_recorder.time.monotonic', return_value=30):
            root = Path(folder)
            path = root / 'segment.mp4'
            path.write_bytes(headers() + fragment(0) + fragment(2000, composition=True))
            info = segment_profile(path)
            self.assertEqual((info.samples, info.longest), (5, 2.5))
            self.assertEqual(completed_video((path, 99, 29), root, 20), 99)
            for at, stamp in [(101, 29), (80, 29), (99, 19), (99, 31), (99, 10)]:
                self.assertIsNone(completed_video((path, at, stamp), root, 20))
            self.assertEqual(completed_video((root/'ram'/path.name, 99, 29), root, 20), 99)
            path.write_bytes(b'unverified')
            self.assertIsNone(completed_video((path, 99, 29), root, 20))
            path.write_bytes((headers() + fragment(0)).replace(b'vide', b'soun'))
            self.assertIsNone(completed_video((path, 99, 29), root, 20))

    def test_trex_defaults_multiple_runs_signed_reordering_and_decode_gap(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'timing.mp4'
            origin = 2**34
            path.write_bytes(headers() + fragment(origin, composition=True) + fragment(origin + 7100))
            self.assertEqual(segment_intervals(path), [(0.0, 4.5), (7.1, 2.0)])

    def test_incomplete_or_ambiguous_runs_are_rejected(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'timing.mp4'
            first = headers() + fragment(100000)
            for data in (first[:-1], first[:-16], first + fragment(101000), first + b'\0'):
                with self.subTest(size=len(data)):
                    path.write_bytes(data)
                    self.assertIsNone(segment_intervals(path))

    def test_source_replaced_during_extraction_has_no_evidence(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'timing.mp4'
            replacement = path.with_name('replacement.mp4')
            sample = headers() + fragment(100000)
            path.write_bytes(sample)
            replacement.write_bytes(sample)
            read = Reader.read
            def replace_on_first_read(reader, offset, size):
                if replacement.exists():
                    replacement.replace(path)
                return read(reader, offset, size)
            with patch.object(Reader, 'read', replace_on_first_read):
                self.assertIsNone(segment_intervals(path))

    def test_processing_is_bounded_and_payload_is_never_read(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'timing.mp4'
            sample = headers() + fragment(100000, composition=True)
            path.write_bytes(sample)
            calls = []
            read = Reader.read
            def measured(reader, offset, size):
                calls.append((offset, offset + size))
                return read(reader, offset, size)
            with patch.object(Reader, 'read', measured):
                self.assertEqual(segment_intervals(path), [(0.0, 4.5)])
                self.assertLessEqual(max(end for _, end in calls), len(sample) - 12)
            for limit in ('MAX_METADATA_BYTES', 'MAX_BOXES', 'MAX_SAMPLES'):
                with patch('mp4_coverage.' + limit, 1):
                    self.assertIsNone(segment_intervals(path))


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
class RecorderTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.silent, cls.silent_segments = recording_segments(root / 'silent', segment=2.4, keyframes=1)
        cls.audio, cls.audio_segments = recording_segments(root / 'audio', segment=2.4, keyframes=1,
                                                           audio=True, b_frames=2)

    def video_info(self, path):
        raw = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                       '-show_entries', 'stream=duration,start_time',
                                       '-of', 'json', str(path)], timeout=8)
        return json.loads(raw)['streams'][0]

    def test_normal_mp4_and_recorder_fragments_match_ffprobe(self):
        for original, samples in ((self.silent, self.silent_segments), (self.audio, self.audio_segments)):
            with self.subTest(audio=original == self.audio):
                self.assertEqual(segment_intervals(original), [(0.0, 7.5)])
                self.assertGreaterEqual(len(samples), 2)
                self.assertGreater(len(set(round(float(self.video_info(p)['duration']), 1)
                                           for p in samples)), 1)
                with samples[0].open('rb', buffering=0) as stream:
                    reader = Reader(stream)
                    boxes = list(reader.boxes(0, samples[0].stat().st_size))
                    self.assertGreater(sum(b.tag == b'moof' for b in boxes), 1)
                    movie = next(b for b in boxes if b.tag == b'moov')
                    video = next(b for b in reader.boxes(movie.payload, movie.end) if b.tag == b'trak')
                    mdia = reader.children(video, b'mdia')[b'mdia']
                    mdhd = reader.children(mdia, b'mdhd')[b'mdhd']
                    self.assertEqual(struct.unpack_from('>I', reader.fields(mdhd, 20), 16)[0], 0)
                for sample in samples:
                    with self.subTest(segment=sample.name):
                        ranges = segment_intervals(sample)
                        self.assertIsNotNone(ranges)
                        self.assertAlmostEqual(ranges[-1][0] + ranges[-1][1],
                                               float(self.video_info(sample)['duration']), delta=.051)
