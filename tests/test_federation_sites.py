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
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.app import create_app
from akealens.archive_detections import visible_detections
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.federation_archive import _playlist, _recording_link
from akealens.federation_transport import PATH, FederationError, destination, encode
from akealens.ptz import move_camera
from akealens.ptz_control import MANAGEMENT
from session_fixture import authenticate_fixture
from werkzeug.exceptions import BadGateway
from werkzeug.serving import WSGIRequestHandler, make_server


class Quiet(WSGIRequestHandler):
    def log_request(self, *a, **kw):
        pass


class FederationTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_browser_live_archive_and_logout(self):
        import os
        import re

        from playwright.sync_api import expect, sync_playwright

        # Disable the local fixture to prevent any network access to camera addresses.
        self.fed.db.set_camera_status(1, enabled=0, status="offline")
        peer = self.pair()
        site = peer["site"]
        camera_value = site + ".1"
        self.fed.state["settings"].save({"daily_export_enabled": False})
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=10",
                "-t",
                "7",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-threads",
                "1",
                "-g",
                "10",
                "-preset",
                "ultrafast",
                str(self.clip),
            ],
            check=True,
        )
        for _ in range(30):
            if self.client.get(self.timeline).json["events"]:
                break
            time.sleep(0.15)
        segments = self.tmp / "hls"
        segments.mkdir()
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(self.clip),
                "-c",
                "copy",
                "-hls_time",
                "1",
                "-hls_flags",
                "omit_endlist",
                "-hls_segment_filename",
                str(segments / "seg-%08d.ts"),
                str(segments / "index.m3u8"),
            ],
            check=True,
        )
        manager = self.remote.state["live_manager"]
        self.enterContext(patch.object(manager, "start", return_value="a" * 32))
        self.enterContext(
            patch.object(
                manager, "stream_for", return_value=SimpleNamespace(profile="SD", route="shared")
            )
        )
        self.enterContext(
            patch.object(
                manager, "get", side_effect=lambda cid, token, name: ((segments / name).read_bytes(), 200)
            )
        )
        move = self.enterContext(patch("akealens.live.move_camera"))
        server = make_server("127.0.0.1", 0, self.base, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        cookie = self.base.config["SESSION_COOKIE_NAME"]
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv("CHROMIUM_EXECUTABLE"),
                args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
            )
            page = browser.new_page(timezone_id="Asia/Bangkok")
            page.set_default_timeout(10000)
            page.context.add_cookies(
                [{"name": cookie, "value": self.client.get_cookie(cookie).value, "url": origin}]
            )
            requests = []
            errors = []
            page.on("request", lambda req: requests.append(req.url))
            page.on("pageerror", lambda error: errors.append(str(error)))
            if os.getenv("HLS_JS"):
                page.route(
                    "**/vendor/hls/hls.min.js", lambda route: route.fulfill(path=os.environ["HLS_JS"])
                )
            # Simulate a cold/expired cache and a slow site. No reload, duplicate
            # request or local player replacement while discovery is pending.
            self.fed.snapshots[site].update(valid=0, next=0)
            started, release = threading.Event(), threading.Event()
            refresh = self.fed.refresh

            def delayed(remote):
                started.set()
                release.wait(15)
                refresh(remote)

            with patch.object(self.fed, "refresh", side_effect=delayed) as worker:
                try:
                    page.goto(origin)
                    self.assertTrue(started.wait(1))
                    self.assertEqual(page.locator("#nvr-camera option[data-site]").count(), 0)
                    page.evaluate("window.originalVideo=document.getElementById('nvr-video')")
                    self.assertTrue(self.client.get("/api/federation/inventory").json["pending"])
                    self.assertEqual(self.viewer.get("/api/federation/inventory").json["cameras"], [])
                finally:
                    release.set()
                expect(page.locator("#nvr-camera option[data-site]")).to_have_count(1, timeout=10000)
                self.assertTrue(
                    page.evaluate("window.originalVideo===document.getElementById('nvr-video')")
                )
                worker.assert_called_once()
            camera = page.locator("#nvr-camera")
            expect(camera).to_have_value("1")
            expect(page.locator(".nvr-export")).to_be_hidden()
            # Returning to a long-idle tab also updates camera availability.
            self.fed.snapshots[site].update(valid=0, next=0)
            self.remote.db.set_camera_status(1, enabled=0, status="offline")
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            remote_option = page.locator("#nvr-camera option[data-site]")
            expect(remote_option).to_have_attribute("data-enabled", "0", timeout=10000)
            self.remote.db.set_camera_status(1, enabled=1, status="online")
            self.fed.refresh(peer)
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            expect(remote_option).to_have_attribute("data-enabled", "1", timeout=10000)
            self.assertTrue(page.evaluate("window.originalVideo===document.getElementById('nvr-video')"))
            camera.select_option(camera_value)
            expect(page.locator("#nvr-quality")).to_have_value("sd")
            expect(page.locator("#nvr-talk")).to_be_hidden()
            expect(page.locator("#nvr-date-title")).to_contain_text(self.fed.snapshots[site]["timezone"])
            with page.expect_response("**/live/*/index.m3u8") as response:
                page.locator("#nvr-quality").select_option("hls")
            self.assertEqual(response.value.status, 200)
            if page.evaluate("""()=>window.Hls?.isSupported() ||
                    document.querySelector('#nvr-video').canPlayType('application/vnd.apple.mpegurl')"""):
                page.wait_for_function("""()=>{const v=document.querySelector('#nvr-video');
                    return v.currentTime>0 && v.videoWidth>0;}""")
            page.evaluate("""()=>{const v=document.querySelector('#nvr-video');
                window.ptzPlayback=[v.src,v.srcObject,v.muted,v.volume];}""")
            with page.expect_response("**/live/ptz") as opened:
                page.locator("#nvr-ptz-toggle").click()
            self.assertEqual(opened.value.status, 200)
            expect(page.locator("#nvr-ptz-pad")).to_be_visible()
            expect(page.locator("#nvr-ptz-settings")).to_be_hidden()
            with page.expect_response("**/live/ptz") as moved:
                page.locator('[data-ptz-edge="left"]').click()
            self.assertEqual(moved.value.status, 200)
            expect(page.locator("#nvr-ptz-state")).not_to_be_empty()
            page.keyboard.press("Escape")
            expect(page.locator("#nvr-ptz-pad")).to_be_hidden()
            self.assertTrue(page.evaluate("""()=>{const v=document.querySelector('#nvr-video');
                return v===originalVideo && [v.src,v.srcObject,v.muted,v.volume].every((x,i)=>x===ptzPlayback[i]);}"""))
            expect(camera).to_have_value(camera_value)
            expect(page.locator("#nvr-quality")).to_have_value("hls")
            date = page.locator("#nvr-date")
            date.fill(self.day)
            page.wait_for_function(
                """prefix=>{const v=document.querySelector('#nvr-video');
                return v.currentSrc.includes(prefix+'/media/1/')&&v.readyState>=2&&v.videoWidth>0;}""",
                arg=self.prefix,
            )
            move.assert_called_once()
            expect(page.locator("#nvr-files")).to_be_visible()
            self.assertIn("camera=" + camera_value, page.locator("#nvr-files").get_attribute("href"))
            page.locator(".export-range summary").click()
            page.locator("#export-start").fill(self.day + "T09:59:30")
            page.locator("#export-end").fill(self.day + "T10:01:00")
            page.locator("#nvr-export").click()
            download = page.locator("#nvr-export-download")
            expect(download).to_be_visible(timeout=15000)
            with page.expect_download() as ready:
                download.click()
            self.assertIn(b"ftyp", ready.value.path().read_bytes()[:32])
            camera.select_option("1")
            expect(download).not_to_have_attribute("href", re.compile(".+"))
            self.assertTrue(
                any(url.startswith(origin + self.prefix + "/cameras/1/live/") for url in requests)
            )
            self.assertFalse(any(url.startswith("https://") for url in requests))
            grant = self.remote.config["in"][self.fed.config["site"]]
            self.remote.change("in", grant["site"], dict(grant, grants={"1": ["live"]}))
            self.fed.refresh(peer)
            page.reload()
            camera.select_option(camera_value)
            expect(page.locator("#nvr-calendar-panel")).to_be_hidden()
            expect(page.locator("#nvr-date")).to_be_hidden()
            # Now authorize only the archive. No live producer should be requested.
            camera.select_option("1")
            self.remote.change("in", grant["site"], dict(grant, grants={"1": ["archive"]}))
            self.fed.refresh(peer)
            page.reload()
            requests.clear()
            camera.select_option(camera_value)
            expect(page.locator("#timeline-app")).to_have_attribute("data-mode", "archive")
            expect(page.locator("#nvr-live")).to_be_disabled()
            expect(page.locator("#nvr-ptz-toggle")).to_be_hidden()
            expect(page.locator("#nvr-date-title")).to_contain_text(self.fed.snapshots[site]["timezone"])
            self.assertFalse(any(self.prefix + "/cameras/" in url for url in requests))
            date.fill(self.day)
            expect(page.locator("#nvr-video")).to_have_attribute("src", re.compile(".*/media/1/.*"))
            self.remote.change("in", grant["site"], None)
            page.locator("#nvr-refresh").click()
            expect(date).to_have_value("")
            expect(page.locator("#nvr-events")).to_be_empty()
            expect(page.locator("#nvr-video")).not_to_have_attribute("src", re.compile(".+"))
            camera.select_option("1")
            expect(date).not_to_have_value("")
            self.fed.db.revoke_login_sessions(self.admin)
            page.locator("#nvr-refresh").click()
            page.wait_for_url("**/login*")
            self.assertFalse(errors, errors)
            browser.close()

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
        self.addCleanup(self.fed.state['ptz'].quit.set)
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
        self.assertEqual(self.fed.inventory(self.regular), self.fed.inventory(self.admin))
        return peer

    def test_passive_contact_in_both_directions_does_not_extend_grants(self):
        peer = self.pair()
        remote = peer["site"]
        controller = self.fed.config["site"]
        self.fed.db.save_preferences(self.admin, language="en")
        self.remote.db.save_preferences(self.owner, language="en")
        cached = self.fed.snapshots[remote]
        valid_until = cached["valid"]
        self.assertTrue(self.remote.last_contact("in", controller)["recent"])
        self.remote.contacts.clear()
        self.fed.contacts.clear()
        with self.assertRaises(FederationError):
            self.fed.post(peer, 1, "purge", {})
        self.assertFalse(self.fed.contacts or self.remote.contacts)
        self.assertEqual(self.viewer.get(self.timeline).status_code, 200)
        self.assertTrue(self.fed.contacts and self.remote.contacts)
        self.assertEqual(valid_until, cached["valid"])
        cached["valid"] = 0
        cached["at"] = 1
        with patch.object(self.fed, "_snapshot") as poll, patch.object(self.fed, "refresh") as refresh:
            for actor in (self.client, self.issuer):
                html = actor.get("/settings/integrations").text.split("<main", 1)[1].split("</main>", 1)[0]
                self.assertIn("Last successful contact", html)
                self.assertNotIn(peer["auth"], html)
                self.assertNotIn(peer["ip"], html)
            self.fed.contacts.clear()
            html = self.client.get("/settings/integrations").text.split("<main", 1)[1].split("</main>", 1)[0]
            self.assertIn("Over 5 minutes ago", html)
            self.assertNotIn("No recent check", html)
            cached["error"] = 503
            self.assertIn("Offline", self.client.get("/settings/integrations").text)
            poll.assert_not_called()
            refresh.assert_not_called()
        self.assertFalse(cached["valid"])
        self.fed.change("out", remote, None)
        self.fed.note_contact("out", peer)
        self.assertFalse(self.fed.contacts)

    def test_admin_settings_enroll_revoke(self):
        def stamp(client):
            return re.search(
                r'name="revision" value="([^"]+)"', client.get("/settings/federation").text
            )[1]

        self.assertEqual(self.viewer.get("/settings/federation").status_code, 403)
        self.assertEqual(self.client.post("/settings/federation").status_code, 400)
        self.assertEqual(self.client.get("/settings/federation").status_code, 200)
        name = {"csrf_token": "test", "operation": "rename", "revision": stamp(self.issuer),
                "name": "Thailand"}
        self.assertEqual(self.issuer.post("/settings/federation", data=name).status_code, 302)
        name["name"] = "old value"
        self.assertEqual(self.issuer.post("/settings/federation", data=name).status_code, 409)
        # Imported legacy grant. New pairing modes never issue removal rights.
        code = self.remote.issue(self.remote.db.user_by_id(self.owner), "Thailand",
                                 {"1": ["archive", "delete", "live", "purge"]})
        page = self.client.post(
            "/settings/federation",
            data=dict(self.addr, operation="prepare", name="Basel", code=code, csrf_token="test"),
            follow_redirects=True,
        )
        self.assertIn(self.remote.config["site"].encode(), page.data)
        # Verify the pin through a trusted channel before confirming. This
        # warning stays visible even when the field help remains closed.
        self.assertIn(f'SHA-256 · {self.addr["pin"]}</p><p class="alert alert-warning">', page.text)
        self.assertFalse(self.remote.config["in"])
        self.assertNotIn(code.encode(), page.data)
        pair = {"ticket": self.fed.pending[2], "operation": "pair", "csrf_token": "test"}
        cancel = dict(pair, operation="cancel_review")
        self.assertEqual(self.client.post("/settings/federation", data=cancel).status_code, 302)
        self.assertIsNone(self.fed.pending)
        self.assertEqual(self.client.post("/settings/federation", data=pair).status_code, 403)
        self.client.post("/settings/federation", data=dict(
            self.addr, operation="prepare", code=code, csrf_token="test"))
        pair["ticket"] = self.fed.pending[2]
        self.assertEqual(
            self.browser(self.base, self.admin).post("/settings/federation", data=pair).status_code, 403
        )
        page = self.client.post("/settings/federation", data=pair, follow_redirects=True)
        self.assertIn(b"Thailand", page.data)
        self.assertIn(b"edge camera", page.data)
        self.assertNotIn(code.encode(), page.data)
        self.assertIsNone(self.remote.pairing)
        self.assertEqual(self.viewer.get(self.timeline).status_code, 200)
        self.assertEqual(self.client.post("/settings/federation",
                                         data={"csrf_token": "test", "operation": "users"}).status_code, 400)
        self.assertEqual(self.fed.inventory(self.regular)[0]["grants"], ["archive", "live"])
        self.assertEqual(self.fed.inventory(self.admin)[0]["grants"], ["archive", "live"])
        site = self.remote.config["site"]
        self.fed.db.save_role("user", "user", {site + ".1": ["live", "archive", "delete", "purge"]})
        for role in ("user", "admin"):
            self.assertFalse({"purge", "delete"}.intersection(self.fed.db.rights(role, 1, site)))
        self.assertEqual(self.viewer.get(self.timeline).status_code, 200)
        main = self.viewer.get("/")
        self.assertIn((self.remote.config["site"] + ".1").encode(), main.data)
        edit = {"csrf_token": "test", "operation": "share", "site": self.fed.config["site"],
                "revision": stamp(self.issuer), "camera-1": "live"}
        self.assertEqual(self.issuer.post("/settings/federation", data=edit).status_code, 302)
        self.assertEqual(self.remote.config["in"][edit["site"]]["grants"]["1"], ["archive", "delete", "live", "purge"])
        edit["off-camera-1"] = "archive"
        self.assertEqual(self.issuer.post("/settings/federation", data=edit).status_code, 302)
        self.assertEqual(self.remote.config["in"][edit["site"]]["grants"]["1"], ["live"])
        self.assertEqual(self.issuer.post("/settings/federation", data=edit).status_code, 409)
        self.issuer.post(
            "/settings/federation",
            data={"csrf_token": "test", "operation": "revoke", "site": self.fed.config["site"],
                  "revision": stamp(self.issuer)},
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
        for cid, action in [(2, "archive"), (1, "talk"), (1, "delete"), (1, "purge"), (1, "admin")]:
            with self.assertRaises(FederationError):
                self.fed.post(peer, cid, action, {})
        self.assertNotIn(secret, json.dumps(self.fed.config))
        self.assertNotIn(secret, json.dumps(self.remote.config))

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_native_media_range_compatibility_and_grants(self):
        from test_native_archive import native

        self.pair()
        path = self.clip.with_suffix(".mov")
        native(path)
        media = self.media[:-4] + ".mov"
        with self.client.get(media, headers={"Range": "bytes=20-70"}) as original:
            self.assertEqual(original.status_code, 206)
            self.assertEqual(original.mimetype, "video/quicktime")
            self.assertEqual(original.data, path.read_bytes()[20:71])
        compatible = media + "?compatible=1"
        with self.client.get(compatible + "&download=1") as export:
            self.assertEqual(export.status_code, 200)
            self.assertEqual(export.mimetype, "video/mp4")
            self.assertIn(self.clip.name, export.headers["Content-Disposition"])
            self.assertNotEqual(export.data, path.read_bytes())
            expected = export.data[20:71]
        with self.client.get(compatible, headers={"Range": "bytes=20-70"}) as seek:
            self.assertEqual(seek.status_code, 206)
            self.assertEqual(seek.data, expected)
        self.fed.db.save_role("user", "user", {self.remote.config["site"] + ".1": ["live"]})
        self.assertEqual(self.viewer.get(compatible).status_code, 403)
        self.assertEqual(self.viewer.get(media + "?download=1").status_code, 403)

    def test_http_range_and_local_permissions(self):
        peer = self.pair()
        self.clip.write_bytes(b"abcdefghijkl")
        self.fed.db.save_role("user", "user", {peer["site"] + ".1": []})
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

    def test_manual_deactivation_keeps_archive_and_export_only(self):
        self.remote.db.set_talk_secret(1, self.remote.vault.encrypt("speaker-password"))
        peer = self.pair(("live", "talk", "archive", "ptz", "export"))
        grant = self.remote.config["in"][self.fed.config["site"]]
        self.clip.write_bytes(b"abcdefghijkl")
        self.assertTrue(self.remote.edge_allowed(grant, 1, "talk"))
        self.assertEqual(self.issuer.post("/cameras/1/deactivate", data={
            "csrf_token": "test", "confirm": "yes"
        }).status_code, 303)
        # The edge must enforce the new state even before the next inventory refresh.
        for action in ("live", "talk", "ptz", "hls"):
            self.assertFalse(self.remote.edge_allowed(grant, 1, action))
        with patch("akealens.live.move_camera") as move:
            self.assertEqual(self.viewer.post(self.prefix + "/cameras/1/live/ptz", data={
                "direction": "up", "csrf_token": "test"
            }).status_code, 403)
            move.assert_not_called()
        self.fed.refresh(peer)
        self.assertFalse(self.fed.inventory(self.admin)[0]["enabled"])
        self.assertNotIn("speaker-password", json.dumps(self.remote.describe(grant)))
        for suffix in ("", "?download=1"):
            with self.client.get(self.media + suffix, headers={"Range": "bytes=1-3"}) as res:
                self.assertEqual(res.status_code, 206)
                self.assertEqual(res.data, b"bcd")

    def test_directional_control_ceiling_and_role_after_refresh(self):
        peer = self.pair()
        url = self.prefix + "/cameras/1/live/ptz"
        form = {"direction": "up", "csrf_token": "test"}
        with patch("akealens.live.move_camera") as move:
            self.assertEqual(self.viewer.post(url, data=form).status_code, 200)
            self.fed.db.save_role("user", "user", {peer["site"] + ".1": ["live"]})
            self.assertEqual(self.viewer.post(url, data=form).status_code, 403)
            controller = self.fed.config["site"]
            edge = self.remote.config["in"][controller]
            self.remote.change("in", controller, dict(edge, grants={"1": ["live"]}))
            self.fed.refresh(peer)
            self.assertEqual(self.client.post(url, data=form).status_code, 403)
            self.remote.change("in", controller, edge)
            self.fed.refresh(peer)
            self.assertTrue(self.fed.allowed(self.admin, peer["site"], 1, "ptz"))
            self.assertEqual(self.viewer.post(url, data=form).status_code, 403)
            move.assert_called_once()

    def test_direction_only_edge_cannot_turn_a_hold_or_fine_tap_into_a_coarse_step(self):
        self.pair()
        url = self.prefix + "/cameras/1/live/ptz"
        # 1.0 only understands the old direction-only PTZ endpoint.
        self.remote.handlers.pop("ptz_gesture")
        legacy = self.remote.handlers["ptz"] = Mock(return_value={"ok": True})
        for command in (dict(action="begin"), dict(action="move", fine="1"),
                        dict(action="move", hold="1"), dict(action="keep"), dict(action="stop")):
            form = dict(command, token="a"*32, direction="left", csrf_token="test")
            self.assertEqual(self.viewer.post(url, data=form).status_code, 403)
        legacy.assert_not_called()
        response = self.viewer.post(url, data=dict(direction="left", csrf_token="test"))
        self.assertEqual(response.status_code, 200)
        legacy.assert_called_once()

    def test_stream_only_ptz_owner_resolves_orientation_for_matching_local_ids(self):
        peer = self.pair(("live", "ptz"))
        target = self.prefix + "/cameras/1/live/ptz"
        controls = self.remote.state["ptz"]
        ch = controls.channel(1)
        self.fed.db.set_camera_status(1, ptz_inverted=1)
        self.fed.db.save_camera_check(self.fed.db.camera_by_id(1), None, 'camera', True,
                                      dict(info=dict(model='C200'), flip='center'))
        self.enterContext(patch("akealens.live.safe_context", return_value=SimpleNamespace(onvif_netloc="owner.test")))
        discovery = self.enterContext(patch("akealens.ptz.discover", return_value=("ptz", "p", "")))
        moves, identities = [], []

        def wire(ctx, url, body, timeout):
            if 'GetDeviceInformation' in body:
                identities.append(url)
                return ('<Envelope><GetDeviceInformationResponse><Manufacturer>tp-link</Manufacturer>'
                        f'<Model>Tapo {model}</Model></GetDeviceInformationResponse></Envelope>')
            moves.append(ET.fromstring(body))
            ch.active[1].set()

        def control(*args, **kw):
            return move_camera(*args, call=wire, **kw)

        self.enterContext(patch("akealens.live.move_camera", side_effect=control))
        for model, inverted in [('C210', 0), ('C200', 1)]:
            self.remote.db.set_camera_status(1, ptz_inverted=inverted, onvif_port=2020 + inverted)
            for kind, speed in [('legacy', .5), ('fine', .3), ('large', .5)]:
                for index, arrow in enumerate(('right', 'up', 'left', 'down')):
                    ch.last_move = 0
                    moves.clear()
                    # An old controller has no model metadata or PTZ capabilities.
                    if kind == 'legacy':
                        self.fed.post(peer, 1, 'ptz', dict(direction=arrow))
                    else:
                        form = dict(direction=arrow, csrf_token='test', action='begin', fine=int(kind == 'fine'),
                                    token=f'{inverted}{int(kind == "fine")}{index}'.zfill(32),
                                    ptz_inverted=str(1-inverted), reverse_velocity='y', flip='center')
                        self.assertEqual(self.viewer.post(target, data=form).status_code, 200)
                        self.assertTrue(ch.lock.acquire(timeout=1))
                        ch.lock.release()
                    self.assertEqual(len(moves), 2)
                    self.assertTrue(moves[0].tag.endswith('ContinuousMove'))
                    self.assertTrue(moves[1].tag.endswith('Stop'))
                    axis = 'xy'[index % 2]
                    self.assertEqual(float(moves[0].find('.//{*}PanTilt').get(axis)),
                                     speed if index < 2 else -speed)
        self.assertEqual(identities, ['http://owner.test/onvif/device_service'] * 2)
        discovery.return_value = ("ptz", "p", "/TranslationGenericSpace")
        moves.clear()
        ch.last_move = 0
        self.fed.post(peer, 1, 'ptz', dict(direction='right'))
        self.assertEqual(len(moves), 1)
        self.assertEqual(float(moves[0].find('.//{*}PanTilt').get('x')), .12)

    def test_first_federated_set_home_initializes_return_only_on_the_camera_site(self):
        _, controls = self.setup_editor()
        url = self.prefix + '/cameras/1/live/ptz'
        camera = self.remote.db.camera_by_id(1)
        local = self.fed.state['ptz']
        before = local.load(self.fed.db.camera_by_id(1))
        with patch('akealens.live.safe_context'), patch('akealens.ptz_control.Positioning') as device:
            device.return_value.stable.return_value = [.25, -.2]
            reply = self.viewer.post(url, data=dict(action='set_home', mode='camera', editor='1',
                                                     revision=controls.load(camera)['revision'], csrf_token='test'))
        self.assertEqual(reply.status_code, 200)
        self.assertEqual((reply.json['delay'], reply.json['reconnect']), (60, True))
        cfg = controls.load(camera)
        self.assertEqual((cfg['fixed'], cfg['delay'], cfg['reconnect']), ([.25, -.2], 60, True))
        self.assertEqual(local.load(self.fed.db.camera_by_id(1)), before)

    def test_control_only_fixed_return_runs_on_owner_after_disconnect(self):
        peer = self.pair(('live', 'ptz', 'ptz_recall', 'ptz_patrol'))
        url = self.prefix + '/cameras/1/live/ptz'
        controls = self.remote.state['ptz']
        camera = self.remote.db.camera_by_id(1)
        target = [.25, -.2]
        controls.store(camera, dict(controls.load(camera), mode='fixed', fixed=target, delay=60, reconnect=True))
        cfg = controls.load(camera)
        self.fed.db.save_role('user', 'user', {peer['site'] + '.1': ['live', 'ptz', 'ptz_recall', 'ptz_patrol']})

        def send(action):
            return self.viewer.post(url, data=dict(action=action, direction='right', mode='fixed',
                                                   revision=cfg['revision'], delay=0, csrf_token='test'))

        def move(*args, **kw):
            kw['on_dispatch']()

        with patch('akealens.live.safe_context'), patch('akealens.live.move_camera', side_effect=move), \
                patch('akealens.ptz_control.Positioning') as device:
            self.assertEqual(send('move').status_code, 200)
            for denied in ('set_home', 'fixed', 'configure'):
                self.assertEqual(send(denied).status_code, 403)
            ch = controls.channel(1)
            self.assertGreater(ch.deadline, time.monotonic() + 50)
            self.assertFalse(self.fed.state['ptz'].channel(1).deadline)
            self.fed.db.save_role('user', 'user', {peer['site'] + '.1': []})
            ch.manual_until = 0
            ch.deadline = time.monotonic() - 1
            with patch.object(self.fed, 'post', side_effect=AssertionError('controller unavailable')):
                controls.tick(camera, controls.load(camera), ch)
            device.return_value.go.assert_called_once()
            self.assertEqual(device.return_value.go.call_args.args[0], target)
        self.assertEqual(controls.load(camera), cfg)

    def test_federated_hold_requires_both_grants_for_every_renewal(self):
        peer = self.pair()
        controls = self.edge.extensions['akealens']['ptz']
        controller = self.fed.config["site"]
        edge = self.remote.config["in"][controller]
        url = self.prefix + "/cameras/1/live/ptz"
        started, done = threading.Event(), threading.Event()
        motion = []

        def send(action, code, client=None):
            form = dict(action=action, token='d'*32, direction='up', csrf_token='test')
            self.assertEqual((client or self.viewer).post(url, data=form).status_code, code)

        def drive(ctx, direction, **kw):
            started.set()
            end = time.monotonic() + 3
            while time.monotonic() < end and kw['sustain']() and kw['allowed']():
                motion.append(direction)
                kw['cancelled'].wait(.03)
            done.set()

        with patch("akealens.live.safe_context"), patch("akealens.live.move_camera", side_effect=drive) as move:
            send("begin", 200)
            self.assertTrue(started.wait(1))
            send("keep", 200)
            self.fed.db.save_role("user", "user", {peer["site"] + ".1": ["live"]})
            send("keep", 403)
            self.remote.change("in", controller, dict(edge, grants={"1": ["live"]}))
            send("keep", 403, self.client)
            self.assertTrue(done.wait(1.2))
            self.assertTrue(controls.channel(1).lock.acquire(timeout=1))
            controls.channel(1).lock.release()
            self.assertIn('up', motion)
            self.remote.change("in", controller, edge)
            send("keep", 429, self.client)
            send("begin", 429, self.client)
            move.assert_called_once()

    def test_federated_home_needs_both_sites_even_for_a_linked_preset(self):
        peer = self.pair(("live", "ptz"))
        controller = self.fed.config["site"]
        edge = self.remote.config["in"][controller]
        key = peer["site"] + ".1"
        scope = ["live", "ptz", "ptz_manage", "ptz_recall", "ptz_settings"]
        self.remote.change("in", controller, dict(edge, grants={"1": [*scope, "ptz_home"]}))
        self.fed.refresh(peer)
        url = self.prefix + "/cameras/1/live/ptz"
        controls = self.edge.extensions["akealens"]["ptz"]
        cam = self.remote.db.camera_by_id(1)

        def send(client, action, status=200, **data):
            data.setdefault("revision", str(controls.load(cam)["revision"]))
            result = client.post(url, data=dict(data, action=action, csrf_token="test"))
            self.assertEqual(result.status_code, status, (action, result.get_json(silent=True)))
            return result.get_json(silent=True)

        with patch("akealens.live.safe_context"), patch("akealens.ptz_control.Positioning") as device:
            device.return_value.stable.return_value = [.2, -.4]
            send(self.viewer, "save", 403, name="Gate")
            saved = send(self.client, "save", name="Gate")
            preset = next(iter(saved["presets"]))
            send(self.client, "configure", mode="preset", linked=preset)
            self.fed.db.save_role("user", "user", {key: scope})
            device.return_value.go.return_value = [.2, -.4]
            send(self.viewer, "recall", preset=preset)
            self.assertEqual(device.return_value.go.call_args.args[0], [.2, -.4])
            send(self.viewer, "fixed", 403, rights="ptz_home")
            send(self.viewer, "set_home", 403, mode="preset", rights="ptz_home")
            renamed = send(self.viewer, "rename", preset=preset, name="Entry")
            self.assertEqual(renamed["presets"][preset]["uses"], ["home"])
            self.assertEqual(controls.load(cam)["linked"], preset)
            send(self.viewer, "save", 403, name="New gate", preset=preset, rights="ptz_home")
            send(self.viewer, "remove", 403, preset=preset)
            send(self.viewer, "configure", 403, mode="camera")
            self.fed.db.save_role("user", "user", {key: [*scope, "ptz_home"]})
            # The edge must reject writes even before the controller's cached
            # inventory reflects a revocation at the source.
            self.remote.change("in", controller, dict(edge, grants={"1": scope}))
            send(self.viewer, "save", 403, name="New gate", preset=preset)
            send(self.client, "fixed", 403)
            send(self.client, "set_home", 403, mode="preset")
            self.assertEqual(controls.load(cam)["presets"][preset]["position"], [.2, -.4])
            device.return_value.stable.assert_called_once()
            self.remote.change("in", controller, dict(edge, grants={"1": [*scope, "ptz_home"]}))
            device.return_value.stable.return_value = [.3, .7]
            send(self.viewer, "save", name="New gate", preset=preset)
            self.assertEqual(controls.load(cam)["presets"][preset]["position"], [.3, .7])
            send(self.viewer, "set_home", mode="preset")
            self.assertEqual(controls.load(cam)["mode"], "fixed")
            self.fed.db.revoke_login_sessions(self.regular)
            self.assertIn(self.viewer.post(url, data=dict(action="recall", preset=preset,
                                                        csrf_token="test")).status_code, (302, 401, 403))
            device.return_value.go.assert_called_once()

    def setup_editor(self):
        peer = self.pair(("live", "ptz"))
        for fed, name in ((self.remote, 'Edge entrance'), (self.fed, 'Private local camera')):
            cam = fed.db.camera_by_id(1)
            cid = fed.db.add_camera(0, name, "192.0.2.2", 554, 2020, "stream1",
                                    cam["username_enc"], cam["password_enc"])
            self.assertEqual(cid, 2)
            fed.db.set_camera_status(cid, status='online', enabled=1)
        controller = self.fed.config["site"]
        edge = self.remote.config["in"][controller]
        self.remote.change("in", controller, dict(edge, grants={"1": list(MANAGEMENT), "2": list(MANAGEMENT)}))
        self.fed.refresh(peer)
        self.fed.db.save_role("user", "user", {peer["site"] + "." + str(i): list(MANAGEMENT) for i in (1, 2)})
        controls = self.remote.state["ptz"]
        for i in (1, 2):
            cam = self.remote.db.camera_by_id(i)
            controls.store(cam, dict(controls.load(cam), presets={"gate": {"name": "Gate", "position": [.2, .3]}}))
        return peer, controls

    def test_remote_editor_checks_both_sites_preserves_hidden_rule_and_rejects_cycles(self):
        peer, controls = self.setup_editor()
        site, controller = peer["site"], self.fed.config["site"]
        url = self.prefix + "/cameras/{}/live/ptz"
        edge = self.remote.config["in"][controller]
        cam = self.remote.db.camera_by_id(1)
        self.remote.db._run("INSERT INTO application_meta VALUES (?,?)", ('ptz_preview:1:gate', 'image'))

        def send(action='state', cid=1, code=200, **data):
            data.setdefault('revision', str(controls.load(self.remote.db.camera_by_id(cid))['revision']))
            result = self.viewer.post(url.format(cid), data=dict(action=action, csrf_token='test', editor='1', **data))
            self.assertEqual(result.status_code, code, result.data)
            return result.json

        with patch("akealens.live.archive_zone", return_value="Europe/Zurich") as zone:
            state = send(previews='1')
        zone.assert_called_once_with()
        self.assertEqual(state['timezone'], 'Europe/Zurich')
        self.assertEqual(state['sources'], {'2': 'Edge entrance'})
        self.assertEqual(state['presets']['gate']['preview'], 'image')
        send('configure', mode='preset', linked='gate', patrol='gate', interval='17', schedule='09:05',
             reconnect='1', delay='90', trigger='2', target='gate', event='motion')
        before = controls.load(cam)
        self.assertTrue(before['source_device'])
        self.assertEqual(before['schedule'], '09:05')
        self.assertFalse(self.fed.state['ptz'].load(self.fed.db.camera_by_id(1))['revision'])
        send('configure', cid=2, trigger='1', target='gate', code=400)
        send('configure', revision='1', delay='30', code=429)
        for side in ('edge', 'controller'):
            if side == 'edge':
                # Even a controller whose cache still lists the source cannot see it.
                self.remote.change('in', controller, dict(edge, grants={'1': list(MANAGEMENT)}))
            else:
                self.remote.change('in', controller, edge)
                self.fed.db.save_role('user', 'user', {site + '.1': list(MANAGEMENT), site + '.2': []})
            state = send(source_ids='[2]')
            self.assertTrue(state['hidden_rule'])
            self.assertFalse(state['sources'])
            self.assertFalse({'trigger', 'target', 'event'} & set(state))
            self.assertNotIn('Edge entrance', json.dumps(state))
            send('configure', source_ids='[2]', trigger='2', target='gate', code=403)
            send('configure', trigger='0', code=403)
            send('configure', delay='60', schedule='07:15')
            for field in ('trigger', 'target', 'event', 'source_device'):
                self.assertEqual(controls.load(cam)[field], before[field])
            send('save', preset='gate', name='Gate', code=403)
        self.fed.db.save_role('user', 'user', {site + '.1': ['live', 'ptz', 'ptz_recall', 'ptz_patrol']})
        send(code=403)
        send('configure', delay='8', code=403)
        self.assertEqual(controls.load(cam)['delay'], 60)

    def test_browser_remote_editor_delegation_and_hidden_source(self):
        import os
        from playwright.sync_api import expect, sync_playwright

        peer, controls = self.setup_editor()
        site = peer['site']
        cam = self.remote.db.camera_by_id(1)
        self.enterContext(patch('akealens.live.safe_context'))
        self.enterContext(patch('akealens.ptz_control.Positioning')).return_value.stable.return_value = [.2, .3]
        server = make_server('127.0.0.1', 0, self.base, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        cookie = self.base.config['SESSION_COOKIE_NAME']
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            page = browser.new_page(has_touch=True, timezone_id='Asia/Bangkok')
            page.set_default_timeout(6000)
            page.context.add_cookies([dict(name=cookie, value=self.viewer.get_cookie(cookie).value, url=origin)])
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            # Neither node may contact a camera. Exercise the real editor endpoints.
            page.route('**/webrtc*', lambda r: r.fulfill(status=503, json={}))
            page.route('**/live/start', lambda r: r.fulfill(status=503, json={}))
            page.goto(origin)
            find = page.locator
            find('#nvr-camera').select_option(site + '.1')
            find('#nvr-live-stop').click()
            find('#nvr-ptz-toggle').click()
            find('#nvr-ptz-settings').click()
            expect(find('#ptz-options')).to_be_visible()
            expect(find('#ptz-device')).to_be_hidden()
            expect(find('#ptz-refresh')).to_be_hidden()
            expect(find('#ptz-camera')).to_contain_text('edge camera')
            expect(find('#ptz-timezone')).to_have_text(self.fed.snapshots[site]['timezone'])
            find('#ptz-mode').select_option('preset')
            find('#ptz-linked').select_option('gate')
            find('#ptz-delay').fill('17')
            find('label:has(#ptz-reconnect)').click()
            find('#ptz-stops label').click()
            find('#ptz-interval').fill('29')
            find('#ptz-schedule').fill('08:25')
            find('#ptz-events summary').click()
            expect(find('#ptz-trigger option')).to_have_text(['–', 'Edge entrance'])
            find('#ptz-trigger').select_option('2')
            find('#ptz-target').select_option('gate')
            find('[data-command=configure]').click()
            expect(find('#ptz-editor')).to_be_hidden()
            cfg = controls.load(cam)
            self.assertEqual((cfg['trigger'], cfg['target'], cfg['schedule'], cfg['interval']), (2, 'gate', '08:25', 29))
            self.assertTrue(cfg['reconnect'])
            self.fed.db.save_role('user', 'user', {site + '.1': list(MANAGEMENT), site + '.2': []})
            page.set_viewport_size({'width': 360, 'height': 740})
            find('#nvr-ptz-settings').tap()
            expect(find('#ptz-hidden-rule')).to_be_visible()
            expect(find('#ptz-events')).to_be_hidden()
            expect(find('#ptz-trigger option')).to_have_text(['–'])
            self.assertTrue(find('#ptz-editor').evaluate('el=>el.scrollWidth<=el.clientWidth+1'))
            find('#ptz-delay').fill('24')
            find('[data-command=configure]').tap()
            expect(find('#ptz-editor')).to_be_hidden()
            self.assertEqual((controls.load(cam)['delay'], controls.load(cam)['trigger']), (24, 2))
            find('#nvr-ptz-settings').tap()
            expect(find('#ptz-options')).to_be_visible()
            self.fed.db.save_role('user', 'user', {site + '.1': ['live', 'ptz', 'ptz_recall', 'ptz_patrol']})
            find('#ptz-delay').fill('37')
            find('[data-command=configure]').tap()
            expect(find('#ptz-result')).not_to_be_empty()
            self.assertEqual(controls.load(cam)['delay'], 24)
            self.assertFalse(errors, errors)
            browser.close()

    def test_remote_patrol_renewal_cannot_restart_or_survive_controller_revocation(self):
        peer, controls = self.setup_editor()
        target = self.prefix + '/cameras/1/live/ptz'
        ch, cam = controls.channel(1), self.remote.db.camera_by_id(1)
        controls.store(cam, dict(controls.load(cam), patrol=['gate']))
        with patch("akealens.federation_ptz.renew_patrol") as worker:
            result = self.viewer.post(target, data=dict(action='patrol', start='1', revision='2', csrf_token='test'))
            self.assertEqual(result.status_code, 200)
            self.assertNotIn('patrol_session', result.json)
            self.assertTrue(ch.next_stop)
            self.assertTrue(worker.called)
            _, _, _, check, token, expires = worker.call_args.args
        payload = dict(action='patrol_keep', rights=['ptz_patrol'], expires=expires,
                       patrol_session=token)
        self.assertTrue(self.fed.post(peer, 1, 'ptz_patrol', payload)['ok'])
        self.assertTrue(check())
        self.fed.db.save_role('user', 'user', {peer['site'] + '.1': ['live', 'ptz']})
        self.assertFalse(check())
        ch.patrol_allowed.until = time.monotonic() - 1
        with self.assertRaises(FederationError):
            self.fed.post(peer, 1, 'ptz_patrol', payload)
        controls.tick(cam, controls.load(cam), ch)
        self.assertFalse(ch.next_stop)
        with self.assertRaises(FederationError):
            self.fed.post(peer, 1, 'ptz_patrol', payload)
        self.assertFalse(ch.next_stop)

    def test_edge_patrol_stops_after_controller_session_expiry(self):
        peer = self.pair(("live",))
        controller = self.fed.config["site"]
        edge = self.remote.config["in"][controller]
        self.remote.change("in", controller, dict(edge, grants={"1": ["live", "ptz_patrol"]}))
        self.fed.refresh(peer)
        controls = self.edge.extensions["akealens"]["ptz"]
        cam = self.remote.db.camera_by_id(1)
        controls.store(cam, dict(controls.load(cam), patrol=["gate"],
                                 presets={"gate": {"name": "Gate", "position": [.2, .3]}}))
        with self.client.session_transaction() as session:
            sid = session["sid"]
        expires = self.fed.db._one("SELECT expires FROM login_sessions WHERE id=?", (sid,))["expires"]
        response = self.client.post(self.prefix + "/cameras/1/live/ptz", data={
            "action": "patrol", "start": "1", "revision": "1", "csrf_token": "test",
            "expires": str(expires + 1000)})
        self.assertEqual(response.status_code, 200)
        with patch("akealens.federation_ptz.time") as clock, patch("akealens.ptz_control.Positioning") as device:
            clock.time.return_value = expires + 1
            controls.tick(cam, controls.load(cam), controls.channel(1))
            self.assertFalse(controls.channel(1).next_stop)
            device.assert_not_called()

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
    def test_export_coverage_with_an_unrelated_timing_gap(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from akealens.cameras import camera_data_dir
        from akealens.archive_time import archive_zone
        from recording_validation import media_identity, validated_media
        from timeline_index import current_key, store_duration
        from timeline_metadata import write_metadata

        self.pair()
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10",
            "-f", "lavfi", "-i", "sine=sample_rate=16000", "-t", "120", "-c:v", "libx264",
            "-preset", "ultrafast", "-g", "10", "-threads", "2", "-c:a", "aac", str(self.clip),
        ], check=True, timeout=45)
        original = hashlib.sha256(self.clip.read_bytes()).digest()
        root = camera_data_dir(self.remote.state["settings"], self.remote.db.camera_by_id(1))
        root.mkdir(parents=True, exist_ok=True)
        at = datetime.fromisoformat(self.day + "T10:00").replace(tzinfo=ZoneInfo(archive_zone())).timestamp()
        for gap, partial in ((0, False), (.04, False), (0, True)):
            left, right = (0, 8) if partial else (4, 12)
            selection = {"start": self.day + f"T10:00:{left:02}", "end": self.day + f"T10:00:{right:02}"}
            # The 40 ms marker lies outside the selection. RC1 conservatively
            # retains the full clip, independent of the missing-time counter.
            meta = dict(version=1, start=at, motion=at, clock="receive", requested_end=at+120+gap,
                        segments=[[at, 60], [at+60+gap, 60]], gaps=[[at+60, at+60+gap]] if gap else [])
            if partial:
                # The sidecar accounts for only eight seconds of playable video.
                meta["segments"] = [[at, 8]]
            write_metadata(self.clip, meta)
            self.assertTrue(store_duration(root / "timeline-index.sqlite3", self.clip,
                            current_key(self.clip), validated_media(self.clip, meta),
                            meta, media_identity(self.clip.stat())))
            for client, prefix in [(self.issuer, ""), (self.viewer, self.prefix)]:
                with self.subTest(gap=gap, partial=partial, prefix=prefix):
                    start = client.post(prefix + "/api/export/1", json=selection, headers={"X-CSRF-Token": "test"})
                    self.assertEqual(start.status_code, 202, start.json)
                    url = start.json["status_url"]
                    for _ in range(100):
                        job = client.get(url).json
                        if job["status"] != "running":
                            break
                        time.sleep(.1)
                    self.assertEqual(job["status"], "ready", job)
                    coverage = job["coverage"]
                    self.assertEqual(coverage["requested"], [at+left, at+right])
                    self.assertEqual(coverage["source"], [at, at+120+gap] if gap else [at+left, at+right])
                    self.assertEqual(coverage["missing"], 0)
                    self.assertEqual(coverage.get("unmapped", False), partial)
                    self.assertEqual(coverage["estimated"], partial)
                    result = self.tmp / "export.mp4"
                    with client.get(job["download"]) as output:
                        self.assertEqual(output.status_code, 200)
                        result.write_bytes(output.data)
                    probe = json.loads(subprocess.check_output([
                        "ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                        "format=duration:stream=nb_frames", "-of", "json", str(result),
                    ], timeout=10))
                    self.assertEqual(int(probe["streams"][0]["nb_frames"]), 1200 if gap or partial else 80)
                    self.assertAlmostEqual(float(probe["format"]["duration"]), 120 if gap or partial else 8, delta=.2)
                    self.assertEqual(hashlib.sha256(self.clip.read_bytes()).digest(), original)
        self.fed.db.save_role("user", "user", {self.remote.config["site"] + ".1": ["archive"]})
        self.assertEqual(self.viewer.get(url).status_code, 403)
        self.assertEqual(self.viewer.get(job["download"]).status_code, 403)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_timeline_revision_and_stream(self):
        from datetime import datetime
        from timeline_metadata import write_metadata

        self.pair()
        at = datetime.fromisoformat(self.day + "T10:00:00").timestamp()
        markers = [[at, at+.1, "person"], [at+1, at+1.5, "motion"], [at+2, at+2.5, "person"]]
        write_metadata(self.clip, dict(version=1, start=at, motion=at, requested_end=at+3,
                                       continuous=True, detections=markers))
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
        expected = [[at, at+2.5, "person"], [at+1, at+1.5, "motion"]]
        self.assertEqual(reply.json["detections"], expected)
        self.assertEqual(self.issuer.get("/api/timeline/1?day=" + self.day).json["detections"], expected)
        post = self.fed.post

        def legacy(*args, **kwargs):
            payload = post(*args, **kwargs)
            payload.pop("detection_gap_seconds", None)
            payload["detections"] = markers
            return payload

        with patch("akealens.federation_archive.visible_detections", wraps=visible_detections) as project:
            grouped = self.client.get(self.timeline).json
            self.assertEqual(grouped["detections"], expected)
            self.assertNotIn("detection_gap_seconds", grouped)
            project.assert_not_called()
            with patch.object(self.fed, "post", side_effect=legacy):
                self.assertEqual(self.client.get(self.timeline).json["detections"], expected)
            project.assert_called_once()
            self.assertEqual(project.call_args.args[1], markers)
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
