"""Real SQLite migration, roles, settings, and archival path/rotation tests."""
import ast
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from akealens.db import Database, SCHEMA
from akealens.config import Settings
from akealens.runtime_settings import RuntimeSettings
from akealens.retention import local_storages, run_local_retention
from akealens.cameras import camera_data_dir
from akealens.crypto import Vault

OLD_SCHEMA = SCHEMA.replace('id INTEGER PRIMARY KEY AUTOINCREMENT,\n    user_id INTEGER NOT NULL, -- legacy archive namespace, NOT an account owner','id INTEGER PRIMARY KEY,\n    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,')

class SharedTests(unittest.TestCase):
    def test_migration(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'tapo.db'
            with sqlite3.connect(p) as c:
                c.executescript(OLD_SCHEMA.split('CREATE TABLE IF NOT EXISTS account_preferences')[0]+'CREATE TABLE schema_version (version INTEGER NOT NULL); INSERT INTO schema_version VALUES (5);')
                c.execute("INSERT INTO users(id,origin,username,display_name,role,password_hash,created_at) VALUES (1,'local','admin','Admin','admin','hash',0),(2,'local','owner','Owner','user','hash2',0)")
                c.execute("INSERT INTO cameras(id,user_id,name,host,port,onvif_port,stream,username_enc,password_enc,enabled,created_at) VALUES (4,2,'Cam','192.168.1.10',554,2020,'stream1','u','p',1,0)")
                c.execute('ALTER TABLE cameras ADD COLUMN ptz_inverted INTEGER NOT NULL DEFAULT 0')
                c.execute('UPDATE cameras SET ptz_inverted=1 WHERE id=4')
                c.execute("INSERT INTO camera_talk VALUES(4,'secret')")
                c.execute("INSERT INTO events(camera_id,ts,kind) VALUES(4,1,'motion')")
                c.execute("INSERT INTO user_settings VALUES(2,0,0)")
            settings=RuntimeSettings(Settings(data_dir=Path(d),local_keep_days=30,local_quota_gb=1),{})
            archive=Path(d)/'videos'/'2'/'camera-4'/'Tapo 2026-12-05';archive.mkdir(parents=True)
            video=archive/'Tapo 2026-12-05 event 09-30-00.mp4';video.write_bytes(b'old recording')
            db=Database(p);db.migrate();db.initialize_shared_limits(settings)
            self.assertEqual((settings.local_keep_days,settings.local_quota_gb),(0,0))
            self.assertTrue(Path(str(p)+'.before-shared-v6').is_file())
            self.assertEqual(db.user_by_id(1)['password_hash'],'hash')
            self.assertEqual(db.camera_for_user(1,4),db.camera_for_user(2,4))
            self.assertEqual(db.camera_by_id(4)['ptz_inverted'],1)
            self.assertEqual(db.talk_secret(4),'secret');self.assertTrue(db.events_for_camera(4))
            self.assertEqual(camera_data_dir(settings,db.camera_by_id(4)),Path(d)/'users'/'2'/'camera-4')
            self.assertFalse(db.delete_camera(2,4))
            db.manage_user(2,active=False);self.assertIsNone(db.camera_for_user(2,4))
            self.assertEqual(len(db.all_enabled_cameras()),1)
            db.manage_user(2,delete=True);self.assertEqual(len(db.all_enabled_cameras()),1)
            self.assertEqual(len(local_storages(settings,db,None,None,{'id':1})),1)
            run_local_retention(settings,db,None,None,datetime(2026,12,5),free_bytes=lambda _:10**12)
            self.assertEqual(video.read_bytes(),b'old recording')
            self.assertFalse(db._all('PRAGMA foreign_key_check'));db.migrate();self.assertEqual(db.talk_secret(4),'secret')
            new=db.add_camera(0,'New','192.168.88.75',554,2020,'stream1','u','p');self.assertGreater(new,4)
            self.assertEqual(len(db.cameras_for_user(1)),2)
    def test_admin_and_preferences(self):
        db=Database(':memory:');db.migrate();a=db.add_user('local','admin','Admin','admin','hash');b=db.add_user('local','user','User','user','hash2')
        for kw in ({'delete':True},{'active':False},{'role':'user'}):
            with self.assertRaises(ValueError):db.manage_user(a,**kw)
        db.save_preferences(a,language='de',theme='light');db.save_preferences(b,language='th',quality='sd');db.save_preferences(b,zoom='6')
        self.assertEqual(db.preferences(a)['language'],'de');self.assertEqual(db.preferences(b)['language'],'th');self.assertEqual(db.preferences(b)['quality'],'sd')
        auth=db.user_by_id(b)['auth_version'];db.change_password(b,'new');self.assertNotEqual(auth,db.user_by_id(b)['auth_version'])
        db.manage_user(b,role='admin');db.manage_user(a,role='user');self.assertEqual(db.user_by_id(a)['role'],'user')
    def test_camera_exclusions_survive_rename_and_prevent_concurrent_last_revocation(self):
        db = Database(':memory:')
        db.migrate()
        admin = db.add_user('local', 'admin', 'Admin', 'admin')
        owner = db.add_user('local', 'owner', 'Owner', 'user')
        first, second = [db.add_camera(0, name, '192.168.1.4', 554, 2020, 'stream1', 'u', 'p')
                         for name in ('First', 'Second')]

        def exclude(camera):
            try:
                return bool(db.update_camera_permissions({(owner, camera): False}))
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(exclude, (first, second))), 1)
        kept = db.cameras_for_user(owner)[0]['id']
        blocked = second if kept == first else first
        db.set_camera_status(blocked, name='Renamed')
        self.assertIsNone(db.camera_for_user(owner, blocked))
        self.assertEqual([r['id'] for r in db.users_losing_last_camera(kept)], [owner])
        db.delete_camera(admin, kept)
        self.assertFalse(db.cameras_for_user(owner))
        new = db.add_camera(0, 'New', '192.168.1.5', 554, 2020, 'stream1', 'u', 'p')
        self.assertEqual([r['id'] for r in db.cameras_for_user(owner)], [new])
        with self.assertRaises(PermissionError):
            db.update_camera_permissions({(admin, new): False})
        db.manage_user(owner, role='admin')
        self.assertFalse(db.permission_rows())
        self.assertEqual(len(db.cameras_for_user(owner)), 2)
        db.manage_user(owner, role='user')
        self.assertIsNotNone(db.camera_for_user(owner, blocked))
        db.update_camera_permissions({(owner, blocked): False})
        db.manage_user(owner, delete=True)
        self.assertFalse(db.permission_rows())

    def test_admin_route_decorators(self):
        root=Path(__file__).resolve().parents[1]/'source'/'akealens'
        for name in ('cameras.py','settings_page.py','storage_page.py','admin.py'):
            for f in ast.walk(ast.parse((root/name).read_text())):
                if not isinstance(f,ast.FunctionDef):continue
                dec=[ast.unparse(d) for d in f.decorator_list]
                if any(d.startswith(('app.get(','app.post(')) for d in dec):self.assertIn('app.admin_required',dec,(name,f.name))
        for f in ast.walk(ast.parse((root/'gateway.py').read_text())):
            if isinstance(f,ast.FunctionDef) and f.name in ('talk_settings','talk_settings_save'):
                self.assertIn('app.admin_required',[ast.unparse(d) for d in f.decorator_list])
if __name__=='__main__':unittest.main()
