"""Public SQLite baseline and atomic update contract."""
import json
import sqlite3
import tempfile
from contextlib import closing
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
        trace.clear()
        self.store.migrate()
        self.assertEqual(self.versions(), [db.SCHEMA_VERSION])
        self.assertFalse(any(sql.strip().upper().startswith('ALTER TABLE') for sql in trace))
        self.assertIn('native_audio', {r[1] for r in self.conn.execute('PRAGMA table_info(camera_recording)')})
        self.assertFalse(self.store._one("SELECT name FROM sqlite_master WHERE name='user_settings'"))
        self.assertEqual(self.conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
        self.assertEqual(self.conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        for table, fields in {
            'users': {'auth_version'},
            'cameras': {'ptz_inverted', 'inherit_local', 'inherit_tapo'},
            'account_preferences': {'play_audio', 'advanced_diagnostics'},
            'camera_roles': {'role', 'name', 'policy'},
            'detection_windows': {'epoch', 'episode', 'interruption'},
            'detection_events': {'epoch', 'receipt_mono', 'operation', 'derived', 'point'},
            'integrity_periods': {'camera', 'checkpoint', 'media_resumed'},
            'detection_motion_state': {'due'},
        }.items():
            self.assertLessEqual(fields, {r[1] for r in self.conn.execute(f'PRAGMA table_info({table})')})

    def test_camera_birth_controls_the_user_default_without_upgrading_implicit_rows(self):
        from akealens.roles import LOCAL_DEFAULT, NEW_CONTROL
        self.store.migrate()
        self.store._run("""INSERT INTO cameras
            (id,user_id,name,host,port,onvif_port,stream,username_enc,password_enc,created_at)
            VALUES (1,0,'Old','localhost',554,2020,'stream1','u','p',0)""")
        new = self.store.add_camera(0, "New", "localhost", 554, 2020, "stream1", "u", "p")
        self.store.migrate()
        self.assertEqual(set(self.store.rights("user", 1)), set(LOCAL_DEFAULT))
        self.assertEqual(set(self.store.rights("user", new)), set(LOCAL_DEFAULT + NEW_CONTROL))
        self.store.save_role("user", "user", {f"local.{new}": ["live"]})
        self.assertEqual(self.store.rights("user", new), ("live",))
        self.store.save_role("user", "user", {})
        self.assertEqual(set(self.store.rights("user", new)), set(LOCAL_DEFAULT + NEW_CONTROL))
        self.assertEqual(set(self.store.rights("user", 1)), set(LOCAL_DEFAULT))

    def test_role_upgrade_preserves_per_account_permissions_and_offline_sites(self):
        with patch.object(db, "SCHEMA_VERSION", 21):
            self.store.migrate()
        admin = self.store.add_user("local", "a", "Admin", "admin")
        visitor = self.store.add_user("local", "v", "Visitor", "user")
        other = self.store.add_user("local", "o", "Other", "user")
        local = self.store.add_camera(0, "West", "localhost", 554, 2020, "stream1", "u", "p")
        self.store._run("INSERT INTO user_camera_exclusions VALUES (?,?)", (visitor, local))
        actor = f"{visitor}@{self.store.user_by_id(visitor)['created_at']}"
        site = "a" * 32
        config = {"out": {site: {"grants": {actor: {"1": ["live", "ptz"]}}}}}
        self.store._run("INSERT INTO application_meta VALUES ('federation_v1',?)", (json.dumps(config),))
        self.store.migrate()
        self.store.migrate()
        self.assertEqual(self.store.user_by_id(admin)["role"], "admin")
        role = self.store.user_by_id(visitor)["role"]
        other_role = self.store.user_by_id(other)["role"]
        self.assertFalse(self.store.rights(role, local))
        self.assertEqual(self.store.rights(role, 1, site), ("live", "ptz"))
        self.assertFalse(self.store.rights(other_role, 1, site))
        self.assertIn("archive", self.store.rights(other_role, local))
        self.assertFalse(self.store.rights(other_role, local + 1))
        self.assertIn("ptz", self.store.rights("user", local + 1))
        self.assertFalse(self.store._one("SELECT 1 FROM sqlite_master WHERE name='user_camera_exclusions'"))
        self.assertFalse(self.store._all("PRAGMA foreign_key_check"))

    def test_beta15_archive_viewers_keep_hide_only_and_exclusions(self):
        with patch.object(db, 'SCHEMA_VERSION', 25):
            self.store.migrate()
        site = 'c' * 32
        role = 'd' * 32
        self.store._run('INSERT INTO camera_roles VALUES (?,?,?)', (role, 'Restricted', json.dumps({
            'local.1': ['archive', 'export'], 'local.2': ['live'], site+'.1': ['archive']})))
        self.store._run("UPDATE camera_roles SET policy=? WHERE role='user'", (json.dumps({
            'local.1': ['archive'], 'local.2': [], site+'.1': ['archive']}),))
        self.store.migrate()
        self.store.migrate()
        self.assertEqual(set(self.store.rights(role, 1)), {'archive', 'export', 'delete'})
        self.assertEqual(set(self.store.rights('user', 1)), {'archive', 'delete'})
        self.assertEqual(self.store.rights(role, 2), ('live',))
        self.assertFalse(self.store.rights('user', 2))
        self.assertFalse(self.store.rights(role, 3))
        self.assertIn('delete', self.store.rights('user', 3))
        self.assertNotIn('purge', self.store.rights('user', 3))
        for name in ('admin', 'user', role):
            self.assertFalse({'delete', 'purge'}.intersection(self.store.rights(name, 1, site)))
        self.assertFalse(self.store._all('PRAGMA foreign_key_check'))
        # A policy edit is fetched at most once, even across cameras.
        trace = []
        self.conn.set_trace_callback(trace.append)
        for _ in range(5):
            self.store.rights('user', 1)
            self.store.rights(role, 2)
            self.store.rights('admin', 1)
        self.assertEqual(trace, [])

    def test_legacy_snapshot_cannot_supply_new_or_remote_delete_permissions(self):
        from akealens.roles import validate_roles
        with patch.object(db, 'SCHEMA_VERSION', 25):
            self.store.migrate()
        self.store._run("UPDATE camera_roles SET policy=? WHERE role='user'", (json.dumps({
            'local.1': ['archive', 'purge']}),))
        with self.assertRaises(ValueError):
            validate_roles(self.conn, 25)
        with self.assertRaises(ValueError):
            self.store.migrate()
        self.assertEqual(self.versions(), [25])
        self.store._run("UPDATE camera_roles SET policy=? WHERE role='user'", (json.dumps({
            'f'*32+'.1': ['archive', 'delete']}),))
        with self.assertRaises(ValueError):
            validate_roles(self.conn, 26)

    def test_malformed_federation_data_rolls_back_role_upgrade(self):
        with patch.object(db, "SCHEMA_VERSION", 23):
            self.store.migrate()
        self.store._run("INSERT INTO application_meta VALUES ('federation_v1','invalid')")
        with self.assertRaises(ValueError):
            self.store.migrate()
        self.assertEqual(self.versions(), [23])
        self.assertFalse(self.store._one("SELECT 1 FROM sqlite_master WHERE name='camera_roles'"))

    def test_failed_write_and_caller_owned_transaction(self):
        for upgrade in (False, True):
            with self.subTest(upgrade=upgrade), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'test.db'
                with closing(db.Database(path)) as store, closing(sqlite3.connect(path)) as reader:
                    conn = store._conn
                    if upgrade:
                        conn.executescript(db.SCHEMA)
                        conn.execute('INSERT INTO schema_version VALUES (20)')
                        conn.commit()
                    store.migrate()
                    store.add_user('local', 'admin', 'Admin', 'admin')
                    with self.assertRaises(sqlite3.IntegrityError):
                        store.add_user('local', 'admin', 'Duplicate', 'user')
                    self.assertFalse(conn.in_transaction)
                    store.add_camera(0, 'First', 'localhost', 554, 2020, 'stream1', 'u', 'p')
                    self.assertEqual(reader.execute('SELECT count(*) FROM cameras').fetchone()[0], 1)
                    conn.execute('BEGIN IMMEDIATE')
                    store.add_user('local', 'second', 'Second', 'user')
                    with self.assertRaises(sqlite3.IntegrityError):
                        store.add_user('local', 'second', 'Duplicate', 'user')
                    self.assertTrue(conn.in_transaction)
                    self.assertEqual(conn.execute('SELECT count(*) FROM users').fetchone()[0], 2)
                    self.assertEqual(reader.execute('SELECT count(*) FROM users').fetchone()[0], 1)
                    conn.rollback()
                    self.assertEqual(conn.execute('SELECT count(*) FROM users').fetchone()[0], 1)

    def test_backup_reference_and_upgrade_from_schema_21(self):
        from akealens.backup import _check_schema
        with patch.object(db, 'SCHEMA_VERSION', 21):
            self.store.migrate()
        cid = self.store.add_camera(0, 'Older', 'localhost', 554, 2020, 'stream1', 'u', 'p')
        self.store._run('INSERT INTO camera_recording VALUES (?,12,45,?)', (cid, 'IsPeople'))
        _check_schema(self.conn, 21)
        self.store.migrate()
        _check_schema(self.conn, db.SCHEMA_VERSION)
        self.assertEqual(self.store.recording_options(cid), dict(motion_pre_seconds=12,
                         motion_post_seconds=45, motion_events='IsPeople'))

    def test_explicit_audio_survives_upgrade_from_schema_22(self):
        with patch.object(db, 'SCHEMA_VERSION', 22):
            self.store.migrate()
        cameras = [self.store.add_camera(0, name, 'localhost', 554, 2020, 'stream1', 'u', 'p')
                   for name in ('Native', 'Default')]
        for cid, choice in zip(cameras, [1, None]):
            self.store._run('INSERT INTO camera_recording VALUES (?,12,45,?,?)', (cid, 'IsPeople', choice))
        self.store.migrate()
        self.assertEqual([self.store.recording_options(cid).get('native_audio') for cid in cameras], [1, None])
        self.store.save_recording_options(cameras[0], {'native_audio': 0})
        self.assertEqual(self.store.recording_options(cameras[0]), dict(motion_pre_seconds=12,
                         motion_post_seconds=45, motion_events='IsPeople', native_audio=0))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_recording_options(cameras[1], {'native_audio': 2})

    def test_beta15_credentials_are_independently_preserved(self):
        from akealens.crypto import Vault
        vault = Vault(Vault.generate_key())
        with patch.object(db, 'SCHEMA_VERSION', 25):
            self.store.migrate()
        self.store._run("INSERT INTO camera_credential_defaults VALUES ('local',?,?)",
                        (vault.encrypt('account'), vault.encrypt('original')))
        self.store._run("INSERT INTO camera_credential_defaults VALUES ('tapo',NULL,?)",
                        (vault.encrypt('speaker'),))
        local = self.store.add_camera(0, 'West', 'localhost', 554, 2020, 'stream1', '', '')
        talk = self.store.add_camera(0, 'East', 'localhost', 554, 2020, 'stream1',
                                     vault.encrypt('other'), vault.encrypt('individual'))
        self.store._run("UPDATE cameras SET inherit_local=1,enabled=1,status='online' WHERE id=?", (local,))
        self.store._run("INSERT INTO camera_talk VALUES (?,?)", (local, vault.encrypt('private')))
        self.store._run("UPDATE cameras SET inherit_tapo=1,status='stopped' WHERE id=?", (talk,))
        self.store.migrate()
        self.store.migrate()
        a, b = self.store.all_cameras()
        self.assertEqual([a['enabled'], b['enabled']], [1, 0])
        self.assertEqual([a['status'], b['status']], ['online', 'stopped'])
        self.assertFalse(a['manually_disabled'] or b['manually_disabled'])
        self.assertEqual([vault.decrypt(c['password_enc']) for c in (a, b)], ['original', 'individual'])
        self.assertEqual([vault.decrypt(self.store.talk_secret(cid)) for cid in (local, talk)], ['private', 'speaker'])
        self.assertEqual([a['inherit_local'], b['inherit_local'], a['inherit_tapo'], b['inherit_tapo']], [1, 0, 0, 1])
        self.assertEqual(self.store.credential_default('local')['name'], 'Default')
        self.assertEqual(self.store.credential_default('tapo')['name'], 'Default')
        self.assertFalse(self.store._all("PRAGMA foreign_key_check"))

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
