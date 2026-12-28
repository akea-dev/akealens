"""Non-destructive database/index migration and required environment key regressions."""
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from akealens.config import Settings, SettingsError
from akealens.db import Database


class OptimizationTests(unittest.TestCase):
    def test_required_keys(self):
        for env in ({}, {'SECRET_KEY': 'test', 'ENCRYPTION_KEY': 'invalid'}):
            with self.assertRaises(SettingsError):
                Settings.from_env(env).validate_for_web()

    def test_additive_indexes_preserve_data(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'tapo.db'
            db = Database(path)
            try:
                # Only the public baseline repairs missing baseline indexes.
                with patch('akealens.db.SCHEMA_VERSION', 20):
                    db.migrate()
                uid = db.add_user('local', 'admin', 'Admin', 'admin', 'hash')
                cid = db.add_camera(uid, 'Cam', '192.168.1.10', 554, 2020, 'stream1', 'u', 'p')
                db.add_event(cid, 'motion', 'old event', ts=1)
                db.add_event(cid, 'motion', 'new event', ts=2)
                db._run('CREATE TABLE legacy_provider (token_enc TEXT)')
                db._run("INSERT INTO legacy_provider VALUES ('encrypted-placeholder')")
                for index in ('idx_events_camera_ts', 'idx_events_ts'):
                    db._run('DROP INDEX ' + index)
                before = db._all('SELECT * FROM cameras'), db.list_users(), db.events_for_camera(cid)
                for _ in range(2):
                    db.migrate()
                legacy_fields = ','.join(before[0][0])
                self.assertEqual(before, (db._all(f'SELECT {legacy_fields} FROM cameras'),
                                          db.list_users(), db.events_for_camera(cid)))
                self.assertFalse(db._all('PRAGMA foreign_key_check'))
                self.assertEqual(db._one('SELECT token_enc FROM legacy_provider')['token_enc'], 'encrypted-placeholder')
                self.assertEqual([e['detail'] for e in db.events_for_camera(cid)], ['new event', 'old event'])
                plan = db._all('EXPLAIN QUERY PLAN SELECT * FROM events WHERE camera_id=? ORDER BY ts DESC,id DESC LIMIT 50',(cid,))
                self.assertIn('idx_events_camera_ts', str(plan))
                plan = db._all('EXPLAIN QUERY PLAN DELETE FROM events WHERE ts < ?', (3,))
                self.assertIn('idx_events_ts', str(plan))
            finally:
                db._conn.close()

if __name__ == '__main__':
    unittest.main()
