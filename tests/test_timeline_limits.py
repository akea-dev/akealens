"""A malformed timeline must not starve later clips during archive recovery."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens_motion import save_pending
from akealens_storage.base import StorageError
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from timeline_metadata import metadata_path, read_metadata, write_metadata


META = dict(version=1, start=100, motion=101, requested_end=102)
OVERFLOW = json.dumps(dict(META, requested_end=10**400))
NESTED = '[' * 10000 + '0' + ']' * 10000


class MetadataLimits(unittest.TestCase):
    def test_invalid_optional_value_keeps_coverage_and_native_evidence(self):
        clip = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'clip.mov'
        evidence = dict(META, native_content=[24, 1234], segments=[[100, 2]],
                        clock='receive', continuous=True)
        for digits in (400, 5000):
            raw = dict(evidence, triggers=[[999, 'Test']], detections=[[100, 999, 'motion']],
                       gaps=[[100, 999]], head_clock=['a' * 16, 1, 999, .1, .1])
            metadata_path(clip).write_text(json.dumps(raw).replace('999', '9' * digits))
            self.assertEqual(read_metadata(clip), evidence)

    def test_unrelated_reader_error_is_visible(self):
        clip = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'clip.mp4'
        write_metadata(clip, META)
        with patch('timeline_metadata.json.loads', side_effect=RuntimeError('unexpected')), \
                self.assertRaisesRegex(RuntimeError, 'unexpected'):
            read_metadata(clip)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class RecoveryLimits(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sample = self.root / 'sample.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=32x32:r=5:d=2',
                        '-c:v', 'mpeg4', self.sample], check=True, timeout=15)

    def pair(self, case):
        root = self.root / case
        ctx = CameraContext('camera', 'localhost', data_dir=root,
                            storage=LocalStorage(root / 'archive', 'Tapo'))
        ctx.ensure_dirs()
        day = ctx.events_dir / '20261231'
        day.mkdir()
        first, later = day / '010000.mp4', day / '020000.mp4'
        for clip in (first, later):
            shutil.copyfile(self.sample, clip)
            write_metadata(clip, META)
        return ctx, first, later

    def check_sweep(self, ctx, later, *, conflict=False):
        report = Mock()
        retries = {}
        self.assertEqual(save_pending(ctx, report, retries=retries), not conflict)
        self.assertFalse(later.exists())
        [published] = ctx.storage.root.rglob('*02-00-00.mp4')
        self.assertEqual(read_metadata(published), META)
        self.assertEqual(published.read_bytes(), self.sample.read_bytes())
        save_pending(ctx, report, retries=retries)
        save_pending(ctx, report)  # No in-memory retry state after restart.
        uploads = [call for call in report.call_args_list if call.args[0] == 'uploaded'
                   and '02-00-00' in call.args[1]]
        self.assertEqual(len(uploads), 1)

    def test_legacy_mp4_validated_even_without_readable_metadata(self):
        cases = {k: json.dumps({name: v for name, v in META.items() if name != k})
                 for k in ('start', 'motion', 'requested_end')}
        cases.update(truncated='{', overflow=OVERFLOW, nested=NESTED)
        for name, raw in cases.items():
            with self.subTest(case=name):
                ctx, first, later = self.pair(name)
                metadata_path(first).write_text(raw)
                self.check_sweep(ctx, later)
                self.assertFalse(first.exists())
                self.assertEqual(len(list(ctx.storage.root.rglob('*.mp4'))), 2)

    def test_existing_archive_with_unknown_owner_retains_source(self):
        for name, raw in [('overflow', OVERFLOW), ('nested', NESTED)]:
            with self.subTest(case=name):
                ctx, first, later = self.pair(name)
                write_metadata(first, dict(META, episode_version=1, episode_id='a' * 32,
                                           episode_start=100, part=0, final=True))
                dest = ctx.storage._folder('2026-12-31') / 'Tapo 2026-12-31 event 01-00-00.mp4'
                dest.parent.mkdir(parents=True)
                shutil.copyfile(first, dest)
                metadata_path(dest).write_text(raw)
                self.check_sweep(ctx, later, conflict=True)
                self.assertEqual(first.read_bytes(), dest.read_bytes())
                self.assertEqual(metadata_path(dest).read_text(), raw)

    def test_native_requires_evidence_and_volume_errors_still_propagate(self):
        ctx, first, later = self.pair('native')
        native = first.with_suffix('.mov')
        first.rename(native)
        metadata_path(native).write_text(OVERFLOW)
        with patch.object(ctx.storage, 'put', side_effect=StorageError('volume')), \
                self.assertRaisesRegex(StorageError, 'volume'):
            save_pending(ctx)
        self.assertTrue(later.exists())
        self.check_sweep(ctx, later, conflict=True)
        self.assertTrue(native.is_file())
