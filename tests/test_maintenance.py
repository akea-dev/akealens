"""Regression checks for maintenance changes; no real camera required."""
import importlib.util
import json
import queue
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from camera_context import CameraContext
from akealens.onvif_transport import soap_envelope
from akealens_motion import Event, controller, save_clip
from akealens_storage.local import LocalStorage

class MaintenanceTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("werkzeug"), "Werkzeug not installed")
    def test_expired_login_buckets_removed(self):
        from akealens.auth_local import LoginLimiter
        now = [100.0]
        limiter = LoginLimiter(window=60, clock=lambda: now[0])
        for i in range(100):
            limiter.fail(('ip', str(i)))
        for _ in range(6):
            limiter.fail(('ip','blocked'))
        self.assertTrue(limiter.blocked(('ip','blocked')))
        self.assertFalse(limiter.blocked(('ip','never-failed')))
        self.assertNotIn(('ip','never-failed'), limiter._failures)
        now[0] += 61
        self.assertFalse(limiter.blocked(('ip','blocked')))
        self.assertFalse(limiter._failures)

    def test_corrupt_motion_journal_preserved(self):
        for content in ('not JSON', '{"pending":[{"start":"bad","end":4}]}', '{"pending":{}}', '{"active":{"start":NaN,"end":4}}'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as tmp:
                ctx = CameraContext(name='test', host='camera', data_dir=Path(tmp))
                journal = ctx.data_dir / 'motion-journal.json'
                journal.write_text(content)
                reports=[]
                stop=threading.Event();stop.set()
                controller(ctx, queue.Queue(), stop, lambda k,d:reports.append((k,d)))
                self.assertEqual(json.loads(journal.read_text()), {'active':None,'pending':[]})
                saved=list(ctx.data_dir.glob('motion-journal.corrupt-*.json'))
                self.assertEqual(len(saved),1)
                self.assertEqual(saved[0].read_text(),content)
                self.assertEqual(reports[0][0],'error')

    def test_missing_video_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx=CameraContext(name='test',host='camera',data_dir=Path(tmp))
            self.assertIs(save_clip(ctx,Event(100,105)),False)
            # A missing segment must produce a visible error and must not permanently block newer events.
            (ctx.data_dir/'motion-journal.json').write_text(json.dumps({'pending':[{'start':100,'end':105}]}))
            stop=threading.Event(); reports=[]
            class Events:
                def get(self,timeout):
                    stop.set();raise queue.Empty
            with patch('akealens_motion.time.time',return_value=1000):
                controller(ctx,Events(),stop,lambda k,d:reports.append((k,d)))
            self.assertTrue(any(k=='error' and 'No persisted video' in d for k,d in reports))
            retry = json.loads((ctx.data_dir/'motion-journal.json').read_text())
            self.assertEqual(retry['pending'], [{'start':100, 'end':105}])
            self.assertEqual(retry['retries'], {'100000000': [1, 1030]})

    def test_storage_probe_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);old=root/'.tapo-probe';old.write_text('preserve')
            LocalStorage(root,'Tapo').check()
            self.assertEqual(old.read_text(),'preserve')
            self.assertEqual(list(root.iterdir()),[old])

    def test_soap_escapes_username(self):
        ctx=CameraContext(name='test',host='camera',user='a&<b',password='p')
        self.assertIn(b'a&amp;&lt;b',soap_envelope(ctx,''))

    @unittest.skipUnless(importlib.util.find_spec('flask'),'Flask not installed')
    def test_health_endpoint(self):
        from akealens.app import create_app
        from akealens.config import Settings
        from akealens.crypto import Vault
        with tempfile.TemporaryDirectory() as tmp:
            settings=Settings(data_dir=Path(tmp),secret_key='test',encryption_key=Vault.generate_key())
            app=create_app(settings)
            client=app.test_client()
            self.assertEqual(client.get('/healthz').status_code,200)
            db=app.extensions['akealens']['db']
            with patch.object(db,'_one',side_effect=RuntimeError('test')):
                self.assertEqual(client.get('/healthz').status_code,503)
            db._conn.close()

if __name__=='__main__':unittest.main()
