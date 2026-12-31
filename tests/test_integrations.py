"""Exercise optional integration setup via the shipped pages and state API."""
import unittest
from unittest.mock import patch

import test_admin_overview as overview

ENTRY = "/settings/integrations"
HOME = "/settings/home-assistant"
SITES = "/settings/federation"
REMOTE = "/settings?tab=remote"


class IntegrationSettings(unittest.TestCase):
    def setUp(self):
        fx = self.fx = overview.AdminOverview()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        secret = fx.state["vault"].encrypt("fixture")
        fx.db.add_camera(fx.admin_id, "Second camera", "192.168.1.5", 554, 2020,
                         "stream1", secret, secret)

    def test_access_and_passive_status(self):
        fx = self.fx
        fed = fx.state["federation"]
        site = "a" * 32
        fed.config["out"][site] = dict(name="Remote site", site=site, host="example.org",
                                       ip="10.0.0.1", port=443, auth="peer-material-should-never-render")
        with patch.object(fed, "_snapshot") as poll, patch.object(fed, "refresh") as refresh:
            for path in (ENTRY, REMOTE, HOME, SITES):
                self.assertEqual(fx.viewer.get(path).status_code, 403)
                page = fx.admin.get(path)
                self.assertEqual(page.status_code, 200)
                if path in (ENTRY, SITES):
                    self.assertIn("No recent check", page.text)
            fed.snapshots[site] = {"error": 503, "valid": 0}
            for path in (ENTRY, SITES):
                page = fx.admin.get(path)
                self.assertIn("Remote site", page.text)
                self.assertIn("Offline", page.text)
                self.assertNotIn("peer-material-should-never-render", page.text)
            poll.assert_not_called()
            refresh.assert_not_called()
        fx.state["probe"].assert_not_called()

    def test_relay_observation_requires_media_and_matching_configuration(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import json
        import time
        from test_turn import CFG, DIRECT, sdp

        fx = self.fx
        checks = fx.state["turn_checks"]
        fx.state["turn"] = CFG
        fx.state["gateway"] = SimpleNamespace(proc=Mock())
        fx.state["gateway"].proc.poll.return_value = None
        proof = checks.relay
        self.assertEqual(checks.summary()["status"], "Deaktiviert")
        with checks.settings_change():
            fx.state["settings"].save(dict(turn_enabled=True))
        self.assertEqual(checks.summary()["status"], "integration_unobserved")
        with patch("akealens.integration_status.threading.Timer") as timer:
            proof.observe(fx.state, "video", sdp(DIRECT))
            timer.assert_not_called()
            proof.observe(fx.state, "video", sdp())
            proof.observe(fx.state, "video", sdp())
            timer.assert_called_once()
            sample = timer.call_args.args[1]
            args = timer.call_args.kwargs["args"]
        address = CFG.relay_ip + ":49160 relay 0.0.0.0:0"
        base = dict(remote_addr=address, format_name="webrtc/whep", bytes_send=500)
        with patch("akealens.gateway.api") as api:
            for bad in ({"bytes_send": 0}, {"format_name": "rtsp"},
                        {"remote_addr": address.replace("49160", "49161")},
                        {"remote_addr": address.replace("relay", "host")}, {"bytes_send": True}):
                api.return_value = json.dumps({"video": {"consumers": [{**base, **bad}]}})
                sample(*args)
                self.assertIsNone(proof.at)
            api.return_value = json.dumps({"video": {"consumers": [base]}})
            sample(*args)
            self.assertTrue(checks.summary()["contact"]["recent"])
            proof.at = time.time() - 301
            api.reset_mock()
            with patch.object(fx.db, "write_turn_checks") as write, patch("akealens.turn_checks.setup_rows") as probe:
                for path in (ENTRY, REMOTE):
                    page = fx.admin.get(path)
                    self.assertIn("Last media sent via TURN", page.text)
                    self.assertIn("Over 5 minutes ago", page.text)
                    self.assertNotIn(CFG.relay_ip, page.text)
                    self.assertNotIn("a" * 64, page.text)
                probe.assert_not_called()
                api.assert_not_called()
                write.assert_not_called()
            revision = checks.begin_probe()
            checks.finish_probe(revision, {"listener": "failed", "allocation": "untested", "permission": "untested"})
            self.assertTrue(checks.summary()["failure"]["recent"])
            with checks.settings_change():
                fx.state["settings"].save(dict(turn_ttl_seconds=900))
            sample(*args)
            self.assertIsNone(proof.at)
            self.assertFalse(checks.summary()["failure"])

    def test_turn_preference_and_effective_availability(self):
        from akealens.app import create_app
        from akealens.runtime_settings import RuntimeSettings
        from akealens.i18n import CATALOGS
        from test_turn import CFG
        from playwright.sync_api import expect

        fx = self.fx
        settings = fx.state["settings"]
        settings.save(dict(turn_enabled=True, go2rtc_enabled=False))
        fx.db.save_preferences(fx.admin_id, language="de")
        effective = "/settings?tab=effective"

        def restart():
            current = RuntimeSettings(settings.base, {})
            fresh = create_app(current, fx.db)
            # Swap the application behind one origin with the original login.
            fx.app.wsgi_app = fresh.wsgi_app
            state = fresh.extensions["akealens"]
            with state["turn_checks"].settings_change():
                state["turn"] = CFG
            return current, state

        current, state = restart()
        page, origin = fx.camera_browser()
        requests = []
        page.on("request", lambda req: requests.append(req.url) if req.method != "GET" else None)

        def compare(status, pending=False):
            before = dict(current.overrides)
            for path in (ENTRY, effective):
                page.goto(origin + path)
                section = page.locator(".integration-card").last if path == ENTRY else page.locator(".settings-list")
                expect(section).to_contain_text(CATALOGS["de"][status], timeout=1500)
                if pending:
                    expect(section).to_contain_text(CATALOGS["de"]["turn_restart_needed"])
                if path == effective and current.turn_enabled:
                    expect(section).to_contain_text(CATALOGS["de"]["turn_preference_on"])
                if status != "integration_relay":
                    self.assertNotIn(CATALOGS["de"]["integration_relay"], section.inner_text())
            self.assertEqual(current.overrides, before)
            self.assertFalse(requests)

        with patch("akealens.gateway.api") as api, patch("akealens.turn_checks.setup_rows") as probe:
            compare("integration_webrtc_off")
            with state["turn_checks"].settings_change():
                current.reset(["go2rtc_enabled"])
            self.assertNotIn("go2rtc_enabled", current.overrides)
            compare("integration_webrtc_off", pending=True)
            self.assertIn(CATALOGS["de"]["setting_go2rtc_enabled"], page.locator(".settings-list").inner_text())
            current, state = restart()
            page.set_viewport_size({"width": 360, "height": 800})
            compare("integration_unobserved")
            import time
            state["turn_checks"].relay.at = time.time()
            compare("integration_relay")
            with state["turn_checks"].settings_change():
                current.save(dict(go2rtc_enabled=False))
            compare("integration_webrtc_off", pending=True)
            with state["turn_checks"].settings_change():
                current.save(dict(turn_enabled=False))
            compare("Deaktiviert")
            state["turn"] = None
            with state["turn_checks"].settings_change():
                current.save(dict(turn_enabled=True, go2rtc_enabled=True))
            compare("turn_status_missing")
            api.assert_not_called()
            probe.assert_not_called()

    def test_integration_tabs_and_history(self):
        from playwright.sync_api import expect

        fx = self.fx
        page, origin = fx.camera_browser()
        writes = []
        page.on("request", lambda req: writes.append(req.method) if req.method == "POST" else None)
        links = page.locator("[data-integration-tabs] a")

        def check(path):
            expect(page).to_have_url(origin + path)
            expect(page.locator(".settings-tabs [aria-current=page]")).to_have_attribute("href", ENTRY)
            expect(page.locator("[data-integration-tabs] [aria-current=page]")).to_have_attribute("href", path)
            self.assertEqual([a.get_attribute("href") for a in links.all()], [ENTRY, SITES, HOME, REMOTE])
            if path == ENTRY:
                expect(page.locator(".integration-card h2 a")).to_have_count(3)

        for width in (320, 1280):
            page.set_viewport_size(dict(width=width, height=800))
            page.goto(origin + HOME)
            check(HOME)
            links.nth(3).press("Enter")
            check(REMOTE)
            links.nth(1).press("Enter")
            check(SITES)
            links.nth(0).tap()
            check(ENTRY)
            page.go_back()
            check(SITES)
            page.go_forward()
            check(ENTRY)
            for index, target in enumerate((SITES, HOME, REMOTE)):
                card = page.locator(".integration-card").nth(index)
                link = card.locator("h2 a")
                expect(link).to_have_attribute("href", target)
                box = card.bounding_box()
                point = dict(x=box["width"] - 12, y=box["height"] - 12)
                if width == 320:
                    card.tap(position=point)
                else:
                    link.focus()
                    self.assertEqual(link.evaluate(
                        "e => getComputedStyle(e, '::after').outlineStyle"), "solid")
                    card.hover(position=point)
                    self.assertNotEqual(link.evaluate(
                        "e => getComputedStyle(e, '::after').boxShadow"), "none")
                    card.click(position=point)
                check(target)
                page.go_back()
                check(ENTRY)
                page.locator(".integration-card h2 a").nth(index).press("Enter")
                check(target)
                links.nth(0).tap()
                check(ENTRY)
            links.nth(2).tap()
            check(HOME)
        self.assertEqual(writes, [])
        fx.state["probe"].assert_not_called()

    def test_browser_permissions_and_cancel(self):
        from playwright.sync_api import expect

        fx = self.fx
        page, origin = fx.camera_browser()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for lang in overview.LANGUAGES:
            fx.db.save_preferences(fx.admin_id, language=lang)
            for path in (ENTRY, REMOTE, HOME, SITES):
                page.goto(origin + path)
                expect(page.locator("[data-integration-tabs] [aria-current=page]")).to_have_attribute("href", path)
                expect(page.locator(".settings-tabs [aria-current=page]")).to_have_attribute("href", ENTRY)
                if path == HOME:
                    expect(page.locator("[name=control-1]")).to_be_hidden()
                    page.locator("[name=monitor-1]").press("Space")
                    expect(page.locator("[name=control-1]")).to_be_visible()
                    page.locator("[name=control-1]").tap()
                    expect(page.locator("[data-policy-warning]").first).to_be_visible()
                elif path == SITES:
                    page.locator("details").evaluate_all("nodes => nodes.forEach(n => n.open = true)")
                for width in (320, 1280):
                    page.set_viewport_size(dict(width=width, height=800))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"),
                                    (lang, path, width))
        port = page.locator("[name=port]")
        ip = page.locator("[name=ip]")
        for field, invalid, valid in ((port, "444", "8443"), (ip, "172.32.0.1", "172.31.0.1")):
            field.fill(invalid)
            self.assertFalse(field.evaluate("el => el.checkValidity()"))
            field.fill(valid)
            self.assertTrue(field.evaluate("el => el.checkValidity()"))
        fx.db.save_preferences(fx.admin_id, language="en")
        page.set_viewport_size(dict(width=360, height=800))
        page.goto(origin + ENTRY)
        page.locator(f'[data-integration-tabs] a[href="{HOME}"]').tap()
        for field in ("monitor-1", "media-1", "monitor-2", "ptz-2"):
            page.locator(f"[name={field}]").tap()
        save = page.locator("button[value=save]")
        save.tap()
        token = page.locator("input[readonly]").input_value()
        page.locator("[data-help-key=ha_request]").tap()
        expect(page.locator("#setting-help-text")).to_contain_text("Check the server URL")
        self.assertNotIn(token, page.locator("#setting-help-dialog").inner_text())
        page.keyboard.press("Escape")

        def state():
            return fx.app.test_client().get("/api/ha/v1/state", headers={"Authorization": "Bearer " + token})

        rows = state().json["cameras"]
        self.assertTrue(rows[0]["media"] and rows[1]["ptz"])
        self.assertFalse(rows[0]["ptz"] or rows[1]["media"])
        page.goto(origin + ENTRY)
        self.assertNotIn(token, page.content())
        expect(page.locator("main")).to_contain_text("UTC")
        expect(page.locator("[data-help-key=ha_request]")).to_have_count(0)
        page.goto(origin + HOME)
        page.locator("[name=monitor-1]").tap()
        expect(page.locator("[data-revoke]").first).to_be_visible()
        save.tap()
        expect(page.locator("#ha-access strong").first).to_have_text("Access disabled")
        page.locator(f'#ha-access a[href="{HOME}"]').tap()
        self.assertEqual(len(state().json["cameras"]), 2)
        expect(page.locator("[name=media-1]")).to_be_checked()
        page.locator("[name=monitor-1]").tap()
        save.tap()
        expect(page.locator("#ha-access strong").first).to_have_text("Access disabled")
        save.tap()
        expect(page.locator("[name=monitor-1]")).not_to_be_checked()
        self.assertEqual([row["id"] for row in state().json["cameras"]], [2])
        revoke = page.locator("button[value=disable]")
        revoke.tap()
        expect(page.locator("#ha-access strong").first).to_have_text("Access disabled")
        self.assertEqual(state().status_code, 200)
        revoke.tap()
        expect(page.locator("[name=monitor-2]")).not_to_be_checked()
        self.assertEqual(state().status_code, 401)
        self.assertEqual(errors, [])

    def test_mobile_share_and_partial_revoke(self):
        from playwright.sync_api import expect

        fx = self.fx
        page, origin = fx.camera_browser()
        page.set_viewport_size(dict(width=360, height=800))
        fed = fx.state["federation"]
        code = fed.issue(fx.db.user_by_id(fx.admin_id), "Local", {"1": ["archive", "live", "talk"]})
        site = "a" * 32
        with fx.app.test_request_context():
            fed.accept(dict(code=code, site=site, name="Controller", action="pair"))
        page.goto(origin + SITES)
        expect(page.locator("main")).to_contain_text("Unavailable")
        page.locator("[data-site-share] input[value=live][name=camera-1]").tap()
        with page.expect_response(lambda r: r.url.endswith(SITES) and r.request.method == "POST"):
            page.locator("button[value=share]").tap()
        self.assertEqual(fed.config["in"][site]["grants"], {"1": ["archive"]})
        with page.expect_response(lambda r: r.url.endswith(SITES) and r.request.method == "POST"):
            page.locator("button[value=revoke]").tap()
        self.assertFalse(fed.config["in"])

    def test_contextual_help_preserves_edits_and_returns_focus(self):
        from playwright.sync_api import expect

        fx = self.fx
        page, origin = fx.camera_browser()
        errors, posts = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda req: posts.append(req.method) if req.method == "POST" else None)
        dialog = page.locator("#setting-help-dialog")
        paths = {
            ENTRY: ("integration_sites", "integration_ha", "turn_proxy"),
            HOME: ("ha_permissions",),
            SITES: ("site_name", "integration_roles", "site_ip", "site_host", "site_code",
                    "site_port", "site_pin", "camera_permissions"),
            "/settings/roles?role=new": ("role", "role_name", "camera_permissions"),
            "/settings/users": ("username", "role"),
            "/profile": ("play_audio", "active_sessions"),
        }
        for lang in overview.LANGUAGES:
            fx.db.save_preferences(fx.admin_id, language=lang)
            for path, keys in paths.items():
                page.goto(origin + path)
                self.assertEqual(page.locator("html").get_attribute("lang"), lang)
                if path == HOME:
                    page.locator("[name=monitor-1]").check()
                    page.locator("[name=control-1]").check()
                    expect(page.locator("[data-policy-warning]").first).to_be_visible()
                elif path == SITES:
                    page.locator("main details").evaluate_all("nodes => nodes.forEach(n => n.open = true)")
                    page.locator("#site-host").fill("example.org")
                    page.locator("#site-code").fill("a" * 43)
                elif path == "/settings/users":
                    page.locator("[data-manage-open=add-user]").click()
                    page.locator("#add-user [name=username]").fill("new-user")
                elif path.startswith("/settings/roles"):
                    page.locator("#role-name").fill("Test role")
                    page.locator("[data-right][value=live]").first.check()
                    expect(page.locator("[data-camera-row] output")).to_have_count(0)
                controls = page.locator("form input,form select")
                values = "nodes => nodes.map(e => [e.name, e.value, e.checked])"
                before = controls.evaluate_all(values)
                for width in (320, 1280):
                    page.set_viewport_size(dict(width=width, height=800))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"),
                                    (lang, path, width))
                    for key in keys:
                        trigger = page.locator(f'[data-help-key="{key}"]').first
                        text = trigger.get_attribute("data-help-text")
                        self.assertTrue(text and not text.startswith("help_"), (lang, path, key))
                        self.assertNotIn(text, page.locator("main").inner_text())
                        self.assertEqual(trigger.get_attribute("type"), "button")
                        if width == 320:
                            trigger.tap()
                        else:
                            trigger.press("Enter")
                        expect(dialog).to_be_visible()
                        extra = trigger.get_attribute("data-help-extra")
                        expected = text + "\n\n" + extra if extra else text
                        self.assertEqual(dialog.locator("#setting-help-text").text_content(), expected)
                        if path == ENTRY:
                            expect(page).to_have_url(origin + ENTRY)
                        self.assertTrue(dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                        dialog.evaluate("""el => {
                            window.helpClosed = new Promise(done => el.addEventListener(
                                'close', () => done(true), {once: true}));
                        }""")
                        if width == 320:
                            dialog.locator(".setting-help-close").tap()
                        else:
                            page.keyboard.press("Escape")
                        page.evaluate("window.helpClosed")
                        expect(dialog).to_be_hidden()
                        expect(trigger).to_be_focused()
                self.assertEqual(controls.evaluate_all(values), before)
        self.assertFalse(errors)
        self.assertFalse(posts)
        fx.state["probe"].assert_not_called()
