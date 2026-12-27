"""End-to-end requests between two Flask apps through an isolated HTTPS origin."""

import hashlib
import hmac
import json
import shutil
import socket
import ssl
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
from akealens.federation_archive import _playlist, _recording_link
from akealens.federation_transport import PATH, FederationError, destination, encode
from session_fixture import authenticate_fixture
from werkzeug.exceptions import BadGateway
from werkzeug.serving import WSGIRequestHandler, make_server


class Quiet(WSGIRequestHandler):
    def log_request(self, *a, **kw):
        pass


class FederationTest(unittest.TestCase):
    def node(self, name):
        root = self.tmp / name
        root.mkdir()
        db = Database(root / "tapo.db")
        self.addCleanup(db.close)
        db.migrate()
        settings = Settings(
            data_dir=root,
            secret_key=name,
            encryption_key=Vault.generate_key(),
            allow_private_hosts=True,
            daily_export_enabled=True,
        )
        owner = db.add_user("local", "admin", "Owner", "admin", "disabled")
        user = db.add_user("local", "viewer", "Viewer", "user", "disabled")
        vault = Vault(settings.encryption_key)
        cid = db.add_camera(
            0,
            name + " camera",
            "192.168.5.8",
            554,
            2020,
            "stream1",
            vault.encrypt("dummy"),
            vault.encrypt("dummy"),
        )
        db.set_camera_status(cid, status="online", enabled=1)
        app = create_app(settings, db)
        app.testing = True
        state = app.extensions["akealens"]
        self.addCleanup(state["timeline_indexer"].thread.join, 3)
        self.addCleanup(state["timeline_indexer"].close)
        self.addCleanup(state["live_manager"].close)
        return app, state["federation"], owner, user

    def browser(self, app, uid):
        client = app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(app.extensions["akealens"]["db"], session, uid)
        return client

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.edge, self.remote, self.owner, _ = self.node("edge")
        self.base, self.fed, self.admin, self.regular = self.node("base")
        self.server = make_server(
            "127.0.0.1", 0, self.edge, threaded=True, ssl_context="adhoc", request_handler=Quiet
        )
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        ).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        port = self.server.server_port
        with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with ctx.wrap_socket(sock, server_hostname="edge.test") as tls:
                pin = hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()
        self.addr = destination("10.1.1.1", "edge.test", pin, port)
        connect = socket.create_connection

        def local(endpoint, *a, **kw):
            self.assertEqual(endpoint, ("10.1.1.1", port))
            return connect(("127.0.0.1", port), *a, **kw)

        self.enterContext(
            patch("akealens.federation_transport.socket.create_connection", side_effect=local)
        )
        self.client = self.browser(self.base, self.admin)
        self.viewer = self.browser(self.base, self.regular)
        self.issuer = self.browser(self.edge, self.owner)
        self.prefix = "/federation/" + self.remote.config["site"]
        self.day = "2024-10-01"
        self.timeline = self.prefix + "/api/timeline/1?day=" + self.day
        self.clip = (
            self.tmp
            / "edge"
            / "videos"
            / "0"
            / "camera-1"
            / ("Tapo " + self.day)
            / ("Tapo " + self.day + " event 10-00-00.mp4")
        )
        self.clip.parent.mkdir(parents=True)
        self.media = self.prefix + "/media/1/" + self.day + "/" + self.clip.name

    def pair(self, grants=("live", "archive", "ptz", "export")):
        code = self.remote.issue(self.remote.db.user_by_id(self.owner), "Thailand", {"1": list(grants)})
        self.fed.connect("Basel", self.addr, code)
        peer = self.fed.config["out"][self.remote.config["site"]]
        self.assertEqual(self.fed.inventory(self.admin)[0]["name"], "edge camera")
        self.assertEqual(self.fed.inventory(self.regular), [])
        return peer

    def test_admin_settings_enroll_revoke(self):
        self.assertEqual(self.viewer.get("/settings/federation").status_code, 403)
        self.assertEqual(self.client.post("/settings/federation").status_code, 400)
        self.assertEqual(self.client.get("/settings/federation").status_code, 200)
        page = self.issuer.post(
            "/settings/federation",
            data={
                "csrf_token": "test",
                "operation": "issue",
                "name": "Thailand",
                "camera-1": ["archive", "live"],
            },
        )
        code = self.remote.pairing[0]
        self.assertIn(code.encode(), page.data)
        page = self.client.post(
            "/settings/federation",
            data=dict(self.addr, operation="prepare", name="Basel", code=code, csrf_token="test"),
            follow_redirects=True,
        )
        self.assertIn(self.remote.config["site"].encode(), page.data)
        self.assertFalse(self.remote.config["in"])
        self.assertNotIn(code.encode(), page.data)
        pair = {"ticket": self.fed.pending[2], "operation": "pair", "csrf_token": "test"}
        self.assertEqual(
            self.browser(self.base, self.admin).post("/settings/federation", data=pair).status_code, 403
        )
        page = self.client.post("/settings/federation", data=pair, follow_redirects=True)
        self.assertIn(b"Thailand", page.data)
        self.assertIn(b"edge camera", page.data)
        self.assertNotIn(code.encode(), page.data)
        self.assertIsNone(self.remote.pairing)
        self.assertEqual(self.viewer.get(self.timeline).status_code, 403)
        response = self.client.post(
            "/settings/federation",
            data={
                "csrf_token": "test",
                "operation": "users",
                "site": self.remote.config["site"],
                "u2-camera-1": ["live", "talk", "export", "archive"],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.fed.inventory(self.regular)[0]["grants"], ["archive", "live"])
        self.assertEqual(self.viewer.get(self.timeline).status_code, 200)
        main = self.viewer.get("/")
        self.assertIn((self.remote.config["site"] + ".1").encode(), main.data)
        self.issuer.post(
            "/settings/federation",
            data={"csrf_token": "test", "operation": "revoke", "site": self.fed.config["site"]},
        )
        self.assertEqual(self.viewer.get(self.timeline).status_code, 403)
        self.fed.refresh(self.fed.config["out"][self.remote.config["site"]])
        self.assertEqual(self.fed.inventory(self.regular), [])

    def test_wrong_pin_expiry_and_plain_http(self):
        code = self.remote.issue(self.remote.db.user_by_id(self.owner), "Edge", {"1": ["live"]})
        with self.assertRaises(FederationError):
            self.fed.connect("Basel", dict(self.addr, pin="0" * 64), code)
        self.assertTrue(self.remote.pairing)
        self.assertEqual(
            self.edge.test_client()
            .post(
                PATH,
                json={
                    "api": 1,
                    "action": "pair",
                    "code": code,
                    "site": self.fed.config["site"],
                    "name": "Basel",
                },
            )
            .status_code,
            403,
        )
        with (
            patch("akealens.federation_sites.time.monotonic", return_value=time.monotonic() + 301),
            self.assertRaises(FederationError),
        ):
            self.fed.connect("Basel", self.addr, code)
        for ip in ("127.0.0.1", "8.8.8.8", "10.0.0.1/path", "localhost"):
            with self.assertRaises(ValueError):
                destination(ip)

    def test_signed_scope_and_one_use(self):
        peer = self.pair()
        secret = self.fed.vault.decrypt(peer["auth"])
        raw = encode(
            {
                "site": self.fed.config["site"],
                "action": "inventory",
                "api": 1,
                "nonce": "1" * 32,
                "time": int(time.time()),
            }
        )
        auth = "Akealens " + hmac.digest(secret.encode(), raw, "sha256").hex()

        def signed(value, body=raw):
            return self.edge.test_client().post(
                PATH,
                data=body,
                headers={"Authorization": value},
                content_type="application/json",
                base_url="https://edge.test",
            )

        self.assertEqual(signed("bogus").status_code, 403)
        self.assertEqual(signed(auth, raw + b" ").status_code, 403)
        self.assertEqual(signed(auth).status_code, 200)
        self.assertEqual(signed(auth).status_code, 403)
        for cid, action in [(2, "archive"), (1, "talk"), (1, "delete"), (1, "admin")]:
            with self.assertRaises(FederationError):
                self.fed.post(peer, cid, action, {})
        self.assertNotIn(secret, json.dumps(self.fed.config))
        self.assertNotIn(secret, json.dumps(self.remote.config))

    def test_http_range_and_local_permissions(self):
        peer = self.pair()
        self.clip.write_bytes(b"abcdefghijkl")
        self.assertEqual(self.viewer.get(self.media).status_code, 403)
        with self.client.get(self.media, headers={"Range": "bytes=2-5"}) as res:
            self.assertEqual(res.status_code, 206)
            self.assertEqual(res.headers.get("Content-Range"), "bytes 2-5/12")
            self.assertEqual(res.data, b"cdef")
        self.assertEqual(self.client.get(self.media, headers={"Range": "bytes=13-"}).status_code, 416)
        self.assertEqual(self.client.get(self.media.replace("/media/1/", "/media/2/")).status_code, 403)
        self.remote.db.set_camera_status(1, status="offline")
        self.fed.refresh(peer)
        self.assertEqual(self.fed.inventory(self.admin)[0]["status"], "offline")
        with patch.object(self.fed, "post", side_effect=FederationError()):
            self.fed.refresh(peer)
            self.assertFalse(self.fed.inventory(self.admin))
        self.fed.refresh(peer)
        self.assertEqual(len(self.fed.inventory(self.admin)), 1)

    def test_live_only_status(self):
        self.pair(("live",))
        self.clip.write_bytes(b"abcdefgh")
        self.assertEqual(self.client.get(self.timeline).json["events"], [])
        self.assertEqual(self.client.get(self.media).status_code, 403)
        self.assertEqual(
            self.client.post(
                self.prefix + "/cameras/1/live/ptz", data={"direction": "up", "csrf_token": "test"}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                self.prefix + "/api/export/1", json={}, headers={"X-CSRF-Token": "test"}
            ).status_code,
            403,
        )

    def test_isolated_inventories_restart_and_incompatibility(self):
        peer = self.pair(("live",))
        first = peer["site"]
        second = dict(peer, site="b" * 32, name="Second site")
        self.fed.change("out", second["site"], second)
        inventory = self.remote.describe(self.remote.config["in"][self.fed.config["site"]])
        with patch.object(
            self.fed, "post", return_value=dict(inventory, site=second["site"], timezone="Asia/Bangkok")
        ):
            self.fed.refresh(second)
        self.assertEqual(
            [(c["id"], c["site"]) for c in self.fed.inventory(self.admin)],
            [(1, first), (1, second["site"])],
        )
        self.assertEqual(
            self.client.get("/federation/" + second["site"] + "/api/timeline/1").json["timezone"],
            "Asia/Bangkok",
        )
        with patch.object(self.fed, "post", return_value=dict(inventory, api=2)):
            self.fed.refresh(peer)
        self.assertFalse(self.fed.allowed(self.admin, first, 1, "live"))
        self.assertTrue(self.fed.allowed(self.admin, second["site"], 1, "live"))
        self.assertEqual(self.fed.snapshots[first]["error"], 409)
        self.fed.refresh(peer)
        self.assertTrue(self.fed.allowed(self.admin, first, 1, "live"))
        self.fed.snapshots[first]["valid"] = 0
        self.assertFalse(self.fed.allowed(self.admin, first, 1, "live"))
        self.fed.refresh(peer)
        self.fed.change("out", second["site"], None)
        from akealens.federation_sites import Federation

        with patch.object(Federation, "_snapshot"):
            restarted = Federation(self.base.extensions["akealens"])
        self.assertEqual(restarted.config, self.fed.config)
        restarted.refresh(peer)
        self.assertTrue(restarted.allowed(self.admin, first, 1, "live"))

    def test_transfer_checks_login_and_edge_grants_after_start(self):
        self.pair()
        self.clip.write_bytes(b"x" * 512000)
        with self.client.get(self.media, buffered=False) as response:
            self.assertEqual(response.status_code, 200)
            self.fed.db.revoke_login_sessions(self.admin)
            time.sleep(0.6)
            self.assertLess(len(response.data), self.clip.stat().st_size)
        controller = self.fed.config["site"]
        entry = self.remote.config["in"][controller]
        self.assertTrue(self.remote.edge_allowed(entry, 1, "live"))
        self.remote.change("in", controller, dict(entry, grants={"1": ["archive"]}))
        self.assertFalse(self.remote.edge_allowed(entry, 1, "live"))
        self.assertTrue(self.remote.edge_allowed(entry, 1, "archive"))
        self.remote.change("in", controller, None)
        self.assertFalse(self.remote.edge_allowed(entry, 1, "archive"))

    def test_bad_remote_metadata(self):
        for value in [
            "//edge/path",
            "/media/2/2025-01-01/c.mp4",
            "/media/1/2025-01-01/..%2Fc.mp4",
            "https://edge/media/1/2025-01-01/c.mp4",
        ]:
            with self.assertRaises(BadGateway):
                _recording_link(value, 1)
        with self.assertRaises(BadGateway):
            _playlist(b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="secret"\n')
        good = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1.000,\nseg-00000001.ts\n"
        self.assertEqual(_playlist(good), good)

    def test_ptz_and_hls(self):
        self.pair()
        url = self.prefix + "/cameras/1/live/"
        with patch("akealens.live.move_camera") as move:
            response = self.client.post(url + "ptz", data={"csrf_token": "test", "direction": "left"})
            self.assertEqual(response.status_code, 200)
            move.assert_called_once()
        token = "1" * 32
        manager = self.edge.extensions["akealens"]["live_manager"]
        manifest = b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1.000,\nseg-00000001.ts\n"
        with (
            patch.object(manager, "start", return_value=token),
            patch.object(
                manager, "stream_for", return_value=SimpleNamespace(profile="SD", route="shared")
            ),
            patch.object(manager, "get", side_effect=[(None, 202), (manifest, 200), (b"segment", 200)]),
        ):
            response = self.client.post(url + "start", data={"csrf_token": "test"})
            self.assertEqual(response.status_code, 200)
            playlist = response.json["playlist"]
            self.assertEqual(playlist, url + token + "/index.m3u8")
            self.assertEqual(self.client.get(playlist).status_code, 202)
            self.assertEqual(self.client.get(playlist).data, manifest)
            with self.client.get(url + token + "/seg-00000001.ts") as response:
                self.assertEqual(response.data, b"segment")

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_timeline_revision_and_stream(self):
        self.pair()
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
                "libx264",
                str(self.clip),
            ],
            check=True,
        )
        for _ in range(25):
            reply = self.client.get(self.timeline)
            self.assertEqual(reply.status_code, 200)
            if reply.json["events"]:
                break
            time.sleep(0.2)
        event = reply.json["events"][0]
        self.assertFalse(reply.json["remote_access"])
        self.assertNotIn("action_url", event)
        self.assertTrue(event["url"].startswith(self.prefix + "/media/1/"))
        self.assertTrue(event["preview"].startswith(self.prefix + "/api/timeline/1/"))
        with self.client.get(event["url"]) as res:
            self.assertEqual(res.data, self.clip.read_bytes())
        with self.client.get(event["preview"]) as res:
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.mimetype, "image/jpeg")
        known = self.client.get(self.timeline + "&known=" + reply.json["revision"])
        self.assertNotIn("events", known.json)
        start = self.client.post(
            self.prefix + "/api/export/1",
            json={"start": self.day + "T09:59:30", "end": self.day + "T10:01:00"},
            headers={"X-CSRF-Token": "test"},
        )
        self.assertEqual(start.status_code, 202)
        url = start.json["status_url"]
        self.assertTrue(url.startswith(self.prefix + "/api/export/1/status/"))
        self.assertEqual(self.browser(self.base, self.admin).get(url).status_code, 404)
        for _ in range(50):
            job = self.client.get(url)
            self.assertEqual(job.status_code, 200)
            if job.json.get("status") != "running":
                break
            time.sleep(0.2)
        self.assertEqual(job.json.get("status"), "ready", job.json)
        self.assertTrue(job.json["download"].startswith(self.prefix + "/api/export/1/download/"))
        with self.client.get(job.json["download"]) as output:
            self.assertEqual(output.status_code, 200)
            self.assertIn(b"ftyp", output.data[:32])
