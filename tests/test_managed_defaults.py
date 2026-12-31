"""Managed defaults over the same signed loopback TLS transport as camera traffic."""

import os
import queue
import re
import threading
import time
import unittest
from unittest.mock import patch

import test_federation_modes as modes
from akealens.cameras import prefers_native_audio, recording_snapshot
from akealens.federation_transport import FederationError
from akealens.managed_defaults import ManagedDefaults, SHARED, _read_limits, compatible_clip, selected
from akealens.runtime_settings import RuntimeSettings, rotation
from akealens_motion import controller
from camera_context import CameraContext


class LimitsTest(unittest.TestCase):
    def test_examples_fit_both_segment_sizes_even_near_the_cap(self):
        for local in range(2, 31):
            for remote in range(2, 31):
                for requested in (10, 125, 1800):
                    clip = compatible_clip(requested, local, remote)
                    for segment in (local, remote):
                        self.assertEqual(clip, rotation(segment, clip))

    def test_hints_are_optional_and_restricted_to_numeric_limits(self):
        self.assertEqual(_read_limits(None), {})
        self.assertEqual(_read_limits(dict(buffer_segment_seconds=0, nas_days=True,
                                           local_quota_gb="private", disk_min_free_gb=float("inf"))), {})
        self.assertEqual(_read_limits(dict(host="private", nas_days=36500)), {"nas_days": 36500})


