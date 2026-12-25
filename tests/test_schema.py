"""Public SQLite baseline and atomic update contract."""
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens import db


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.store = db.Database(':memory:')
        self.conn = self.store._conn
        self.addCleanup(self.conn.close)

    def versions(self):
        return [row[0] for row in self.conn.execute('SELECT version FROM schema_version')]

    def test_fresh_and_repeat(self):
        trace = []
        self.conn.set_trace_callback(trace.append)
        self.store.migrate()
        self.store.migrate()
        self.assertEqual(self.versions(), [db.SCHEMA_VERSION])
        self.assertFalse(any(sql.strip().upper().startswith('ALTER TABLE') for sql in trace))
        self.assertFalse(self.store._one("SELECT name FROM sqlite_master WHERE name='user_settings'"))
        self.assertEqual(self.conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
        self.assertEqual(self.conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        for table, fields in {
            'users': {'auth_version'},
            'cameras': {'ptz_inverted', 'inherit_local', 'inherit_tapo'},
            'account_preferences': {'play_audio'},
            'detection_windows': {'epoch', 'episode', 'interruption'},
            'detection_events': {'epoch', 'receipt_mono', 'operation', 'derived', 'point'},
            'integrity_periods': {'camera', 'checkpoint', 'media_resumed'},
            'detection_motion_state': {'due'},
        }.items():
            self.assertLessEqual(fields, {r[1] for r in self.conn.execute(f'PRAGMA table_info({table})')})

    def test_ordered_upgrade_and_rollback(self):
        self.store.migrate()
        uid = self.store.add_user('local', 'admin', 'Admin', 'admin', 'hash')
        version = db.SCHEMA_VERSION

        def first(conn):
            conn.execute('CREATE TABLE example (id INTEGER PRIMARY KEY REFERENCES users(id))')
            conn.execute('INSERT INTO example VALUES (?)', (uid,))

        def second(conn):
            self.assertEqual(self.versions(), [version + 1])
            conn.execute('ALTER TABLE example ADD COLUMN active INTEGER DEFAULT 1')
            conn.execute('DROP INDEX idx_events_ts')

        def fail(conn):
            conn.execute('UPDATE users SET password_hash=NULL')
            raise sqlite3.OperationalError('interrupted')

        with patch.object(db, 'SCHEMA_VERSION', version + 2), patch.dict(
            db.MIGRATIONS, {version + 1: first, version + 2: fail}
        ):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'interrupted'):
                self.store.migrate()
            self.assertEqual(self.versions(), [version])
            self.assertFalse(self.store._one("SELECT name FROM sqlite_master WHERE name='example'"))
            self.assertEqual(self.store.user_by_id(uid)['password_hash'], 'hash')
            db.MIGRATIONS[version + 2] = second
            self.store.migrate()
            self.store.migrate()
            self.assertEqual(self.versions(), [version + 2])
            self.assertFalse(self.store._one("SELECT name FROM sqlite_master WHERE name='idx_events_ts'"))
            self.assertEqual(self.store._one('SELECT * FROM example'), dict(id=uid, active=1))

    def test_unversioned_database_is_untouched(self):
        self.store._run('CREATE TABLE existing (value TEXT)')
        self.store._run("INSERT INTO existing VALUES ('preserve')")
        before = list(self.conn.iterdump())
        with self.assertRaisesRegex(RuntimeError, 'Unversioned'):
            self.store.migrate()
        self.assertEqual(before, list(self.conn.iterdump()))

    def test_unknown_or_ambiguous_schema_is_untouched(self):
        self.store._run('CREATE TABLE schema_version(version INTEGER NOT NULL)')
        for versions in ([], [19], [db.SCHEMA_VERSION + 1], [20, 20]):
            self.store._run('DELETE FROM schema_version')
            for version in versions:
                self.store._run('INSERT INTO schema_version VALUES (?)', (version,))
            with self.assertRaises(RuntimeError):
                self.store.migrate()
            self.assertEqual(self.versions(), versions)
            self.assertFalse(self.store._one("SELECT name FROM sqlite_master WHERE name='users'"))
