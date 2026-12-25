"""Non-destructive database/index migration and ENV cleanup regressions."""
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from akealens.config import Settings, SettingsError
from akealens.crypto import Vault
from akealens.db import Database


class OptimizationTests(unittest.TestCase):
    def test_retired_variables_and_required_keys(self):
        key = Vault.generate_key()
        for flag in ('0', '1', None):
            env = {'SECRET_KEY': 'test', 'ENCRYPTION_KEY': key,
                   'MAX_CAMERAS_PER_USER': 'invalid legacy value', 'LOCAL_LOGIN': '0'}
            if flag is not None:
                env['MULTIUSER'] = flag
            settings = Settings.from_env(env)
            settings.validate_for_web()
            self.assertFalse(hasattr(settings, 'multiuser'))
            self.assertFalse(hasattr(settings, 'max_cameras_per_user'))
        for env in ({}, {'SECRET_KEY': 'test', 'ENCRYPTION_KEY': 'invalid'}):
            with self.assertRaises(SettingsError):
                Settings.from_env(env).validate_for_web()

    def test_additive_indexes_preserve_data(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'tapo.db'
            db = Database(path)
            try:
                db.migrate()
                uid = db.add_user('local', 'admin', 'Admin', 'admin', 'hash')
                cid = db.add_camera(uid, 'Cam', '192.168.1.10', 554, 2020, 'stream1', 'u', 'p')
                db.add_event(cid, 'motion', 'old event', ts=1)
                db.add_event(cid, 'motion', 'new event', ts=2)
                db._run('CREATE TABLE legacy_provider (token_enc TEXT)')
                db._run("INSERT INTO legacy_provider VALUES ('encrypted-placeholder')")
                for index in ('idx_events_camera_ts', 'idx_events_ts'):
                    db._run('DROP INDEX ' + index)
                before = db.all_cameras(), db.list_users(), db.events_for_camera(cid)
                for _ in range(2):
                    db.migrate()
                self.assertEqual(before, (db.all_cameras(), db.list_users(), db.events_for_camera(cid)))
                self.assertFalse(db._all('PRAGMA foreign_key_check'))
                self.assertEqual(db._one('SELECT token_enc FROM legacy_provider')['token_enc'], 'encrypted-placeholder')
                self.assertEqual([e['detail'] for e in db.events_for_camera(cid)], ['new event', 'old event'])
                plan = db._all('EXPLAIN QUERY PLAN SELECT * FROM events WHERE camera_id=? ORDER BY ts DESC,id DESC LIMIT 50',(cid,))
                self.assertIn('idx_events_camera_ts', str(plan))
                plan = db._all('EXPLAIN QUERY PLAN DELETE FROM events WHERE ts < ?', (3,))
                self.assertIn('idx_events_ts', str(plan))
            finally:
                db._conn.close()

    def test_env_cleanup_with_backup(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'akealens.env'
            keep = '# sample\nSECRET_KEY=fake\nENCRYPTION_KEY=fake\nDATA_DIR=/data\nMOTION_POST_SECONDS=5\nCUSTOM_VALUE=keep\n'
            original = keep + 'MULTIUSER=1\nLOCAL_LOGIN=1\nMOTION_EXTEND_WITHIN=30\nMAX_CAMERAS_PER_USER=9\nSTORAGE=local\n'
            path.write_text(original)
            subprocess.run(['bash', str(ROOT/'tests/fixtures/cleanup-env.sh'), str(path)], check=True, capture_output=True)
            self.assertEqual(path.read_text(), keep)
            backups = list(Path(d).glob('*.before-cleanup.*'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), original)
            self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
            path.write_text('MULTIUSER=1\n')
            result = subprocess.run(['bash', str(ROOT/'tests/fixtures/cleanup-env.sh'), str(path)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_text(), 'MULTIUSER=1\n')

if __name__ == '__main__':
    unittest.main()