class ManagedDefaultsTest(unittest.TestCase):
    form = modes.ModeTest.form
    review = modes.ModeTest.review
    confirm = modes.ModeTest.confirm
    manage = modes.ModeTest.manage

    def setUp(self):
        modes.ModeTest.setUp(self)
        self.main = self.a.state["settings"]
        self.edge_settings = self.b.state["settings"]
        self.main.save(dict(motion_pre_seconds=5))
        self.url = f"/settings/federation/{self.edge}/retention"

    def test_upgrade_can_open_existing_shares_offline(self):
        from akealens.federation_sites import Federation
        self.fx.pair(('archive',))
        offline = Federation(dict(db=self.b.db, vault=self.b.vault))
        self.assertEqual(offline.config['in'][self.site]['grants'], {'1':['archive']})
        self.assertFalse(offline.defaults.running)

    def test_current_event_exception_audio_and_continuous_mode(self):
        self.edge_settings.save(dict(ram_buffer_enabled=False, disk_min_free_gb=4, local_quota_gb=17))
        cid = self.b.db.add_camera(0, "Exception", "localhost", 554, 2020, "stream1", "u", "p")
        self.b.db.save_recording_options(cid, dict(motion_pre_seconds=15, motion_events="IsPeople", native_audio=0))
        peer = self.manage()
        self.assertEqual(self.edge_settings.motion_pre_seconds, 5)
        baseline = self.edge_settings.recording_signature()
        policy = recording_snapshot(self.edge_settings, lambda: self.b.db.recording_options(1))
        special = recording_snapshot(self.edge_settings, lambda: self.b.db.recording_options(cid))
        self.assertEqual(special()["motion_pre_seconds"], 15)
        events, stop, starts, slot = queue.Queue(), threading.Event(), [], [None]
        ctx = CameraContext(name="test", host="camera", data_dir=self.fx.tmp, segment=6,
                            post=25, policy_slot=slot, rotation_settings=policy)
        now = time.time()
        for at, state in ((0, True), (2, False), (27, True), (28, False), (54, True)):
            events.put((now + at, "IsMotion", state))

        def report(kind, detail):
            if kind == "motion":
                current = slot[0]
                starts.append((current.pre, current.post))
                if len(starts) == 1:
                    self.main.save(dict(motion_pre_seconds=10, motion_post_seconds=12, max_clip_seconds=180))
                    self.a.defaults.exchange(peer)
                    self.assertEqual((current.pre, current.post), (5, 25))
            if events.empty():
                stop.set()

        with patch("akealens_motion.time.time", return_value=now), patch("akealens_motion.prune_buffer"), \
                patch("akealens_motion.save_clip"), patch("akealens.cameras.safe_context") as camera:
            controller(ctx, events, stop, report)
            self.assertEqual(starts, [(5, 25), (10, 12)])
            self.assertEqual(policy()["motion_pre_seconds"], 10)
            self.assertGreater(self.a.defaults.status(peer)["warming"], 0)
            self.assertEqual(special()["motion_pre_seconds"], 15)
            self.main.save(dict(motion_events="Continuous", native_audio=True, rec_enabled=True))
            self.a.defaults.exchange(peer)
            self.assertEqual(special()["motion_events"], "Continuous")
            self.assertEqual(special()["motion_pre_seconds"], policy()["motion_pre_seconds"])
            self.assertFalse(special()["native_audio"])
            self.assertIs(special(), special())
            self.assertFalse(prefers_native_audio(self.b.db.camera_by_id(cid), self.edge_settings))
            self.assertTrue(prefers_native_audio(self.b.db.camera_by_id(1), self.edge_settings))
            self.assertTrue(self.b.state["incidents"].enabled)
            self.main.save(dict(motion_events="IsMotion"))
            self.a.refresh(peer)
            self.assertEqual(special()["motion_events"], "IsPeople")
            self.assertEqual(special()["motion_pre_seconds"], 15)
            self.assertEqual(self.edge_settings.recording_signature(), baseline)
            self.assertFalse(self.edge_settings.ram_buffer_enabled)
            self.assertEqual((self.edge_settings.disk_min_free_gb, self.edge_settings.local_quota_gb), (4, 17))
            camera.assert_not_called()
        screen = self.fx.client.get("/settings/federation")
        self.assertIn("Exception", screen.text)
        self.assertIn("data-defaults", screen.text)
        self.assertIn("15", screen.text)

    def test_offline_restart_lost_response_idempotence_and_release(self):
        peer = self.manage()
        original = self.a.defaults._read("out", peer)
        self.main.save({"motion_pre_seconds": 10})
        with patch.object(self.a, "post", side_effect=FederationError(503)):
            self.a.defaults.sync(peer)
        self.assertTrue(self.a.defaults.status(peer)["pending"])
        self.assertEqual(self.edge_settings.motion_pre_seconds, 5)
        post = self.a.post

        def lost(*args, **kwargs):
            post(*args, **kwargs)
            raise FederationError(503)

        with patch.object(self.a, "post", side_effect=lost):
            self.a.defaults.sync(peer)
        self.assertEqual(self.edge_settings.motion_pre_seconds, 10)
        self.assertTrue(self.a.defaults.status(peer)["pending"])
        self.assertEqual(RuntimeSettings(self.edge_settings.base, {}).motion_pre_seconds, 10)
        self.b.defaults = ManagedDefaults(self.b)
        self.a.defaults = ManagedDefaults(self.a)
        with patch.object(self.edge_settings, "_commit") as save:
            self.a.defaults.sync(peer)
            self.assertFalse(self.a.defaults.status(peer)["pending"])
            self.a.defaults.sync(peer)
            save.assert_not_called()
        stale = dict(operation="apply", revision=original["revision"], values=original["desired"])
        with self.assertRaises(FederationError) as failure:
            post(peer, 0, "defaults", stale)
        self.assertEqual(failure.exception.status, 409)
        with self.assertRaises(FederationError):
            post(peer, 0, "defaults", dict(stale, revision=original["revision"] + 1))
        self.b.change("in", self.site, None)
        self.main.save({"motion_pre_seconds": 20})
        self.a.defaults.sync(peer)
        self.assertEqual(self.edge_settings.motion_pre_seconds, 10)
        self.assertNotIn("data-synced=", self.fx.issuer.get("/settings").text)
        self.assertEqual(self.fx.issuer.post("/settings", data=dict(tab="normal", action="save",
                              csrf_token="test", motion_pre_seconds="7")).status_code, 302)
        self.assertEqual(self.edge_settings.motion_pre_seconds, 7)

    def test_no_inheritance_or_dispatch_for_either_limited_share(self):
        for mode in ("live", "recordings"):
            ticket = self.review(mode, selected="1")
            self.assertEqual(self.confirm(ticket).status_code, 302)
            peer = self.a.config["out"][self.edge]
            self.a.defaults.sync(peer)
            self.assertNotIn("data-synced=", self.fx.client.get("/settings").text)
            self.assertNotIn("data-synced=", self.fx.issuer.get("/settings").text)
            data = dict(operation="apply", revision=1, values=selected(self.main.snapshot()))
            with self.assertRaises(FederationError) as failure:
                self.a.post(peer, 0, "defaults", data)
            self.assertEqual(failure.exception.status, 403)
            self.assertEqual(self.edge_settings.motion_pre_seconds, 10)
            self.b.change("in", self.site, None)
            self.a.change("out", self.edge, None)

    def test_read_only_even_for_direct_edits_and_reset(self):
        self.manage()
        for path, group, key, value in (
            ("/settings", "normal", "motion_pre_seconds", "19"),
            ("/settings", "storage", "local_keep_days", "1"),
            ("/settings", "advanced", "native_audio", "1"),
            ("/diagnostics/options", "tools", "rec_enabled", "1"),
        ):
            result = self.fx.issuer.post(path, data={"tab": group, "action": "save",
                                                     "csrf_token": "test", key: value})
            self.assertEqual(result.status_code, 403, key)
        page = self.fx.issuer.get("/settings").text
        revision = re.search('name="revision" value="([^"]+)"', page)[1]
        reset = self.fx.issuer.post("/settings", data=dict(tab="normal", action="reset",
                                                         revision=revision, csrf_token="test"))
        self.assertEqual(reset.status_code, 302)
        self.assertEqual(self.edge_settings.motion_pre_seconds, 5)
        for client in (self.fx.client, self.fx.issuer):
            pages = "".join(client.get(url).text for url in (
                "/settings", "/settings?tab=advanced", "/settings/storage?tab=settings", "/settings/checks?tab=tools"))
            marks = re.findall(r'data-synced="(.*?)"', pages)
            self.assertCountEqual(marks, SHARED)
        self.assertEqual(self.fx.viewer.post(self.url, data=dict(operation="preview",
                                                                 csrf_token="test")).status_code, 403)

    def test_invalid_payload_segment_constraints_and_reconciliation(self):
        self.a.db.save_preferences(self.fx.admin, theme="light", language="en")
        peer = self.manage()
        target = selected(self.main.snapshot())
        for fields in (dict(native_audio="1"), dict(motion_events="invalid"), dict(motion_pre_seconds=300),
                       dict(ram_buffer_enabled=True), dict(go2rtc_lan_ip="127.0.0.1")):
            with self.assertRaises(FederationError) as failure:
                self.a.post(peer, 0, "defaults", dict(operation="apply", revision=9, values=dict(target, **fields)))
            self.assertEqual(failure.exception.status, 400)
        self.assertEqual(selected(self.edge_settings.snapshot()), target)
        self.main.save(dict(buffer_segment_seconds=5, max_clip_seconds=125, motion_pre_seconds=8))
        result = self.a.defaults.exchange(peer)
        self.assertEqual(result["rejected"], {"max_clip_seconds": "clip_dependency"})
        self.assertEqual(result["limits"], {"buffer_segment_seconds": 6})
        self.assertEqual(self.a.defaults.status(peer)["compatible_clip"], 150)
        self.assertIn("150 s works at both sites", self.fx.client.get("/settings/federation").text)
        self.assertEqual(self.edge_settings.motion_pre_seconds, 8)
        self.assertEqual(self.edge_settings.max_clip_seconds, 120)
        self.main.save(dict(max_clip_seconds=150))
        waiting = self.a.defaults.status(peer)
        self.assertTrue(waiting["pending"])
        self.assertNotIn("rejected", waiting)
        self.assertNotIn("compatible_clip", waiting)
        self.main.save(dict(max_clip_seconds=125))
        self.edge_settings.save(dict(buffer_segment_seconds=5))
        recovered = self.a.defaults.exchange(peer)
        self.assertEqual(recovered["rejected"], {})
        self.assertNotIn("limits", recovered)
        self.assertNotIn("compatible_clip", self.a.defaults.status(peer))
        self.assertEqual(self.edge_settings.max_clip_seconds, 125)

    def test_browser_default_symbols_on_both_sites(self):
        from pathlib import Path
        from playwright.sync_api import sync_playwright
        from werkzeug.serving import make_server

        peer = self.manage()
        self.main.save(dict(buffer_segment_seconds=5, max_clip_seconds=125))
        self.a.defaults.exchange(peer)
        self.a.snapshots[peer["site"]]["valid"] = 0
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"),
                                         args=["--no-sandbox"])
            for label, app, client, uid in (
                ("main", self.fx.base, self.fx.client, self.fx.admin),
                ("edge", self.fx.edge, self.fx.issuer, self.fx.owner),
            ):
                server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=modes.sites.Quiet)
                threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                origin = f"http://127.0.0.1:{server.server_port}"
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                cookie = app.config["SESSION_COOKIE_NAME"]
                page.context.add_cookies([dict(name=cookie, value=client.get_cookie(cookie).value, url=origin)])
                for width, theme, lang in ((320, "dark", "de"), (1280, "light", "en")):
                    app.extensions["akealens"]["db"].save_preferences(uid, theme=theme, language=lang)
                    page.set_viewport_size(dict(width=width, height=820))
                    for path in ("/settings", "/settings?tab=advanced", "/settings/federation"):
                        page.goto(origin + path)
                        if path == "/settings/federation":
                            if label == "main":
                                page.locator("[data-defaults] > summary").click()
                                self.assertIn("150 s", page.locator("[data-defaults]").inner_text())
                        else:
                            keys = ("motion_pre_seconds", "motion_post_seconds", "motion_events") if path == "/settings" \
                                else ("motion_sync_enabled", "native_audio", "motion_state_timeout", "max_clip_seconds")
                            for key in keys:
                                self.assertEqual(page.locator(f'label [data-synced="{key}"]').count(), 1)
                                self.assertEqual(page.locator("#" + key).is_disabled(), label == "edge")
                        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"),
                                        (label, width, path))
                        if directory := os.getenv("DEFAULTS_CAPTURE_DIR"):
                            suffix = "status" if "federation" in path else "engine" if "advanced" in path else "normal"
                            page.screenshot(path=Path(directory) / f"{label}-{theme}-{suffix}.png", full_page=True)
                self.assertFalse(errors)
                page.close()
            browser.close()

    def test_retention_requires_fresh_review_on_controller(self):
        self.a.db.save_preferences(self.fx.admin, theme="light", language="en")
        peer = self.manage()
        self.fx.clip.write_bytes(b"temporary")
        self.main.save(dict(local_keep_days=5, motion_pre_seconds=12))
        result = self.a.defaults.exchange(peer)
        self.assertTrue(result["review"])
        self.assertEqual(self.edge_settings.local_keep_days, 30)
        self.assertEqual(self.edge_settings.motion_pre_seconds, 12)
        self.assertIn(self.url, self.fx.client.get("/settings/federation").text)

        def preview():
            result = self.fx.client.post(self.url, data=dict(csrf_token="test", operation="preview"))
            self.assertEqual(result.status_code, 200)
            self.assertIn("Minimum free space (GiB)", result.text)
            self.assertIn("Shared archive limit (GiB)", result.text)
            return re.search('name="ticket" value="([^"]+)"', result.text)[1]

        ticket = preview()
        post = dict(operation="confirm", ticket=ticket, csrf_token="test")
        self.assertEqual(self.fx.client.post(self.url, data=post).status_code, 400)
        post["accept"] = "yes"
        self.assertEqual(self.fx.browser(self.fx.base, self.fx.admin).post(self.url, data=post).status_code, 403)
        self.edge_settings.save({"disk_min_free_gb": 3, "local_quota_gb": 41.5})
        self.assertEqual(self.fx.client.post(self.url, data=post).status_code, 303)
        self.assertEqual(self.edge_settings.local_keep_days, 30)
        post["ticket"] = preview()
        self.assertEqual(self.fx.client.post(self.url, data=post).status_code, 303)
        self.assertEqual(self.edge_settings.local_keep_days, 5)
        self.assertTrue(self.fx.clip.is_file())
        self.assertFalse(self.a.defaults.status(peer)["review"])
        self.main.save({"local_keep_days": 10})
        with patch("akealens.managed_defaults._free_bytes", return_value=1):
            result = self.a.defaults.exchange(peer)
            self.assertEqual(result["rejected"], {"local_keep_days": "impact_space"})
            self.assertEqual(result["limits"], {"disk_min_free_gb": 3, "local_quota_gb": 41.5})
            self.assertIn("41.5", self.fx.client.get("/settings/federation").text)
            self.assertEqual(self.edge_settings.local_keep_days, 5)
        self.a.defaults.sync(peer)
        self.assertEqual(self.edge_settings.local_keep_days, 10)
        self.b.state["nas"].config = dict(mode="archive", days=20)
        self.main.save({"local_keep_days": 22})
        result = self.a.defaults.exchange(peer)
        self.assertEqual(result["rejected"], {"local_keep_days": "nas_days_error"})
        self.assertEqual(result["limits"], {"disk_min_free_gb": 3, "local_quota_gb": 41.5, "nas_days": 20})
        self.assertIn("NAS retention from recording date (days) 20", self.fx.client.get("/settings/federation").text)
        self.assertEqual(self.edge_settings.local_keep_days, 10)
