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
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.app import create_app
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.gateway import Gateway
from akealens.home_assistant import KEY, ROOT, SCOPES
from akealens.ptz import move_camera
from akealens.supervisor import _signature
from akealens_motion import EXTERNAL_TRIGGER
from motion_policy import MotionPolicy
from recording_activity import RecordingActivity
from session_fixture import authenticate_fixture
from timeline_metadata import write_metadata

SETTINGS = "/settings/home-assistant"
CAM = ROOT + "/cameras/1"
OFFER = (
    "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 10.8.0.11\r\na=recvonly\r\n"
    "a=candidate:1 1 udp 1 10.8.0.11 20000 typ host\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 8\r\na=recvonly\r\n"
)
ANSWER = (
    b"v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=sendonly\r\n"
    b"a=candidate:1 1 udp 1 10.8.0.10 8555 typ host\r\n"
    b"a=candidate:2 1 udp 1 10.8.0.12 8555 typ host\r\n"
    b"m=audio 9 UDP/TLS/RTP/SAVPF 8\r\na=sendonly\r\n"
)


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
        form = {"operation": operation, "csrf_token": "test",
                "revision": self.revision(self.client),
                **{f"{scope}-{cid}": "on" if f"{scope}-{cid}" in fields else "0"
                   for scope in ("monitor", *SCOPES) for cid in (1, 2)}}
        result = self.client.post(SETTINGS, data=form)
        approval = re.search(rb'name="approval" value="([^"]+)"', result.data)
        if approval:
            result = self.client.post(SETTINGS, data={**form, "approval": approval[1].decode()})
        self.assertEqual(result.status_code, 200)
        match = re.search(rb'readonly value="([a-zA-Z0-9_-]{43})"', result.data)
        if match:
            token = match[1].decode()
            self.headers = {"Authorization": "Bearer " + token}
            return token

    def revision(self, client):
        return re.search(r'name="revision" value="([^"]+)"', client.get(SETTINGS).text)[1]

    def test_owner_transfer_requires_current_explicit_review(self):
        token = self.configure("monitor-1", "media-1", "monitor-2", "ptz-2")
        other = self.db.add_user("local", "other", "Second admin", "admin", "disabled")
        second = self.app.test_client()
        with second.session_transaction() as session:
            authenticate_fixture(self.db, session, other)
        old = self.revision(self.client)
        form = dict(operation="save", csrf_token="test", revision=self.revision(second))
        review = second.post(SETTINGS, data=form)
        self.assertIn("Second admin", review.text)
        self.assertNotIn(token, review.text)
        self.assertNotIn(token, second.get("/settings/integrations").text)
        self.assertEqual(self.get().status_code, 200)
        approval = re.search(r'name="approval" value="([^"]+)"', review.text)[1]
        form["approval"] = approval
        changed = second.post(SETTINGS, data={**form, "monitor-2": "0"})
        self.assertIn('name="approval"', changed.text)
        self.assertEqual(len(self.get().json["cameras"]), 2)
        saved = second.post(SETTINGS, data=form)
        self.assertEqual(self.get().status_code, 401)
        updated = re.search(r'readonly value="([a-zA-Z0-9_-]{43})"', saved.text)[1]
        self.assertNotEqual(updated, token)
        self.assertNotIn(updated, second.get(SETTINGS).text)
        self.assertEqual(self.client.post(SETTINGS, data={**form, "revision": old}).status_code, 409)
        self.assertEqual(second.post(SETTINGS, data=form).status_code, 409)
        self.headers = {"Authorization": "Bearer " + updated}
        first, last = self.get().json["cameras"]
        self.assertTrue(first["media"] and last["ptz"])
        self.assertFalse(first["ptz"] or last["media"])
        self.db.revoke_login_sessions(other)
        self.assertEqual(self.get().status_code, 401)
        self.assertNotIn(updated, self.client.get("/settings/integrations").text)

    def get(self, url=ROOT + "/state"):
        return self.api.get(url, headers=self.headers)

    def command(self, endpoint, **data):
        return self.api.post(CAM + "/" + endpoint, json=data, headers=self.headers)

    def mock_gateway(self, *, recorder=True):
        gateway = self.state["gateway"] = Gateway()
        gateway.enabled = True
        gateway.lan_ip = "10.8.0.10"
        gateway.proc = SimpleNamespace(poll=lambda: None)
        self.enterContext(patch.object(gateway, "_terminate"))
        self.enterContext(
            patch("akealens.home_assistant.safe_context", return_value=SimpleNamespace(name="camera-1"))
        )
        self.enterContext(
            patch(
                "akealens.home_assistant.diagnostics",
                return_value={"copy_generation": 17, "writer_errors": 0},
            )
        )
        self.enterContext(patch("akealens.gateway.wait_for_publisher"))
        self.enterContext(patch("akealens.gateway.api"))
        source = "rtsp://127.0.0.1:8554/recorder_3" if recorder else "rtsp://camera.invalid:554/stream1"
        self.enterContext(patch("akealens.gateway.resolve", return_value=source + "#backchannel=0"))
        return gateway

    def test_monitor_diagnostics_and_independent_ptz(self):
        self.mock_gateway()
        self.configure("monitor-1", "control-1", "monitor-2", "media-2")
        with patch(
            "akealens.home_assistant.diagnostics",
            return_value={"copy_generation": 197, "writer_errors": 0, "internal": "private-diagnostics"},
        ) as diagnostics:
            response = self.get()
            diagnostics.assert_called_once_with("camera-2")
            a, b = response.json["cameras"]
            self.assertFalse(a["webrtc"])
            self.assertNotIn("latest", a)
            self.assertTrue(b["webrtc"])
            for field in (b"copy_generation", b"writer_errors", b"private-diagnostics", b"10.8.0.10"):
                self.assertNotIn(field, response.data)
            diagnostics.return_value["writer_errors"] = 1
            self.assertFalse(self.get().json["cameras"][1]["webrtc"])
        self.assertEqual(self.command("ptz", direction="left").status_code, 403)
        self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 403)
        self.configure("monitor-1", "ptz-1")
        self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 403)
        self.assertEqual(self.command("mode", mode="motion").status_code, 403)
        self.assertEqual(self.command("ptz", direction="invalid").status_code, 400)
        move = Mock()
        with (patch("akealens.live.safe_context"),
              patch("akealens.ptz.discover", return_value=("service", "profile", "/TranslationGenericSpace")),
              patch("akealens.live.move_camera", side_effect=lambda *a, **kw: move_camera(*a, call=move, **kw))):
            self.assertEqual(self.command("ptz", direction="left").status_code, 200)
            move.assert_called_once()
            self.assertEqual(self.command("ptz", direction="right").status_code, 429)
            self.db.set_camera_status(1, enabled=0)
            self.assertEqual(self.command("ptz", direction="left").status_code, 409)
            move.assert_called_once()

    def test_position_scopes_separate_recall_edit_and_home(self):
        self.configure("monitor-1", "ptz-1")
        self.assertNotIn("presets", self.get().json["cameras"][0])
        self.assertEqual(self.command("position", action="save", name="Gate", revision="0").status_code, 403)
        self.configure("monitor-1", "ptz_manage-1")
        with patch("akealens.live.safe_context"), patch("akealens.ptz_control.Positioning") as device:
            device.return_value.stable.return_value = [.6, -.2]
            saved = self.command("position", action="save", name="Gate", revision="0")
            self.assertEqual(saved.status_code, 200)
            key = next(iter(saved.json["presets"]))
            self.assertEqual(self.command("position", action="recall", preset=key).status_code, 403)
            self.configure("monitor-1", "ptz_recall-1")
            self.db._run("INSERT INTO application_meta VALUES (?,?)", (f"ptz_preview:1:{key}", "image"))
            info = self.command("position", action="state", previews="1").json
            self.assertNotIn("preview", info["presets"][key])
            self.configure("monitor-1", "media-1", "ptz_recall-1")
            info = self.command("position", action="state", previews="1").json
            self.assertEqual(info["presets"][key]["preview"], "image")
            self.configure("monitor-1", "ptz_recall-1")
            row = self.get().json["cameras"][0]
            self.assertTrue(row["ptz_recall"])
            self.assertEqual(row["presets"], {key: "Gate"})
            self.assertFalse(row["ptz"])
            device.return_value.go.return_value = [.6, -.2]
            self.assertEqual(self.command("position", action="recall", preset=key).status_code, 200)
            self.assertEqual(device.return_value.go.call_args.args[0], [.6, -.2])
            self.assertEqual(self.command("position", action="remove", preset=key, revision="1").status_code, 403)
            self.assertEqual(self.command("position", action="fixed", revision="1").status_code, 403)
            self.configure("monitor-1", "ptz_settings-1", "ptz_home-1")
            linked = self.command("position", action="configure", mode="preset", linked=key, revision="1")
            self.assertEqual(linked.status_code, 200)
            self.configure("monitor-1", "ptz_manage-1", "ptz_settings-1")
            for action in ("save", "remove"):
                result = self.command("position", action=action, preset=key, name="Other", revision="2")
                self.assertEqual(result.status_code, 403)
            self.assertEqual(self.command("position", action="configure", mode="camera", revision="2").status_code, 403)
            self.configure("monitor-1")
            self.assertEqual(self.command("position", action="state").status_code, 403)
            self.assertNotIn("presets", self.get().json["cameras"][0])
            self.assertEqual(self.command("position", action="recall", preset=key).status_code, 403)
            device.return_value.go.assert_called_once()
            device.return_value.stable.assert_called_once()

    def test_ha_automation_never_redefines_dynamic_home(self):
        self.configure("monitor-1", "ptz-1", "ptz_home-1", "ptz_settings-1")
        controls = self.state["ptz"]
        camera = self.db.camera_by_id(1)
        saved = [.2, .4]
        controls.store(camera, dict(controls.load(camera), mode="last", last=saved))
        with (patch("akealens.live.safe_context"), patch("akealens.live.move_camera") as move,
              patch("akealens.ptz_control.Positioning") as position, patch("akealens.ptz_control.time") as clock):
            clock.monotonic.return_value = 100
            self.assertEqual(self.command("ptz", direction="left").status_code, 200)
            clock.monotonic.return_value = 102
            result = self.command("position", action="move", direction="right", temporary="0")
            self.assertEqual(result.status_code, 200)
            position.assert_not_called()
            self.assertEqual(move.call_count, 2)
        self.assertEqual(controls.load(camera)["last"], saved)

    def test_ha_obeys_manual_priority_and_patrol_revocation(self):
        self.configure("monitor-1", "ptz-1", "ptz_patrol-1")
        controls = self.state["ptz"]
        camera = self.db.camera_by_id(1)
        controls.store(camera, dict(controls.load(camera), patrol=["gate"],
                                    presets={"gate": {"name": "Gate", "position": [.1, .2]}}))
        move = Mock()
        with (patch("akealens.live.safe_context"),
              patch("akealens.ptz.discover", return_value=("service", "profile", "/TranslationGenericSpace")),
              patch("akealens.live.move_camera", side_effect=lambda *a, **kw: move_camera(*a, call=move, **kw)),
              patch("akealens.ptz_control.Positioning") as device, patch("akealens.ptz_control.time") as clock):
            clock.monotonic.return_value = 100
            response = self.client.post("/cameras/1/live/ptz", data=dict(direction="left", csrf_token="test"))
            self.assertEqual(response.status_code, 200)
            clock.monotonic.return_value = 102
            self.assertEqual(self.command("ptz", direction="up").status_code, 429)
            patrol = dict(action="patrol", start="1", revision="1")
            self.assertEqual(self.command("position", **patrol).status_code, 429)
            clock.monotonic.return_value = 116
            self.assertEqual(self.command("position", **patrol).status_code, 200)
            self.configure("monitor-1", "ptz-1")
            controls.tick(camera, controls.load(camera), controls.channel(1))
            self.assertFalse(controls.channel(1).next_stop)
            device.assert_not_called()
            move.assert_called_once()

    def test_webrtc_media_scope_and_revocation(self):
        gateway = self.mock_gateway()
        self.configure("monitor-1", "media-1")
        self.assertEqual(self.command("ptz", direction="up").status_code, 403)
        self.assertEqual(self.client.post(CAM + "/webrtc", json={"sdp": OFFER}).status_code, 401)
        self.assertEqual(
            self.api.post(
                ROOT + "/cameras/2/webrtc", headers=self.headers, json={"sdp": OFFER}
            ).status_code,
            403,
        )
        self.assertEqual(self.command("webrtc", sdp=OFFER, quality="talk").status_code, 400)
        self.assertEqual(
            self.command("webrtc", sdp=OFFER.replace("recvonly", "sendonly")).status_code, 400
        )
        with patch.dict(self.state, turn_remote=lambda: True):
            self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 403)
        with patch("akealens.federation_live.api", return_value=ANSWER) as signal:
            result = self.command("webrtc", sdp=OFFER)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn(b"10.8.0.11", signal.call_args.args[3])
            self.assertIn("10.8.0.10 8555 typ host", result.json["sdp"])
            self.assertNotIn("10.8.0.12", result.json["sdp"])
            self.assertNotIn("camera-secret", result.json["sdp"])
            self.assertEqual(len(gateway.site_checks), 1)
        self.configure("monitor-1", operation="rotate")
        gateway.expire(time.time())
        gateway._terminate.assert_called_once()
        self.assertFalse(gateway.site_checks)
        self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 403)

    def test_deactivate_revokes_active_peer_and_blocks_all_camera_traffic(self):
        gateway = self.mock_gateway()
        self.configure("monitor-1", "media-1", "ptz-1", "control-1")
        with patch("akealens.federation_live.api", return_value=ANSWER) as signal:
            self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 200)
            self.assertTrue(gateway.site_checks)
            self.assertEqual(self.client.post("/cameras/1/deactivate", data={
                "csrf_token": "test", "confirm": "yes"
            }).status_code, 303)
            gateway._terminate.assert_called_once()
            self.assertFalse(gateway.site_checks)
            self.assertFalse(self.get().json["cameras"][0]["webrtc"])
            self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 409)
            self.assertEqual(self.get(CAM + "/snapshot").status_code, 409)
            self.assertEqual(self.command("trigger", label="Door").status_code, 409)
            self.assertEqual(self.command("mode", mode="continuous").status_code, 409)
            with patch("akealens.live.move_camera") as move:
                self.assertEqual(self.command("ptz", direction="up").status_code, 409)
                move.assert_not_called()
            signal.assert_called_once()

    def test_webrtc_rechecks_owner_after_signaling(self):
        gateway = self.mock_gateway()
        self.configure("monitor-1", "media-1")

        def revoke(*_args, **_kwargs):
            self.db.revoke_login_sessions(self.admin)
            return ANSWER

        with patch("akealens.federation_live.api", side_effect=revoke):
            response = self.command("webrtc", sdp=OFFER)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn(b"candidate:", response.data)
        gateway._terminate.assert_called_once()

    def test_recorder_only_never_opens_second_camera_connection(self):
        gateway = self.mock_gateway(recorder=False)
        self.configure("monitor-1", "media-1")
        with patch("akealens.gateway.api") as register, patch("akealens.federation_live.api") as signal:
            with self.assertRaises(RuntimeError):
                gateway.source(SimpleNamespace(), 1, "hd", recorder_only=True)
            self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 503)
            self.assertEqual(self.get(CAM + "/snapshot").status_code, 503)
            register.assert_not_called()
            signal.assert_not_called()
            self.assertFalse(gateway.registered)

    def test_recorder_restart_expires_stream_and_rejects_inflight_image(self):
        gateway = self.mock_gateway()
        self.configure("monitor-1", "media-1")
        feed = {"copy_generation": 3, "writer_errors": 0}

        def restart(*_args):
            feed["copy_generation"] += 1
            return b"old frame"

        with (
            patch("akealens.home_assistant.diagnostics", return_value=feed),
            patch("akealens.home_assistant.snapshot", side_effect=restart),
            patch("akealens.federation_live.api", return_value=ANSWER),
        ):
            self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 200)
            response = self.get(CAM + "/snapshot")
            self.assertEqual(response.status_code, 409)
            self.assertNotIn(b"old frame", response.data)
            gateway.expire(time.time())
            gateway._terminate.assert_called_once()
            self.assertFalse(gateway.site_checks)
            feed["writer_errors"] = 1
            self.assertEqual(self.command("webrtc", sdp=OFFER).status_code, 503)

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
        invalid = {"operation": "save", "csrf_token": "test", "revision": self.revision(self.client),
                   "monitor-1": "on", "media-2": "on", "control-2": "on"}
        self.assertEqual(self.client.post(SETTINGS, data=invalid).status_code, 400)
        self.assertEqual(self.get().status_code, 401)
        token = self.configure("monitor-1")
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

    def _qualified_clips(self, offset):
        from dataclasses import replace
        from queue import Queue
        from test_recording_integrity import run_controller, Receipt
        from akealens.cameras import context_for, recording_snapshot
        state=self.state
        cfg=state['settings']
        ctx=context_for(self.db.camera_by_id(1),state['vault'],cfg)
        snap=recording_snapshot(cfg,lambda:self.db.recording_options(1))
        ctx=replace(ctx,rotation_settings=snap,policy_slot=[ctx])
        ctx.ensure_dirs()
        events,clips=Queue(),[]
        for seconds,name,active in ((0,'ismotion',True),(1,'ismotion',False),(20,'ismotion',True),(21,'ispeople',True),
                                    (22,'ispeople',False),(23,'ismotion',False)):
            events.put((Receipt(offset+seconds,offset+seconds),name,active,'','changed'))
        run_controller(ctx,events,Receipt(offset+60,offset+60),lambda *args:None,archive=lambda c,e:clips.append(e.start-offset))
        return clips

    def test_person_rule_and_inheritance_survive_legacy_commands(self):
        self.configure("monitor-1", "control-1")
        for offset, rule in enumerate(("inherit", "person")):
            settings = self.state["settings"]
            settings.save(dict(motion_events='IsPeople', motion_post_seconds=4, motion_pre_seconds=0))
            def apply(mode):
                self.configure("monitor-1", "control-1")
                self.assertEqual(self.command("mode", mode=mode).status_code, 200)
            apply(rule)
            apply(self.get().json["cameras"][0]["mode"])
            self.assertEqual(self.get().json["cameras"][0]["rule"], rule)
            apply("continuous")
            apply("motion")
            self.assertEqual(self.get().json["cameras"][0]["rule"], rule)
            self.assertEqual(self._qualified_clips(1000 + offset*10000), [20])
            settings.save(dict(motion_events='IsMotion'))
            self.assertEqual(self._qualified_clips(2000 + offset*10000), [0, 20] if not offset else [20])
            apply("all_motion")
            self.assertEqual(self._qualified_clips(3000 + offset*10000), [0, 20])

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
    def test_native_media_keeps_ha_mp4_contract(self):
        from test_native_archive import native

        self.configure("monitor-1", "media-1")
        date = "2024-10-01"
        root = self.tmp / "videos" / "0" / "camera-1" / ("Tapo " + date)
        root.mkdir(parents=True)
        path = root / ("Tapo " + date + " event 10-00-00.mov")
        native(path)
        for _ in range(40):
            listing = self.get(CAM + "/recordings?day=" + date)
            if listing.json["clips"]:
                break
            time.sleep(0.15)
        item = listing.json["clips"][0]
        url = CAM + "/recordings/" + item["id"]
        with self.get(url) as result:
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.mimetype, "video/mp4")
            self.assertIn(b"mp4a", result.data)
            expected = result.data[5:40]
        with self.api.get(url, headers={**self.headers, "Range": "bytes=5-39"}) as seek:
            self.assertEqual(seek.status_code, 206)
            self.assertEqual(seek.data, expected)
        self.configure("monitor-1")
        self.assertEqual(self.get(url).status_code, 403)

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
