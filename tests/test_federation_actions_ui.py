"""Remote archive controls in Chromium against two isolated HTTPS test sites."""

import re
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

import test_admin_overview as overview
import test_federation_modes as modes
import test_federation_recordings as recordings
from akealens.auth_local import hash_password
from akealens.federation_transport import FederationError
from akealens.i18n import CATALOGS, LANGUAGES


class RoleDeletionUI(unittest.TestCase):
    def setUp(self):
        self.case = modes.ModeTest()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        fx = self.fx = self.case.fx
        fx.fed.db.change_password(fx.admin, hash_password("admin-fixture"))
        fx.client = self.admin = fx.browser(fx.base, fx.admin)
        self.app = fx.base
        self.page, self.origin = overview.AdminOverview.camera_browser(self)
        errors = []
        self.addCleanup(self.assertEqual, errors, [])
        self.page.on("pageerror", lambda error: errors.append(str(error)))

    def save(self):
        self.page.locator("[name=admin_confirm_password]").fill("admin-fixture")
        with self.page.expect_response(lambda r: r.request.method == "POST" and r.request.is_navigation_request()) as saved:
            self.page.locator("button[value=save]").click()
        self.assertEqual(saved.value.status, 302)
        self.page.goto(self.origin + "/settings/roles?role=user")

    def test_managed_columns_preserve_unrelated_edits_and_legacy_limits(self):
        from playwright.sync_api import expect

        self.case.manage()
        page, fed = self.page, self.fx.fed
        previous = {"live", "ptz", "archive"}  # Movement only and playback only.
        fed.db.save_role("user", "user", {"local.1": [], self.case.edge + ".1": sorted(previous)})
        page.set_viewport_size(dict(width=1280, height=800))
        page.goto(self.origin + "/settings/users")
        page.locator('[data-section-tabs] a[href="/settings/roles"]').click()
        local, remote = page.locator("[data-camera-row]").all()
        local.locator("[data-right][value=live]").check()
        for action in recordings.BOTH:
            header = page.locator(f"[data-bulk=function][value={action}]")
            local.locator(f"[data-right][value={action}]").tap()
            expect(header).to_have_js_property("indeterminate", True)
            header.press("Space")
            expect(header).to_be_checked()
            expect(page.locator(f"[data-right][value={action}]:checked")).to_have_count(2)
            expect(page.locator("[data-right][value=archive]:checked")).to_have_count(2)
        expect(remote.locator("[data-convert]")).not_to_be_checked()
        self.assertFalse(fed.deletion_rights(fed.config["out"][self.case.edge], "user", 1))

        def verify_saved(methods):
            self.save()
            self.assertEqual(set(fed.db.rights("user", 1)), {"live", "archive", "export"} | methods)
            self.assertEqual(set(fed.inventory(self.fx.regular)[0]["grants"]), previous | methods)
            self.assertFalse(fed.deletion_rights(fed.config["out"][self.case.edge], "admin", 1))
            expect(page.locator("[data-individual]:checked")).to_have_count(len(methods))

        verify_saved(set(recordings.BOTH))
        page.set_viewport_size(dict(width=360, height=800))
        for action in recordings.BOTH:
            page.locator(f"[data-bulk=function][value={action}]").tap()
            expect(page.locator(f"[data-right][value={action}]:checked")).to_have_count(0)
        verify_saved(set())

    def test_limited_shares_exclude_both_methods_even_on_direct_submit(self):
        from playwright.sync_api import expect

        page, fx = self.page, self.fx
        for mode in ("live", "recordings"):
            ticket = self.case.review(mode, selected="1")
            self.assertEqual(self.case.confirm(ticket).status_code, 302)
            page.goto(self.origin + "/settings/roles")
            for action in recordings.BOTH:
                page.locator(f"[data-bulk=function][value={action}]").check()
                box = page.locator(f"[data-individual][value={action}]")
                expect(box).to_be_disabled()
                expect(box).not_to_be_checked()
            key = self.case.edge + ".1"
            form = overview.AdminOverview.role_form(self, grouped="1", **{
                "camera-local.1": ["archive", *recordings.BOTH],
                "camera-" + key: ["live", "archive", *recordings.BOTH],
            })
            self.assertEqual(self.admin.post("/settings/roles", data=form).status_code, 302)
            self.assertTrue(set(recordings.BOTH).issubset(fx.fed.db.rights("user", 1)))
            peer = fx.fed.config["out"][self.case.edge]
            self.assertFalse(fx.fed.deletion_rights(peer, "user", 1))
            expected = {"live"} if mode == "live" else {"live", "archive", "export"}
            self.assertEqual(set(fx.fed.inventory(fx.regular)[0]["grants"]), expected)
            self.assertEqual(self.case.form("revoke", site=self.case.site).status_code, 302)
            fx.fed.change("out", self.case.edge, None)


