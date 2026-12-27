"""Run with the installed Flask/Werkzeug dependencies; no physical camera needed."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))

@unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask not installed')
class SharedHTTP(unittest.TestCase):
    def test_roles_and_sessions(self):
        from akealens.app import create_app
        from akealens.config import Settings
        from akealens.db import Database
        from akealens.crypto import Vault
        from akealens.auth_local import hash_password
        with tempfile.TemporaryDirectory() as d:
            settings=Settings(data_dir=Path(d),secret_key='test-only',encryption_key=Vault.generate_key())
            db=Database(Path(d)/'tapo.db')
            self.addCleanup(db.close)
            db.migrate()
            a=db.add_user('local','admin','Admin','admin',hash_password('admin-test-pw'))
            u=db.add_user('local','user','User','user',hash_password('user-test-pw'))
            c=db.add_camera(a,'Shared camera','192.168.1.10',554,2020,'stream1','u','p')
            app=create_app(settings,db);app.testing=True
            def client(uid):
                cl=app.test_client()
                with cl.session_transaction() as sess:
                    from session_fixture import authenticate_fixture
                    authenticate_fixture(db,sess,uid)
                return cl
            user=client(u);admin=client(a);anonymous=app.test_client()
            for path in ('/settings','/settings?tab=cameras','/settings/storage','/settings/users','/admin','/cameras/new',f'/cameras/{c}',f'/cameras/{c}/talk-settings'):
                self.assertEqual(user.get(path).status_code,403,path)
            for path in ('/settings','/storage/local','/admin/users/new',f'/admin/users/{a}/active',f'/admin/users/{a}/role',f'/admin/users/{a}/delete',f'/admin/users/{a}/password',f'/admin/users/{a}/edit','/cameras/new',f'/cameras/{c}',f'/cameras/{c}/test',f'/cameras/{c}/delete',f'/cameras/{c}/talk-settings'):
                self.assertEqual(user.post(path,data={'csrf_token':'test'}).status_code,403,path)
            self.assertEqual(anonymous.get('/').status_code,302)
            self.assertIn(b'Shared camera',user.get('/').data)
            self.assertIn(b'Shared camera',admin.get('/').data)
            self.assertEqual(user.get(f'/api/timeline/{c}').status_code,200)
            self.assertEqual(user.post('/profile',data={'csrf_token':'test','language':'th','theme':'dark','quality':'sd','zoom':'6','camera_id':str(c)}).status_code,302)
            self.assertEqual(db.preferences(u)['language'],'th')
            form = dict(csrf_token='test',language='th',theme='dark',quality='sd',zoom='6')
            for sound in ('0','1','bad'):
                response = user.post('/profile',data=dict(form,play_audio=sound))
                self.assertEqual(response.status_code,400 if sound=='bad' else 302)
                self.assertEqual(b'playsinline muted' in user.get('/').data, sound=='0')
                self.assertNotIn(b'playsinline muted',admin.get('/').data)
            self.assertEqual(user.post('/profile/password',data={'csrf_token':'test','current':'user-test-pw','password':'changed-test-pw','confirm':'changed-test-pw'}).status_code,302)
            self.assertEqual(user.get('/profile').status_code,200)
            self.assertEqual(admin.post(f'/admin/users/{u}/active',data={'csrf_token':'test','active':'0','admin_confirm_password':'admin-test-pw'}).status_code,302)
            self.assertEqual(user.get('/').status_code,302)
            self.assertIsNotNone(db.camera_by_id(c))
if __name__=='__main__':unittest.main()
