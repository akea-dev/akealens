"""Real synthetic MP4s, no camera or web dependencies."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from recording_validation import Media, validated_duration, wallclock_valid
from timeline_metadata import read_metadata, write_metadata
from akealens_motion import recover_interrupted, save_pending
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
