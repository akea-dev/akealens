"""Persistent media identity, export snapshot and bounded background coordination."""
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from akealens.daily_export import Exports, Recording
from akealens.export_core import ExportError, concat_files, remux, stream_signature
from akealens.timeline import Indexer
from recording_validation import _probe, validated_media
from timeline_index import connect_index, indexed_media
from timeline_metadata import metadata_path, write_metadata


class RemuxProgress(unittest.TestCase):
    def test_progress_ignores_invalid_or_regressing_timestamps(self):
        output = (b'out_time_us=N/A\nprogress=continue\r\n'
                  b'out_time_us=120\nout_time_us=100\nout_time_us=400\nprogress=end\n')
        command = [sys.executable, '-c', f'import os; os.write(1, {output!r})']
        with tempfile.TemporaryDirectory() as work:
            for duration, expected in (
                (500, [('merging', 0, 500), ('merging', 120, 500), ('merging', 400, 500)]),
                (None, [('merging', 0, None)]),
            ):
                phases = []
                status = remux(command, Path(work), 0, time.monotonic() + 3, duration,
                               lambda *phase: phases.append(phase), lambda: None)
                self.assertEqual(status, 0)
                self.assertEqual(phases, [*expected, ('finishing', None, None)])

    def test_quiet_process_times_out_or_is_cancelled(self):
        with tempfile.TemporaryDirectory() as work:
            command = [sys.executable, '-c', 'import time; time.sleep(30)']
            with self.assertRaisesRegex(ExportError, 'Zeitlimit'):
                remux(command, Path(work), 0, time.monotonic() + .1, None, lambda *_: None, lambda: None)

            def cancel():
                if time.monotonic() >= after:
                    raise ExportError('cancelled')
            after = time.monotonic() + .1
            with self.assertRaisesRegex(ExportError, 'cancelled'):
                remux(command, Path(work), 0, time.monotonic() + 3, None, lambda *_: None, cancel)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class ExportIndex(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.day = '2026-01-10'
        self.archive = self.root / 'archive' / f'Tapo {self.day}'
        self.archive.mkdir(parents=True)
        self.sample = self.root / 'sample.mp4'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=size=48x32:rate=5',
                        '-f','lavfi','-i','sine=frequency=660:sample_rate=16000',
                        '-t','3','-threads','1','-c:v','libx264','-c:a','aac',str(self.sample)], check=True)
        self.index = self.root / 'timeline-index.sqlite3'
        self.manager = self.new_manager()

    def new_manager(self):
        settings = SimpleNamespace(local_root=str(self.root), legacy_pre_seconds=5)
        with patch('akealens.daily_export.threading.Thread'):
            return Exports(settings, threading.RLock())

    def test_preflight_includes_remote_staging_and_limit(self):
        from akealens.export_core import ExportError, MAX_FILES
        from dataclasses import replace
        one = self.add(1)
        remote = replace(one, path=self.root/'remote.mp4')
        self.manager.settings.disk_min_free_gb = 2
        free = self.manager.reserve_bytes() + 64*1024**2 + 2*one.identity[2]
        with patch('akealens.daily_export.shutil.disk_usage', return_value=SimpleNamespace(free=free)):
            self.manager.preflight([one, one])
            with self.assertRaisesRegex(ExportError, 'export_staging'):
                self.manager.preflight([one, remote])
        with patch('akealens.daily_export.shutil.disk_usage', return_value=SimpleNamespace(free=10**12)):
            self.manager.preflight([one]*(MAX_FILES-1))
            self.manager.preflight([one]*MAX_FILES)
            with self.assertRaisesRegex(ExportError, 'export_too_many'):
                self.manager.preflight([one]*(MAX_FILES+1))

    def test_export_wakes_after_last_recorder_even_on_failure(self):
        from concurrent.futures import ThreadPoolExecutor
        from recorder import finalization

        waiting = threading.Event()
        with tempfile.TemporaryDirectory() as root, ThreadPoolExecutor(1) as pool:
            with patch.object(finalization, 'cpu_capacity', return_value=4):
                with self.assertRaisesRegex(OSError, 'interrupted'):
                    with finalization.slot(root):
                        with finalization.slot(root):
                            job = pool.submit(finalization.yield_to_recorders, time.monotonic() + 5, waiting.set)
                            self.assertTrue(waiting.wait(2))
                            self.assertFalse(job.done())
                        self.assertFalse(job.done())
                        raise OSError('interrupted')
                job.result(timeout=2)
                finalization.yield_to_recorders(time.monotonic() + 1, lambda: self.fail('idle wait'))

    def test_export_budget_and_deadline_are_not_per_clip(self):
        from recorder import finalization
        from akealens.export_core import ExportError

        with finalization.slot():
            clock = [0.]
            def advance(seconds):
                self.assertLessEqual(seconds, .2)
                clock[0] += seconds
            with patch.object(finalization, 'monotonic', side_effect=lambda: clock[0]), \
                    patch.object(finalization._activity, 'wait', side_effect=advance):
                finalization.yield_to_recorders(200, lambda: None)
                self.assertAlmostEqual(clock[0], 10.)
                finalization.yield_to_recorders(10.5, lambda: None)
                self.assertAlmostEqual(clock[0], 10.5)

            with patch.object(finalization, 'EXPORT_WAIT_SECONDS', .03), \
                    patch('akealens.export_core.finalization.yield_to_recorders',
                          wraps=finalization.yield_to_recorders) as wait:
                with self.assertRaises(ExportError):
                    concat_files([self.root / 'one', self.root / 'two'], self.root, 0,
                                 prepare=lambda *_: None)
                self.assertEqual(wait.call_count, 1)
            with patch('akealens.export_core.prepare_clip') as prepare:
                with self.assertRaisesRegex(ExportError, 'Zeitlimit'):
                    concat_files([self.root / 'clip'], self.root, 0, timeout=.02, prepare=prepare)
                prepare.assert_not_called()

    def add(self, n, *, corrupt=False):
        path = self.archive / f'Tapo {self.day} event 10-{n:02d}-00.mp4'
        if corrupt:
            path.write_bytes(b'broken MP4')
        else:
            shutil.copyfile(self.sample, path)
        return Recording.select(path)

    def export(self, clips, name, *, manager=None):
        manager = manager or self.manager
        directory = self.root / name
        directory.mkdir()
        phases = []
        extra = []
        result = concat_files(clips, directory, 0, progress=lambda *p: phases.append(p),
                              prepare=lambda clip, target: manager.prepare(
                                  clip, target, self.day, self.index, lambda: extra.append(clip.path)))
        self.assertEqual([p.name for p in directory.iterdir()], ['day.mp4'])
        self.assertEqual([phase for phase, _, _ in phases[:len(clips) + 1]], ['preparing'] * (len(clips) + 1))
        merging = [(position, duration) for phase, position, duration in phases if phase == 'merging']
        self.assertEqual(merging[0][0], 0)
        self.assertGreater(merging[-1][0], 0)
        self.assertTrue(all(duration == result * 3_000_000 for _, duration in merging))
        self.assertEqual(phases[-1], ('finishing', None, None))
        return result, extra

    def test_legacy_corrupt_and_warm_export_after_restart(self):
        one, two, bad = self.add(1), self.add(2), self.add(3, corrupt=True)
        # Model a version-1 index with a valid duration and no full stream proof.
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute('CREATE TABLE durations (key TEXT PRIMARY KEY, value REAL, checked REAL NOT NULL)')
            db.execute('INSERT INTO durations VALUES (?,3,?)', (one.key,time.time()))
            db.execute('PRAGMA user_version=1')
        with patch('recording_validation.subprocess.run', wraps=subprocess.run) as probes, \
                patch('akealens.export_core.subprocess.Popen', wraps=subprocess.Popen) as processes:
            result, extra = self.export([one, two, bad], 'cold')
            self.assertEqual((result, extra), (2, [one.path, two.path, bad.path]))
            self.assertEqual([call.args[0][0] for call in probes.call_args_list],
                             ['ffprobe','ffmpeg','ffmpeg','ffprobe','ffmpeg','ffmpeg','ffprobe'])
            self.assertEqual(processes.call_args_list[-1].args[0][0], 'ffmpeg')
            probes.reset_mock()
            processes.reset_mock()
            _probe.cache_clear()
            result, extra = self.export([one, two, bad], 'warm', manager=self.new_manager())
            self.assertEqual((result, extra), (2, []))
            probes.assert_not_called()
            self.assertEqual(processes.call_count, 1)
        with closing(connect_index(self.index)) as db:
            self.assertEqual(indexed_media(db, one.key, one.identity, one.metadata).signature, stream_signature(one.path))
            self.assertIsNone(indexed_media(db, one.key, (one.identity[0] + 1, *one.identity[1:]), one.metadata))

    def test_warm_export_uses_the_rechecked_sidecar_for_timing(self):
        path = self.add(1).path
        write_metadata(path, dict(version=1, start=100, motion=101, requested_end=103, segments=[[100, 3]]))
        clip = Recording.select(path)
        self.assertIsNotNone(self.manager.prepare(clip, self.root/'cold.mp4', self.day, self.index, lambda: None))
        with (patch('timeline_metadata.metadata_path', wraps=metadata_path) as sidecar,
              patch('akealens.daily_export.store_duration') as store):
            result = self.manager.prepare(clip, self.root/'warm.mp4', self.day, self.index,
                                          lambda: self.fail('unexpected validation'))
        self.assertIsNotNone(result)
        # Check the snapshot before and after staging, with no third read for interval calculation.
        self.assertEqual(sidecar.call_args_list, [call(path), call(path)])
        store.assert_not_called()

    def test_replacement_and_metadata_changes_do_not_reuse_old_proofs(self):
        one, two = self.add(1), self.add(2)
        self.export([one, two], 'before')
        original = one.path.with_suffix('.old')
        one.path.rename(original)
        shutil.copyfile(self.sample, one.path)
        before = two.path.stat()
        ts = datetime.fromisoformat(f'{self.day}T10:02').timestamp()
        write_metadata(two.path, {'version':1, 'start':ts, 'motion':ts, 'requested_end':ts+10})
        self.assertEqual(two.path.stat().st_ino, before.st_ino)
        three = self.add(3)
        with patch('akealens.daily_export.validated_media', wraps=validated_media) as probe:
            self.assertEqual(self.export([one, two, three], 'stale')[0], 1)
            self.assertEqual(probe.call_count, 1)
            probe.reset_mock()
            replacement, edited = Recording.select(one.path), Recording.select(two.path)
            self.assertEqual(self.export([replacement, edited, three], 'current')[0], 3)
            self.assertEqual(probe.call_count, 2)

    def test_background_validation_and_export_do_not_probe_the_same_clip_twice(self):
        clip = self.add(1)
        indexer = Indexer(self.manager.lifecycle_lock)
        self.addCleanup(indexer.close)
        entered, release = threading.Event(), threading.Event()

        def validate(path, metadata):
            entered.set()
            if not release.wait(6):
                raise AssertionError('validation timed out')
            return validated_media(path, metadata)

        with patch('akealens.timeline.validated_media', side_effect=validate) as background, \
                patch('akealens.daily_export.validated_media', wraps=validated_media) as export_probe, \
                ThreadPoolExecutor(max_workers=2) as pool:
            indexing = pool.submit(indexer.process, self.index, clip.path, clip.key, None)
            try:
                self.assertTrue(entered.wait(5))
                exporting = pool.submit(self.export, [clip], 'parallel')
            finally:
                release.set()
            indexing.result(5)
            self.assertEqual(exporting.result(5), (1, []))
            background.assert_called_once()
            export_probe.assert_not_called()

    def test_file_removed_during_snapshot_validation_is_excluded(self):
        removed, kept = self.add(1), self.add(2)

        def validate(path, metadata):
            if path.name == 'clip-00001.mp4':
                with self.manager.lifecycle_lock:
                    removed.path.unlink()
            return validated_media(path, metadata)

        with patch('akealens.daily_export.validated_media', side_effect=validate):
            result, extra = self.export([removed, kept], 'rotated')
        self.assertEqual((result, extra), (1, [removed.path, kept.path]))
        with closing(connect_index(self.index)) as db:
            self.assertIsNone(indexed_media(db, removed.key, removed.identity, removed.metadata))