class FederatedArchiveUI(unittest.TestCase):
    def setUp(self):
        fixture = self.fx = recordings.RemoteDeletion()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.fed.db.set_camera_status(1, enabled=0, status="offline")
        fixture.fed.db.change_password(fixture.admin, hash_password("admin-fixture"))
        fixture.client = fixture.browser(fixture.base, fixture.admin)
        fixture.pair(("archive", *recordings.BOTH))
        self.key = fixture.site + ".1"
        self.app = fixture.base
        self.admin = fixture.client
        self.errors = []
        self.page, self.origin = overview.AdminOverview.camera_browser(self)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_offline_site_keeps_only_the_previous_method(self):
        fx, page = self.fx, self.page
        fx.assign(("delete",), "user")
        with patch.object(fx.fed, "_snapshot", return_value={}):
            page.goto(self.origin + "/settings/roles")
            self.assertEqual(page.locator("[data-camera-row]").count(), 1)
            page.locator("[data-bulk=function][value=delete]").uncheck()
            page.locator("[data-bulk=function][value=purge]").check()
            page.locator("[name=admin_confirm_password]").fill("admin-fixture")
            page.locator("button[value=save]").click()
            self.assertEqual(set(fx.fed.db.rights("user", 1)) & set(recordings.BOTH), {"purge"})
        self.assertEqual(set(fx.fed.inventory(fx.regular)[0]["grants"]), {"archive", "delete"})

    def test_legacy_columns_and_individual_only_admin_and_source(self):
        from playwright.sync_api import expect

        page = self.page
        page.goto(self.origin + "/settings/roles?role=new")
        page.locator("[data-bulk=all]").tap()
        expect(page.locator("[data-individual]:checked")).to_have_count(0)
        expect(page.locator("[data-right][value=purge]:checked")).to_have_count(0)
        page.locator("[data-bulk=function][value=purge]").press("Space")
        expect(page.locator("[data-individual][value=purge]")).to_be_checked()
        expect(page.locator("[data-individual][value=delete]")).not_to_be_checked()
        page.locator("[data-bulk=function][value=delete]").tap()
        expect(page.locator("[data-individual]:checked")).to_have_count(2)
        page.locator("[data-bulk=function][value=archive]").tap()
        expect(page.locator("[data-individual]:checked")).to_have_count(0)
        page.goto(self.origin + "/settings/roles?role=admin")
        expect(page.locator("[data-right]:enabled")).to_have_count(2)
        expect(page.locator("[data-individual]:checked")).to_have_count(0)
        expect(page.locator("[data-bulk]:enabled")).to_have_count(0)
        page.locator("[data-individual][value=delete]").press("Space")
        page.locator("[name=admin_confirm_password]").fill("admin-fixture")
        page.locator("button[value=save]").click()
        expect(page.locator("[data-individual][value=delete]")).to_be_checked()
        expect(page.locator("[data-individual][value=purge]")).not_to_be_checked()
        self.assertEqual(set(self.fx.fed.inventory(self.fx.admin)[0]["grants"]), {"archive", "delete"})
        self.assertEqual(set(self.fx.fed.inventory(self.fx.regular)[0]["grants"]), {"archive"})

        # The second browser context is limited to this test's ephemeral TLS origin.
        source = self.page.context.browser.new_context(ignore_https_errors=True, has_touch=True)
        self.addCleanup(source.close)
        origin = f"https://127.0.0.1:{self.fx.server.server_port}"
        cookie = self.fx.edge.config["SESSION_COOKIE_NAME"]
        source.add_cookies([dict(name=cookie, value=self.fx.issuer.get_cookie(cookie).value, url=origin)])
        tab = source.new_page()
        tab.set_default_timeout(5000)
        tab.on("pageerror", lambda error: self.errors.append(str(error)))
        tab.goto(origin + "/settings/federation")
        share = tab.locator("[data-site-share]")
        expect(share.locator("[data-individual]:checked")).to_have_count(2)
        share.locator("[value=delete][data-right]").tap()
        share.locator("button[value=share]").click()
        expect(share.locator("[value=delete][data-right]")).not_to_be_checked()
        expect(share.locator("[value=purge][data-right]")).to_be_checked()
        self.fx.fed.refresh(self.fx.fed.config["out"][self.fx.site])
        self.assertEqual(set(self.fx.fed.inventory(self.fx.admin)[0]["grants"]), {"archive"})
        share.locator("[value=archive][data-right]").press("Space")
        expect(share.locator("[data-individual]:checked")).to_have_count(0)
        share.locator("[value=delete][data-right]").tap()
        expect(share.locator("[value=archive][data-right]")).to_be_checked()
        share.locator("button[value=share]").click()
        expect(share.locator("[value=purge][data-right]")).not_to_be_checked()
        self.fx.fed.refresh(self.fx.fed.config["out"][self.fx.site])
        self.assertEqual(set(self.fx.fed.inventory(self.fx.admin)[0]["grants"]), {"archive", "delete"})

    def files(self, camera=None):
        self.page.goto(self.origin + "/?view=list&camera=" + (camera or self.key) + "&day=" + self.fx.day)

    def test_methods_and_scope_all_languages(self):
        from playwright.sync_api import expect

        self.fx.publish()
        page = self.page
        for index, lang in enumerate(LANGUAGES):
            methods = [(), ("delete",), ("purge",), recordings.BOTH][index % 4]
            viewer = index >= 4
            if index == 4:
                cookie = self.app.config["SESSION_COOKIE_NAME"]
                page.context.add_cookies([dict(name=cookie, value=self.fx.viewer.get_cookie(cookie).value,
                                               url=self.origin)])
            self.fx.assign(methods, "user" if viewer else "admin")
            self.fx.fed.db.save_preferences(self.fx.regular if viewer else self.fx.admin, language=lang)
            with self.subTest(lang=lang, methods=methods, viewer=viewer):
                self.files()
                expect(page.locator("#file-rows")).to_contain_text("Thailand · edge camera")
                expect(page.locator("#file-remote-help")).to_have_text(CATALOGS[lang]["remote_files_help"])
                expect(page.locator("#file-recent")).to_be_hidden()
                expect(page.locator("input[name=deleted]")).to_be_hidden()
                for width in (1280, 320):
                    page.set_viewport_size(dict(width=width, height=760))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
                trash = page.locator("#file-rows button[aria-label]")
                if not methods:
                    expect(trash).to_have_count(0)
                    continue
                trash.tap()
                if len(methods) > 1:
                    expect(page.locator("#file-summary")).to_have_text("Thailand · edge camera")
                    expect(page.locator("[data-choice=delete]")).to_be_visible()
                    expect(page.locator("[data-choice=restore]")).to_be_hidden()
                    page.locator("[data-choice=purge]").tap()
                expect(page.locator("#file-choices")).to_be_hidden()
                expect(page.locator("#file-scope")).to_contain_text("Thailand · edge camera")
                apply = page.locator("#file-apply")
                if "purge" in methods:
                    expect(apply).to_be_disabled()
                    page.locator("#file-danger input").press("Space")
                    expect(apply).to_have_text(CATALOGS[lang]["recording_purge"])
                else:
                    expect(page.locator("#file-danger")).to_be_hidden()
                    expect(page.locator("#file-warning")).to_have_text(CATALOGS[lang]["remote_hide"])
                    expect(apply).to_have_text(CATALOGS[lang]["recording_delete"])
                expect(apply).to_be_enabled()
                self.assertTrue(page.locator("#file-confirm").evaluate("d => d.scrollWidth <= d.clientWidth + 1"))
                page.locator("#file-cancel").tap()
                expect(page.locator("#file-confirm")).to_be_hidden()
                self.assertTrue(self.fx.clip.is_file())

    def test_mixed_unknown_is_checked_once_and_never_retried(self):
        from playwright.sync_api import expect

        fx, page = self.fx, self.page
        fx.fed.db.save_preferences(fx.admin, language="en")
        fx.publish()
        local = fx.tmp / "base" / fx.clip.relative_to(fx.tmp / "edge")
        fx.publish(local, fx.fed)
        self.files()
        page.locator("#file-filters select").select_option("all")
        page.locator("#file-filters button").click()
        expect(page.locator(".file-entry")).to_have_count(2)
        page.locator("#file-all").click()
        expect(page.locator("#file-mixed")).to_be_visible()
        expect(page.locator("#file-manage")).to_be_hidden()
        fx.assign(("purge",))
        page.locator("#file-filters button").click()
        expect(page.locator(".file-entry")).to_have_count(2)
        page.locator("#file-all").click()
        page.locator("#file-manage").click()
        for name in ("Thailand · edge camera", "base camera"):
            expect(page.locator("#file-scope")).to_contain_text(name)
        history = []

        def interrupt(route):
            data = route.request.post_data_json
            history.append(data)
            if data["op"] == "execute":
                route.fulfill(status=202, json=dict(unknown=1, skipped=1, done=0, failed=0))
            else:
                route.abort()

        page.route("**/api/files", interrupt)
        page.locator("#file-danger input").check()
        page.locator("#file-apply").click()
        result = page.locator("#file-result")
        for text in ("Unconfirmed 1", "Skipped 1", CATALOGS["en"]["remote_check_archive"]):
            expect(result).to_contain_text(text)
        self.assertEqual([item["op"] for item in history], ["execute", "status"])
        self.assertEqual(history[1], dict(history[0], op="status"))
        self.assertTrue(history[0]["permanent"])
        self.assertTrue(local.is_file() and fx.clip.is_file())
        expect(page.locator("#file-manage")).to_be_hidden()

    def test_bulk_commit_lost_receipt_checks_source_then_reports_actual_counts(self):
        from playwright.sync_api import expect

        fx, page = self.fx, self.page
        fx.fed.db.save_preferences(fx.admin, language="en")
        fx.publish()
        fx.assign(("delete",))
        local = fx.tmp / "base" / fx.clip.relative_to(fx.tmp / "edge")
        fx.publish(local, fx.fed)
        self.files()
        page.locator("#file-filters select").select_option("all")
        page.locator("#file-filters button").click()
        expect(page.locator(".file-entry")).to_have_count(2)
        page.locator("#file-all").click()
        page.locator("#file-manage").click()
        expect(page.locator("#file-apply")).to_have_text(CATALOGS["en"]["recording_delete"])
        history, post = [], fx.fed.post

        def drop_response(peer, cid, action, data, **kwargs):
            result = post(peer, cid, action, data, **kwargs)
            if data.get("operation") in ("commit", "status"):
                history.append(data["operation"])
                if data["operation"] == "commit":
                    raise FederationError()
            return result

        with patch.object(fx.fed, "post", side_effect=drop_response):
            page.locator("#file-apply").click()
            expect(page.locator("#file-result")).to_contain_text("Completed 2")
        self.assertEqual(history, ["commit", "status"])
        self.assertTrue(local.is_file() and fx.clip.is_file())
        self.assertEqual(fx.client.get(fx.timeline).json["events"], [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_remote_timeline_play_review_and_hide(self):
        from playwright.sync_api import expect

        fx, page = self.fx, self.page
        fx.fed.db.save_preferences(fx.admin, language="en")
        fx.assign()
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10",
                        "-t", "7", "-c:v", "libx264", "-threads", "1", "-g", "10", "-preset",
                        "ultrafast", str(fx.clip)], check=True)
        for _ in range(30):
            if fx.client.get(fx.timeline).json["events"]:
                break
            time.sleep(.15)
        page.goto(self.origin)
        page.locator("#nvr-camera").select_option(self.key)
        expect(page.locator("#nvr-files")).to_have_attribute("href", re.compile(re.escape(self.key)))
        page.locator("#nvr-date").fill(fx.day)
        page.wait_for_function("() => document.querySelector('#nvr-video').videoWidth > 0")
        trash = page.locator("#nvr-recording-trash")
        trash.click()
        expect(page.locator("#nvr-recording-scope")).to_contain_text("Thailand · edge camera")
        expect(page.locator("#nvr-recording-restore")).to_be_hidden()
        page.locator("#nvr-recording-purge").click()
        expect(page.locator("#nvr-recording-dialog-note")).to_have_text(CATALOGS["en"]["recording_confirm_purge"])
        page.evaluate("window.reviewVideo = document.querySelector('#nvr-video')")
        # An inventory update invalidates the old confirmation without interrupting playback.
        fx.assign(())
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#nvr-recording-dialog")).to_be_hidden()
        expect(trash).to_be_hidden()
        self.assertTrue(fx.clip.is_file())
        fx.assign(("delete",))
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(trash).to_be_visible()
        self.assertTrue(page.evaluate("reviewVideo === document.querySelector('#nvr-video') && reviewVideo.videoWidth > 0"))
        trash.click()
        expect(page.locator("#nvr-recording-dialog-note")).to_have_text(CATALOGS["en"]["remote_hide"])
        expect(page.locator("#nvr-recording-purge")).to_be_hidden()
        expect(page.locator("#nvr-recording-purge-confirm")).to_be_hidden()
        page.locator("#nvr-recording-delete").click()
        expect(page.locator("#nvr-message")).to_contain_text(CATALOGS["en"]["recording_action_ok"])
        self.assertTrue(fx.clip.is_file())
        self.assertEqual(fx.client.get(fx.timeline).json["events"], [])
        self.assertTrue(fx.issuer.get("/api/timeline/1?day=" + fx.day).json["events"][0]["deleted"])

    def test_dialog_does_not_steal_keyboard_focus_on_delayed_paint(self):
        from playwright.sync_api import expect

        fx, page = self.fx, self.page
        fx.fed.db.save_preferences(fx.admin, language="es")
        fx.assign(("purge",))
        fx.publish()
        self.files()
        # Reproduce a delayed first paint after the asynchronous scope response.
        # Keyboard input may already have started before the next animation frame.
        page.evaluate("""() => {
            const next = window.requestAnimationFrame.bind(window), pending = [];
            window.requestAnimationFrame = callback => {
                if (!document.getElementById('file-confirm').open) return next(callback);
                pending.push(callback);
            };
            window.paint = () => {
                window.requestAnimationFrame = next;
                for (const callback of pending) callback(performance.now());
            };
        }""")
        page.locator("#file-rows button[aria-label]").tap()
        expect(page.locator("#file-scope")).to_contain_text("Thailand · edge camera")
        checkbox = page.locator("#file-danger input")
        checkbox.focus()
        page.keyboard.down("Space")
        page.evaluate("window.paint()")
        page.keyboard.up("Space")
        expect(checkbox).to_be_focused(timeout=1500)
        expect(checkbox).to_be_checked()
        expect(page.locator("#file-apply")).to_be_enabled()
        page.locator("#file-cancel").click()
        self.assertTrue(fx.clip.exists())
