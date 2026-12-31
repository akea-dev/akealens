"""Recorder-side native MOV validation, offline H.264 and G.711 camera inputs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
import queue
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens_motion import (Event, assembly_part, clip_target, controller, event_segments, join, pending_recordings,
                             recover_interrupted, save_clip, save_pending, segments)
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from durable_files import sync_file
from mp4_coverage import Reader, audio_boundary, segment_profile
from recorder import finalization
from recorder.command import ffmpeg_cmd
from recorder.audio import RecordingAudio, recorded_audio
from recorder.journal import event_id, snapshot
from recorder.native import FormatBoundary, expected_content, layout
from recording_activity import RecordingActivity, recording_id
from recording_buffer import MemoryBudget, SegmentReceiver, SegmentSpool, recover_transfers
from segment_clock import SegmentClock
from timeline_metadata import read_metadata, write_metadata

BASE = 1700000000
VIDEO = dict(codec_type='video', codec_name='h264')
AUDIO = dict(index=1, codec_type='audio', codec_name='pcm_alaw', channels=1, sample_rate='8000')
PACKET = dict(stream_index=1, size='160', flags='K_')


def filename(at, suffix='.mov'):
    return datetime.fromtimestamp(BASE + at, timezone.utc).strftime('%Y%m%d_%H%M%SZ') + suffix


class NativeCommands(unittest.TestCase):
    def test_shutdown_during_probe_does_not_start_another_recording(self):
        from akealens_recorder import record_loop
        ctx = CameraContext('test', '127.0.0.1', native_audio=True)
        stop = threading.Event()

        def probe(*args, **kwargs):
            stop.set()
            raise subprocess.TimeoutExpired('ffprobe', 3)

        with patch('recorder.monitor.Storage.available', return_value=True), \
                patch('recorder.command.subprocess.run', side_effect=probe), \
                patch('akealens_recorder.running') as launch:
            record_loop(ctx, ctx.buffer_dir, 2, stop)
            launch.assert_not_called()

    def test_disabled_never_probes_and_recheck_on_each_launch(self):
        ctx = CameraContext('test', '127.0.0.1')
        url = 'http://127.0.0.1:30000/private/%Y%m%d_%H%M%SZ.mp4'
        with patch('recorder.command.subprocess.run') as probe:
            self.assertFalse(ctx.native_audio)
            default = ffmpeg_cmd(ctx, Path('.'), 2, url)
            probe.assert_not_called()
            self.assertIn('aac', default)
            ctx = replace(ctx, native_audio=True)
            for streams in ([VIDEO], [VIDEO, dict(AUDIO, channels=2)], [VIDEO, dict(AUDIO, codec_name='aac')],
                            [VIDEO, dict(AUDIO, sample_rate='16000')], [VIDEO, AUDIO, AUDIO],
                            [dict(VIDEO, codec_name='hevc'), AUDIO], [{}]):
                probe.return_value.stdout = json.dumps({'streams': streams})
                self.assertEqual(ffmpeg_cmd(ctx, Path('.'), 2, url), default)
            for packets in ([], [dict(PACKET, stream_index=0)], [dict(PACKET, flags='KC')],
                            [dict(PACKET, size='0')]):
                probe.return_value.stdout = json.dumps({'streams': [VIDEO, AUDIO], 'packets': packets})
                self.assertEqual(ffmpeg_cmd(ctx, Path('.'), 2, url), default)
            probe.return_value.stdout = json.dumps({'streams': [VIDEO, AUDIO], 'packets': [PACKET]})
            native = ffmpeg_cmd(ctx, Path('.'), 2, url)
            self.assertEqual(native[-1], url[:-4] + '.mov')
            self.assertEqual(native[native.index('-segment_format') + 1], 'mov')
            self.assertEqual(native[native.index('-c:a') + 1], 'copy')
            self.assertFalse({'-b:a', '-ar', '-ac'} & set(native))
            probe.side_effect = subprocess.TimeoutExpired('ffprobe', 3)
            self.assertEqual(ffmpeg_cmd(ctx, Path('.'), 2, url), default)

    def test_receiver_clock_and_transfer_recovery(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ctx = CameraContext('test', '127.0.0.1', data_dir=root)
        ctx.ensure_dirs()
        settings = SimpleNamespace(ram_buffer_enabled=True)
        (root/'ram').mkdir()
        budget = MemoryBudget(settings, root/'ram', lambda _: True, constraints=lambda: [('linux', 2**31, 2**30)])
        spool = SegmentSpool(ctx, budget)
        self.addCleanup(spool.close)
        receiver = SegmentReceiver()
        self.addCleanup(receiver.server_close)
        self.addCleanup(receiver.close)
        receiver.register(spool)
        name = filename(0)
        conn = HTTPConnection('127.0.0.1', receiver.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request('POST', f'/{spool.token}/{name}', [b'first', b'second'], encode_chunked=True)
        self.assertEqual(conn.getresponse().status, 200)
        clock = SegmentClock(spool, BASE, True)
        clock.entry(name + ',0.00,2.000')
        self.assertEqual(spool.clocks[name][:2], (BASE, BASE+2))
        ctx = replace(ctx, segment_spool=spool)
        [(stamp, path)] = segments(ctx)
        self.assertEqual(stamp, BASE)
        self.assertEqual(path.parent, spool.ram_dir)
        self.assertEqual(path.read_bytes(), b'firstsecond')
        with patch('recording_buffer.publish', side_effect=OSError('interruption')):
            with self.assertRaises(OSError):
                spool.persist([path])
        recover_transfers(ctx.buffer_dir)
        self.assertFalse((ctx.buffer_dir/filename(0, '.mp4')).exists())
        self.assertEqual((ctx.buffer_dir/name).read_bytes(), b'firstsecond')
        spool.persist([path])
        self.assertIn(name, spool.durable)
        self.assertFalse(path.exists())


def run(*args):
    return subprocess.check_output(args, timeout=30, stderr=subprocess.PIPE)


def packets(path, stream):
    data = run('ffprobe', '-v', 'error', '-show_packets', '-select_streams', stream,
               '-show_data_hash', 'sha256', '-show_entries', 'packet=data_hash,pts_time',
               '-of', 'json', str(path))
    rows = json.loads(data)['packets']
    times = [float(row['pts_time']) for row in rows]
    if not all(a < b for a, b in zip(times, times[1:])):
        raise AssertionError('non-increasing presentation timestamps')
    return [row['data_hash'] for row in rows]


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class NativeMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = cls.enterClassContext(tempfile.TemporaryDirectory())
        root = Path(work)
        cls.camera = root/'camera.mov'
        run('ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=duration=8.1:size=160x120:rate=20',
            '-f', 'lavfi', '-i', 'sine=duration=8:sample_rate=8000', '-c:v', 'libx264', '-threads', '1',
            '-preset', 'ultrafast', '-bf', '0', '-g', '20', '-c:a', 'pcm_alaw', str(cls.camera))
        for native in (True, False):
            ctx = CameraContext('test', '127.0.0.1', native_audio=native)
            with patch('recorder.command.native_fallback_reason', return_value=''):
                cmd = ffmpeg_cmd(ctx, root, 2, str(root/'segment-%02d.mp4'))
            for flag in ('-segment_atclocktime', '-strftime'):
                cmd[cmd.index(flag)+1] = '0'
            run('ffmpeg', '-v', 'error', '-i', str(cls.camera), *cmd[cmd.index('-c:v'):])
        cls.mov = sorted(root.glob('segment-*.mov'))
        cls.mp4 = sorted(root.glob('segment-*.mp4'))

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = CameraContext('test', '127.0.0.1', data_dir=self.root/'work', segment=2,
                                 pre=2, storage=LocalStorage(self.root/'archive', 'Tapo'))
        self.ctx.ensure_dirs()

    def event(self, start, end, **options):
        return Event(BASE+start, BASE+end, episode_id='a'*32, episode_start=BASE+2, nominal=2, **options)

    def test_audio_verifies_packets_and_preserves_silent_video(self):
        for path in self.mov[:-1]:
            self.assertEqual(recorded_audio(path), 'native')
        for path in self.mp4[:-1]:
            self.assertEqual(recorded_audio(path), 'aac')
        silent = self.root/'silent.mov'
        run('ffmpeg', '-v', 'error', '-i', str(self.mov[0]), '-an', '-c:v', 'copy',
            '-movflags', '+frag_keyframe+empty_moov+default_base_moof', str(silent))
        self.assertEqual(recorded_audio(silent), 'missing')
        state = RecordingAudio()
        state.begin(True, '')
        for i in range(5):
            self.assertFalse(state.check((silent, 0, 100 + i*30), self.root, 99))
            self.assertEqual(state.snapshot()['format'], 'missing')
        self.assertFalse(state.check((self.mov[0], 0, 300), self.root, 99))
        self.assertEqual(state.snapshot()['format'], 'native')
        joined = self.root/'joined.mov'
        join([silent], joined)
        self.assertEqual(packets(silent, 'v'), packets(joined, 'v'))

    def test_mismatch_latches_aac_for_only_one_recorder_and_rechecks_on_reconnect(self):
        first, second = RecordingAudio(), RecordingAudio()
        ctx = CameraContext('test', '127.0.0.1', native_audio=True, segment_spool=SimpleNamespace(audio=first))
        with patch('recorder.command.native_fallback_reason', return_value='') as probe:
            self.assertTrue(ffmpeg_cmd(ctx, self.root, 2)[-1].endswith('.mov'))
            self.assertFalse(first.check((self.mp4[0], 0, 8), self.root, 9))
            self.assertFalse(first.check((self.mp4[0], 0, 10), self.root, 9))
            self.assertFalse(first.check((self.mp4[0], 0, 10), self.root, 9))
            self.assertTrue(first.check((self.mp4[1], 0, 12), self.root, 9))
            self.assertTrue(ffmpeg_cmd(ctx, self.root, 2)[-1].endswith('.mp4'))
            self.assertFalse(first.check((self.mp4[1], 0, 20), self.root, 19))
            self.assertEqual(first.snapshot(), {'format':'aac', 'reason':'unreliable'})
            self.assertTrue(ctx.native_audio)
            probe.assert_called_once()
            other = replace(ctx, segment_spool=SimpleNamespace(audio=second))
            probe.return_value = 'unsupported'
            self.assertTrue(ffmpeg_cmd(other, self.root, 2)[-1].endswith('.mp4'))
            self.assertEqual(second.snapshot()['reason'], 'unsupported')
            probe.return_value = ''
            self.assertTrue(ffmpeg_cmd(other, self.root, 2)[-1].endswith('.mov'))

    def test_motion_pre_roll_rotation_retry_and_archive(self):
        self.assertEqual(len(self.mov), 5)
        for i, part in enumerate(self.mov):
            shutil.copyfile(part, self.ctx.buffer_dir/filename(2*i))
        first = self.event(2, 4, pre=2)
        second = self.event(4, 8.1, pre=0, part=1, continuation=True, final=True)
        for event in first, second:
            self.assertTrue(save_clip(self.ctx, event))
            target = clip_target(self.ctx, event)
            self.assertEqual(target.suffix, '.mov')
            self.assertEqual(recording_id(target.name), str(round(event.start * 1_000_000)))
            self.assertEqual(read_metadata(target)['native_content'], list(layout(target)[1:]))
            with patch('akealens_motion.join', side_effect=AssertionError('unexpected second join')):
                self.assertTrue(save_clip(self.ctx, event))
        self.assertTrue(save_pending(self.ctx))
        self.assertFalse(list(pending_recordings(self.ctx)))
        archived = sorted(self.ctx.storage.root.rglob('*.mov'))
        self.assertEqual(len(archived), 2)
        self.assertEqual([len(read_metadata(path)['segments']) for path in archived], [2, 3])
        for stream in ('v', 'a'):
            self.assertEqual(packets(self.camera, stream),
                             [digest for path in archived for digest in packets(path, stream)])
        self.assertEqual(sum(layout(p).frames for p in archived), 162)
        durations = [json.loads(run('ffprobe', '-v', 'error', '-show_entries', 'stream=duration',
                                    '-of', 'json', str(p)))['streams'] for p in archived]
        for i, expected in enumerate((8.1, 8.0)):
            self.assertAlmostEqual(sum(float(streams[i]['duration']) for streams in durations), expected, delta=.1)

    def test_archive_index_points_to_fragments_and_keeps_packet_times(self):
        # Compare with the previous fragmented MOV layout using identical input.
        parts = self.mov[:4]
        original = self.root / 'original.mov'
        indexed = self.root / 'indexed.mov'
        manifest = self.root / 'list.txt'
        for i, path in enumerate(parts):
            shutil.copyfile(path, self.root / f'{i}.mov')
        manifest.write_text(''.join(f'file {i}.mov\nduration 2\n' for i in range(len(parts))))
        run('ffmpeg', '-v', 'error', '-f', 'concat', '-auto_convert', '0', '-i', str(manifest),
            '-c', 'copy', '-movflags', '+frag_keyframe+empty_moov+default_base_moof', str(original))
        join(parts, indexed)
        for stream in ('v', 'a'):
            def timeline(path):
                return run('ffprobe', '-v', 'error', '-show_packets', '-select_streams', stream,
                           '-show_data_hash', 'sha256', '-show_entries',
                           'packet=data_hash,pts,dts,duration,flags', '-of', 'csv', str(path))
            self.assertEqual(timeline(original), timeline(indexed))

        with indexed.open('rb') as source:
            reader = Reader(source)
            boxes = list(reader.boxes(0, indexed.stat().st_size))
            fragments = [b.start for b in boxes if b.tag == b'moof']
            indexes = [b for b in boxes if b.tag == b'sidx']
            self.assertGreater(len(fragments), 2)
            self.assertEqual(len(indexes), 2)
            for box in indexes:
                data = reader.fields(box)
                self.assertEqual(data[0], 1)
                offset, count = struct.unpack_from('>Q2xH', data, 20)
                self.assertEqual(count, len(fragments))
                # Each reference is relative to the end of its own sidx box.
                start = box.end + offset
                for i, expected in enumerate(fragments):
                    self.assertEqual(start, expected)
                    start += struct.unpack_from('>I', data, 32 + 12*i)[0]
                self.assertEqual(start, next(b.start for b in boxes if b.tag == b'mfra'))

    def test_interruption_rejects_even_a_decodable_prefix(self):
        event = self.event(2, 6, pre=2, final=True)
        for i, path in enumerate(self.mov[:3]):
            shutil.copyfile(path, self.ctx.buffer_dir/filename(2*i))
        target = clip_target(self.ctx, event).with_suffix('.mov')
        target.parent.mkdir(parents=True)
        write_metadata(target, dict(version=1, start=BASE, motion=BASE+2, requested_end=BASE+6))
        shutil.copyfile(self.mov[0], assembly_part(target))
        self.assertEqual(recover_interrupted(self.ctx), [])
        self.assertFalse(target.exists())
        self.assertTrue(save_clip(self.ctx, event))
        original = target.read_bytes()
        shutil.copyfile(self.mov[0], target)
        self.assertFalse(save_pending(self.ctx))
        self.assertTrue(target.is_file())
        target.write_bytes(original)
        self.assertTrue(save_pending(self.ctx))
        self.assertEqual(len(list(self.ctx.storage.root.rglob('*.mov'))), 1)

    def test_stream_change_and_invalid_assembly_never_silently_drop_audio(self):
        with self.assertRaises(FormatBoundary):
            join([self.mov[0], self.mp4[1]], self.root/'mixed.mov')
        expected = expected_content(self.mov[:2])
        with patch('akealens_motion.run_assembly', side_effect=lambda cmd, drain:
                   shutil.copyfile(self.mov[0], cmd[-1])):
            with self.assertRaisesRegex(ValueError, 'frame or media byte'):
                join(self.mov[:2], self.root/'short.mov', expected=expected)
        self.assertFalse((self.root/'short.mov').exists())
        self.assertFalse(list(self.root.glob('*.part')))
        tail = self.root/'tail.mov'
        join(self.mov[-1:], tail)
        self.assertEqual(layout(tail).frames, 2)

    def test_unacknowledged_native_prefix_is_rebuilt_with_all_original_audio(self):
        event = self.event(2, 6, pre=2, final=True)
        for i, path in enumerate(self.mov[:3]):
            shutil.copyfile(path, self.ctx.buffer_dir / filename(2*i))
        self.assertTrue(save_clip(self.ctx, event))
        target = clip_target(self.ctx, event)
        shutil.copyfile(self.mov[0], target)
        self.assertEqual(self.recover_episode(event), [target])
        self.assertTrue(save_pending(self.ctx))
        self.drain_at(60)
        self.assertTrue(save_pending(self.ctx))
        published, = self.ctx.storage.root.rglob('*.mov')
        for kind in ('v', 'a'):
            self.assertEqual(packets(published, kind), [h for part in self.mov[:3] for h in packets(part, kind)])

    def drain_at(self, at):
        stop = threading.Event()
        ticks = 0

        def tick(timeout):
            nonlocal ticks
            ticks += 1
            if ticks == 9:
                stop.set()
            raise queue.Empty

        with patch('akealens_motion.time.time', return_value=BASE+at):
            controller(self.ctx, SimpleNamespace(get=tick), stop)

    def recover_episode(self, event):
        journal = self.ctx.data_dir/'motion-journal.json'
        journal.write_text(json.dumps(dict(active=None, pending=[vars(event)])))
        self.drain_at(20)
        self.assertEqual(json.loads(journal.read_text())['pending'], [])
        return sorted(pending_recordings(self.ctx))

    def test_retry_before_format_split_holds_only_the_same_episodes_rotations(self):
        from akealens.recordings import episode_files

        for i, src in enumerate((self.mov[0], self.mp4[1], self.mp4[2], self.mov[3])):
            shutil.copyfile(src, self.ctx.buffer_dir / filename(2*i, src.suffix))
        first = replace(self.event(0, 4, pre=0), episode_start=BASE)
        tail = replace(first, start=BASE+4, end=BASE+6, continuation=True, part=1, final=True)
        other = replace(first, start=BASE+6, end=BASE+8, episode_start=BASE+6, episode_id='b'*32, final=True)
        journal = self.ctx.data_dir/'motion-journal.json'
        journal.write_text(json.dumps(snapshot(None, [first, tail, other], [], {event_id(first): (1, BASE+45)})))

        self.drain_at(20)
        self.assertTrue(save_pending(self.ctx))
        self.assertEqual([p['part'] for p in json.loads(journal.read_text())['pending']], [0, 1])
        published, = self.ctx.storage.root.rglob('*.m??')
        self.assertEqual(read_metadata(published)['episode_id'], other.episode_id)
        self.drain_at(55)
        self.assertTrue(save_pending(self.ctx))
        self.assertEqual(json.loads(journal.read_text()), {'active': None, 'pending': []})
        index = self.ctx.data_dir/'timeline-index.sqlite3'
        parts = [read_metadata(path) for _, path, _ in episode_files(index, self.ctx.storage, first.episode_id)]
        self.assertEqual([(m['part'], m['final'], m['motion']-BASE, m['requested_end']-BASE) for m in parts],
                         [(0, False, 0, 2), (1, False, 2, 4), (2, True, 4, 6)])

    def test_shutdown_cannot_publish_a_tail_before_its_predecessor_splits(self):
        from recording_stop import Drain, StopBudget

        for i, src in enumerate((self.mov[0], self.mp4[1], self.mp4[2])):
            shutil.copyfile(src, self.ctx.buffer_dir / filename(2*i, src.suffix))
        first = replace(self.event(0, 4, pre=0), episode_start=BASE)
        tail = replace(first, start=BASE+4, end=BASE+6, continuation=True, part=1, final=True)
        journal = self.ctx.data_dir/'motion-journal.json'
        journal.write_text(json.dumps(snapshot(None, [first, tail], [], {})))
        settings = SimpleNamespace(ram_buffer_enabled=False)
        spool = SegmentSpool(self.ctx, MemoryBudget(settings, self.root/'ram', lambda _: False))
        self.addCleanup(spool.close)
        drain = Drain()
        drain.request(StopBudget(), 'shutdown')
        drain.cutoff = BASE+6
        stop = threading.Event()
        stop.set()
        controller(replace(self.ctx, segment_spool=spool, drain=drain), queue.Queue(), stop)
        self.assertTrue(drain.durable)
        self.assertEqual([p['part'] for p in json.loads(journal.read_text())['pending']], [0, 1])
        self.assertEqual(len(segments(self.ctx)), 3)
        self.assertFalse(list(self.ctx.storage.root.rglob('*.m??')))

    def test_receive_pre_roll_keeps_identical_frames_across_filename_phases_and_restart(self):
        from akealens_motion import EXTERNAL_TRIGGER
        from event_receipt import Receipt
        from recorder.journal import restore

        def frames(path):
            output = run('ffmpeg', '-v', 'error', '-i', str(path), '-an', '-fps_mode', 'passthrough',
                         '-f', 'framemd5', '-')
            return [line.split(b',')[-1] for line in output.splitlines() if not line.startswith(b'#')]

        for parts in (self.mov[:3], self.mp4[1:4]):
            expected = [digest for path in parts for digest in frames(path)]
            self.assertGreaterEqual(len(expected), 100)  # AAC has a shorter final fragment.
            for shift, ram, restart in ((0, True, False), (1, False, False), (0, False, True)):
                with self.subTest(format=parts[0].suffix, shift=shift, ram=ram, restart=restart):
                    root = Path(self.enterContext(tempfile.TemporaryDirectory()))
                    ctx = replace(self.ctx, data_dir=root, post=1, storage=LocalStorage(root/'archive', 'Test'))
                    ctx.ensure_dirs()
                    (root/'ram').mkdir()
                    budget = MemoryBudget(SimpleNamespace(ram_buffer_enabled=ram), root/'ram', lambda _: True,
                                          constraints=lambda: [('linux', 2**31, 2**30)])
                    spool = SegmentSpool(ctx, budget)
                    self.addCleanup(spool.close)
                    ctx = replace(ctx, segment_spool=spool)
                    clock = SegmentClock(spool, BASE, False)
                    clock.header(f'Duration: N/A, start: {BASE}.830725, bitrate: N/A')
                    for i, path in enumerate(parts):
                        name = filename(shift + 2*i, path.suffix)
                        spool.receive(name, [path.read_bytes()])
                        clock.entry(f'{name},{2*i},{2*i+2}')
                    self.assertEqual(len(spool.ram_files), 3 if ram else 0)
                    if not ram:
                        spool.persist([segments(ctx)[0][1]])  # Already protected by another event.
                    stop = threading.Event()
                    trigger = Receipt(BASE + 4.336274, 10)

                    def pulse(timeout):
                        stop.set()
                        return trigger, EXTERNAL_TRIGGER, 'pulse'

                    with patch.object(Receipt, 'now', return_value=trigger):
                        controller(ctx, SimpleNamespace(get=pulse), stop)
                    self.assertEqual(len(spool.durable), 3)
                    self.assertFalse(spool.ram_files)
                    journal = root/'motion-journal.json'
                    (clip,), _ = restore(json.loads(journal.read_bytes()), BASE + 8)
                    if restart:
                        # Reopen from disk without any CSV clocks.
                        spool.close()
                        spool = SegmentSpool(ctx, budget)
                        self.addCleanup(spool.close)
                        ctx = replace(ctx, segment_spool=spool)
                        spool.persist([path for _, path in event_segments(ctx, clip)])
                    else:
                        clip.predecessor = None  # Exercise live assembly independently of the journal.
                    self.assertTrue(save_clip(ctx, clip))
                    journal.unlink()
                    self.assertTrue(save_pending(ctx))
                    movie, = ctx.storage.root.rglob('*' + parts[0].suffix)
                    self.assertEqual(frames(movie), expected)
                    metadata = read_metadata(movie)
                    if restart:
                        self.assertNotEqual(metadata.get('clock'), 'receive')
                    else:
                        self.assertAlmostEqual(metadata['start'], BASE + .830725)

    def test_audio_loss_and_return_inside_one_mp4_episode(self):
        # Reconnect with the microphone disabled, then restore it in the
        # same episode. The initial video-only segment must not mask AAC.
        for i, path in enumerate(self.mp4[:4]):
            target = self.ctx.buffer_dir / filename(2*i, '.mp4')
            if i in (0, 3):
                run('ffmpeg', '-v', 'error', '-i', str(path), '-an', '-c:v', 'copy',
                    '-movflags', '+frag_keyframe+empty_moov+default_base_moof', str(target))
            else:
                shutil.copyfile(path, target)
        paths = sorted(self.ctx.buffer_dir.glob('*.mp4'))
        profiles = [segment_profile(path) for path in paths]
        with patch('mp4_coverage._audio_track', side_effect=AssertionError('duplicate file read')):
            self.assertEqual(audio_boundary(paths, profiles), 1)
        self.assertEqual(audio_boundary(paths, [None]), 1)
        self.assertEqual(audio_boundary(paths[1:], []), 2)
        files = self.recover_episode(replace(self.event(0, 8, pre=0, final=True), episode_start=BASE))
        self.assertEqual([read_metadata(p)['part'] for p in files], [0, 1, 2])
        self.assertEqual([read_metadata(p)['final'] for p in files], [False, False, True])
        self.assertEqual([len(packets(p, 'v')) for p in files],
                         [len(packets(self.mp4[0], 'v')),
                          sum(len(packets(p, 'v')) for p in self.mp4[1:3]), len(packets(self.mp4[3], 'v'))])
        self.assertEqual([packets(p, 'a') for p in files],
                         [[], packets(self.mp4[1], 'a') + packets(self.mp4[2], 'a'), []])
        self.assertTrue(save_pending(self.ctx))
        self.assertEqual(len(list(self.ctx.storage.root.rglob('*.mp4'))), 3)

    def test_mixed_recovery_journals_each_boundary_before_copy(self):
        # A setting change in pre-roll followed by an unsupported reconnect.
        for i, path in enumerate((self.mp4[0], self.mov[1], self.mov[2], self.mp4[3])):
            shutil.copyfile(path, self.ctx.buffer_dir / filename(2*i, path.suffix))
        event = self.event(3, 8, pre=3, final=True, triggers=[[BASE+3, 'door']])
        files = self.recover_episode(event)
        self.assertEqual([p.suffix for p in files], ['.mp4', '.mov', '.mp4'])
        meta = [read_metadata(p) for p in files]
        self.assertEqual([m['part'] for m in meta], [0, 1, 2])
        self.assertEqual([m['final'] for m in meta], [False, False, True])
        self.assertEqual([r for m in meta for r in m.get('triggers', [])], event.triggers)
        self.assertEqual([len(m['segments']) for m in meta], [1, 2, 1])
        self.assertTrue(save_pending(self.ctx))
        self.assertEqual(len(list(self.ctx.storage.root.rglob('*.mov'))), 1)
        self.assertEqual(len(list(self.ctx.storage.root.rglob('*.mp4'))), 2)

    def test_shared_format_boundary_survives_replay_and_immediate_publication(self):
        # Use closed two-second fragments after AAC encoder startup.
        for immediate, post, first, rest in ((False, 0, self.mov[0], self.mp4), (True, 1, self.mp4[1], self.mov)):
            with self.subTest(immediate=immediate):
                root = self.root / str(post)
                ctx = replace(self.ctx, data_dir=root, pre=5, post=post, storage=LocalStorage(root/'archive', 'Tapo'),
                              recording_activity=RecordingActivity('test'))
                ctx.ensure_dirs()
                journal = ctx.data_dir / 'motion-journal.json'
                for i, path in enumerate((first, rest[1], rest[2])):
                    shutil.copyfile(path, ctx.buffer_dir / filename(2*i, path.suffix))

                def drive(ticks):
                    stop = threading.Event()
                    events = iter(ticks)
                    now = BASE

                    def tick(timeout):
                        nonlocal now
                        if immediate:
                            self.assertTrue(save_pending(ctx))
                        at, state = next(events)
                        now = BASE+at
                        if state == 'stop':
                            stop.set()
                        if not isinstance(state, bool):
                            raise queue.Empty
                        return now, 'ismotion', state

                    with patch('akealens_motion.time.time', lambda: now):
                        controller(ctx, SimpleNamespace(get=tick), stop)

                drive([(2.25, True), (3, False), (4.25, True), (5, False), (5.1+post, 'stop')])
                a, b = json.loads(journal.read_text())['pending']
                ids = [a['episode_id'], b['episode_id']]
                self.assertNotEqual(*ids)
                drain = [(20, None)]*10 + [(20, 'stop')]
                if immediate:
                    drive(drain)
                else:
                    # Interrupt after the final rename, before journal acknowledgement.
                    def interrupt(context, clip):
                        saved = save_clip(context, clip)
                        if clip.episode_id == ids[1] and clip.final:
                            raise SystemExit
                        return saved

                    with patch('akealens_motion.save_clip', interrupt), self.assertRaises(SystemExit):
                        drive(drain)
                    tail, = json.loads(journal.read_text())['pending']
                    self.assertEqual((tail['episode_id'], tail['part']), (ids[1], 1))
                    self.assertEqual(len(list(pending_recordings(ctx))), 4)
                    self.assertTrue((ctx.buffer_dir / filename(4, rest[2].suffix)).exists())
                    ctx = replace(ctx, recording_activity=RecordingActivity('test'))
                    self.assertTrue(save_pending(ctx))
                    self.assertEqual(len(list(pending_recordings(ctx))), 1)
                    with patch('akealens_motion.join', side_effect=AssertionError('duplicated part')):
                        drive(drain)
                self.assertTrue(save_pending(ctx))
                drive([(60, 'stop')])
                self.assertTrue(save_pending(ctx))
                self.assertEqual(json.loads(journal.read_text()), {'active': None, 'pending': []})
                self.assertFalse(list(pending_recordings(ctx)))
                self.assertFalse(segments(ctx))
                paths = sorted(ctx.storage.root.rglob('*.m??'))
                self.assertEqual(len(paths), 4)
                self.assertEqual(len({recording_id(p.name) for p in paths}), 4)
                metadata = [read_metadata(path) for path in paths]
                self.assertCountEqual([(m['episode_id'], m['part'], m['final']) for m in metadata],
                                      [(episode, part, bool(part)) for episode in ids for part in (0, 1)])
                last = next(p for p, m in zip(paths, metadata) if m['episode_id'] == ids[1] and m['final'])
                self.assertEqual(packets(last, 'a'), packets(rest[1], 'a') + packets(rest[2], 'a'))

                def frames(path):
                    data = run('ffmpeg', '-v', 'error', '-xerror', '-i', str(path), '-an',
                               '-fps_mode', 'passthrough', '-f', 'framemd5', '-')
                    return [line.split(b',')[-1] for line in data.splitlines() if not line.startswith(b'#')]

                self.assertEqual(frames(last), frames(rest[1]) + frames(rest[2]))
                with closing(sqlite3.connect(root/'timeline-index.sqlite3')) as db:
                    rows = db.execute("""SELECT episode, part, final, start-?, end-?, value
                                        FROM episode_parts JOIN coverage_media USING (key)
                                        JOIN durations USING (key)""", (BASE, BASE)).fetchall()
                self.assertCountEqual(rows, [(ids[0], 0, 0, 0, 2, 2), (ids[0], 1, 1, 2, 4, 2),
                                             (ids[1], 0, 0, 0, 2, 2), (ids[1], 1, 1, 2, 6, 4)])

    def test_identical_bytes_are_not_proof_of_part_ownership(self):
        shutil.copyfile(self.mov[0], self.ctx.buffer_dir / filename(0))
        first = replace(self.event(0, 2, pre=0), episode_start=BASE)
        second = replace(first, part=1, final=True)
        self.assertTrue(save_clip(self.ctx, first))
        with self.assertRaises(FileExistsError):
            save_clip(self.ctx, second)
        self.assertTrue(save_pending(self.ctx))
        self.assertTrue(save_clip(self.ctx, second))
        pending = clip_target(self.ctx, second)
        unlink = Path.unlink

        def stop_after_publication(path, *args, **kwargs):
            if path == pending:
                raise OSError('interrupted after publication')
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', stop_after_publication), self.assertRaises(OSError):
            save_pending(self.ctx)
        self.assertTrue(pending.is_file())
        self.assertTrue(save_pending(self.ctx))
        self.assertFalse(pending.exists())
        archived = self.ctx.storage.root.rglob('*.mov')
        self.assertCountEqual([read_metadata(path)['part'] for path in archived], [0, 1])

    def test_replay_keeps_hidden_archive_identity_when_earlier_name_becomes_free(self):
        from akealens.recordings import deletion_identity, episode_files, is_deleted
        from timeline_index import current_key, discard_media

        shutil.copyfile(self.mov[0], self.ctx.buffer_dir / filename(0))
        first = replace(self.event(0, 2, pre=0, final=True), episode_start=BASE)
        second = replace(first, episode_id='b'*32)
        self.assertTrue(save_clip(self.ctx, first))
        self.assertTrue(save_pending(self.ctx))
        storage = self.ctx.storage
        original, = storage.root.rglob('*.mov')
        self.assertTrue(save_clip(self.ctx, second))
        pending = clip_target(self.ctx, second)
        unlink = Path.unlink

        def stop_after_publication(path, *args, **kwargs):
            if path == pending:
                raise SystemExit
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', stop_after_publication), self.assertRaises(SystemExit):
            save_pending(self.ctx)
        hidden, = (path for path in storage.root.rglob('*.mov') if path != original)
        index = self.ctx.data_dir/'timeline-index.sqlite3'
        key = current_key(hidden)
        markers = {str(hidden): {'identity': deletion_identity(hidden, key)}}
        discard_media(index, [current_key(original)])
        day = original.parent.name[-10:]
        storage.remove(day, original.name)

        for _ in range(2):
            self.assertTrue(save_pending(self.ctx))
        self.assertFalse(pending.exists())
        self.assertEqual(list(storage.root.rglob('*.mov')), [hidden])
        self.assertTrue(is_deleted(markers, hidden))
        self.assertEqual(list(episode_files(index, storage, second.episode_id)), [(day, hidden, key)])
        self.assertFalse(list(pending.parent.glob('.*.archive')))

    def test_archive_collision_binds_before_copy_and_rejects_bad_offsets(self):
        shutil.copyfile(self.mp4[1], self.ctx.buffer_dir / filename(0, '.mp4'))
        first = replace(self.event(0, 2, pre=0, final=True), episode_start=BASE)
        second = replace(first, episode_id='b'*32)
        self.assertTrue(save_clip(self.ctx, first))
        self.assertTrue(save_pending(self.ctx))
        storage = self.ctx.storage
        original, = storage.root.rglob('*.mp4')
        self.assertTrue(save_clip(self.ctx, second))
        pending = clip_target(self.ctx, second)
        with patch.object(storage, 'put', side_effect=SystemExit), self.assertRaises(SystemExit):
            save_pending(self.ctx)
        marker, = pending.parent.glob('.*.archive')
        self.assertEqual(marker.read_bytes(), b'1')
        storage.remove(original.parent.name[-10:], original.name)
        for bad in (b'0', b'128', b'xxx'):
            marker.write_bytes(bad)
            self.assertFalse(save_pending(self.ctx))
            self.assertTrue(pending.is_file())
            self.assertFalse(list(storage.root.rglob('*.mp4')))
        marker.write_bytes(b'1')
        self.assertTrue(save_pending(self.ctx))
        archived, = storage.root.rglob('*.mp4')
        self.assertEqual(int(recording_id(archived.name)), event_id(second)+1)
        self.assertEqual(read_metadata(archived)['episode_id'], second.episode_id)
        self.assertFalse(marker.exists())

    def test_pending_name_reuse_waits_for_sidecar_cleanup_only_at_that_name(self):
        for src in (self.mov[0], self.mp4[1]):
            with self.subTest(suffix=src.suffix):
                root = self.root / src.suffix[1:]
                ctx = replace(self.ctx, data_dir=root, archive_lock=threading.RLock(),
                              storage=LocalStorage(root/'archive', 'Tapo'))
                ctx.ensure_dirs()
                for at in (0, 2):
                    shutil.copyfile(src, ctx.buffer_dir / filename(at, src.suffix))
                first = replace(self.event(0, 2, pre=0, final=True), episode_start=BASE)
                second = replace(first, episode_id='b'*32)
                third = replace(first, episode_id='c'*32)
                other = replace(first, episode_id='d'*32, start=BASE+2, end=BASE+4, episode_start=BASE+2)
                self.assertTrue(save_clip(ctx, first))
                self.assertTrue(save_pending(ctx))
                self.assertTrue(save_clip(ctx, second))
                pending = clip_target(ctx, second)
                removed, resume = threading.Event(), threading.Event()
                unlink = Path.unlink

                def pause_cleanup(path, *args, **kwargs):
                    result = unlink(path, *args, **kwargs)
                    if path == pending:
                        removed.set()
                        self.assertTrue(resume.wait(10))
                    return result

                with patch.object(Path, 'unlink', pause_cleanup), ThreadPoolExecutor(1) as pool:
                    archive = pool.submit(save_pending, ctx)
                    try:
                        self.assertTrue(removed.wait(10))
                        self.assertFalse(pending.exists())
                        self.assertEqual(read_metadata(pending)['episode_id'], second.episode_id)
                        with self.assertRaises(finalization.Busy):
                            save_clip(ctx, third)
                        self.assertTrue(save_clip(ctx, other))
                    finally:
                        resume.set()
                    self.assertTrue(archive.result(timeout=10))
                self.assertTrue(save_clip(ctx, third))
                self.assertEqual(read_metadata(pending)['episode_id'], third.episode_id)

                # A sweep during replay must still publish the independent clip.
                def sweep(path):
                    if path == pending:
                        self.assertIsNone(save_pending(ctx))
                    sync_file(path)

                with patch('akealens_motion.sync_file', sweep):
                    self.assertTrue(save_clip(ctx, third))
                self.assertEqual(list(pending_recordings(ctx)), [pending])
                self.assertTrue(save_pending(ctx))
                self.assertFalse(list(pending_recordings(ctx)))
                self.assertFalse(list(pending.parent.glob('.*.archive')))
                self.assertCountEqual([read_metadata(p)['episode_id'] for p in ctx.storage.root.rglob('*.m??')],
                                      [item.episode_id for item in (first, second, third, other)])
