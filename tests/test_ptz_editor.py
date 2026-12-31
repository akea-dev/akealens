"""Chromium, the real local PTZ routes and isolated SQLite. No camera connections."""
import os
from pathlib import Path
import unittest
from urllib.parse import parse_qs

import test_admin_overview as overview


class PTZEditor(unittest.TestCase):
    def setUp(self):
        fx = self.fx = overview.AdminOverview()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.camera = cam = fx.db.camera_by_id(fx.cid)
        fx.db.set_camera_status(fx.cid, enabled=1, status="online")
        other = fx.db.add_camera(fx.admin_id, "Entrance", "192.0.2.2", 554, 2020, "stream1",
                                 cam["username_enc"], cam["password_enc"])
        fx.db.set_camera_status(other, enabled=1, status="online")
        self.camera = fx.db.camera_by_id(fx.cid)
        self.control = fx.state["ptz"]
        presets = {key: dict(name=name, position=[index / 10, .2])
                   for index, (key, name) in enumerate(zip(("z", "a", "q"), "ABC"))}
        self.control.store(self.camera, dict(self.config(), presets=presets))
        self.page, self.origin = fx.camera_browser()
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.errors, self.requests = [], []
        self.tracking = "on"
        self.page.route(f"**/cameras/{fx.cid}/info", self.info)
        self.page.goto(f"{self.origin}/cameras/{fx.cid}#features")
        self.find = self.page.locator

    def info(self, route):
        request = route.request
        if request.headers.get("x-review") != "tracking":
            route.continue_()
            return
        body = parse_qs(request.post_data)
        self.requests.append(body)
        if self.tracking == "error":
            route.fulfill(status=409, json={"error": "Device busy"})
        else:
            route.fulfill(json={"status": self.tracking, "checked": "2026-12-01T07:15:10Z"})

    def config(self):
        return self.control.load(self.camera)

    def open(self):
        from playwright.sync_api import expect

        self.find("#edit-ptz").click()
        expect(self.find("#ptz-options")).to_be_visible()
        expect(self.find("#ptz-checked")).not_to_be_empty()

    def save(self):
        from playwright.sync_api import expect

        self.find("#ptz-editor [data-command=configure]").click()
        expect(self.find("#ptz-editor")).to_be_hidden()

    def test_first_set_home_updates_the_return_fields_even_after_saving_presets(self):
        from unittest.mock import patch
        from playwright.sync_api import expect

        self.tracking = 'off'
        self.open()
        self.find('#ptz-mode').select_option('fixed')
        self.find('#ptz-set-home').click()
        with patch('akealens.live.safe_context'), patch('akealens.ptz_control.Positioning') as device:
            device.return_value.stable.return_value = [.2, -.4]
            self.find('#nvr-save-confirm').click()
            expect(self.find('#nvr-save-position')).to_be_hidden()
        cfg = self.config()
        self.assertEqual((cfg['fixed'], cfg['delay'], cfg['reconnect']), ([.2, -.4], 60, True))
        expect(self.find('#ptz-delay')).to_have_value('60')
        expect(self.find('#ptz-reconnect')).to_be_checked()
        self.save()
        self.open()
        expect(self.find('#ptz-delay')).to_have_value('60')
        expect(self.find('#ptz-reconnect')).to_be_checked()
        self.assertFalse(self.errors)

    def test_first_set_home_keeps_a_draft_delay_until_save(self):
        from unittest.mock import patch
        from playwright.sync_api import expect

        self.tracking = 'off'
        self.open()
        self.find('#ptz-mode').select_option('fixed')
        self.find('#ptz-delay').fill('30')
        self.find('#ptz-set-home').click()
        with patch('akealens.live.safe_context'), patch('akealens.ptz_control.Positioning') as device:
            device.return_value.stable.return_value = [.2, -.4]
            self.find('#nvr-save-confirm').click()
            expect(self.find('#nvr-save-position')).to_be_hidden()
        self.assertEqual(self.config()['delay'], 60)
        expect(self.find('#ptz-delay')).to_have_value('30')
        expect(self.find('#ptz-reconnect')).to_be_checked()
        self.save()
        self.assertEqual(self.config()['delay'], 30)

    def test_unconfirmed_setup_and_explicit_home(self):
        from unittest.mock import patch
        from playwright.sync_api import expect

        self.tracking = 'off'
        self.control.store(self.camera, dict(self.config(), mode='fixed', delay=60, reconnect=True))
        self.open()
        expect(self.find('#ptz-mode')).to_have_value('fixed')
        expect(self.find('#ptz-delay')).to_have_value('60')
        expect(self.find('#ptz-reconnect')).to_be_checked()
        expect(self.find('#ptz-missing-home')).to_be_visible()
        self.find('#ptz-set-home').click()
        with patch('akealens.live.safe_context'), patch('akealens.ptz_control.Positioning') as device:
            device.return_value.stable.return_value = [.2, -.4]
            self.find('#nvr-save-confirm').click()
            expect(self.find('#ptz-missing-home')).to_be_hidden()
        self.assertEqual(self.config()['fixed'], [.2, -.4])
        self.assertFalse(self.errors)

    def test_pending_source_check_does_not_clear_rule_on_unrelated_save(self):
        from playwright.sync_api import expect

        self.open()
        self.find("#ptz-events summary").click()
        self.find("#ptz-trigger").select_option(index=1)
        self.find("#ptz-target").select_option("a")
        self.save()
        rule = self.config()
        self.fx.db.require_check(rule["trigger"])
        self.open()
        self.find("#ptz-mode").select_option("last")
        self.find("#ptz-delay").fill("19")
        self.save()
        saved = self.config()
        self.assertEqual(saved["delay"], 19)
        for key in ("trigger", "event", "target", "source_device"):
            self.assertEqual(saved[key], rule[key])
        self.open()
        expect(self.find("#ptz-hidden-rule")).to_be_visible()
        expect(self.find("#ptz-events")).to_be_hidden()

    def test_selection_order_rename_and_protected_delete(self):
        from playwright.sync_api import expect

        self.open()
        stops = self.find("#ptz-stops label")
        sequence = self.find("#ptz-sequence button")
        expect(stops).to_have_text(["A", "B", "C"])
        for index in [2, 0, 1]:
            stops.nth(index).click()
        expect(sequence).to_have_text(["1C ×", "2A ×", "3B ×"])
        self.find("#ptz-trigger").evaluate("el=>el.closest('details').open=true")
        self.find("#ptz-trigger").select_option(index=1)
        self.find("#ptz-target").select_option("a")
        self.save()
        self.assertEqual(self.config()["patrol"], ["q", "z", "a"])
        self.open()
        expect(sequence).to_have_text(["1C ×", "2A ×", "3B ×"])
        sequence.nth(1).press("Enter")
        expect(sequence).to_have_text(["1C ×", "2B ×"])
        stops.first.click()
        expect(sequence).to_have_text(["1C ×", "2B ×", "3A ×"])
        stops.nth(1).click()
        stops.nth(1).click()
        expect(sequence).to_have_text(["1C ×", "2A ×", "3B ×"])
        sequence.nth(1).click()
        stops.first.click()
        self.find("#ptz-mode").select_option("preset")
        self.find("#ptz-linked").select_option("a")
        self.find("#ptz-delay").fill("38")
        self.find("#ptz-stops .ptz-more").nth(1).click()
        expect(self.find("#nvr-remove")).to_be_disabled()
        expect(self.find("#nvr-save-note")).to_contain_text("Patrol")
        self.find("#nvr-rename").click()
        self.find("#nvr-preset-name").fill("B" * 40)
        self.find("#nvr-save-confirm").click()
        expect(self.find("#nvr-save-position")).to_be_hidden()
        expect(self.find("#ptz-delay")).to_have_value("38")
        expect(self.find("#ptz-linked")).to_have_value("a")
        expect(self.find("#ptz-target")).to_have_value("a")
        expect(self.find("#ptz-trigger")).to_have_value("2")
        self.assertEqual(self.config()["presets"]["a"]["position"], [.1, .2])
        self.page.set_viewport_size({"width": 320, "height": 650})
        self.assertTrue(self.find("#ptz-editor").evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
        self.save()
        self.assertEqual(self.config()["patrol"], ["q", "a", "z"])
        self.assertEqual(self.config()["target"], "a")
        self.open()
        expect(stops).to_have_text(["A", "B" * 40, "C"])
        self.find("#ptz-stops .ptz-more").nth(1).tap()
        for use in ("Home mode", "Patrol", "Trigger from another camera"):
            expect(self.find("#nvr-save-note")).to_contain_text(use)
        self.page.keyboard.press("Escape")
        self.assertFalse(self.errors)

    def test_tracking_choices_and_readback(self):
        from playwright.sync_api import expect

        self.open()
        self.assertEqual([entry["action"] for entry in self.requests], [["status"]])
        expect(self.find(".ptz-conflict:visible")).to_have_count(0)
        self.find("#ptz-stops label").first.click()
        self.find("#ptz-mode").select_option("last")
        self.find("#ptz-delay").fill("5")
        self.find("#ptz-events summary").click()
        self.find("#ptz-trigger").select_option(index=1)
        for selector in ("#ptz-return-options .ptz-conflict", "#ptz-sequence + .ptz-conflict",
                         "#ptz-events + .ptz-conflict"):
            expect(self.find(selector)).to_be_visible()
        self.find("#ptz-delay").fill("0")
        expect(self.find(".ptz-conflict:visible")).to_have_count(2)
        expect(self.find("#ptz-conflict-home")).to_be_hidden()
        self.find("#ptz-delay").fill("5")
        if directory := os.environ.get("PTZ_CAPTURE_DIR"):
            for label, width in (("desktop", 1280), ("phone", 375)):
                self.page.set_viewport_size(dict(width=width, height=900))
                for theme in ("light", "dark"):
                    self.page.evaluate("theme=>document.documentElement.dataset.theme=theme", theme)
                    self.find("#ptz-editor").evaluate("el=>el.scrollTop=0")
                    self.page.screenshot(path=Path(directory) / f"editor-{label}-{theme}.png")
        self.find("#ptz-keep").click()
        self.assertEqual(len(self.requests), 1)
        expect(self.find("#ptz-tracking-actions")).to_be_hidden()
        for status, value in (("stale", "Out of date"), ("unknown", "Unknown"),
                              ("unsupported", "Unsupported"), ("off", "Off"), ("on", "On")):
            self.tracking = status
            self.find("#ptz-refresh").click()
            expect(self.find("#ptz-tracking-value")).to_have_text(value)
            expect(self.find(".ptz-conflict:visible")).to_have_count(3 if status == "on" else 0)
        self.tracking = "error"
        self.page.once("dialog", lambda d: d.accept())
        self.find("#ptz-disable").click()
        expect(self.find("#ptz-tracking-error")).to_have_text("Device busy")
        self.tracking = "on"
        self.find("#ptz-refresh").click()
        expect(self.find("#ptz-disable")).to_be_visible()
        self.page.once("dialog", lambda d: d.dismiss())
        self.find("#ptz-disable").click()
        self.assertEqual(self.requests[-1]["action"], ["refresh"])
        self.tracking = "off"
        self.page.once("dialog", lambda d: d.accept())
        self.find("#ptz-disable").click()
        expect(self.find("#ptz-tracking-value")).to_have_text("Off")
        self.assertEqual(self.requests[-1]["confirm"], ["yes"])
        self.assertEqual(self.requests[-1]["action"], ["disable"])
        self.assertEqual(self.config()["mode"], "camera")
        expect(self.find("#ptz-delay")).to_have_value("5")
        self.assertFalse(self.errors)

    def test_unlinked_preset_requires_explicit_delete_confirmation(self):
        from playwright.sync_api import expect

        self.open()
        for button in ("cancel", "confirm"):
            self.find("#ptz-stops .ptz-more").nth(1).click()
            self.find("#nvr-remove").click()
            expect(self.find("#nvr-save-note")).to_contain_text("B")
            self.assertIn("a", self.config()["presets"])
            self.find("#nvr-save-" + button).click()
            expect(self.find("#nvr-save-position")).to_be_hidden()
        self.assertEqual(list(self.config()["presets"]), ["z", "q"])
        expect(self.find("#ptz-stops label")).to_have_text(["A", "C"])
        self.assertFalse(self.errors)
