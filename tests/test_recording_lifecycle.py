"""The recorder journal, archive wake-up and timeline activity share event IDs."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens_motion import archive_loop, controller, save_pending
from akealens_storage.base import StorageError
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from durable_files import write_json
from recording_activity import RecordingActivity
from recording_buffer import MemoryBudget, SegmentSpool
from recording_fixture import recording_segments
from timeline_metadata import read_metadata


class RecordingLifecycle(unittest.TestCase):
    def wait_for(self, condition, timeout=12):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if result := condition():
                return result
            time.sleep(.01)
        self.fail('recording did not reach the expected lifecycle state')

    def test_snapshot_clips_requested_time_to_the_visible_day_and_now(self):
        activity = RecordingActivity('camera-test')
        activity.track('1', 98, 150, 'recording', 100)
        self.assertEqual(activity.snapshot(0, 100, 103, 5, 102, 'recording'),
                         [{'id': '1', 'start': 98, 'end': 100, 'status': 'recording'}])
        self.assertEqual(activity.snapshot(100, 200, 103, 5, 102, 'recording'),
                         [{'id': '1', 'start': 100, 'end': 103, 'status': 'recording'}])
        activity.phase('1', 'persistence_error', 104)
        self.assertEqual(activity.snapshot(100, 200, 112, 5, 109, 'recording'),
                         [{'id': '1', 'start': 100, 'end': 104, 'status': 'delayed'}])
        activity.phase('1', 'indexed', 112)
        self.assertEqual(activity.snapshot(100, 200, 112, 5, 109, 'recording'), [])

    def test_acknowledgement_during_publication_is_not_lost(self):
        activity = RecordingActivity('camera-test')
        stop = threading.Event()
        boot, working, resume, second = (threading.Event() for _ in range(4))
        calls = []
        old, new = Path('older.mp4'), Path('newer.mp4')

        def publish(ctx, report, *, clips=None, retries=None):
            calls.append(clips)
            if clips == (old,):
                working.set()
                resume.wait(3)
            if clips == (new,):
                second.set()
            return True

        def status(kind, _):
            if kind == 'archive_state':
                boot.set()

        ctx = CameraContext('test', 'localhost', recording_activity=activity)
        with patch('akealens_motion.save_pending', side_effect=publish):
            thread = threading.Thread(target=archive_loop, args=(ctx, stop, status), daemon=True)
            thread.start()
            try:
                self.assertTrue(boot.wait(3))
                activity.acknowledge('1', old, time.time())
                self.assertTrue(working.wait(3))
                activity.acknowledge('2', new, time.time())
                resume.set()
                self.assertTrue(second.wait(3))
                self.assertEqual(calls, [None, (old,), (new,)])
            finally:
                resume.set()
                stop.set()
                activity.wake.set()
                thread.join(3)

    def test_storage_failure_preserves_bounded_retry_and_reconciles(self):
        activity = RecordingActivity('camera-test')
        class Stop:
            stopped = False
            delays = []
            def is_set(self):
                return self.stopped
            def wait(self, seconds):
                self.delays.append(seconds)
        stop = Stop()
        ctx = CameraContext('test', 'localhost', recording_activity=activity)
        attempts = []

        def publish(ctx, report, *, clips=None, retries=None):
            attempts.append(clips)
            if len(attempts) <= 2:
                activity.acknowledge('1', Path('pending.mp4'), time.time())
                if len(attempts) == 1:
                    raise FileNotFoundError('missing volume')
                raise OSError(28, 'no space')
            stop.stopped = True
            return True

        with patch('akealens_motion.save_pending', side_effect=publish):
            archive_loop(ctx, stop)
        self.assertEqual(stop.delays, [5, 10])
        self.assertEqual(attempts, [None, None, None])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_durable_ack_wakes_two_archive_workers_after_lock_contention(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        _, clips = recording_segments(root / 'fixture', duration=2)
        sample = clips[0].read_bytes()
        ram = root / 'ram'
        ram.mkdir()
        budget = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True),
                              ram, mounted=lambda _: True, constraints=lambda: [('linux', 2**31, 2**30)])
        ack_waiting = [threading.Event(), threading.Event()]
        release_ack = threading.Event()
        stop = threading.Event()
        threads = []

        def finish():
            release_ack.set()
            stop.set()
            for ctx, *_ in contexts:
                ctx.recording_activity.wake.set()
            for thread in threads:
                thread.join(5)
        contexts = []
        self.addCleanup(finish)
        start = int(time.time()) - 15
        filename = datetime.fromtimestamp(start, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
        for number in range(2):
            data = root / f'camera-{number}'
            activity = RecordingActivity(data.name)
            ctx = CameraContext(data.name, 'localhost', data_dir=data, pre=0, post=0, segment=2,
                                storage=LocalStorage(data / 'archive', 'Tapo'),
                                archive_lock=threading.RLock(), recording_activity=activity)
            ctx.ensure_dirs()
            spool = SegmentSpool(ctx, budget)
            budget.settings.ram_buffer_enabled = number == 0
            spool.receive(filename, [sample])
            items, archived = queue.Queue(), threading.Event()
            contexts.append((replace(ctx, segment_spool=spool), items, archived))
        self.assertTrue(contexts[0][0].segment_spool.ram_files)
        self.assertEqual(contexts[1][0].segment_spool.reason, 'disabled')

        def journal(path, data):
            write_json(path, data)
            if path.name == 'motion-journal.json' and not (data['active'] or data['pending']):
                if list(path.parent.glob('events/*/*.mp4')):
                    idx = int(path.parent.name.rsplit('-', 1)[1])
                    ack_waiting[idx].set()
                    release_ack.wait(10)
        lock_blocked = threading.Event()
        save = save_pending

        def observe_lock(ctx, *args, **kwargs):
            result = save(ctx, *args, **kwargs)
            if result is None:
                lock_blocked.set()
            return result

        with patch('akealens_motion.write_json', side_effect=journal), patch(
                'akealens_motion.save_pending', side_effect=observe_lock):
            try:
                for ctx, items, archived in contexts:
                    started = threading.Event()
                    def report(kind, _, ready=started, done=archived):
                        if kind == 'archive_state':
                            ready.set()
                        if kind == 'uploaded':
                            done.set()
                    threads.extend((threading.Thread(target=archive_loop, args=(ctx, stop, report, 60), daemon=True),
                                    threading.Thread(target=controller, args=(ctx, items, stop), daemon=True)))
                    for thread in threads[-2:]:
                        thread.start()
                    self.assertTrue(started.wait(3))
                    items.put((start, 'IsMotion', True))
                for ctx, items, _ in contexts:
                    self.wait_for(lambda: ctx.recording_activity.snapshot(0, time.time(), time.time(), 2,
                                                                          time.time(), 'recording'))
                    snapshot = ctx.recording_activity.snapshot(0, time.time(), time.time(), 2, time.time(), 'recording')
                    self.assertEqual(snapshot[0]['status'], 'recording')
                    self.assertEqual(snapshot[0]['id'], str(start*1_000_000))
                    items.put((start+2, 'IsMotion', False))
                self.assertTrue(all(event.wait(8) for event in ack_waiting))
                for ctx, _, archived in contexts:
                    # Journal already contains the new JSON, but hasn't returned
                    # from the durable write. Even a reconciliation cannot publish.
                    self.assertTrue(save_pending(ctx))
                    self.assertFalse(archived.is_set())
                    self.assertEqual(list(ctx.storage.root.glob('*/*.mp4')), [])
                with contexts[0][0].archive_lock:
                    released_at = time.monotonic()
                    release_ack.set()
                    self.assertTrue(lock_blocked.wait(3))
                    self.assertTrue(contexts[1][2].wait(5))
                    self.assertFalse(contexts[0][2].is_set())
                self.assertTrue(contexts[0][2].wait(8))
                print(f'two-camera durable acknowledgement to indexed archive: {time.monotonic()-released_at:.3f} s')
                for ctx, _, _ in contexts:
                    archived = next(ctx.storage.root.glob('*/*.mp4'))
                    self.assertIn('segments', read_metadata(archived))
                    self.assertEqual(ctx.recording_activity.snapshot(0, time.time(), time.time(), 2,
                                                                      time.time(), 'recording'), [])
            finally:
                finish()
