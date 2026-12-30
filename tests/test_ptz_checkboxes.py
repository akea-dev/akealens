"""Real Chromium form submissions for PTZ permissions on two synthetic sites."""
import os
from pathlib import Path
import secrets
import threading
import unittest

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import test_federation_sites as sites
from akealens.auth_local import hash_password
from akealens.i18n import CATALOGS
from akealens.permission_groups import PTZ_LEVELS


CONTROL = PTZ_LEVELS["control"]
MANAGEMENT = PTZ_LEVELS["management"]
FEDERATION = "/settings/federation"


class PtzCheckboxes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"), args=["--no-sandbox"])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.fx = sites.FederationTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.a, self.b = self.fx.fed, self.fx.remote
        self.site = self.b.config["site"]
        self.password = secrets.token_urlsafe(24)
        self.a.db._run("UPDATE users SET password_hash=? WHERE id=?", (hash_password(self.password), self.fx.admin))
        for node, name in ((self.a, "Eingang"), (self.b, "Garten")):
            node.db._run("UPDATE cameras SET name=? WHERE id=1", (name,))
            self.assertTrue(node.db.save_camera_check(node.db.camera_by_id(1), None, "ptz", True, {"supported": True}))

    def connect(self, rights):
        code = self.b.issue(self.b.db.user_by_id(self.fx.owner), "Atelier", {"1": sorted(rights)})
        self.a.connect("Studio", self.fx.addr, code)

    def open_page(self, path, *, edge=False, width=1280, theme="light"):
        if edge:
            app, client, uid = self.fx.edge, self.fx.issuer, self.fx.owner
        else:
            app, client, uid = self.fx.base, self.fx.client, self.fx.admin
        app.extensions["akealens"]["db"].save_preferences(uid, theme=theme, language="de")
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=sites.Quiet)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        page = self.browser.new_page(viewport=dict(width=width, height=844), is_mobile=width < 600,
                                     has_touch=width < 600)
        errors = []
        self.addCleanup(self.assertEqual, errors, [])
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        cookie = app.config["SESSION_COOKIE_NAME"]
        page.context.add_cookies([dict(name=cookie, value=client.get_cookie(cookie).value, url=origin)])
        self.assertEqual(page.goto(origin + path).status, 200)
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        return page

    def capture(self, page, area, name):
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
        self.assertTrue(area.evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
        if directory := os.getenv("PTZ_CHECKBOX_CAPTURE_DIR"):
            area.screenshot(path=Path(directory) / (name + ".png"), animations="disabled")

    def save(self, page, operation="save"):
        if operation in ("save", "copy"):
            page.locator("input[name=admin_confirm_password]").fill(self.password)
        with page.expect_response(lambda r: r.request.method == "POST" and r.request.is_navigation_request()) as response:
            page.locator(f"button[name=operation][value={operation}]").click()
        self.assertEqual(response.value.status, 200 if operation == "issue" else 302)
        page.wait_for_load_state()

    def boxes(self, row, control, management):
        self.assertEqual(row.locator("select").count(), 0)
        for key, checked in (("control", control), ("management", management)):
            box = row.locator(f"input[type=checkbox][data-ptz={key}]")
            expect(box).to_be_visible()
            expect(box).to_be_checked(checked=checked)
            self.assertTrue(box.get_attribute("aria-label") or box.evaluate("el => el.labels[0].innerText.trim()"))

    def change_levels(self, row):
        control = row.locator("[data-ptz=control]")
        management = row.locator("[data-ptz=management]")
        control.uncheck()
        self.boxes(row, False, False)
        management.press("Space")
        self.boxes(row, True, True)
        management.uncheck()
        self.boxes(row, True, False)
        management.check()
        control.uncheck()
        self.boxes(row, False, False)

    def legacy(self, page, row, previous, capture=None):
        labels = row.locator("label.rights-ptz-legacy")
        self.assertEqual(labels.count(), 2)
        # Inspect actual theme colours so a CSS override cannot silently erase the warning.
        for label in labels.all():
            expect(label.locator("[data-ptz]")).to_have_attribute("aria-description", label.get_attribute("title"))
            self.assertTrue(label.evaluate("""el => {
                const css = getComputedStyle(el);
                return [css.color, css.backgroundColor, css.borderColor].some(value => {
                    const [r,g,b] = (value.match(/[0-9]+/g) || []).map(Number);
                    return r > g + 35 && r > b + 35;
                });
            }"""))
        info = row.locator("button[data-ptz-info]")
        expect(info).to_be_visible()
        info.press("Enter")
        expect(page.locator("#setting-help-dialog")).to_be_visible()
        expect(page.locator("#setting-help-text")).to_contain_text(previous)
        if capture:
            self.capture(page, page.locator("#setting-help-dialog"), capture)
        page.keyboard.press("Escape")
        expect(page.locator("#setting-help-dialog")).to_be_hidden()
        expect(info).to_be_focused()

    def test_matrix_labels_and_contextual_help(self):
        page = self.open_page("/settings/roles")
        for lang, words in CATALOGS.items():
            with self.subTest(language=lang):
                self.a.db.save_preferences(self.fx.admin, language=lang)
                page.reload()
                heading = page.locator(".rights-head")
                for method, label in (("delete", "Soft Delete"), ("purge", "Hard Delete")):
                    expect(heading.locator(f"label:has([value={method}])")).to_have_text(label)
                page.locator("[data-help-key=camera_permissions]").press("Enter")
                help_text = page.locator("#setting-help-text")
                expect(help_text).to_be_visible()
                detail = help_text.inner_text()
                for label in ("Soft Delete", "Hard Delete"):
                    self.assertIn(label, detail)
                for item in ("live", "talk", "ptz_control", "ptz_management", "archive", "soft", "hard"):
                    self.assertIn(words[f"rights_{item}_help"], detail)
                if lang == "de":
                    self.capture(page, page.locator("#setting-help-dialog"), "help-light-1280")
                page.keyboard.press("Escape")
                expect(help_text).to_be_hidden()

    def test_user_defaults_save_management_and_explicit_off(self):
        self.connect({"live", "talk", "archive", "export", *MANAGEMENT})
        page = self.open_page("/settings/roles")
        local, remote = page.locator("[data-camera-row]").all()
        self.capture(page, page.locator(".role-page"), "defaults-light-1280")
        for row in (local, remote):
            self.boxes(row, True, False)
            self.change_levels(row)
        local.locator("[data-ptz=management]").check()
        self.save(page)
        self.boxes(local, True, True)
        self.boxes(remote, False, False)
        local.locator("[data-right][value=talk]").uncheck()
        page.locator("[data-bulk=all]").click()
        self.save(page)
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights("user", 1)), MANAGEMENT)
        self.assertFalse(MANAGEMENT.intersection(self.a.db.rights("user", 1, self.site)))
        self.assertFalse(MANAGEMENT.intersection(self.a.inventory(self.fx.regular)[0]["grants"]))
        remote.locator("[data-ptz=control]").check()
        self.save(page)
        self.assertEqual(MANAGEMENT.intersection(self.a.inventory(self.fx.regular)[0]["grants"]), CONTROL)
        self.assertEqual(page.locator("[data-ptz-legacy]").count(), 0)

    def test_legacy_roles_preserve_partial_grants_until_individual_choice(self):
        self.connect({"live", "talk", "archive", "export", *MANAGEMENT})
        self.a.db.add_camera(0, "Hof", "localhost", 554, 2020, "stream1", "unused", "unused")
        self.a.db.save_role("user", "user", {"local.1": ["live", "ptz_manage", "archive"],
                                             self.site + ".1": ["live", "ptz", "archive"]})
        for width in (1280, 360):
            for theme in ("light", "dark"):
                page = self.open_page("/settings/roles", width=width, theme=theme)
                local, ordinary, remote = page.locator("[data-camera-row]").all()
                self.assertEqual(ordinary.locator("[data-ptz-info]").count(), 0)
                self.legacy(page, local, "Positionen verwalten", f"previous-{theme}-{width}")
                self.legacy(page, remote, "Bewegen und zu Home zurückkehren")
                self.capture(page, page.locator(".role-page"), f"roles-{theme}-{width}")
        local.locator("[data-right][value=talk]").check()
        self.save(page)
        self.assertIn("talk", self.a.db.rights("user", 1))
        page.locator("[data-bulk=all]").click()
        page.locator("[data-bulk=function][value=ptz_management]").click()
        self.save(page)
        for site, expected in (("local", {"ptz_manage"}), (self.site, {"ptz"})):
            rights = self.a.db.rights("user", 1, site)
            self.assertEqual(MANAGEMENT.intersection(rights), expected)
            self.assertNotIn("export", rights)
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights("user", 2)), MANAGEMENT)
        local.locator("[data-ptz=control]").tap()
        remote.locator("[data-ptz-off]").tap()
        self.save(page)
        self.boxes(local, True, False)
        self.boxes(remote, False, False)
        self.assertEqual(page.locator("[data-ptz-legacy]").count(), 0)
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights("user", 1)), CONTROL)
        self.assertFalse(MANAGEMENT.intersection(self.a.db.rights("user", 1, self.site)))

    def test_copy_does_not_expand_old_or_unavailable_ptz_rights(self):
        self.connect({"live", *CONTROL})
        role, _, _ = self.a.db.save_role(None, "Team", {
            "local.1": ["live", "ptz_home"], self.site + ".1": ["live", "ptz_recall"],
        })
        page = self.open_page(f"/settings/roles?role={role}&copy=1", width=320)
        local, remote = page.locator("[data-camera-row]").all()
        expect(remote.locator("[data-ptz=management]")).to_be_disabled()
        page.locator("#role-name").fill("Aushilfe")
        page.locator("[data-bulk=all]").click()
        self.save(page, "copy")
        copy = next(key for key, name in self.a.db.role_names().items() if name == "Aushilfe")
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights(copy, 1)), {"ptz_home"})
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights(copy, 1, self.site)), {"ptz_recall"})
        local.locator("[data-ptz=management]").check()
        self.save(page)
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights(copy, 1)), MANAGEMENT)
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights(role, 1)), {"ptz_home"})
        self.assertEqual(MANAGEMENT.intersection(self.a.db.rights(copy, 1, self.site)), {"ptz_recall"})

    def test_existing_legacy_share_and_explicit_off(self):
        self.connect({"live", "ptz"})
        page = self.open_page(FEDERATION, edge=True, width=360, theme="dark")
        form = page.locator("form[data-site-share]")
        row = form.locator("[data-camera-row]")
        self.legacy(page, row, "Bewegen und zu Home zurückkehren")
        self.capture(page, form, "share-dark-360")
        form.locator("[data-bulk=all]").click()
        self.save(page, "share")
        peer = self.a.config["site"]
        self.assertEqual(MANAGEMENT.intersection(self.b.config["in"][peer]["grants"]["1"]), {"ptz"})
        row.locator("[data-ptz-off]").tap()
        self.save(page, "share")
        self.boxes(row, False, False)
        self.assertFalse(MANAGEMENT.intersection(self.b.config["in"][peer]["grants"]["1"]))
        row.locator("[data-ptz=management]").check()
        self.save(page, "share")
        self.boxes(row, True, True)
        self.assertTrue(MANAGEMENT.issubset(self.b.config["in"][peer]["grants"]["1"]))

    def test_pairing_selection_and_editing_a_limited_share(self):
        page = self.open_page(FEDERATION, edge=True)
        form = page.locator("form:has(button[value=issue])")
        page.locator("details:has(button[value=issue]) > summary").click()
        form.locator("[name=mode][value=recordings]").check()
        form.locator("[data-select-cameras]").check()
        row = form.locator("[data-pair-row]")
        self.boxes(row, False, False)
        self.change_levels(row)
        row.locator("[data-ptz=management]").check()
        self.capture(page, form, "pair-light-1280")
        self.save(page, "issue")
        code = self.b.pairing[0]
        review = self.fx.client.post(FEDERATION, data=dict(self.fx.addr, operation="prepare", csrf_token="test", code=code))
        self.assertEqual(review.status_code, 200)
        paired = self.fx.client.post(FEDERATION, data=dict(operation="pair", csrf_token="test", ticket=self.a.pending[2]))
        self.assertEqual(paired.status_code, 302)
        page.goto(page.url)
        row = page.locator("form[data-site-share] [data-pair-row]")
        self.boxes(row, True, True)
        row.locator("[data-ptz=control]").uncheck()
        self.save(page, "share")
        self.boxes(row, False, False)
        peer = self.b.config["in"][self.a.config["site"]]
        self.assertEqual(set(peer["grants"]["1"]), {"live", "archive", "export"})
