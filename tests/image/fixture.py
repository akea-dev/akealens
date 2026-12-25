"""Seed or verify a disposable, offline installation using the normal database API."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from akealens.__main__ import create_admin
from akealens.auth_local import verify_password
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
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
if sys.argv[1] == "seed":
    db.migrate()
    assert create_admin(db, "fixture", "fixture-only-password") == 1
    cid = db.add_camera(1, "Offline fixture", "192.0.2.1", 554, 2020, "stream1",
                        vault.encrypt("fixture-user"), vault.encrypt("fixture-password"))
    assert cid == 1
    db.set_camera_status(cid, enabled=0)
    config.write_text('{"version":1,"values":{"motion_post_seconds":17}}')
    archive.parent.mkdir(parents=True)
    pending.parent.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=size=64x64",
                    "-t", "1", "-c:v", "libx264", str(archive)], check=True)
    shutil.copyfile(archive, pending)
    os.utime(pending, (1, 1))
elif sys.argv[1] == "verify":
    user = db.user_by_username("local", "fixture")
    assert user["role"] == "admin" and verify_password("fixture-only-password", user["password_hash"])
    camera = db.camera_by_id(1)
    assert vault.decrypt(camera["username_enc"]) == "fixture-user"
    assert vault.decrypt(camera["password_enc"]) == "fixture-password"
    assert RuntimeSettings(settings, os.environ).motion_post_seconds == 17
    assert archive.stat().st_size > 0 and archive.read_bytes() == pending.read_bytes()
    assert list_pending(events, 1)[0]["videos"][0]["ref"].endswith(pending.name)
else:
    raise SystemExit("expected seed or verify")
