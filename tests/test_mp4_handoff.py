"""Account for closed MP4 inputs before releasing journal ownership."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))

import akealens_motion as motion
from akealens.archive_time import recording_intervals
from akealens.cameras import camera_data_dir
from akealens.db import Database
from akealens.export_range import source_ranges
from akealens.integrity import RecordingIntegrity
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from durable_files import write_json
from mp4_coverage import Reader
from recorder.journal import Event, snapshot
from recording_buffer import MemoryBudget, SegmentSpool
from recording_fixture import recording_segments
from recording_validation import validated_duration
from segment_clock import SegmentClock
from timeline_metadata import read_metadata

BASE = 1700000000


def frames(path):
    data = subprocess.check_output([
        'ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', path, '-map', '0:v',
        '-fps_mode', 'passthrough', '-f', 'framehash', '-'], timeout=20)
    return [row.rsplit(b',', 1)[1] for row in data.splitlines() if not row.startswith(b'#')]


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class MP4Handoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.fixtures = {}
        for audio in (False, True):
            _, parts = recording_segments(root / str(audio), duration=6, rate=12, audio=audio)
            cls.fixtures[audio] = parts, [frames(p) for p in parts]

    def prepare(self, audio=True, receive=False, offset=0):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = SimpleNamespace(local_root=root/'archive', data_dir=root/'data', ram_buffer_enabled=False)
        db = Database(root/'test.db')
        self.addCleanup(db.close)
        db.migrate()
        self.monitor = RecordingIntegrity(dict(settings=settings, db=db))
        self.camera = dict(id=1, user_id=1)
        data = camera_data_dir(settings, self.camera)
        archive = settings.local_root / data.parent.name / data.name
        ctx = CameraContext('test', 'camera.invalid', data_dir=data, pre=0, segment=2,
                            storage=LocalStorage(archive, 'Camera'))
        ctx.ensure_dirs()
        if receive:
            spool = SegmentSpool(ctx, MemoryBudget(settings, root/'ram', mounted=lambda _: False))
            self.addCleanup(spool.close)
            ctx = replace(ctx, segment_spool=spool)
            clock = SegmentClock(spool, BASE, native=False)
            clock.header(f'Duration: N/A, start: {BASE+offset:.6f}, bitrate: N/A')
        parts, self.reference = self.fixtures[audio]
        self.assertEqual([len(group) for group in self.reference], [24]*3)
        self.assertEqual(len(set(sum(self.reference, []))), 72)
        paths = []
        for i, part in enumerate(parts):
            name = datetime.fromtimestamp(BASE+2*i, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            paths.append(Path(shutil.copyfile(part, ctx.buffer_dir/name)))
            if receive:
                clock.entry(f'{name},{2*i},{2*i+2}')
        if receive:
            spool.persist(paths)
        self.event = Event(BASE, BASE+6, episode_id='a'*32, episode_start=BASE, pre=0, nominal=2, final=True)
        self.journal = data/'motion-journal.json'
        write_json(self.journal, snapshot(None, [self.event], [], {}))
        return ctx, paths

    def replay(self, ctx):
        stop = threading.Event()

        def tick(timeout):
            stop.set()
            raise queue.Empty

        motion.controller(ctx, SimpleNamespace(get=tick), stop)
        self.assertTrue(motion.save_pending(ctx))

    def verify(self, ctx, intact):
        self.assertEqual(json.loads(self.journal.read_bytes())['pending'], [])
        clip, = ctx.storage.root.rglob('*.mp4')
        first, middle, last = self.reference
        self.assertEqual(frames(clip), first + (middle if intact else []) + last)
        meta, duration = read_metadata(clip), validated_duration(clip)
        for spans in (recording_intervals(clip, '', duration, 0, meta), source_ranges(clip, duration, 0, meta)):
            self.assertEqual([any(at <= BASE+t < at+length for at, length, *_ in spans) for t in (1, 3, 5)],
                             [True, intact, True])
        window = dict(start=BASE+.1, end=BASE+5.9, camera=1, status='pending', end_reason='closed', segment=2)
        result = self.monitor.verify(window, self.camera, BASE+400, {})[:2]
        self.assertEqual(result, ('covered', 'verified_result') if intact else ('partial', 'video_gap'))

    def test_journal_and_pruning_preserve_good_frames_and_source_times(self):
        for mode in ('intact', 'absent', 'empty', 'header', 'payload'):
            with self.subTest(mode=mode):
                ctx, paths = self.prepare()
                middle = paths[1]
                if mode == 'absent':
                    middle.unlink()
                elif mode in ('empty', 'header', 'payload'):
                    with middle.open('rb') as stream:
                        size = middle.stat().st_size
                        last = [box for box in Reader(stream).boxes(0, size) if box.tag == b'mdat'][-1]
                    middle.write_bytes(middle.read_bytes()[:dict(empty=0, header=240,
                                                               payload=(last.payload+last.end)//2)[mode]])
                    originals = [p.read_bytes() for p in paths]
                for _ in range(3):
                    self.replay(ctx)
                    motion.prune_buffer(ctx, None, BASE+400)
                self.assertFalse(any(p.exists() for p in paths))
                self.verify(ctx, mode == 'intact')
                if mode not in ('intact', 'absent'):
                    held, = (ctx.buffer_dir/'quarantine').glob('*/event.json')
                    self.assertEqual([(held.parent/p.name).read_bytes() for p in paths], originals)

    def test_live_selection_with_receive_clock_and_without_audio(self):
        for audio in (False, True):
            with self.subTest(audio=audio):
                ctx, paths = self.prepare(audio, receive=True, offset=.830725)
                paths[1].write_bytes(paths[1].read_bytes()[:240])
                with self.assertLogs('akealens', level='ERROR') as logs:
                    self.assertTrue(motion.save_clip(ctx, self.event))
                self.assertIn('quarantine', str(logs.output))
                target = motion.clip_target(ctx, self.event)
                before = read_metadata(target)
                self.assertEqual(before['clock'], 'receive')
                self.assertAlmostEqual(before['segments'][-1][0], BASE + 4.830725, places=5)
                # Crash between the atomic rename and the controller checkpoint.
                self.replay(replace(ctx, segment_spool=None))
                self.verify(ctx, False)
                clip, = ctx.storage.root.rglob('*.mp4')
                self.assertEqual(read_metadata(clip), before)

    def test_silent_success_with_only_a_prefix_cannot_acknowledge(self):
        ctx, paths = self.prepare()
        # A successful command can create a decodable prefix and emit no stderr.
        executable = ctx.data_dir/'ffmpeg'
        executable.write_text('#!/bin/sh\nfor out do :; done\ncp "$FIRST_SEGMENT" "$out"\n')
        executable.chmod(0o700)
        with patch.dict(os.environ, PATH=str(ctx.data_dir)+os.pathsep+os.environ['PATH'],
                        FIRST_SEGMENT=str(paths[0])):
            with self.assertRaisesRegex(ValueError, 'sample count'):
                motion.save_clip(ctx, self.event)
        self.assertFalse(motion.clip_target(ctx, self.event).exists())
        self.assertTrue(json.loads(self.journal.read_bytes())['pending'])
        self.assertTrue(all(p.exists() for p in paths))
        self.replay(ctx)
        self.verify(ctx, True)

    def test_no_salvage_when_links_cannot_be_made_durable(self):
        ctx, paths = self.prepare(audio=False)
        paths[1].write_bytes(b'')
        with patch('akealens_motion.sync_file', side_effect=OSError('unavailable')), self.assertRaises(OSError):
            motion.save_clip(ctx, self.event)
        self.assertFalse(motion.clip_target(ctx, self.event).exists())
        self.assertTrue(all(p.exists() for p in paths))
        self.replay(ctx)
        self.verify(ctx, False)

    def test_complete_fragment_headers_without_final_payload_cannot_acknowledge(self):
        for audio in (False, True):
            with self.subTest(audio=audio):
                ctx, paths = self.prepare(audio)
                valid = ctx.data_dir/'complete.mp4'
                motion.join(paths, valid)
                with valid.open('rb') as stream:
                    boxes = Reader(stream).boxes(0, valid.stat().st_size)
                    last = [b for b in boxes if b.tag == b'mdat'][-1]
                damaged = ctx.data_dir/'truncated.mp4'
                damaged.write_bytes(valid.read_bytes()[:last.start])
                executable = ctx.data_dir/'ffmpeg'
                executable.write_text('#!/bin/sh\nfor out do :; done\ncp "$TRUNCATED" "$out"\n')
                executable.chmod(0o700)
                with patch.dict(os.environ, PATH=str(ctx.data_dir)+os.pathsep+os.environ['PATH'],
                                TRUNCATED=str(damaged)):
                    with self.assertRaisesRegex(ValueError, 'outside complete media data'):
                        motion.save_clip(ctx, self.event)
                self.assertFalse(motion.clip_target(ctx, self.event).exists())
                self.assertTrue(all(p.exists() for p in paths))
                self.replay(ctx)
                self.verify(ctx, True)

    def test_unreadable_event_does_not_hold_a_later_episode(self):
        ctx, paths = self.prepare()
        paths[0].write_bytes(b'')
        broken = replace(self.event, end=BASE+2)
        later = replace(self.event, start=BASE+2, episode_start=BASE+2, episode_id='b'*32)
        write_json(self.journal, snapshot(None, [broken, later], [], {}))
        self.replay(ctx)
        self.replay(ctx)
        clip, = ctx.storage.root.rglob('*.mp4')
        self.assertEqual(frames(clip), self.reference[1] + self.reference[2])
        self.assertTrue(paths[0].exists())
        self.assertEqual([e['episode_id'] for e in json.loads(self.journal.read_bytes())['pending']],
                         [broken.episode_id])

    def test_final_quarantine_adds_late_tail_after_failed_salvage(self):
        ctx, paths = self.prepare()
        paths[1].write_bytes(b'')
        tail = paths[2].read_bytes()
        paths[2].unlink()
        with patch.object(motion, 'join', side_effect=OSError('unavailable')), self.assertRaises(OSError):
            motion.save_clip(ctx, self.event)
        paths[2].write_bytes(tail)
        retries = {motion.event_id(self.event): (3, BASE)}
        write_json(self.journal, snapshot(None, [self.event], [], retries))
        self.replay(ctx)
        self.assertEqual(json.loads(self.journal.read_bytes())['pending'], [])
        motion.prune_buffer(ctx, None, BASE+400)
        retained, = (ctx.buffer_dir/'quarantine').rglob(paths[2].name)
        self.assertEqual(retained.read_bytes(), tail)
