"""Spool bounds, handoff failure, and recovery using real FFmpeg media."""
import dataclasses
import errno
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens_motion import controller, save_pending, segments
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from recording_buffer import disk_segments, MIB, MemoryBudget, SegmentReceiver, SegmentSpool, read_chunks, recover_transfers
from timeline_metadata import read_metadata


class RecordingBufferTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(root)
        ram_root = '/dev/shm' if os.path.isdir('/dev/shm') else root
        self.ram = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ram_root)))
        self.settings = SimpleNamespace(ram_buffer_enabled=True)
        self.budget = MemoryBudget(self.settings, self.ram, lambda _: True,
                                   constraints=lambda: [('linux', 2**31, 2**30)])

    def setup_camera(self, name):
        root = self.root / name
        ctx = CameraContext(name, '127.0.0.1', data_dir=root, pre=5, post=1, segment=2,
                            storage=LocalStorage(root / 'recordings', 'Tapo'))
        ctx.ensure_dirs()
        spool = SegmentSpool(ctx, self.budget)
        self.addCleanup(spool.close)
        return dataclasses.replace(ctx, segment_spool=spool), spool

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_continuous_clock_step_preserves_both_sides(self):
        from concurrent.futures import Future
        from event_receipt import Receipt
        from recording_fixture import recording_segments
        from mp4_coverage import segment_intervals

        _, parts = recording_segments(self.root/'input', duration=4, segment=2)
        payload = parts[0].read_bytes()
        for step in (-300, 300):
            with self.subTest(step=step):
                ctx, spool = self.setup_camera(str(step))
                ctx = dataclasses.replace(ctx, motion_events=frozenset({'continuous'}), rotation_default=10)
                stop = threading.Event()
                now = Receipt(1700000000, 0)
                base = now.wall

                def tick(timeout):
                    nonlocal now
                    t = now.monotonic + 2
                    now = Receipt(base + t + (step if t >= 10 else 0), t)
                    if t in (4, 6, 8) or 12 <= t <= 24:
                        name = datetime.fromtimestamp(now.wall-2, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
                        spool.receive(name, [payload])
                    if t >= 30:
                        stop.set()
                    raise queue.Empty

                def submit(fn, *args):
                    result = Future()
                    result.set_result(fn(*args))
                    return result

                with patch('akealens_motion.ThreadPoolExecutor') as pool, patch(
                        'akealens_motion.Receipt.now', lambda: now), patch('akealens_motion.time.time', lambda: now.wall):
                    pool.return_value.submit.side_effect = submit
                    controller(ctx, SimpleNamespace(get=tick), stop)
                clips = {read_metadata(p)['motion']: p for p in ctx.events_dir.rglob('*.mp4')}
                self.assertEqual(set(clips), {base+2, base+10+step})
                self.assertTrue(read_metadata(clips[base+2])['interrupted'])
                for start, length in ((base+2, 6), (base+10+step, 10)):
                    self.assertAlmostEqual(sum(d for _, d in segment_intervals(clips[start])), length, delta=.1)

    def test_late_final_segment(self):
        from concurrent.futures import Future
        from mp4_coverage import segment_intervals
        from recording_fixture import recording_segments

        _, parts = recording_segments(self.root, duration=6)
        for reconnect in (True, False):
            with self.subTest(reconnect=reconnect):
                ctx, spool = self.setup_camera(str(reconnect))
                stop = threading.Event()
                published = []
                base = 1700000000

                def upload(index):
                    stamp = datetime.fromtimestamp(base + 2 * index, timezone.utc)
                    spool.receive(stamp.strftime('%Y%m%d_%H%M%SZ.mp4'), [parts[index].read_bytes()])

                def submit(fn, *args):
                    result = Future()
                    result.set_result(fn(*args))
                    published.append(now - base)
                    return result

                ticks = iter((0, 2, 4, 9, 10, 20, 21, 45, 46))
                now = base

                def tick(timeout):
                    nonlocal now
                    offset = next(ticks)
                    now = base + offset
                    if offset == 0:
                        return now, 'ismotion', True
                    if offset == 2:
                        upload(0)
                        return now, 'ismotion', False
                    if reconnect and offset in (20, 21):
                        upload(offset - 19)
                    if offset == 46:
                        stop.set()
                    raise queue.Empty

                with patch('akealens_motion.ThreadPoolExecutor') as pool, \
                     patch('akealens_motion.time.time', lambda: now):
                    pool.return_value.submit.side_effect = submit
                    controller(ctx, SimpleNamespace(get=tick), stop)
                clip, = ctx.events_dir.rglob('*.mp4')
                self.assertEqual(round(sum(d for _, d in segment_intervals(clip))), 4 if reconnect else 2)
                self.assertEqual(published, [20 if reconnect else 45])

    def observe_stream(self, spool):
        from akealens.stream_diagnostics import Stream
        monitor = SimpleNamespace(enabled=True, clock=time.time, wake=lambda: None, streams={})
        spool.diagnostics = Stream(monitor, 1, 2)
        return spool.diagnostics

    def test_shared_limit_allows_live_spill_without_losing_bytes(self):
        first, a = self.setup_camera('a')
        second, b = self.setup_camera('b')
        streams = [self.observe_stream(x) for x in (a, b)]
        name = '20261212_110000Z.mp4'
        self.budget.constraints = lambda: [('linux', 100*MIB, 7*MIB-self.budget.used)]
        gate = threading.Barrier(2)
        chunk = b'x' * (64 * 1024)

        def chunks():
            yield chunk
            gate.wait(timeout=3)
            yield from [chunk] * 20

        threads = [threading.Thread(target=spool.receive, args=(name, chunks())) for spool in (a, b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(4)
        paths = list(self.root.rglob(name)) + list(self.ram.rglob(name))
        self.assertEqual(len(paths), 2)
        self.assertEqual([p.read_bytes() for p in paths], [chunk*21]*2)
        self.assertLessEqual(self.budget.snapshot()['peak'], 2*MIB)
        self.assertGreaterEqual(self.budget.snapshot()['fallbacks'], 1)
        self.assertIn('fallback', [r[1] for stream in streams for r in stream.events])

    def test_quiet_ticks_late_arrival_replacement_and_recovery(self):
        ctx, spool = self.setup_camera('discovery')
        first = ctx.buffer_dir / '20261212_110000Z.mp4'
        late = ctx.buffer_dir / '20261212_105959Z.mp4'
        first.write_bytes(b'first')
        partial = late.with_suffix('.transfer')
        partial.write_bytes(b'late')
        with patch('recording_buffer.disk_segments', wraps=disk_segments) as scan:
            for _ in range(30):
                self.assertEqual([p for _, p in segments(ctx)], [first])
                spool.persist([first])
            self.assertEqual(scan.call_count, 1)
            partial.replace(late)
            self.assertEqual([p for _, p in segments(ctx)], [late, first])
            self.assertEqual(scan.call_count, 2)
            partial.write_bytes(b'other')
            partial.replace(first)
            spool.persist([first])
            self.assertEqual(spool.persisted, 2)
            first.unlink()
            first.symlink_to(late)
            self.assertEqual([p for _, p in segments(ctx)], [late])
            first.unlink()
            spool.receive(first.name, [b'ram'])
            self.assertEqual(segments(ctx)[-1][1], spool.ram_dir / first.name)
            spool.persist([spool.ram_dir / first.name])
            self.assertEqual(segments(ctx)[-1][1], first)
            spool.discard(late)
            self.assertEqual([p for _, p in segments(ctx)], [first])
            spool.close()
            recovered, _ = self.setup_camera('discovery')
            self.assertEqual([p for _, p in segments(recovered)], [first])

    def test_scan_fallback_resync_and_disk_spill(self):
        ctx, spool = self.setup_camera('spill')
        self.budget.constraints = lambda: [('linux', 100*MIB, 7*MIB)]
        with patch('recorder.changes.ctypes.CDLL', side_effect=OSError), patch(
                'recording_buffer.disk_segments', wraps=disk_segments) as scan:
            self.assertFalse(segments(ctx))
            spool.receive('20261212_110000Z.mp4', [b'X' * (3*MIB)])
            self.assertEqual(segments(ctx)[0][1].parent, ctx.buffer_dir)
            self.assertEqual(len(segments(ctx)), 1)
            self.assertEqual(scan.call_count, 3)
        with patch('recording_buffer.disk_segments', wraps=disk_segments) as scan:
            segments(ctx)
            spool.directory.scanned -= 11
            segments(ctx)
            spool.directory.scanned += 20
            segments(ctx)
            self.assertEqual(scan.call_count, 3)
            with patch.object(spool.directory.watch, 'matches', return_value=False):
                segments(ctx)
            self.assertEqual(scan.call_count, 4)

    def test_transfer_sync_failure_preserves_both_recovery_paths(self):
        ctx, spool = self.setup_camera('a')
        name = '20261212_110000Z.mp4'
        stream = self.observe_stream(spool)
        spool.receive(name, [b'video'])
        ram = spool.ram_dir / name
        with patch('recording_buffer.publish', side_effect=OSError(errno.EIO, 'sync failed')):
            with self.assertRaises(OSError):
                spool.persist([ram])
        self.assertTrue(ram.exists())
        self.assertEqual(stream.events[-1][1], 'persistence')
        self.assertTrue((ctx.buffer_dir / name).with_suffix('.transfer').exists())
        self.assertFalse((ctx.buffer_dir / name).exists())
        recover_transfers(ctx.buffer_dir)
        self.assertTrue((ctx.buffer_dir / name).exists())
        spool.persist([ram])
        self.assertFalse(ram.exists())
        self.assertEqual((ctx.buffer_dir / name).read_bytes(), b'video')

    def test_process_crash_after_sync_recovers_the_completed_transfer(self):
        ctx, spool = self.setup_camera('a')
        name = '20261212_110000Z.mp4'
        spool.receive(name, [b'closed-segment'])
        source = spool.ram_dir / name
        dest = ctx.buffer_dir / name
        program = """
import os, sys
from pathlib import Path
from unittest.mock import Mock, patch
from durable_files import sync_file
from recording_buffer import copy_complete
def crash(part, _):
    sync_file(part)
    os._exit(73)
with patch('recording_buffer.publish', side_effect=crash):
    copy_complete(Path(sys.argv[1]), Path(sys.argv[2]))
"""
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "source")}
        process = subprocess.run([sys.executable, '-c', program, str(source), str(dest)],
                                 timeout=6, env=env)
        self.assertEqual(process.returncode, 73)
        source.unlink()  # Simulate losing the original memory mount.
        for _ in range(2):
            recover_transfers(ctx.buffer_dir)
            self.assertEqual(dest.read_bytes(), b'closed-segment')
        self.assertEqual(list(ctx.buffer_dir.glob('*.mp4')), [dest])

    def test_unavailable_tmpfs_and_disk_reserve(self):
        ctx, spool = self.setup_camera('a')
        self.budget.mounted = lambda _: False
        spool._anonymous = Mock(side_effect=OSError)
        spool.receive('20261212_110000Z.mp4', [b'video'])
        self.assertEqual(spool.reason, 'allocation_failed')
        with patch.object(spool, 'reserve_available', return_value=False):
            with self.assertRaises(OSError):
                spool.receive('20261212_110010Z.mp4', [b'video'])
        self.assertEqual(spool.failures, 1)
        self.assertEqual(len(list(ctx.buffer_dir.glob('*.mp4'))), 1)

    def test_persistent_source_not_published_on_incomplete_chunked_upload(self):
        import io
        ctx, spool = self.setup_camera('a')
        self.settings.ram_buffer_enabled = False
        stream = self.observe_stream(spool)
        with self.assertRaises(ValueError):
            spool.receive('20261212_110000Z.mp4', read_chunks(io.BytesIO(b'5\r\nvideo\r\n')))
        self.assertFalse(list(ctx.buffer_dir.glob('*.mp4')))
        self.assertEqual(len(list(ctx.buffer_dir.glob('*.incomplete'))), 1)
        self.assertEqual(stream.events[-1][1], 'receipt')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_ffmpeg_upload_motion_and_interrupted_event_are_recovered_once(self):
        ctx, spool = self.setup_camera('a')
        receiver = SegmentReceiver()
        self.addCleanup(receiver.close)
        url = receiver.register(spool)
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:d=1',
                        '-c:v', 'libx264', '-threads', '1', '-g', '10', '-f', 'segment', '-segment_format', 'mp4',
                        '-segment_format_options', 'movflags=+frag_keyframe+empty_moov+default_base_moof',
                        '-strftime', '1', url], check=True, timeout=10,
                       env={**os.environ, 'TZ': 'UTC', 'no_proxy': '127.0.0.1'})
        deadline = time.monotonic() + 3
        while spool.completed < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(spool.completed, 1)
        self.assertTrue(list(spool.ram_dir.glob('*.mp4')))
        self.assertFalse(list(ctx.buffer_dir.glob('*.mp4')))
        at = time.time()
        events = queue.Queue()
        events.put((at, 'IsMotion', True))
        stop = threading.Event()
        worker = threading.Thread(target=controller, args=(ctx, events, stop))
        worker.start()
        deadline = time.monotonic() + 4
        while not list(ctx.buffer_dir.glob('*.mp4')) and time.monotonic() < deadline:
            time.sleep(0.05)
        stop.set()
        worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertTrue(list(ctx.buffer_dir.glob('*.mp4')))
        self.assertTrue(json.loads((ctx.data_dir / 'motion-journal.json').read_text())['active'])

        def recover():
            stop = threading.Event()
            worker = threading.Thread(target=controller, args=(ctx, queue.Queue(), stop))
            worker.start()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                saved = json.loads((ctx.data_dir / 'motion-journal.json').read_text())
                if not saved['active'] and not saved['pending']:
                    break
                time.sleep(0.05)
            stop.set()
            worker.join(4)
            self.assertFalse(worker.is_alive())

        recover()
        self.assertTrue(save_pending(ctx))
        recover()
        archive = list(ctx.storage.root.rglob('*.mp4'))
        self.assertEqual(len(archive), 1)
        self.assertTrue(read_metadata(archive[0])['interrupted'])
        self.assertTrue(read_metadata(archive[0])['segments'])


if __name__ == '__main__':
    unittest.main()
