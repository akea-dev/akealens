"""Exercise optional integration setup via the shipped pages and state API."""
import unittest
from unittest.mock import patch

import test_admin_overview as overview

ENTRY = "/settings/integrations"
HOME = "/settings/home-assistant"
SITES = "/settings/federation"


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
            for path in (ENTRY, HOME, SITES):
                self.assertEqual(fx.viewer.get(path).status_code, 403)
                page = fx.admin.get(path)
                self.assertEqual(page.status_code, 200)
                if path != HOME:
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

    def test_browser_permissions_and_cancel(self):
        from playwright.sync_api import expect

        fx = self.fx
        page, origin = fx.camera_browser()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for lang in overview.LANGUAGES:
            fx.db.save_preferences(fx.admin_id, language=lang)
            for path in (ENTRY, HOME, SITES):
                page.goto(origin + path)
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
        page.locator(f'main a[href="{HOME}"]').tap()
        for field in ("monitor-1", "media-1", "monitor-2", "ptz-2"):
            page.locator(f"[name={field}]").tap()
        save = page.locator("button[value=save]")
        save.tap()
        token = page.locator("input[readonly]").input_value()

        def state():
            return fx.app.test_client().get("/api/ha/v1/state", headers={"Authorization": "Bearer " + token})

        rows = state().json["cameras"]
        self.assertTrue(rows[0]["media"] and rows[1]["ptz"])
        self.assertFalse(rows[0]["ptz"] or rows[1]["media"])
        page.goto(origin + ENTRY)
        self.assertNotIn(token, page.content())
        expect(page.locator("main")).to_contain_text("UTC")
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
