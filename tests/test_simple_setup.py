import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))

from akealens.__main__ import _open, bootstrap_admin
from akealens.auth_local import hash_password, verify_password
from akealens.config import Settings, SettingsError
from akealens.crypto import Vault
from akealens.http_config import waitress_proxy_options
from akealens.startup import configure_lan, configure_timezone, host_zone, installation_keys


class SimpleSetup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = self.root / "installation.key"
        self.env = {"DATA_DIR": tmp.name}

    def test_first_start_and_restart(self):
        settings, db = _open(self.env)
        self.assertFalse(settings.public_url)
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)
        token = Vault(settings.encryption_key).encrypt("fixture")
        with self.assertRaises(SettingsError):
            bootstrap_admin(db, {"ADMIN_PASSWORD": "CHANGE_ME"})
        bootstrap_admin(db, {"ADMIN_PASSWORD": "fixture-unique"})
        db._conn.close()
        again, db = _open(self.env)
        self.addCleanup(db._conn.close)
        self.assertEqual(settings, again)
        self.assertEqual(Vault(again.encryption_key).decrypt(token), "fixture")
        bootstrap_admin(db, {"ADMIN_USERNAME": "other", "ADMIN_PASSWORD": "different-pass"})
        self.assertEqual(len(db.list_users()), 1)
        admin = db.user_by_username("local", "admin")
        self.assertTrue(verify_password("fixture-unique", admin["password_hash"]))

    def test_dummy_check_cannot_validate_a_local_password(self):
        from akealens import auth_local
        valid = hash_password('fixture-only')
        self.assertTrue(verify_password('fixture-only', valid))
        self.assertFalse(verify_password('not-the-password', valid))
        for invalid in (None, '', b'not text', 'incomplete', valid[:-1], 'unsupported$' + valid.split('$', 1)[1]):
            with self.subTest(invalid=type(invalid).__name__), patch.object(
                    auth_local, 'check_password_hash', return_value=True) as check:
                self.assertFalse(verify_password('fixture-only', invalid))
                check.assert_called_once_with(auth_local._DUMMY_HASH, 'fixture-only')

    def test_damaged_or_missing_keys_never_replaced(self):
        _, db = _open(self.env)
        db._conn.close()
        before = (self.root / "tapo.db").read_bytes()
        self.key.write_text("broken")
        with self.assertRaises(SettingsError):
            _open(self.env)
        self.assertEqual(self.key.read_text(), "broken")
        self.key.unlink()
        with self.assertRaisesRegex(SettingsError, "Existing database"):
            _open(self.env)
        self.assertFalse(self.key.exists())
        self.assertEqual(before, (self.root / "tapo.db").read_bytes())

    def test_key_file_symlink_rejected(self):
        original = self.root / "backup.key"
        installation_keys(Settings(data_dir=self.root))
        self.key.rename(original)
        self.key.symlink_to(original)
        with self.assertRaisesRegex(SettingsError, "regular installation.key"):
            installation_keys(Settings(data_dir=self.root))

    def test_external_pair_and_partial_config(self):
        settings = Settings(data_dir=self.root, secret_key="external", encryption_key=Vault.generate_key())
        self.assertIs(installation_keys(settings), settings)
        with self.assertRaises(SettingsError):
            installation_keys(Settings(data_dir=self.root, secret_key="partial"))
        self.assertFalse(self.key.exists())

    def test_lan_defaults_and_overrides(self):
        env = {"LAN_IP": "192.168.2.3"}
        configure_lan(env)
        self.assertEqual(env["ONVIF_WEBHOOK_BASE_URL"], "http://192.168.2.3:8081")
        self.assertEqual(env["GO2RTC_LAN_IP"], "192.168.2.3")
        env["LAN_IP"] = "192.168.2.4"
        configure_lan(env)
        self.assertEqual(env["GO2RTC_LAN_IP"], "192.168.2.3")
        self.assertEqual(env["ONVIF_WEBHOOK_BASE_URL"], "http://192.168.2.3:8081")
        for addr in ("0.0.0.0", "bad", "224.0.0.1"):
            with self.assertRaises(SettingsError):
                configure_lan({"LAN_IP": addr})

    def test_proxy_defaults(self):
        for proxy, hops in [("", 0), ("0", 0), ("192.168.2.1", 1)]:
            env = {"TRUSTED_PROXY_IP": proxy}
            actual = Settings.from_env(env).trusted_proxy_hops
            self.assertEqual(actual, hops)
            options = waitress_proxy_options(env, actual)
            self.assertEqual(options.get("trusted_proxy_count", 0), hops)
        self.assertEqual(Settings.from_env(dict(env, TRUSTED_PROXY_HOPS="2")).trusted_proxy_hops, 2)

    def test_host_timezone_and_override(self):
        file = self.root / "localtime"
        zones = self.root / "zones"
        zones.mkdir()
        file.write_bytes(b"TZifexample")
        (zones / "Example").write_bytes(file.read_bytes())
        (zones / "Alias").write_bytes(file.read_bytes())
        (zones / "zone1970.tab").write_text("XX\t+0000+00000\tExample\n")
        self.assertEqual(host_zone(file, zones), "Example")
        env = {}
        with patch("akealens.startup.host_zone", return_value=None):
            with self.assertLogs(level="WARNING"):
                configure_timezone(env)
            self.assertEqual(env["TZ"], "UTC")
            env["TZ"] = "Europe/Zurich"
            configure_timezone(env)
            self.assertEqual(env["TZ"], "Europe/Zurich")
