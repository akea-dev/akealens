"""Seed or verify a disposable, offline installation using the normal database API."""
import os
import shutil
import subprocess
import sys

from akealens.__main__ import create_admin
from akealens.auth_local import verify_password
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database, SCHEMA_VERSION
from akealens.federation_sites import Federation
from akealens.pending import list_pending
from akealens.runtime_settings import RuntimeSettings

settings = Settings.from_env(os.environ)
data = settings.data_dir
db = Database(data / "tapo.db")
vault = Vault(settings.encryption_key)
archive = data / "videos/1/camera-1/Tapo 2026-12-05/Tapo 2026-12-05 event 09-30-00.mp4"
events = data / "users/1/camera-1/events"
pending = events / "20261205/093000_1796463000.mp4"
config = data / "application-settings.json"
peer_id = "a" * 32
state = {"db": db, "vault": vault}
if sys.argv[1] == "seed":
    db.migrate()
    assert SCHEMA_VERSION == 27
    assert create_admin(db, "fixture", "fixture-only-password") == 1
    db.save_preferences(1, advanced_diagnostics=True)
    db.change_credential_default("local", vault.encrypt("shared-user"), vault.encrypt("shared-password"), None, set())
    db.change_credential_default("tapo", None, vault.encrypt("shared-talk"), None, set())
    cid = db.add_camera(1, "Offline fixture", "192.0.2.1", 554, 2020, "stream1",
                        vault.encrypt("fixture-user"), vault.encrypt("fixture-password"), inherit_tapo=True)
    assert cid == 1
    db.set_camera_status(cid, enabled=0)
    assert db.add_camera(1, "Second fixture", "192.0.2.2", 554, 2020, "stream1", "", "",
                         inherit_local=True, tapo_secret=vault.encrypt("individual-talk")) == 2
    db.edit_profile("local", "save", None, set(), vault, name="Profile",
                    username_enc=vault.encrypt("profile-user"), password_enc=vault.encrypt("profile-secret"))
    profile, = [row for row in db.profiles("local").values() if not row["is_default"]]
    assert db.add_camera(1, "Disabled", "192.0.2.3", 554, 2020, "stream2", "", "",
                         local_profile=profile["id"]) == 3
    db.save_recording_options(3, {"motion_events": "Continuous", "native_audio": 1})
    assert db.deactivate(3)
    role, _, _ = db.save_role(None, "One archive", {"local.1": ["archive", "delete"]})
    db.add_user("local", "restricted", "Restricted", role)
    purge, _, _ = db.save_role(None, "Purge only", {"local.3": ["archive", "purge"]})
    db.add_user("local", "cleanup", "Cleanup", purge)
    db.save_role("user", "user", {"local.2": ["live"]})
    federation = Federation(state)
    code = federation.issue(db.user_by_id(1), "Offline", {"1": ["archive"]})
    federation.accept({"code": code, "site": peer_id, "name": "Peer", "action": "pair"})
    config.write_text('{"version":1,"values":{"motion_post_seconds":17}}')
    archive.parent.mkdir(parents=True)
    pending.parent.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=size=64x64",
                    "-t", "1", "-c:v", "libx264", str(archive)], check=True)
    shutil.copyfile(archive, pending)
    os.utime(pending, (1, 1))
elif sys.argv[1] == "verify":
    assert db._one("SELECT version FROM schema_version")["version"] == SCHEMA_VERSION
    assert db._one("PRAGMA integrity_check")["integrity_check"] == "ok"
    assert not db._all("PRAGMA foreign_key_check")
    user = db.user_by_username("local", "fixture")
    assert user["role"] == "admin" and verify_password("fixture-only-password", user["password_hash"])
    assert db.preferences(1)["advanced_diagnostics"]
    assert {"delete", "purge"}.issubset(db.rights("admin", 1))
    assert "delete" in db.rights("user", 1) and "purge" not in db.rights("user", 1)
    assert db.rights("user", 2) == ("live",)
    assert "purge" not in db.rights("user", 3)
    role = db.user_by_username("local", "restricted")["role"]
    assert set(db.rights(role, 1)) == {"archive", "delete"}
    assert not db.rights(role, 2) and not db.rights(role, 3)
    purge = db.user_by_username("local", "cleanup")["role"]
    assert set(db.rights(purge, 3)) == {"archive", "purge"} and not db.rights(purge, 1)
    third = db.camera_by_id(3)
    assert third["manually_disabled"] and not third["enabled"] and third["stream"] == "stream2"
    assert third["recording"] == {"motion_events": "Continuous", "native_audio": 1}
    assert db.profiles("local")[third["local_profile"]]["name"] == "Profile"
    assert vault.decrypt(third["username_enc"]) == "profile-user"
    assert vault.decrypt(third["password_enc"]) == "profile-secret"
    federation = Federation(state)
    peer = federation.config["in"][peer_id]
    assert vault.decrypt(peer["auth"]) and peer["grants"] == {"1": ["archive"]}
    assert federation.edge_allowed(peer, 1, "archive") and not federation.edge_allowed(peer, 2, "archive")
    for kind in ("local", "tapo"):
        assert db.credential_default(kind)["name"] == "Default"
    camera = db.camera_by_id(1)
    second = db.camera_by_id(2)
    for row in (camera, second):
        assert not row["enabled"] and not row["manually_disabled"]
        assert row["local_profile"] is None and row["tapo_profile"] is None
    assert not camera["inherit_local"] and camera["inherit_tapo"]
    assert second["inherit_local"] and not second["inherit_tapo"]
    assert vault.decrypt(camera["username_enc"]) == "fixture-user"
    assert vault.decrypt(camera["password_enc"]) == "fixture-password"
    assert vault.decrypt(db.talk_secret(1)) == "shared-talk"
    assert vault.decrypt(second["username_enc"]) == "shared-user"
    assert vault.decrypt(second["password_enc"]) == "shared-password"
    assert vault.decrypt(db.talk_secret(2)) == "individual-talk"
    assert RuntimeSettings(settings, os.environ).motion_post_seconds == 17
    assert archive.stat().st_size > 0 and archive.read_bytes() == pending.read_bytes()
    assert list_pending(events, 1)[0]["videos"][0]["ref"].endswith(pending.name)
else:
    raise SystemExit("expected seed or verify")
