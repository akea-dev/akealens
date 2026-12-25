"""Regression tests for the local archive and real FFmpeg export (no camera or Docker needed)."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.export_core import concat_files, ExportError, stream_signature
from akealens_storage.local import LocalStorage
from akealens_storage.base import StorageError
from camera_context import CameraContext
from recording_validation import Media
from timeline_metadata import read_metadata, write_metadata
from akealens_motion import save_pending
from akealens.storage import build, resolve


def make_video(path, size='320x180', seconds=1, refs=3, sample_rate=16000):
    subprocess.run(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-y','-f','lavfi','-i',f'testsrc2=size={size}:rate=15',
                    '-f','lavfi','-i',f'sine=frequency=440:sample_rate={sample_rate}','-t',str(seconds),'-c:v','libx264','-threads','1',
                    '-refs',str(refs),'-pix_fmt','yuv420p','-c:a','aac','-ar',str(sample_rate),'-ac','1',str(path)],check=True,capture_output=True)


class LocalTests(unittest.TestCase):
    def test_config_ignores_old_provider_settings(self):
        with tempfile.TemporaryDirectory() as d:
            settings=Settings.from_env({'DATA_DIR':d,'STORAGE':'youtube','STORAGE_ALLOWED':'obsolete','STORAGE_LOCAL_ROOT':d+'/videos',
                                        'UPLOAD_AT':'bad','LOCAL_KEEP_DAYS':'17','LOCAL_QUOTA_GB':'5','DAILY_EXPORT_ENABLED':'0'})
            self.assertEqual(settings.local_keep_days,17);self.assertFalse(settings.daily_export_enabled)
            ctx=CameraContext(name='camera-1',host='192.168.1.10',data_dir=Path(d)/'users'/'3'/'camera-1')
            storage=build(resolve(settings,None,None,3),settings,ctx)
            self.assertEqual(storage.root,Path(d)/'videos'/'3'/'camera-1')

    @patch("akealens_motion.validated_media", return_value=Media(3, ()))
    def test_archive_publish_and_retry(self, _validation):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); storage=LocalStorage(root/'videos'/'1'/'camera-1','Tapo')
            ctx=CameraContext(name='camera-1',host='192.168.1.10',data_dir=root/'users'/'1'/'camera-1',storage=storage)
            ctx.ensure_dirs(); day=ctx.events_dir/'20261205'; day.mkdir(); clip=day/'093000.mp4'; clip.write_bytes(b'video bytes')
            meta={'version':1,'start':1796459370,'motion':1796459400,'requested_end':1796459700};write_metadata(clip,meta)
            with patch.object(storage,'put',side_effect=StorageError('write failed')):
                with self.assertRaises(StorageError):save_pending(ctx)
            self.assertTrue(clip.exists()); self.assertEqual(read_metadata(clip),meta)
            statuses=[];save_pending(ctx,lambda k,v: statuses.append(k))
            dest=storage.root/'Tapo 2026-12-05'/'Tapo 2026-12-05 event 09-30-00.mp4'
            self.assertEqual(dest.read_bytes(),b'video bytes');self.assertEqual(read_metadata(dest),meta)
            self.assertFalse(clip.exists());self.assertEqual(statuses,['uploaded'])
            self.assertEqual(len(storage.list_day('2026-12-05')),1)
            chunks,total=storage.open('2026-12-05',dest.name,1,4);self.assertEqual(b''.join(chunks),b'ideo')
            self.assertEqual(total,11)
            self.assertGreater(storage.remove('2026-12-05',dest.name),0);self.assertFalse(dest.exists())

    def test_existing_database_kept(self):
        with tempfile.TemporaryDirectory() as d:
            db=Database(Path(d)/'tapo.db');db.migrate();uid=db.add_user('local','owner','Owner','admin','original-hash')
            vault=Vault(Vault.generate_key());cid=db.add_camera(uid,'C200','192.168.1.10',554,2020,'stream1',vault.encrypt('u'),vault.encrypt('p'))
            db.set_talk_secret(cid,vault.encrypt('talk'));db._run('INSERT INTO user_settings(user_id,local_keep_days) VALUES (?,?)',(uid,30))
            db._run('CREATE TABLE youtube_links (user_id INTEGER, token_enc TEXT)');db._run('INSERT INTO youtube_links VALUES (?,?)',(uid,'legacy'))
            db.migrate(); self.assertEqual(db.user_by_id(uid)['password_hash'],'original-hash');self.assertEqual(db.camera_by_id(cid)['name'],'C200')
            self.assertEqual(vault.decrypt(db.talk_secret(cid)),'talk');self.assertEqual(db._one('SELECT local_keep_days FROM user_settings WHERE user_id=?',(uid,))['local_keep_days'],30)
            self.assertEqual(db._one('SELECT token_enc FROM youtube_links')['token_enc'],'legacy')

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'FFmpeg required')
    def test_real_day_export_and_format_guard(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); a=root/'event one.mp4'; b=root/'event two.mp4'; c=root/'other codec settings.mp4'
            make_video(a);make_video(b,seconds=2);make_video(c,size='640x360')
            hashes=[hashlib.sha256(p.read_bytes()).hexdigest() for p in (a,b,c)]
            work=root/'job';work.mkdir();updates=[]
            concat_files([a,b],work,0,timeout=30,progress=lambda *p: updates.append(p))
            self.assertEqual(updates, [('preparing', 0, 2), ('preparing', 1, 2),
                                       ('preparing', 2, 2), ('merging', 0, None), ('finishing', None, None)])
            result=work/'day.mp4';self.assertTrue(result.exists());self.assertEqual([p.name for p in work.iterdir()],['day.mp4'])
            probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(result)]))
            self.assertAlmostEqual(float(probe['format']['duration']),3,delta=.2);self.assertEqual({s['codec_name'] for s in probe['streams']},{'h264','aac'})
            subprocess.run(['ffmpeg','-v','error','-i',str(result),'-f','null','-'],check=True,capture_output=True)
            fail=root/'bad';fail.mkdir()
            with self.assertRaises(ExportError):concat_files([a,c],fail,0,timeout=30)
            self.assertEqual(list(fail.iterdir()),[])
            low=root/'low';low.mkdir()
            with self.assertRaises(ExportError):concat_files([a,b],low,10**18,timeout=30)
            self.assertEqual(list(low.iterdir()),[])
            self.assertEqual([hashlib.sha256(p.read_bytes()).hexdigest() for p in (a,b,c)],hashes)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'FFmpeg required')
    def test_mixed_h264_parameter_sets_lossless(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); a=root/'a.mp4'; b=root/'b.mp4'; c=root/'c.mp4'
            make_video(a, refs=1); make_video(b, refs=4, seconds=2)
            make_video(c, sample_rate=32000)
            sa,sb=stream_signature(a),stream_signature(b)
            self.assertEqual(sa[0][:-1],sb[0][:-1]);self.assertNotEqual(sa[0][-1],sb[0][-1]);self.assertEqual(sa[1],sb[1])
            originals=[hashlib.sha256(p.read_bytes()).digest() for p in (a,b,c)]
            work=root/'mixed';work.mkdir();concat_files([a,b,a],work,0,timeout=30)
            result=work/'day.mp4'
            def frames(path):
                data=subprocess.check_output(['ffmpeg','-v','error','-xerror','-i',str(path),'-map','0:v:0','-fps_mode','passthrough','-f','framemd5','-'],stderr=subprocess.PIPE,text=True)
                return [line.split(',')[-1].strip() for line in data.splitlines() if line and not line.startswith('#')]
            self.assertEqual(frames(result),frames(a)+frames(b)+frames(a))
            probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(result)]))
            self.assertEqual(probe['streams'][0]['codec_tag_string'],'avc3')
            self.assertAlmostEqual(float(probe['format']['duration']),4,delta=.25)
            subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(result),'-f','null','-'],check=True,capture_output=True)
            self.assertEqual(list(work.iterdir()),[result])
            bad=root/'bad-audio';bad.mkdir()
            with self.assertRaises(ExportError):concat_files([a,c],bad,0,timeout=30)
            self.assertEqual(list(bad.iterdir()),[])
            self.assertEqual([hashlib.sha256(p.read_bytes()).digest() for p in (a,b,c)],originals)

if __name__=='__main__':unittest.main()
