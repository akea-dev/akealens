"""Local service grants, recorder ingress and archive delivery for Home Assistant."""

import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.app import create_app
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.home_assistant import KEY, ROOT
from akealens.supervisor import _signature
from akealens_motion import EXTERNAL_TRIGGER
from motion_policy import MotionPolicy
from recording_activity import RecordingActivity
from session_fixture import authenticate_fixture
from timeline_metadata import write_metadata

SETTINGS = "/settings/home-assistant"
CAM = ROOT + "/cameras/1"


class HomeAssistantTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        db = self.db = Database(self.tmp / "tapo.db")
        self.addCleanup(db.close)
        db.migrate()
        self.admin = db.add_user("local", "admin", "Owner", "admin", "disabled")
        self.regular = db.add_user("local", "viewer", "Viewer", "user", "disabled")
        settings = Settings(data_dir=self.tmp, secret_key="test", encryption_key=Vault.generate_key())
        vault = Vault(settings.encryption_key)
        for i, label in enumerate(("Entry", "Private")):
            cid = db.add_camera(
                0,
                label,
                f"192.168.2.{4 + i}",
                554,
                2020,
                "stream1",
                vault.encrypt("camera-name"),
                vault.encrypt("camera-secret"),
            )
            db.set_camera_status(cid, enabled=1, status="online")
        self.app = create_app(settings, db)
        self.app.testing = True
        self.state = state = self.app.extensions["akealens"]
        self.addCleanup(state["timeline_indexer"].thread.join, 3)
        self.addCleanup(state["timeline_indexer"].close)
        self.addCleanup(state["live_manager"].close)
        self.client = self.app.test_client()
        self.api = self.app.test_client()
        with self.client.session_transaction() as session:
            authenticate_fixture(db, session, self.admin)
        self.headers = {}

    def configure(self, *fields, operation="save"):
        form = {"operation": operation, "csrf_token": "test", **{field: "on" for field in fields}}
        result = self.client.post(SETTINGS, data=form)
        self.assertEqual(result.status_code, 200)
        match = re.search(rb'readonly value="([a-zA-Z0-9_-]{43})"', result.data)
        if match:
            token = match[1].decode()
            self.headers = {"Authorization": "Bearer " + token}
            return token

    def get(self, url=ROOT + "/state"):
        return self.api.get(url, headers=self.headers)

    def command(self, name, **data):
        return self.api.post(CAM + "/" + name, json=data, headers=self.headers)

    def test_scoped_token_and_rotation(self):
        regular = self.app.test_client()
        with regular.session_transaction() as session:
            authenticate_fixture(self.db, session, self.regular)
        self.assertEqual(regular.get(SETTINGS).status_code, 403)
        self.assertEqual(
            self.client.post(SETTINGS, data={"operation": "save", "monitor-1": "on"}).status_code, 400
        )
        self.assertEqual(
            self.client.post(
                SETTINGS, data={"operation": "save", "csrf_token": "test", "media-1": "on"}
            ).status_code,
            400,
        )
        self.assertEqual(self.get().status_code, 401)
        token = self.configure("monitor-1", "media-2", "control-2")
        self.assertIsNotNone(token)
        self.assertNotIn(token.encode(), self.client.get(SETTINGS).data)
        row = self.db._one("SELECT value FROM application_meta WHERE key=?", (KEY,))
        self.assertNotIn(token, row["value"])
        self.assertEqual(self.client.get(ROOT + "/state").status_code, 401)
        result = self.get()
        self.assertEqual(result.status_code, 200)
        self.assertEqual([camera["name"] for camera in result.json["cameras"]], ["Entry"])
        self.assertFalse(result.json["cameras"][0]["media"])
        self.assertFalse(result.json["cameras"][0]["control"])
        for secret in (token, "192.168.2.", "camera-secret", "camera-name", "Private"):
            self.assertNotIn(secret.encode(), result.data)
        for cid in (1, 2):
            path = ROOT + f"/cameras/{cid}/"
            self.assertEqual(self.get(path + "recordings").status_code, 403)
            self.assertEqual(self.get(path + "snapshot").status_code, 403)
            self.assertEqual(
                self.api.post(
                    path + "mode", json={"mode": "continuous"}, headers=self.headers
                ).status_code,
                403,
            )
        previous = self.headers
        self.assertNotEqual(token, self.configure("monitor-2", operation="rotate"))
        self.assertEqual(self.api.get(ROOT + "/state", headers=previous).status_code, 401)
        self.assertEqual(self.get().json["id"], result.json["id"])
        self.assertEqual(self.get().json["cameras"][0]["id"], 2)
        self.configure(operation="disable")
        self.assertEqual(self.get().status_code, 401)

    def test_mode_and_global_override(self):
        self.configure("monitor-1", "control-1")
        self.db.save_recording_options(1, {"motion_pre_seconds": 13})
        self.assertEqual(self.command("mode", mode="continuous").status_code, 200)
        self.assertEqual(self.db.recording_options(1)["motion_events"], "Continuous")
        self.assertEqual(self.db.recording_options(1)["motion_pre_seconds"], 13)
        self.assertEqual(self.get().json["cameras"][0]["mode"], "continuous")
        self.assertEqual(self.command("mode", mode="motion").status_code, 429)
        self.assertEqual(self.command("unknown").status_code, 404)
        self.assertIsNone(self.configure("monitor-1", "control-1"))
        self.state["settings"].save({"motion_events": "Continuous"})
        self.assertEqual(self.command("mode", mode="motion").status_code, 409)
        self.assertEqual(self.db.recording_options(1)["motion_events"], "Continuous")
        self.assertEqual(self.command("trigger", label="bad\nlabel").status_code, 400)

    def test_monitor_and_trigger_on_active_worker(self):
        self.configure("monitor-1", "control-1")
        self.assertEqual(self.command("trigger").status_code, 409)
        self.configure("monitor-1", "control-1")
        now = time.time()
        activity = RecordingActivity(1)
        activity.update_signals(True, False, now, True)
        self.assertEqual(activity.signals[2], 0)
        activity.update_signals(False, False, now, False)
        activity.update_signals(True, True, now, False)
        activity.track("test", now - 1, now + 10, "recording", now)
        clip = self.tmp / "private.mp4"
        clip.write_bytes(b"recording")
        activity.latest = (clip, {"name": clip.name, "day": "2024-10-01", "epoch": now, "label": "Door"})
        worker = SimpleNamespace(
            alive=True,
            recorder=("recording", now),
            video_at=now,
            archive_state="waiting",
            archive_at=now,
            stop_event=threading.Event(),
            events=queue.Queue(),
            ctx=SimpleNamespace(
                segment=3,
                recording_activity=activity,
                motion_ingress=threading.Lock(),
                rotation_settings=lambda: {"motion_post_seconds": 27},
            ),
        )
        entry = {"worker": worker, "signature": _signature(self.db.camera_by_id(1))}
        self.state["supervisor"] = SimpleNamespace(
            running={1: entry},
            lock=threading.Lock(),
            _stop=threading.Event(),
            stopping={},
            local_state={"disk_low": True},
        )
        result = self.get().json
        self.assertTrue(result["storage_issue"])
        camera = result["cameras"][0]
        self.assertNotIn("latest", camera)
        self.configure("monitor-1", "control-1", "media-1")
        self.assertEqual(self.get().json["cameras"][0]["latest"]["label"], "Door")
        clip.unlink()
        self.assertIsNone(self.get().json["cameras"][0]["latest"])
        self.assertTrue(
            all(camera[x] for x in ("recording", "online", "motion", "person", "recorder_ok"))
        )
        self.assertEqual(camera["motion_at"], now)
        self.assertEqual(self.command("trigger", label="Front door").status_code, 200)
        at, kind, label, settings = worker.events.get_nowait()
        self.assertGreaterEqual(at.wall, now)
        self.assertIsNotNone(at.monotonic)
        self.assertIs(kind, EXTERNAL_TRIGGER)
        self.assertEqual(label, "Front door")
        self.assertEqual(settings["motion_post_seconds"], 27)
        policy = MotionPolicy(timeout=60, post=settings["motion_post_seconds"], only_people=True)
        policy.trigger(at)
        self.assertTrue(policy.episode.qualified)
        self.assertEqual(policy.status, "unknown")
        self.assertEqual(policy.episode.end, at.wall + 27)
        worker.video_at -= 60
        self.configure("monitor-1", "control-1")
        self.assertEqual(self.command("trigger").status_code, 409)
        self.assertTrue(worker.events.empty())
        self.assertFalse(self.get().json["cameras"][0]["online"])

    def test_snapshot_revalidates_access(self):
        self.configure("monitor-1", "media-1")
        with patch("akealens.home_assistant.snapshot", return_value=b"\xff\xd8ok\xff\xd9") as capture:
            for _ in range(2):
                result = self.get(CAM + "/snapshot")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.mimetype, "image/jpeg")
                self.assertIn("no-store", result.headers["Cache-Control"])
            capture.assert_called_once()
            self.configure("monitor-1")
            self.assertEqual(self.get(CAM + "/snapshot").status_code, 403)
            self.configure("monitor-1", "media-1")
            self.db.revoke_login_sessions(self.admin)
            self.assertEqual(self.get().status_code, 401)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_recording_list_and_scoped_range(self):
        self.configure("monitor-1", "media-1", "monitor-2", "media-2")
        date = "2024-10-01"
        clip = (
            self.tmp
            / "videos"
            / "0"
            / "camera-1"
            / ("Tapo " + date)
            / ("Tapo " + date + " event 10-00-00.mp4")
        )
        clip.parent.mkdir(parents=True)
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=size=32x32:rate=5",
                "-t",
                "3",
                "-c:v",
                "mpeg4",
                str(clip),
            ],
            check=True,
        )
        from datetime import datetime

        epoch = datetime.fromisoformat(date + "T10:00:00").timestamp()
        write_metadata(
            clip,
            {
                "version": 1,
                "start": epoch,
                "motion": epoch + 1,
                "requested_end": epoch + 3,
                "triggers": [[epoch + 1, "Door"]],
            },
        )
        for _ in range(30):
            listing = self.get(CAM + "/recordings?day=" + date)
            self.assertEqual(listing.status_code, 200)
            if listing.json["clips"]:
                break
            time.sleep(0.15)
        item = listing.json["clips"][0]
        self.assertEqual(item["title"], clip.name)
        self.assertEqual(item["triggers"], [[epoch + 1, "Door"]])
        self.assertNotIn(str(self.tmp).encode(), listing.data)
        url = CAM + "/recordings/" + item["id"]
        with self.api.get(url, headers={**self.headers, "Range": "bytes=1-7"}) as response:
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.data, clip.read_bytes()[1:8])
        self.assertEqual(self.get(url.replace("/1/", "/2/")).status_code, 403)
        self.assertEqual(self.get(url + "bad").status_code, 404)
        self.configure("monitor-1")
        self.assertEqual(self.get(url).status_code, 403)
