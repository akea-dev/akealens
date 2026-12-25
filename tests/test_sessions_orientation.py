"""Session expiry/revocation and orientation; real SQLite and optional real Flask HTTP."""
import hashlib
import importlib.util
import secrets
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.db import Database, SCHEMA_VERSION, SCHEMA
from akealens.ptz import oriented_direction, DIRECTIONS


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Sessions(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:'); self.db.migrate()
        self.addCleanup(self.db._conn.close)
        self.uid = self.db.add_user('local','test','Test','admin','hash')
        self.other = self.db.add_user('local','other','Other','user','hash')
        self.now = 1000000

    def issue(self, uid=None, remember=True):
        uid = uid or self.uid
        sid, token = secrets.token_hex(16), secrets.token_urlsafe(32)
        self.db.create_login_session(self.db.user_by_id(uid),digest(token),sid,remember,'test browser',self.now)
        return sid, token

    def authenticate(self,pair,when=None):
        return self.db.authenticate_session(pair[0],digest(pair[1]),self.now if when is None else when)

    def test_expiry_hash_and_activity(self):
        persistent = self.issue(); normal = self.issue(remember=False)
        row = self.db._one('SELECT * FROM login_sessions WHERE id=?',(persistent[0],))
        self.assertEqual(row['token_hash'],digest(persistent[1]));self.assertNotIn(persistent[1],str(row))
        self.assertIsNone(self.authenticate((persistent[0],'wrong')))
        self.assertTrue(self.authenticate(persistent,self.now+30*86400-1)[1]);self.assertIsNone(self.authenticate(persistent,self.now+30*86400))
        self.assertFalse(self.authenticate(normal,self.now+86400-1)[1]);self.assertIsNone(self.authenticate(normal,self.now+86400))
        self.assertEqual(self.db._one('SELECT expires FROM login_sessions WHERE id=?',(persistent[0],))['expires'],self.now+30*86400)

    def test_revoke_user_scope_password_role_and_deactivation(self):
        a,b,c=self.issue(),self.issue(),self.issue(self.other)
        self.db.revoke_login_session(self.other,a[0]); self.assertTrue(self.authenticate(a))
        self.db.revoke_login_sessions(self.uid,except_id=a[0]); self.assertIsNone(self.authenticate(b));self.assertTrue(self.authenticate(a));self.assertTrue(self.authenticate(c))
        self.db.change_password(self.uid,'new'); self.assertIsNone(self.authenticate(a))
        self.db.manage_user(self.other,role='admin');self.assertIsNone(self.authenticate(c))
        c=self.issue(self.other);self.db.manage_user(self.other,active=False);self.assertIsNone(self.authenticate(c))
        self.db.manage_user(self.other,active=True);self.assertIsNone(self.authenticate(c))
        a=self.issue();self.db.revoke_login_sessions(self.uid);self.assertIsNone(self.authenticate(a))

    def test_v6_migration_and_orientation(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'old.db'
            before=SCHEMA.split('CREATE TABLE IF NOT EXISTS login_sessions (')[0]+'CREATE TABLE IF NOT EXISTS application_meta'+SCHEMA.split('CREATE TABLE IF NOT EXISTS application_meta',1)[1]
            with sqlite3.connect(path) as conn:
                conn.executescript(before)
                conn.execute('INSERT INTO schema_version VALUES(6)')
                conn.execute("INSERT INTO cameras(id,user_id,name,host,port,onvif_port,stream,username_enc,password_enc,enabled,created_at) VALUES(1,7,'cam','camera',554,2020,'stream1','u','p',1,0)")
            db=Database(path);self.addCleanup(db._conn.close);db.migrate();db.migrate()
            self.assertEqual(db._one('SELECT version FROM schema_version')['version'],SCHEMA_VERSION)
            cam=db.camera_by_id(1);self.assertEqual((cam['ptz_inverted'],cam['enabled'],cam['user_id']),(0,1,7))
            db.set_camera_status(1,ptz_inverted=1);self.assertEqual(db.camera_by_id(1)['enabled'],1)
            for direction in DIRECTIONS:
                self.assertEqual(oriented_direction(direction),direction)
                self.assertEqual(DIRECTIONS[oriented_direction(direction,True)],tuple(-v for v in DIRECTIONS[direction]))


@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask not installed')
class SessionHTTP(unittest.TestCase):
    def test_login_cookie_revoke_and_orientation(self):
        from akealens.app import create_app
        from akealens.config import Settings
        from akealens.crypto import Vault
        from akealens.auth_local import hash_password
        with tempfile.TemporaryDirectory() as d:
            db=Database(Path(d)/'tapo.db');self.addCleanup(db._conn.close);db.migrate()
            uid=db.add_user('local','test','Test','admin',hash_password('test-password'))
            cid=db.add_camera(0,'camera','192.168.1.1',554,2020,'stream1','u','p');db.set_camera_status(cid,enabled=1)
            settings=Settings(data_dir=Path(d),secret_key='test-only',encryption_key=Vault.generate_key(),public_url='https://nvr.test')
            app=create_app(settings,db);app.testing=True;url='https://nvr.test'
            def csrf(client):
                with client.session_transaction(base_url=url) as sess:return sess['csrf']
            def login(remember):
                client=app.test_client();page=client.get('/login',base_url=url)
                self.assertIn(b'name="remember"',page.data)
                response=client.post('/login',base_url=url,data={'username':'test','password':'test-password','remember':str(int(remember)),'csrf_token':csrf(client)})
                self.assertEqual(response.status_code,302)
                cookie=next(c for c in response.headers.getlist('Set-Cookie') if c.startswith('session='))
                for flag in ('HttpOnly','Secure','SameSite=Lax'):self.assertIn(flag,cookie)
                self.assertEqual('Expires=' in cookie,remember)
                self.assertEqual(client.get('/profile',base_url=url).status_code,200)
                return client
            a,b=login(True),login(False)
            with b.session_transaction(base_url=url) as sess:sid=sess['sid']
            self.assertEqual(a.post(f'/cameras/{cid}/orientation',base_url=url,data={'ptz_inverted':'1','csrf_token':csrf(a)}).status_code,302)
            self.assertEqual((db.camera_by_id(cid)['ptz_inverted'],db.camera_by_id(cid)['enabled']),(1,1))
            self.assertEqual(a.post('/profile/sessions/revoke',base_url=url,data={'sid':sid}).status_code,400)
            self.assertEqual(a.post('/profile/sessions/revoke',base_url=url,data={'sid':sid,'csrf_token':csrf(a)}).status_code,302)
            self.assertEqual(b.get('/profile',base_url=url).status_code,302)
            # Simulate restart with the same DB and secret: persistent cookie remains valid.
            restarted=create_app(settings,db);c=restarted.test_client();c.set_cookie('session',a.get_cookie('session',domain='nvr.test').value,domain='nvr.test')
            self.assertEqual(c.get('/profile',base_url=url).status_code,200)
            self.assertEqual(a.post('/logout',base_url=url,data={'csrf_token':csrf(a)}).status_code,302)
            self.assertEqual(c.get('/profile',base_url=url).status_code,302)

if __name__=='__main__':unittest.main()
