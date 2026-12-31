"""Real synthetic MP4s, no camera or web dependencies."""
import os
from contextlib import nullcontext
from dataclasses import replace
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from recording_validation import Media, validated_duration, wallclock_valid
from timeline_metadata import read_metadata, write_metadata
import recording_validation as validation
from akealens_motion import _pending_lock, join, recover_interrupted, save_pending
from akealens_storage.local import LocalStorage
from camera_context import CameraContext


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class MediaValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sample = self.root / 'sample.mp4'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=size=32x32:rate=5',
                        '-t','4','-c:v','mpeg4','-movflags','+faststart',str(self.sample)], check=True)
        self.ctx = CameraContext('camera','localhost',data_dir=self.root,
                                 storage=LocalStorage(self.root/'archive','Tapo'))
        self.ctx.ensure_dirs()

    def test_decodable_and_truncated(self):
        self.assertAlmostEqual(validated_duration(self.sample), 4, delta=.2)
        bad = self.root/'truncated.mp4'
        bad.write_bytes(self.sample.read_bytes()[:len(self.sample.read_bytes())//2])
        with self.assertRaises(ValueError):
            validated_duration(bad)
        audio = self.root/'audio.mp4'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','sine=duration=1','-c:a','aac',str(audio)],check=True)
        with self.assertRaises(ValueError):
            validated_duration(audio)

    def test_wallclock_tolerance_not_absolute_duration_cap(self):
        write_metadata(self.sample, {'version':1,'start':100,'motion':110,'requested_end':4000})
        self.assertTrue(wallclock_valid(self.sample, 3901))
        self.assertFalse(wallclock_valid(self.sample, 5000))
        with patch('recording_validation._probe', return_value=Media(5000, ())):
            with self.assertRaises(ValueError):
                validated_duration(self.sample)

    def test_crash_recovery_and_bad_pending_survives(self):
        folder = self.ctx.events_dir/'20261001'; folder.mkdir()
        good = folder/'010000.mp4'; bad = folder/'020000.mp4'
        shutil.copyfile(self.sample, good.with_suffix('.part'))
        write_metadata(good, {'version':1,'start':100,'motion':100,'requested_end':110,'segments':[[100,10]]})
        bad.with_suffix('.part').write_bytes(b'broken container')
        write_metadata(bad, {'version':1,'start':200,'motion':200,'requested_end':204})
        recover_interrupted(self.ctx)
        self.assertTrue(good.exists())
        self.assertNotIn('segments', read_metadata(good))
        self.assertFalse(bad.exists())
        self.assertEqual(next(folder.glob('020000.part.interrupted-*')).read_bytes(),b'broken container')
        bad.write_bytes(b'bad finalized pending')
        reports=[]
        self.assertFalse(save_pending(self.ctx, lambda k,v: reports.append((k,v))))
        self.assertFalse(good.exists())
        self.assertTrue(bad.exists())
        self.assertEqual(len(list(self.ctx.storage.root.rglob('*.mp4'))),1)
        self.assertTrue(any(k=='error' for k,v in reports))

    def pending(self, name='010000.mp4'):
        target = self.ctx.events_dir / '20261001' / name
        target.parent.mkdir(exist_ok=True)
        write_metadata(target, {'version': 1, 'start': 100, 'motion': 100, 'requested_end': 110})
        return target

    def test_rename_to_archive_starts_only_four_children(self):
        target = self.pending()
        with patch('subprocess.Popen', wraps=subprocess.Popen) as run:
            join([self.sample], target)
            self.assertTrue(save_pending(self.ctx))
        self.assertEqual([call.args[0][0] for call in run.call_args_list],
                         ['ffmpeg', 'ffprobe', 'ffmpeg', 'ffmpeg'])
        self.assertNotIn(target, validation._handoffs)

    def test_recheck_on_uncertain_handoff(self):
        for i, case in enumerate(('restart', 'expired', 'metadata', 'replaced', 'rewrite',
                                  'copy', 'no_watch', 'corrupt', 'symlink')):
            with self.subTest(case=case):
                target = self.pending(f'0100{i:02}.mp4')
                part = target.with_suffix('.part')
                shutil.copyfile(self.sample, part)

                def transfer(source, dest):
                    if case == 'copy':
                        shutil.copy2(source, dest)
                        source.unlink()
                    else:
                        source.replace(dest)
                    if case == 'rewrite':
                        stamp = dest.stat().st_mtime_ns
                        dest.write_bytes(dest.read_bytes())
                        os.utime(dest, ns=(stamp, stamp))

                with patch('recorder.changes.ctypes.CDLL', side_effect=OSError) if case == 'no_watch' else nullcontext():
                    validation.validate_and_publish(part, target, transfer)
                if case == 'restart':
                    validation._handoffs.clear()
                elif case == 'expired':
                    stamp, *proof = validation._handoffs[target]
                    validation._handoffs[target] = (stamp - 31, *proof)
                elif case == 'metadata':
                    write_metadata(target, dict(read_metadata(target), requested_end=111))
                elif case == 'replaced':
                    shutil.copy2(target, part)
                    part.replace(target)
                elif case == 'corrupt':
                    stamp = target.stat().st_mtime_ns
                    target.write_bytes(bytes(target.stat().st_size))
                    os.utime(target, ns=(stamp, stamp))
                elif case == 'symlink':
                    target.unlink()
                    target.symlink_to(self.sample)
                with patch('subprocess.run', wraps=subprocess.run) as run:
                    save_pending(self.ctx, clips=[target])
                self.assertEqual(run.call_count, {'corrupt': 1, 'symlink': 0}.get(case, 3))
                self.assertEqual(target.exists(), case in ('corrupt', 'symlink'))

    def defer_after_preflight(self, target, ctx, lock):
        # Another publisher gets a lock between preflight and final publication.
        def contend(path):
            if not lock.locked():
                lock.acquire()
            return validation.verification_key(path)

        try:
            with patch('akealens_motion.verification_key', side_effect=contend):
                self.assertIsNone(save_pending(ctx, clips=[target]))
            self.assertTrue(target.is_file())
        finally:
            lock.release()

    def test_lock_contention_keeps_the_original_proof_until_publication(self):
        ctx = replace(self.ctx, archive_lock=threading.Lock())
        target = self.pending()
        join([self.sample], target)
        original = validation._handoffs[target]
        with patch('subprocess.run', wraps=subprocess.run) as children:
            for lock in (ctx.archive_lock, _pending_lock(ctx, None), ctx.archive_lock):
                self.defer_after_preflight(target, ctx, lock)
                self.assertIs(validation._handoffs.get(target), original)
            self.assertTrue(save_pending(ctx))
            children.assert_not_called()
        self.assertNotIn(target, validation._handoffs)
        self.assertEqual(len(list(ctx.storage.root.rglob('*.mp4'))), 1)

    def test_deferred_proof_cannot_survive_expiry_replacement_or_restart(self):
        ctx = replace(self.ctx, archive_lock=threading.Lock())
        for n, case in enumerate(('expired', 'replacement', 'replay', 'metadata', 'corrupt')):
            with self.subTest(case=case):
                target = self.pending(f'02000{n}.mp4')
                join([self.sample], target)
                self.defer_after_preflight(target, ctx, ctx.archive_lock)
                if case == 'expired':
                    stamp, *proof = validation._handoffs[target]
                    validation._handoffs[target] = (stamp - 30, *proof)
                elif case == 'replacement':
                    part = target.with_suffix('.part')
                    shutil.copy2(target, part)
                    part.replace(target)
                elif case == 'replay':
                    validation._handoffs.clear()
                elif case == 'metadata':
                    write_metadata(target, dict(read_metadata(target), requested_end=111))
                else:
                    stamp = target.stat().st_mtime_ns
                    target.write_bytes(bytes(target.stat().st_size))
                    os.utime(target, ns=(stamp, stamp))
                with patch('subprocess.run', wraps=subprocess.run) as children:
                    save_pending(ctx, clips=[target])
                self.assertEqual(children.call_count, 1 if case == 'corrupt' else 3)
                self.assertEqual(target.exists(), case == 'corrupt')
                self.assertNotIn(target, validation._handoffs)

    def test_expiry_or_competing_claim_during_lock_acquisition_requires_fresh_validation(self):
        ctx = replace(self.ctx, archive_lock=threading.Lock())
        name_lock = _pending_lock(ctx, None)
        for index, case in enumerate(('expired', 'consumed')):
            with self.subTest(case=case):
                target = self.pending(f'03000{index}.mp4')
                join([self.sample], target)

                def race(path, metadata, identity):
                    self.assertTrue(ctx.archive_lock.locked() and name_lock.locked())
                    if case == 'expired':
                        stamp, *proof = validation._handoffs[path]
                        validation._handoffs[path] = (stamp - 31, *proof)
                    else:
                        self.assertIsNotNone(validation.take_validation(path, metadata, identity))
                    return validation.take_validation(path, metadata, identity)

                with patch('akealens_motion.take_validation', side_effect=race), \
                        patch('subprocess.run', wraps=subprocess.run) as children:
                    self.assertIsNone(save_pending(ctx, clips=[target]))
                    children.assert_not_called()
                self.assertTrue(target.is_file())
                self.assertNotIn(target, validation._handoffs)

                def recheck(*args):
                    self.assertFalse(ctx.archive_lock.locked() or name_lock.locked())
                    return validation.validated_media(*args)

                with patch('akealens_motion.validated_media', side_effect=recheck) as checked:
                    self.assertTrue(save_pending(ctx, clips=[target]))
                    checked.assert_called_once()
                self.assertFalse(target.exists())

    def test_replacement_during_final_claim_is_not_published(self):
        target = self.pending()
        join([self.sample], target)

        def replace_before_publish(path, metadata, identity):
            media = validation.take_validation(path, metadata, identity)
            replacement = path.with_suffix('.part')
            shutil.copy2(path, replacement)
            replacement.replace(path)
            return media

        with patch('akealens_motion.take_validation', side_effect=replace_before_publish):
            self.assertFalse(save_pending(self.ctx))
        self.assertTrue(target.exists())
        self.assertFalse(list(self.ctx.storage.root.rglob('*.mp4')))
        with patch('subprocess.run', wraps=subprocess.run) as children:
            self.assertTrue(save_pending(self.ctx))
            self.assertEqual(children.call_count, 3)

    def test_timeout_does_not_grant_proof(self):
        target = self.pending()
        part = target.with_suffix('.part')
        shutil.copyfile(self.sample, part)
        with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('ffprobe', 8)):
            with self.assertRaises(ValueError):
                validation.validate_and_publish(part, target, Path.replace)
        self.assertFalse(target.exists())
        self.assertNotIn(target, validation._handoffs)
        validation.validate_and_publish(part, target, Path.replace)
        self.assertTrue(save_pending(self.ctx))
