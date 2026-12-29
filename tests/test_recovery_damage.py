"""Fault injection on disposable journal copies and real fragmented media."""
from datetime import datetime, timezone
import errno
import json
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
from akealens_storage.local import LocalStorage
from akealens.quarantine import prune_quarantine, quarantine_usage
from camera_context import CameraContext
from mp4_coverage import Reader, segment_profile
from recorder.journal import Event, snapshot
from recording_activity import RecordingActivity
from recording_fixture import recording_segments
from recording_validation import validated_duration
from timeline_metadata import read_metadata

BASE = 1700000000


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class DamagedRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        _, cls.parts = recording_segments(root, duration=6, audio=True)

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = CameraContext('test', 'camera.invalid', data_dir=root/'work', pre=0, segment=2,
                                 storage=LocalStorage(root/'archive', 'Tapo'), recording_activity=RecordingActivity('1'))
        self.ctx.ensure_dirs()
        self.files = []
        for i, part in enumerate(self.parts):
            name = datetime.fromtimestamp(BASE+2*i, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            self.files.append(Path(shutil.copyfile(part, self.ctx.buffer_dir/name)))
        self.assertEqual(len(self.files), 3)
        self.event = Event(BASE, BASE+6, episode_id='a'*32, episode_start=BASE, pre=0, nominal=2, final=True)
        self.journal = self.ctx.data_dir/'motion-journal.json'
        self.saved = snapshot(None, [self.event], [], {})
        self.journal.write_text(json.dumps(self.saved))
        self.reports = []

    def replay(self, at=120):
        stop = threading.Event()

        def tick(timeout):
            stop.set()
            raise queue.Empty

        with patch('akealens_motion.time.time', return_value=BASE+at):
            motion.controller(self.ctx, SimpleNamespace(get=tick), stop, lambda kind, text: self.reports.append((kind, text)))

    def archived_once(self, frames=120):
        self.assertTrue(motion.save_pending(self.ctx))
        self.replay()
        self.assertTrue(motion.save_pending(self.ctx))
        self.assertFalse(list(motion.pending_recordings(self.ctx)))
        self.assertEqual(json.loads(self.journal.read_text())['pending'], [])
        clip, = self.ctx.storage.root.rglob('*.mp4')
        # Decode through the last frame, independently of sidecar duration.
        pixels = subprocess.check_output(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(clip),
                                          '-map', '0:v', '-vf', 'scale=8:8', '-fps_mode', 'passthrough',
                                          '-pix_fmt', 'gray', '-f', 'rawvideo', '-'], timeout=20)
        self.assertEqual(len(pixels), frames * 64)
        return clip

    def test_independent_qualified_entry_survives_corrupt_sibling(self):
        self.saved['pending'].append(dict(start=BASE+8, end=BASE+7))
        self.journal.write_text(json.dumps(self.saved))
        self.replay()
        self.assertEqual(len(list(motion.pending_recordings(self.ctx))), 1)
        self.assertEqual(read_metadata(self.archived_once())['episode_id'], self.event.episode_id)
        raw, = self.ctx.data_dir.glob('motion-journal.corrupt-*.json')
        self.assertEqual(json.loads(raw.read_text()), self.saved)
        self.assertTrue(any(kind == 'error' for kind, _ in self.reports))

    def test_out_of_range_optional_retry_cannot_discard_a_qualified_clip(self):
        self.saved['retries'] = {str(BASE*1_000_000): [1, 10**400]}
        self.journal.write_text(json.dumps(self.saved))
        self.replay()
        self.archived_once()

    def test_invalid_legacy_part_and_duplicate_names_cannot_hide_an_independent_clip(self):
        duplicate = dict(start=BASE+12, end=BASE+14)
        self.saved['pending'].extend([dict(start=BASE+8, end=BASE+10, part=[], episode_id=None),
                                      duplicate, duplicate])
        self.journal.write_text(json.dumps(self.saved))
        self.replay()
        self.archived_once()
        raw, = self.ctx.data_dir.glob('motion-journal.corrupt-*.json')
        self.assertEqual(json.loads(raw.read_text()), self.saved)

    def test_existing_playable_prefix_rebuilt_before_acknowledgement(self):
        self.assertTrue(motion.save_clip(self.ctx, self.event))
        target = motion.clip_target(self.ctx, self.event)
        with target.open('rb') as f:
            first = next(box for box in Reader(f).boxes(0, target.stat().st_size) if box.tag == b'mdat')
        prefix = target.read_bytes()[:first.end]
        target.write_bytes(prefix)
        self.assertAlmostEqual(validated_duration(target), 1, delta=.2)
        self.assertTrue(motion.save_pending(self.ctx))
        self.assertTrue(target.is_file())
        self.replay()
        self.assertAlmostEqual(validated_duration(target), 6, delta=.2)
        self.archived_once()
        held, = (self.ctx.buffer_dir/'quarantine').rglob(target.name)
        self.assertEqual(held.read_bytes(), prefix)

    def test_malformed_json_protects_sources_on_second_restart(self):
        raw = b'{"pending":[{"start":1700000000,"end":1700000006}],'
        self.journal.write_bytes(raw)
        self.replay()
        self.replay()
        self.assertFalse(list(motion.pending_recordings(self.ctx)))
        self.assertEqual(json.loads(self.journal.read_text())['pending'], [])
        damaged, = self.ctx.data_dir.glob('motion-journal.corrupt-*.json')
        self.assertEqual(damaged.read_bytes(), raw)
        for path, part in zip(self.files, self.parts):
            held, = (self.ctx.buffer_dir/'quarantine').rglob(path.name)
            self.assertEqual(held.read_bytes(), part.read_bytes())
        self.assertEqual(quarantine_usage(self.ctx.data_dir)[0], 1)
        self.assertEqual(prune_quarantine(self.ctx.data_dir, BASE, quota_gb=1e-9), 1)
        self.assertFalse(damaged.exists())

    def test_protection_budget_does_not_authorize_cleanup(self):
        self.journal.write_text('bad')
        for key in ('RECOVERY_BYTES', 'RECOVERY_FILES', 'RECOVERY_SETS'):
            with self.subTest(limit=key), patch('akealens.quarantine.' + key, 0), self.assertRaises(OSError):
                self.replay()
            self.assertTrue(all(path.is_file() for path in self.files))
            self.assertEqual(self.journal.read_text(), 'bad')

    def test_oversized_snapshot_is_left_in_place_for_manual_recovery(self):
        with self.journal.open('ab') as stream:
            stream.truncate(4 * 1024**2 + 1)
        with self.assertRaises(OSError):
            self.replay()
        self.assertEqual(self.journal.stat().st_size, 4 * 1024**2 + 1)
        self.assertTrue(all(path.is_file() for path in self.files))
        self.assertEqual(quarantine_usage(self.ctx.data_dir), (0, 0))

    def test_unqualified_rename_cannot_be_published_after_a_restart(self):
        self.assertTrue(motion.save_clip(self.ctx, self.event))
        self.saved['unqualified'] = [BASE]
        self.journal.write_text(json.dumps(self.saved))
        for _ in range(2):
            self.assertTrue(motion.save_pending(self.ctx))
            self.replay()
        self.assertFalse(list(motion.pending_recordings(self.ctx)))
        self.assertFalse(list(self.ctx.storage.root.rglob('*.mp4')))
        self.assertEqual(quarantine_usage(self.ctx.data_dir)[0], 2)

    def test_same_duration_wrong_content_and_failed_rebuild_retain_inputs(self):
        self.assertTrue(motion.save_clip(self.ctx, self.event))
        target = motion.clip_target(self.ctx, self.event)
        # Reorder the same source files. Duration and frame count still match.
        wrong = self.ctx.data_dir / 'wrong.mp4'
        motion.join([self.files[1], self.files[0], self.files[2]], wrong)
        wrong.replace(target)
        self.assertAlmostEqual(validated_duration(target), 6, delta=.3)
        with patch.object(motion, 'join', side_effect=OSError('storage unavailable')):
            self.replay()
        self.assertFalse(target.is_file())
        self.assertEqual(len(json.loads(self.journal.read_text())['pending']), 1)
        self.assertTrue(all(path.is_file() for path in self.files))
        self.assertTrue(motion.save_pending(self.ctx))
        self.replay(at=160)
        self.archived_once()

    def test_retry_after_interrupted_journal_repair_reuses_hardlinks(self):
        self.saved['pending'].append(None)
        self.journal.write_text(json.dumps(self.saved))
        with patch.object(motion, 'write_json', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            self.replay()
        self.assertEqual(json.loads(self.journal.read_text()), self.saved)
        self.assertTrue(all(path.is_file() for path in self.files))
        self.replay()
        self.archived_once()
        self.assertEqual(quarantine_usage(self.ctx.data_dir)[0], 1)

    def test_unqualified_and_ambiguous_entries_never_become_recordings(self):
        entry, = self.saved['pending']
        for case in (dict(pending=[dict(entry, qualified=False)]),
                     dict(pending=[entry], unqualified=[BASE]),
                     dict(pending=[dict(entry, slot=1)], unqualified=[BASE]),
                     dict(pending=[entry], unqualified='ambiguous'),
                     dict(pending=[entry, dict(entry, end=BASE-1)]),
                     dict(pending=[entry, dict(entry, end=BASE+1)]),
                     dict(pending=[entry, dict(entry, start=BASE+2)]),
                     dict(active=entry, unqualified=[BASE], pending=[dict(start=15, end=10)])):
            with self.subTest(case=case):
                for path, part in zip(self.files, self.parts):
                    shutil.copyfile(part, path)
                self.journal.write_text(json.dumps(case))
                self.replay()
                self.replay()
                self.assertFalse(list(motion.pending_recordings(self.ctx)))
                self.assertEqual(json.loads(self.journal.read_text())['pending'], [])

    def test_valid_recovery_keeps_real_gaps_and_does_not_reassemble(self):
        self.files[1].unlink()
        self.assertTrue(motion.save_clip(self.ctx, self.event))
        with patch.object(motion, 'join', side_effect=AssertionError('unexpected second remux')):
            self.replay()
        archived = self.archived_once(frames=80)
        metadata = read_metadata(archived)
        self.assertEqual(len(metadata['segments']), 2)
        self.assertEqual([at for at, length in metadata['segments']], [BASE, BASE+4])
        self.assertEqual(metadata['segments'][0][1], segment_profile(self.parts[0]).duration)

    def test_disk_full_retains_source_and_original_journal_for_retry(self):
        self.saved['pending'].append(dict(start=1, end=0))
        raw = json.dumps(self.saved)
        self.journal.write_text(raw)
        with patch('os.link', side_effect=OSError(errno.ENOSPC, 'full')), self.assertRaises(OSError):
            self.replay()
        self.assertEqual(self.journal.read_text(), raw)
        self.assertTrue(all(p.is_file() for p in self.files))
        self.replay()
        self.archived_once()

    def test_legacy_rows_keep_active_and_retry_ownership_without_duplicate_publication(self):
        # The broken pending row is unrelated to the legacy active window.
        raw = dict(active=dict(start=BASE, end=BASE+6), pending=[dict(start=BASE-1, end=BASE-2)],
                   retries={str(BASE*1_000_000): [1, BASE+145]})
        self.journal.write_text(json.dumps(raw))
        self.replay()
        repaired = json.loads(self.journal.read_text())
        self.assertEqual(repaired['retries'], raw['retries'])
        self.assertEqual(repaired['pending'], [raw['active']])
        self.assertEqual(repaired['interrupted'], [BASE])
        self.assertTrue(all(path.is_file() for path in self.files))
        self.replay(at=160)
        self.archived_once()

    def test_bad_qualification_keys_are_not_repaired_by_guessing(self):
        self.journal.write_text('{"pending":[{"start":1700000000,"end":1700000006}],'
                                '"unqualified":[1700000000],"unqualified":[]}')
        self.replay()
        self.assertFalse(list(motion.pending_recordings(self.ctx)))
        self.assertEqual(quarantine_usage(self.ctx.data_dir)[0], 1)
