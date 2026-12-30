"""End-to-end configuration snapshots, failure recovery and archive boundaries."""
from contextlib import closing
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
import json
import secrets
import sqlite3
import threading
import time
import zipfile

from akealens import backup as bk, backup_restore as restore
from akealens.auth_local import hash_password
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database, SCHEMA_VERSION
from akealens.runtime_settings import RuntimeSettings
from akealens.startup import installation_keys
from timeline_metadata import receipt, receipt_path


class BackupTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.src = self.make_site("source")
        self.dst = self.make_site("destination")
        db = Database(self.src.data_dir / bk.DB)
        vault = Vault(self.src.encryption_key)
        self.cid = db.add_camera(0, "Test", "example.test", 554, 2020, "stream1",
                                 vault.encrypt("testuser"), vault.encrypt("testpassword"))
        self.uid = db.add_user("local", "user", "user", "user", hash_password("labpass123"))
        db.save_preferences(self.uid, theme="dark")
        db.set_talk_secret(self.cid, vault.encrypt("talk"))
        db._run("INSERT INTO application_meta VALUES ('federation_v1','not-exported')")
        db._run("INSERT INTO login_sessions VALUES ('session','old-token',?,'auth',1,1,99,1,'phone')", (self.uid,))
        db.close()
        self.token = secrets.token_hex(16)
        self.archive = self.base / "test.akeabackup"

    def make_site(self, name):
        s = installation_keys(Settings(data_dir=self.base / name, disk_min_free_gb=0))
        db = Database(s.data_dir / bk.DB)
        db.migrate()
        db.add_user("local", "owner", "Admin", "admin", hash_password("secure-test"))
        db.close()
        return RuntimeSettings(s, {})

    def make_backup(self, pwd=""):
        manifest = bk.create_backup(self.src, self.archive, pwd)
        self.assertEqual(manifest["schema"], SCHEMA_VERSION)
        self.assertEqual(manifest["cameras"], 1)
        self.assertEqual(manifest["users"], 2)
        with self.archive.open("rb") as stream:
            self.assertEqual(bk.is_encrypted(stream), bool(pwd))
            self.assertEqual(stream.tell(), 0)
        return manifest

    def validate(self, pwd=""):
        with self.archive.open("rb") as stream:
            return bk.validate_backup(self.dst, stream, pwd, self.token)

    def restore(self):
        bk.queue_restore(self.dst, self.token)
        restore.finish_shutdown(self.dst, True)
        raw = Settings(data_dir=self.dst.data_dir, disk_min_free_gb=0, storage_local_root=self.dst.storage_local_root)
        restore.begin_startup(raw)
        self.assertTrue(bk.review_required(raw))
        restore.commit_startup(raw)
        self.dst = RuntimeSettings(installation_keys(raw), {})

    def test_legacy_ram_limit_removed_from_backup_without_changing_live_preferences(self):
        import json
        self.src.save({"motion_pre_seconds": 17, "ram_buffer_enabled": False})
        settings = json.loads(self.src.path.read_text())
        settings["values"]["ram_buffer_mib"] = 400
        self.src.path.write_text(json.dumps(settings))
        self.make_backup("lab")
        self.validate("lab")
        self.restore()
        self.assertFalse(self.dst.ram_buffer_enabled)
        self.assertEqual(self.dst.motion_pre_seconds, 17)
        self.assertNotIn("ram_buffer_mib", self.dst.path.read_text())
        self.assertIn("ram_buffer_mib", self.src.path.read_text())

    def test_encrypted_fresh_host_and_settings(self):
        self.src.save({"motion_pre_seconds": 17})
        before = self.make_backup("x")
        raw = self.archive.read_bytes()
        self.assertNotIn(self.src.secret_key.encode(), raw)
        self.assertNotIn(self.src.encryption_key.encode(), raw)
        for password in ("", "bad"):
            self.assertRaisesRegex(bk.BackupError, "backup_wrong_key", self.validate, password)
        self.archive.write_bytes(raw[:-10] + bytes([raw[-10] ^ 1]) + raw[-9:])
        self.assertRaisesRegex(bk.BackupError, "backup_wrong_key", self.validate, "x")
        self.archive.write_bytes(raw)
        self.assertEqual(self.validate("x"), before)
        self.restore()
        self.assertEqual(self.dst.motion_pre_seconds, 17)
        self.assertEqual(self.dst.encryption_key, self.src.encryption_key)
        db = Database(self.dst.data_dir / bk.DB)
        self.assertEqual(db.preferences(self.uid)["theme"], "dark")
        self.assertEqual(Vault(self.dst.encryption_key).decrypt(db.camera_by_id(self.cid)["password_enc"]), "testpassword")
        self.assertEqual(Vault(self.dst.encryption_key).decrypt(db.talk_secret(self.cid)), "talk")
        self.assertIsNone(db._one("SELECT 1 FROM login_sessions"))
        self.assertIsNone(db._one("SELECT 1 FROM application_meta WHERE key='federation_v1'"))
        db.close()
        bk.finish_review(self.dst)
        self.assertFalse(bk.review_required(self.dst))

    def test_inherited_camera_credentials(self):
        db = Database(self.src.data_dir / bk.DB)
        vault = Vault(self.src.encryption_key)
        db.change_credential_default("local", vault.encrypt("usr"), vault.encrypt("pw"), None, set())
        db.add_camera(0, "Inherited", "other.test", 554, 2020, "stream1", "", "", inherit_local=True)
        db._run("INSERT INTO application_meta VALUES ('home_assistant_v1', 'not-exported')")
        db.close()
        self.assertEqual(bk.create_backup(self.src, self.archive, "")["cameras"], 2)
        self.validate()
        self.restore()
        db = Database(self.dst.data_dir / bk.DB)
        self.assertIsNone(db._one("SELECT 1 FROM application_meta WHERE key='home_assistant_v1'"))
        self.assertEqual(vault.decrypt(db.credential_default("local")["password_enc"]), "pw")
        db.close()

    def test_profiles_and_manual_deactivation_survive_encrypted_restore(self):
        vault = Vault(self.src.encryption_key)
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            db.change_credential_default('local', None, None, self.cid, set())
            db.edit_profile('tapo', 'save', None, set(), vault,
                            name='Talk', password_enc=vault.encrypt('speaker-secret'))
            pid = next(iter(db.profiles('tapo')))
            cid = db.add_camera(0, 'Linked', 'other.test', 554, 2020, 'stream1', '', '',
                                inherit_local=True, tapo_profile=pid)
            db.set_camera_status(cid, enabled=1)
            db.set_camera_status(self.cid, enabled=1)
            db.deactivate(cid)
        self.assertEqual(bk.create_backup(self.src, self.archive, 'secure')['cameras'], 2)
        self.validate('secure')
        self.restore()
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            camera = db.camera_by_id(cid)
            self.assertTrue(camera['manually_disabled'])
            self.assertFalse(camera['enabled'])
            self.assertTrue(camera['inherit_local'])
            self.assertFalse(camera['inherit_tapo'])
            self.assertEqual(camera['tapo_profile'], pid)
            self.assertEqual(vault.decrypt(camera['password_enc']), 'testpassword')
            self.assertEqual(vault.decrypt(db.talk_secret(cid)), 'speaker-secret')
            self.assertTrue(db.camera_by_id(self.cid)['enabled'])
            self.assertEqual(vault.decrypt(db.talk_secret(self.cid)), 'talk')
            self.assertFalse(db._all('PRAGMA foreign_key_check'))

    def test_upgraded_public_and_legacy_schema_round_trip(self):
        # Recreate Beta 7's ALTER TABLE layout and older renamed cameras.
        # Keep the fixture independent of access to a Git working tree.
        from akealens.db import SCHEMA
        from akealens.auth_local import verify_password

        additions = {
            "cameras": ("ptz_inverted INTEGER NOT NULL DEFAULT 0",
                        "inherit_local INTEGER NOT NULL DEFAULT 0", "inherit_tapo INTEGER NOT NULL DEFAULT 0"),
            "account_preferences": ("play_audio INTEGER NOT NULL DEFAULT 1",),
            "detection_windows": ("epoch INTEGER", "episode INTEGER", "interruption INTEGER"),
            "detection_motion_state": ("due REAL",),
            "detection_events": ("epoch INTEGER", "receipt_mono REAL", "operation TEXT",
                                 "derived INTEGER NOT NULL DEFAULT 1", "point INTEGER NOT NULL DEFAULT 0"),
            "integrity_periods": ("camera INTEGER", "checkpoint INTEGER", "media_resumed REAL"),
        }
        settings = installation_keys(Settings(data_dir=self.base / "legacy", disk_min_free_gb=0))
        self.src = RuntimeSettings(settings, {})
        vault = Vault(self.src.encryption_key)
        old_password = "long-standing-passphrase"
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            for table, columns in additions.items():
                statement = SCHEMA.split(f"CREATE TABLE IF NOT EXISTS {table} (")[1].split(");")[0]
                original = statement.split(columns[0])[0].rstrip().removesuffix(",")
                name = '"cameras"' if table == "cameras" else table
                db._run(f"CREATE TABLE {name} ({original}\n)")
                for column in columns:
                    db._run(f"ALTER TABLE {table} ADD COLUMN {column}")
            db._conn.executescript(SCHEMA)
            db._run("INSERT INTO schema_version VALUES (20)")
            db._run("CREATE TABLE user_settings (user_id INTEGER PRIMARY KEY REFERENCES users(id) "
                    "ON DELETE CASCADE, local_keep_days INTEGER, local_quota_gb REAL)")
            uid = db.add_user("local", "owner", "Admin", "admin", hash_password(old_password))
            db._run("INSERT INTO user_settings VALUES (?,90,10)", (uid,))
            cid = db.add_camera(uid, "Camera", "old.test", 554, 2020, "stream1",
                                vault.encrypt("legacy-user"), vault.encrypt("legacy-password"))
            db._run("INSERT INTO camera_talk VALUES (?,?)", (cid, vault.encrypt("legacy-talk")))
            retired = ("quota", "storage_configs", "storage_sources", "youtube_links")
            for name in retired:
                db._run(f"CREATE TABLE {name} (token TEXT)")
                db._run(f"INSERT INTO {name} VALUES ('obsolete-secret')")
            for key in ("federation_v1", "home_assistant_v1"):
                value = '{"out":{},"in":{},"marker":"live-grant"}' if key == "federation_v1" else "live-grant"
                db._run("INSERT INTO application_meta VALUES (?,?)", (key, value))
            db.migrate()
            db.initialize_shared_limits(self.src)
            db.save_recording_options(cid, {"motion_events": "Continuous", "native_audio": 1})
            bk.create_backup(self.src, self.archive, "x")
            self.assertEqual(db._one("SELECT token FROM storage_configs")["token"], "obsolete-secret")
            self.assertEqual(db._one("SELECT value FROM application_meta WHERE key='home_assistant_v1'")["value"],
                             "live-grant")
        self.validate("x")
        staged = (bk._stage(self.dst, self.token) / bk.DB).read_bytes()
        for marker in (b"obsolete-secret", b"live-grant"):
            self.assertNotIn(marker, staged)
        self.restore()
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            self.assertTrue(verify_password(old_password, db.user_by_id(uid)["password_hash"]))
            self.assertEqual(db._one("SELECT local_keep_days FROM user_settings")["local_keep_days"], 90)
            vault = Vault(self.dst.encryption_key)
            self.assertEqual(vault.decrypt(db.camera_by_id(cid)["password_enc"]), "legacy-password")
            self.assertEqual(vault.decrypt(db.talk_secret(cid)), "legacy-talk")
            self.assertEqual(db.recording_options(cid), {"motion_events": "Continuous", "native_audio": 1})
            self.assertEqual(db._one("PRAGMA quick_check")["quick_check"], "ok")

    def test_backup_import_starts_at_beta_15(self):
        from akealens.db import BASE_VERSION, MIGRATIONS, SCHEMA

        # Use actual earlier table layouts. Editing just schema_version would
        # also fail the schema comparison, masking a missing version guard.
        vault = Vault(self.src.encryption_key)
        path = self.base / "previous.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(SCHEMA)
            for step in range(BASE_VERSION + 1, 25):
                MIGRATIONS[step](conn)
            conn.execute("INSERT INTO schema_version VALUES (24)")
        with closing(Database(path)) as db:
            db.add_user('local', 'owner', 'Owner', 'admin', hash_password('secure-test'))
            db.add_user('local', 'viewer', 'Viewer', 'user', hash_password('viewer-test'))
            db.save_role('user', 'user', {'local.1': ['archive']})
            db._run("INSERT INTO camera_credential_defaults VALUES ('local',?,?)",
                    (vault.encrypt('local'), vault.encrypt('inherited')))
            db._run("""INSERT INTO cameras
                       (user_id,name,host,port,onvif_port,stream,username_enc,password_enc,created_at,inherit_local)
                       VALUES (0,'First','example.test',554,2020,'stream1','','',1,1)""")
        with self.assertRaisesRegex(bk.BackupError, 'backup_incompatible'):
            bk._check_db(path, vault, imported=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            MIGRATIONS[25](conn)
            conn.execute("UPDATE schema_version SET version=25")
        path.replace(self.src.data_dir / bk.DB)
        self.assertEqual(bk.create_backup(self.src, self.archive, "test")["schema"], 25)
        self.assertEqual(self.validate("test")["schema"], 25)
        self.restore()
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            self.assertEqual(db._one('SELECT version FROM schema_version')['version'], SCHEMA_VERSION)
            self.assertEqual(set(db.rights('user', 1)), {'archive', 'delete'})
            self.assertEqual(vault.decrypt(db.camera_by_id(1)['password_enc']), 'inherited')

    def test_plain_no_reusable_schedule_secret(self):
        vault = Vault(self.src.encryption_key)
        cred = vault.encrypt(json.dumps(dict(user="name", password="smb")))
        password = vault.encrypt("scheduled-password")
        opts = dict(host="nas", share="test", folder="sub", clock="03:00", frequency="daily", weekday=0,
                    enabled=True, keep=14, require_encryption=True, encrypted=True, secret=cred,
                    revision=secrets.token_hex(16), protected=password)
        (self.src.data_dir / bk.SCHEDULE).write_text(json.dumps(opts))
        self.make_backup()
        self.validate()
        root = bk._stage(self.dst, self.token)
        self.assertFalse((root / bk.APP).exists())
        for path in root.iterdir():
            self.assertNotIn(password.encode(), path.read_bytes())
            self.assertNotIn(b"not-exported", path.read_bytes())
            self.assertNotIn(b"old-token", path.read_bytes())
        self.restore()
        saved = json.loads((self.dst.data_dir / bk.SCHEDULE).read_bytes())
        self.assertEqual(saved["secret"], cred)
        self.assertNotIn("protected", saved)
        self.assertFalse(saved["enabled"])

    def test_never_publish_on_encryption_failure(self):
        with mock.patch.object(bk, "_key", side_effect=RuntimeError):
            self.assertRaises(bk.BackupError, self.make_backup, "a")
        self.assertFalse(self.archive.exists())

    def test_current_role_limits_survive_restore(self):
        self.make_backup()
        self.dst = self.src
        site = "a" * 32
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            db.save_role("user", "user", {"local.1": ["archive"], site + ".2": ["live"]})
        self.validate()
        self.restore()
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            role = db.user_by_id(self.uid)["role"]
            self.assertEqual(db.rights(role, self.cid), ("archive",))
            self.assertEqual(db.rights(role, 2, site), ("live",))
            self.assertFalse(db.rights(role, 3, site))
            self.assertNotIn(role, ("admin", "user"))

    def test_saved_purge_grant_cannot_override_newer_restriction(self):
        self.dst = self.src
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            db.save_role("user", "user", {"local.1": ["archive", "purge", "delete"]})
        self.make_backup()
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            db.save_role("user", "user", {"local.1": ["archive", "delete"]})
        self.validate()
        self.restore()
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            role = db.user_by_id(self.uid)["role"]
            self.assertEqual(set(db.rights(role, self.cid)), {"archive", "delete"})

    def test_control_default_survives_backup_without_expanding_existing_movement_only(self):
        from akealens.roles import LOCAL_DEFAULT, NEW_CONTROL
        self.make_backup()
        self.validate()
        self.restore()
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            self.assertEqual(set(db.rights("user", self.cid)), set(LOCAL_DEFAULT + NEW_CONTROL))

    def test_partial_ptz_and_playback_only_survive_restore(self):
        self.dst = self.src
        site = "a" * 32
        policy = {"local.1": ["live", "ptz_manage", "archive"], site + ".1": ["live", "ptz_recall"]}
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            db.save_role("user", "user", policy)
        self.make_backup()
        self.validate()
        self.restore()
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            role = db.user_by_id(self.uid)["role"]
            self.assertEqual(set(db.rights(role, self.cid)), set(policy["local.1"]))
            self.assertEqual(set(db.rights(role, 1, site)), set(policy[site + ".1"]))

    def test_existing_restrictions_and_newer_recordings_survive(self):
        self.make_backup()
        self.dst = self.src
        (self.dst.data_dir / bk.APP).write_text('{"version":1,"values":{"motion_pre_seconds":15}}')
        media = Path(self.dst.local_root) / "0/camera-1/Tapo 2026-12-26/clip.mp4"
        media.parent.mkdir(parents=True)
        media.write_bytes(b"newer video")
        db = Database(self.dst.data_dir / bk.DB)
        db._run("INSERT INTO recording_deletions VALUES (?,?,?,0,1,NULL)", (self.cid,str(media),"marker"))
        db.save_role("user", "user", {f"local.{self.cid}": []})
        db.close()
        self.validate()
        self.restore()
        self.assertFalse((self.dst.data_dir / bk.APP).exists())
        self.assertEqual(media.read_bytes(), b"newer video")
        db = Database(self.dst.data_dir / bk.DB)
        self.assertIsNotNone(db._one("SELECT 1 FROM recording_deletions"))
        self.assertIsNone(db.camera_for_user(self.uid, self.cid))
        db.close()
        bk.finish_review(self.dst)
        self.assertEqual(media.read_bytes(), b"newer video")

    def test_restore_requires_clean_drain_and_stops_nas(self):
        from akealens.nas import NetworkArchive

        self.make_backup()
        self.validate()
        bk.queue_restore(self.dst, self.token)
        restore.finish_shutdown(self.dst, False)
        raw = Settings(data_dir=self.dst.data_dir, disk_min_free_gb=0)
        restore.begin_startup(raw)
        self.assertFalse(bk.review_required(raw))
        self.assertEqual(installation_keys(raw).secret_key, self.dst.secret_key)
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            nas = NetworkArchive(dict(db=db, settings=self.dst, vault=Vault(self.dst.encryption_key),
                                      archive_lifecycle_lock=threading.RLock()))
            nas.config = dict(mode="primary")
            waiting, release = threading.Event(), threading.Event()

            def in_flight():
                waiting.set()
                release.wait(5)
                return True

            with mock.patch.object(nas, "step", side_effect=in_flight):
                nas.start()
                self.assertTrue(waiting.wait(2))
                worker = nas.stop_for_restore()
                self.assertTrue(worker.is_alive())
                release.set()
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertIsNone(nas.worker)

    def test_rollback_after_power_loss_before_commit(self):
        self.make_backup()
        self.validate()
        old = self.dst
        bk.queue_restore(self.dst, self.token)
        restore.finish_shutdown(self.dst, True)
        raw = Settings(data_dir=self.dst.data_dir, disk_min_free_gb=0)
        restore.begin_startup(raw)
        self.assertTrue(bk.review_required(raw))
        restore.begin_startup(raw)
        self.assertFalse(bk.review_required(raw))
        self.assertEqual(installation_keys(raw).secret_key, old.secret_key)
        db = Database(raw.data_dir / bk.DB)
        self.assertEqual(db.all_cameras(), [])
        db.close()

    def test_replace_failure_restores_keys_and_database(self):
        self.src.save({"motion_pre_seconds": 20})
        self.make_backup()
        self.validate()
        bk.queue_restore(self.dst, self.token)
        restore.finish_shutdown(self.dst, True)
        copy = restore._copy_file

        def fail(source, dest):
            if source.parent.name == restore.PENDING and dest.name == bk.APP:
                raise OSError("simulated write failure")
            return copy(source, dest)

        with mock.patch.object(restore, "_copy_file", fail):
            restore.begin_startup(Settings(data_dir=self.dst.data_dir, disk_min_free_gb=0))
        self.assertFalse(bk.review_required(self.dst))
        self.assertEqual(installation_keys(Settings(data_dir=self.dst.data_dir)).secret_key, self.dst.secret_key)
        db = Database(self.dst.data_dir / bk.DB)
        self.assertEqual(db.all_cameras(), [])
        db.close()

    def test_concurrent_writes(self):
        db = Database(self.src.data_dir / bk.DB)
        started = threading.Event()
        stop = threading.Event()

        def writer():
            while not stop.wait(.003):
                db._run("INSERT INTO events(camera_id,ts,kind) VALUES (?,?,'write')", (self.cid, time.time()))
                started.set()

        task = threading.Thread(target=writer)
        task.start()
        try:
            self.assertTrue(started.wait(2))
            self.make_backup()
            self.validate()
        finally:
            stop.set()
            task.join()
            db.close()

    def test_reject_unsafe_member_wrong_key_and_tampered_preview(self):
        self.make_backup()
        raw = self.archive.read_bytes()
        (self.dst.data_dir / "installation.key").unlink()
        self.assertRaisesRegex(bk.BackupError, "backup_wrong_key", self.validate)
        (self.dst.data_dir / "installation.key").write_text(self.dst.secret_key + "\n" + self.dst.encryption_key + "\n")
        with zipfile.ZipFile(self.archive, "a") as z:
            z.writestr("../unexpected", b"data")
        self.assertRaises(bk.BackupError, self.validate)
        self.assertFalse((self.dst.data_dir / "unexpected").exists())
        self.archive.write_bytes(raw)
        self.validate()
        (bk._stage(self.dst, self.token) / bk.DB).write_bytes(b"damaged")
        self.assertRaises(bk.BackupError, bk.queue_restore, self.dst, self.token)

    def test_reject_existing_different_camera_and_unsafe_paths(self):
        self.make_backup()
        db = Database(self.dst.data_dir / bk.DB)
        db.add_camera(0, "Other", "other.test", 554, 2020, "stream1", "unused", "unused")
        db.close()
        path = Path(self.dst.local_root) / "0" / "camera-1"
        path.mkdir(parents=True)
        clip = path / "new.mp4"
        clip.write_bytes(b"newer")
        self.assertRaisesRegex(bk.BackupError, "backup_incompatible", self.validate)
        self.assertEqual(clip.read_bytes(), b"newer")
        self.assertFalse((self.dst.data_dir / restore.PENDING).exists())

    def test_bad_archive(self):
        for blob in (b"AKEABK1", b"AKEABK1\x02", b"AKEABK1\0not a zip", b"AKEABK1\1" + bytes(64)):
            with self.assertRaises(bk.BackupError):
                bk.validate_backup(self.dst, BytesIO(blob), "x", self.token)

    def test_invalid_manifest_settings_and_database_never_applied(self):
        import hashlib

        self.src.save({"motion_pre_seconds": 25})
        vault = Vault(self.src.encryption_key)
        with closing(Database(self.src.data_dir / bk.DB)) as db:
            db.change_credential_default('local', vault.encrypt('local'), vault.encrypt('test'), None, set())
            db.change_credential_default('tapo', None, vault.encrypt('talk'), None, set())
        self.make_backup()
        with zipfile.ZipFile(self.archive) as z:
            original = {key: z.read(key) for key in z.namelist()}
        for change in ("manifest", "settings", "version", "table", "camera", "trigger", "missing", "builtin",
                       "role", "policy", "dependency", "duplicate", "peer_delete", "purge_without_archive",
                       "missing_hash", "empty_hash", "malformed_hash", "wrong_kind", "stale_local", "stale_talk"):
            with self.subTest(change=change):
                files = original.copy()
                manifest = json.loads(original[bk.MANIFEST])
                if change == "manifest":
                    manifest["format"] = 2
                elif change == "settings":
                    files[bk.APP] = bk._json(dict(version=1, values={"motion_pre_seconds": -1}))
                else:
                    dest = self.base / "altered.db"
                    dest.write_bytes(files[bk.DB])
                    sql = {
                        "version": "UPDATE schema_version SET version=99999",
                        "table": "CREATE TABLE unexpected (n INTEGER)",
                        "camera": "INSERT INTO camera_recording(camera_id, motion_post_seconds) VALUES (1,-9)",
                        "missing": "DELETE FROM camera_roles WHERE role='user'",
                        "builtin": "UPDATE camera_roles SET name='Guest' WHERE role='admin'",
                        "role": "UPDATE users SET role='unknown' WHERE role='user'",
                        "missing_hash": "UPDATE users SET password_hash=NULL WHERE role='user'",
                        "empty_hash": "UPDATE users SET password_hash='' WHERE role='admin'",
                        "malformed_hash": "UPDATE users SET password_hash='invalid' WHERE role='admin'",
                        "wrong_kind": """UPDATE cameras SET username_enc='', password_enc='',
                                         local_profile=(SELECT id FROM credential_profiles WHERE kind='tapo')""",
                        "stale_local": "UPDATE cameras SET inherit_local=1",
                        "stale_talk": "UPDATE cameras SET inherit_tapo=1",
                        "peer_delete": """UPDATE camera_roles SET
                                          policy='{"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.1":["archive","delete"]}'
                                          WHERE role='user'""",
                        "purge_without_archive": """UPDATE camera_roles SET policy='{"local.1":["purge"]}'
                                                    WHERE role='user'""",
                        "policy": "UPDATE camera_roles SET policy='invalid' WHERE role='user'",
                        "dependency": """UPDATE camera_roles SET policy='{"local.1":["ptz"]}' WHERE role='user'""",
                        "duplicate": """UPDATE camera_roles SET policy='{"local.1":[],"local.1":["live"]}'
                                        WHERE role='user'""",
                        "trigger": "CREATE TRIGGER extra AFTER UPDATE ON users BEGIN SELECT 1; END",
                    }[change]
                    with closing(sqlite3.connect(dest)) as c, c:
                        c.execute(sql)
                    files[bk.DB] = dest.read_bytes()
                manifest["files"] = {n: hashlib.sha256(data).hexdigest() for n, data in files.items()
                                     if n != bk.MANIFEST}
                files[bk.MANIFEST] = bk._json(manifest)
                payload = BytesIO()
                with zipfile.ZipFile(payload, "w") as z:
                    for name, data in files.items():
                        z.writestr(name, data)
                self.archive.write_bytes(bk.MAGIC + b"\0" + payload.getvalue())
                self.assertRaises(bk.BackupError, self.validate)
                self.assertFalse((self.dst.data_dir / restore.PENDING).exists())
                self.assertFalse(bk._stage(self.dst, self.token).exists())
                self.assertFalse((self.dst.data_dir / bk.APP).exists())

    def test_remote_receipt_and_delete_job(self):
        import hashlib
        from akealens.nas import NetworkArchive
        from recording_fixture import recording_segments
        from recording_validation import validated_media

        _, clips = recording_segments(self.base, duration=5)
        remote_bytes = clips[0].read_bytes()
        checksum = hashlib.sha256(remote_bytes).hexdigest()
        archive = Path(self.src.local_root)
        self.dst = RuntimeSettings(replace(self.dst.base, storage_local_root=str(archive)), {})
        day = "2026-12-15"
        media = archive / "0/camera-1" / ("Tapo " + day) / "sample.mp4"
        media.parent.mkdir(parents=True)
        identity = [1, 2, len(remote_bytes), 4]
        proof = dict(identity=identity, seconds=2, signature="sample")
        receipt_path(media).write_text(json.dumps(proof))
        cfg = dict(host="nas", share="archive", folder="", mode="primary", days=90, namespace=secrets.token_hex(16),
                   secret=Vault(self.src.encryption_key).encrypt(json.dumps(dict(user="name", password="pw"))))
        db = Database(self.src.data_dir / bk.DB)
        db._run("INSERT INTO application_meta VALUES ('nas',?)", (json.dumps(cfg),))
        for path,status in [(media, "remote"),(media.with_name("other.mp4"),"delete")]:
            obj = f"akealens-{cfg['namespace']}/camera-1/{day}/{secrets.token_hex(16)}-{path.name}"
            db._run("INSERT INTO nas_jobs(path,camera,day,identity,object,size,status,checksum) VALUES (?,?,?,?,?,?,?,?)",
                    (str(path),1,day,json.dumps(identity),obj,len(remote_bytes),status,checksum))
        db.close()
        self.make_backup()
        receipt_path(media).unlink()
        self.validate()
        self.restore()
        self.assertFalse(receipt_path(media).exists())
        bk.finish_review(self.dst)
        self.assertEqual(receipt(media), proof)
        with closing(sqlite3.connect(self.dst.data_dir / bk.DB)) as c:
            self.assertEqual(list(c.execute("SELECT status FROM nas_jobs")), [("remote",)])
        with closing(Database(self.dst.data_dir / bk.DB)) as db:
            archive = NetworkArchive(dict(db=db, settings=self.dst, vault=Vault(self.dst.encryption_key),
                                          archive_lifecycle_lock=threading.RLock()))
            recovered = self.base / "recovered.mp4"
            with mock.patch("akealens.nas.download", return_value=(b for b in [remote_bytes])) as smb:
                archive.stage(media, recovered, lambda: 0)
                self.assertEqual(smb.call_args.args[0]["user"], "name")
                self.assertEqual(smb.call_args.args[0]["password"], "pw")
                self.assertEqual(smb.call_args.args[1], archive.row(media)["object"])
            self.assertEqual(recovered.read_bytes(), remote_bytes)
            self.assertGreater(validated_media(recovered, None).seconds, 0)
