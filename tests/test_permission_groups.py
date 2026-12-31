"""Grouped camera permissions with synthetic users, two SQLite stores and loopback TLS."""

from itertools import combinations
import re
import time
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest

import test_admin_overview as accounts
import test_federation_sites as sites
from akealens.permission_groups import ARCHIVE, PTZ_LEVELS, ptz_level, read_row, row_state, summary
from akealens.federation_modes import selection
from akealens.roles import LOCAL_ACTIONS, LOCAL_DEFAULT, actions


class Groups(unittest.TestCase):
    def test_all_partial_ptz_subsets_survive_unrelated_edits_and_copies(self):
        all_ptz = PTZ_LEVELS["management"]
        self.assertEqual(all_ptz, {"ptz", "ptz_home", "ptz_recall", "ptz_manage", "ptz_patrol", "ptz_settings"})
        self.assertEqual(PTZ_LEVELS["control"], {"ptz", "ptz_recall", "ptz_patrol"})
        for size in range(7):
            for grants in combinations(sorted(all_ptz), size):
                with self.subTest(grants=grants):
                    before = {"live", "archive", *grants}
                    state = row_state(before, LOCAL_ACTIONS)
                    self.assertEqual(state["level"], ptz_level(grants) or "keep")
                    self.assertNotIn("export", summary(before))
                    form = MultiDict([("camera-x", "live"), ("camera-x", "archive"), ("ptz-x", state["level"])])
                    self.assertEqual(read_row(form, "x", before), before)
                    self.assertEqual(read_row(form, "x", before, copy=True), before)
        self.assertEqual(ptz_level(["ptz_manage"]), None)
        self.assertEqual(summary(["live", "ptz_manage"]), ["live", "ptz_manage"])
        self.assertEqual(summary(LOCAL_DEFAULT), ["live", "talk", "rights_ptz_move", "archive", "delete"])

    def test_source_caps_and_dependencies(self):
        limited = {"live", "archive", *PTZ_LEVELS["control"]}
        before = {"live", *ARCHIVE, *PTZ_LEVELS["management"]}
        state = row_state(before, limited)
        self.assertEqual(state["level"], "keep")
        self.assertEqual(state["effective"], ["rights_ptz_control"])
        self.assertEqual(state["choices"], ["off", "control"])
        form = MultiDict([("camera-x", "live"), ("camera-x", "archive"), ("ptz-x", "keep")])
        self.assertEqual(read_row(form, "x", before, limited), before)
        self.assertEqual(read_row(form, "x", before, limited, copy=True), limited)
        form["ptz-x"] = "control"
        self.assertEqual(read_row(form, "x", before, limited), limited | {"export"})
        form["ptz-x"] = "management"
        with self.assertRaises(BadRequest):
            read_row(form, "x", before, limited)
        form.setlist("camera-x", ["talk", "delete", "purge", "export", "ptz_home"])
        self.assertFalse(read_row(form, "x", before))
        form.setlist("camera-x", ["live", "ptz_manage", "export"])
        form["ptz-x"] = "off"
        self.assertEqual(read_row(form, "x", before), {"live"})
        form.add("ptz-x", "control")
        with self.assertRaises(BadRequest):
            read_row(form, "x", before)

    def test_limited_pairing_preserves_subsets_and_validates_replacement(self):
        rows = [dict(id=1, ptz=False, talk=True)]
        form = MultiDict([("selected", "1"), ("talk-1", "1"), ("level-1", "keep")])
        old = {"1": ["live", "ptz_manage"]}
        for mode, extra in (("live", set()), ("recordings", ARCHIVE)):
            self.assertEqual(set(selection(form, mode, rows, old)["1"]), {"live", "talk", "ptz_manage", *extra})
        with self.assertRaises(BadRequest):
            selection(form, "live", rows)
        form["level-1"] = "off"
        self.assertEqual(selection(form, "live", rows, old), {"1": ["live", "talk"]})
        form["level-1"] = "control"
        with self.assertRaises(BadRequest):
            selection(form, "live", rows, old)
        rows[0]["ptz"] = True
        for name, rights in PTZ_LEVELS.items():
            form["level-1"] = name
            self.assertEqual(set(selection(form, "live", rows, old)["1"]), {"live", "talk", *rights})
        form.add("level-1", "off")
        with self.assertRaises(BadRequest):
            selection(form, "live", rows, old)


class LocalRoles(unittest.TestCase):
    setUp = accounts.AdminOverview.setUp
    role_form = accounts.AdminOverview.role_form

    def submit(self, role="user", operation="save", **kwargs):
        form = self.role_form(role, operation, grouped="1", **kwargs)
        reply = self.admin.post("/settings/roles", data=form)
        self.assertEqual(reply.status_code, 302)
        return reply.location.split("role=")[-1]

    def test_builtin_legacy_conversion_copy_and_disconnected_entries(self):
        key = f"local.{self.cid}"
        url = "/settings/roles"
        original = self.admin.get(url).text
        self.assertIn('name="ptz-' + key + '" value="control"', original)
        self.assertRegex(original, r'data-ptz="control"[^>]*checked')
        self.assertNotRegex(original, r'data-ptz="management"[^>]*checked')
        self.assertNotIn('value="export"', original)
        self.submit(**{"camera-" + key: list(LOCAL_DEFAULT), "ptz-" + key: "control"})
        self.assertFalse(self.db.role_policy("user"))
        offline = "a" * 32 + ".1"
        legacy = ["live", "ptz_manage", "archive"]
        policy = {key: legacy, offline: ["live", "ptz", "archive"]}
        role, _, _ = self.db.save_role(None, "Lobby", policy)
        page = self.admin.get(url + "?role=" + role).text
        self.assertIn("Lobby · Camera with a long name", page)
        self.assertIn("Playback only", page)
        self.assertIn("Manage presets", page)
        self.assertIn('name="convert-' + key + '"', page)
        submitted = {"camera-" + key: ["live", "archive"], "ptz-" + key: "keep"}
        copy = self.submit(role, "copy", name="Copy", **submitted)
        self.assertEqual(set(self.db.rights(copy, self.cid)), set(legacy))
        self.submit(role, name="Entry", **submitted)
        self.assertEqual(set(self.db.rights(role, self.cid)), set(legacy))
        self.assertEqual(set(self.db.role_policy(role)[offline]), set(policy[offline]))
        submitted.update({"convert-" + key: "1", "ptz-" + key: "control"})
        self.submit(role, name="Entry", **submitted)
        self.assertEqual(set(self.db.rights(role, self.cid)), {"live", *ARCHIVE, *PTZ_LEVELS["control"]})
        page = self.admin.get(url + "?role=" + role).text
        self.assertNotIn('name="convert-' + key + '"', page)
        self.assertNotIn('value="keep"', page)
        self.submit(role, name="Entry", **{"camera-" + key: ["live", "delete", "purge"], "ptz-" + key: "off"})
        self.assertEqual(self.db.rights(role, self.cid), ("live",))
        self.submit(role, name="Entry", **{"camera-" + key: ["archive"], "ptz-" + key: "management"})
        self.assertEqual(set(self.db.rights(role, self.cid)), ARCHIVE)


class PairedRoles(unittest.TestCase):
    setUp = sites.FederationTest.setUp
    browser = sites.FederationTest.browser
    node = sites.FederationTest.node
    pair = sites.FederationTest.pair

    def test_new_remote_default_and_old_peer_keep_first_grant(self):
        controls = PTZ_LEVELS["control"]
        peer = self.pair(("live", *controls))
        site = peer["site"]
        self.assertEqual(set(self.fed.inventory(self.regular)[0]["grants"]), {"live", *controls})
        self.assertFalse(PTZ_LEVELS["management"].issubset(self.fed.db.rights("user", 1, site)))
        self.fed.db.save_role("user", "user", {site + ".1": ["live", "ptz"]})
        self.fed.refresh(peer)
        self.assertEqual(self.fed.inventory(self.regular)[0]["grants"], ["live", "ptz"])
        self.assertTrue(controls.issubset(self.fed.db.rights("user", 1)))
        self.assertFalse(controls.issubset(self.fed.db.rights("user", 1, site)))
        legacy = dict(peer, site="d" * 32)
        self.fed.change("out", legacy["site"], legacy)
        data = self.remote.describe(self.remote.config["in"][self.fed.config["site"]])
        data["site"] = legacy["site"]
        data["cameras"][0].pop("control_default")
        with patch.object(self.fed, "post", return_value=data):
            self.fed.refresh(legacy)
            data["cameras"][0]["control_default"] = True
            self.fed.refresh(legacy)
        self.assertEqual(set(self.fed.db.rights("user", 1, legacy["site"])).intersection(controls), {"ptz"})

    def change_share(self, choices, ptz="off", **kwargs):
        path = "/settings/federation"
        revision = re.search('name="revision" value="([^"]+)"', self.issuer.get(path).text)[1]
        form = {"csrf_token": "test", "operation": "share", "site": self.fed.config["site"],
                "grouped": "1", "revision": revision, "camera-1": choices, "ptz-1": ptz, **kwargs}
        self.assertEqual(self.issuer.post(path, data=form).status_code, 302)
        return self.remote.config["in"][form["site"]]["grants"].get("1", [])

    def test_legacy_source_and_independent_downloads_with_clip_creation_off(self):
        peer = self.pair(("live", "ptz", "archive"))
        key = peer["site"] + ".1"
        self.clip.write_bytes(b"example")
        path = self.media + "?download=1"
        self.assertEqual(self.viewer.get(path).status_code, 403)
        self.assertEqual(self.change_share(["live", "archive"], "keep"), ["archive", "live", "ptz"])
        self.assertEqual(set(self.change_share(["archive"], **{"convert-1": "1"})), ARCHIVE)
        self.remote.state["settings"].save({"daily_export_enabled": False, "max_export_hours": 3})
        self.fed.refresh(peer)
        camera = self.viewer.get("/api/federation/inventory").json["cameras"][0]
        self.assertEqual(set(camera["grants"]), ARCHIVE)
        self.assertFalse(camera["exportEnabled"])
        self.assertEqual(camera["exportHours"], 3)
        for url in (self.media, path):
            with self.viewer.get(url) as reply:
                self.assertEqual(reply.data, b"example")
        export = self.prefix + "/api/export/1"
        self.assertEqual(self.viewer.post(export, json={}, headers={"X-CSRF-Token": "test"}).status_code, 404)
        self.fed.db.save_role("user", "user", {key: ["archive"]})
        self.assertEqual(self.viewer.get(path).status_code, 403)
        self.assertEqual(self.viewer.get(self.media).status_code, 200)
        self.fed.db.save_role("user", "user", {key: list(ARCHIVE)})
        self.assertEqual(self.change_share(["live"]), ["live"])
        # The controller inventory has not refreshed. The source still vetoes copied links.
        for url in (self.media, path, self.timeline):
            self.assertEqual(self.viewer.get(url).status_code, 403)

    def test_remote_job_rechecks_role_session_pairing_and_camera(self):
        peer = self.pair(("archive", "export"))
        job_id = "5" * 32
        base = self.prefix + "/api/export/1/"
        status, download = base + "status/" + job_id, base + "download/" + job_id
        manager = self.remote.state["exports"]

        def capture():
            from flask import g
            manager.jobs[job_id] = dict(uid=(g.user["id"], g.user["auth_version"], None),
                                        cid=1, day=self.day, status="running", updated=time.time(), count=1)

        # Seed the fixture with the same session and pairing identity as a real job.
        def start(camera_id):
            capture()
            return {"status_url": "/api/export/status/" + job_id}, 202

        with patch.dict(self.edge.view_functions, export_start=start):
            result = self.viewer.post(base.rstrip("/"), json={}, headers={"X-CSRF-Token": "test"})
        self.assertEqual(result.json["status_url"], status)
        self.assertEqual(self.viewer.get(status).json["status"], "running")
        self.assertEqual(self.browser(self.base, self.regular).get(status).status_code, 404)
        self.assertEqual(self.viewer.get(status.replace("/1/", "/2/")).status_code, 403)
        self.fed.db.save_role("user", "user", {peer["site"] + ".1": ["archive"]})
        self.assertEqual(self.viewer.get(status).status_code, 403)
        manager.jobs[job_id]["status"] = "ready"
        folder = manager.root / job_id
        folder.mkdir(parents=True)
        (folder / "day.mp4").write_bytes(b"synthetic")
        self.assertEqual(self.viewer.get(download).status_code, 403)
        self.fed.db.save_role("user", "user", {})
        with self.viewer.get(download) as response:
            self.assertEqual(response.data, b"synthetic")
        self.change_share(["live"])
        for url in (status, download):
            self.assertEqual(self.viewer.get(url).status_code, 403)
        self.remote.change("in", self.fed.config["site"], None)
        self.fed.change("out", peer["site"], None)
        self.pair(("archive", "export"))
        for url in (status, download):
            self.assertEqual(self.viewer.get(url).status_code, 404)

    def test_grouped_non_admin_commands_on_both_sites(self):
        peer = self.pair(("live",))
        remote = peer["site"] + ".1"
        manage = ["live", *PTZ_LEVELS["management"]]
        control = ["live", *PTZ_LEVELS["control"]]
        self.assertEqual(set(self.change_share(["live"], "management")), set(manage))
        self.fed.refresh(peer)
        with patch("akealens.live.safe_context"), patch("akealens.live.move_camera"), \
                patch("akealens.ptz_control.Positioning") as position, patch("akealens.home_assistant.snapshot"):
            position.return_value.stable.return_value = [.3, -.2]
            position.return_value.go.return_value = [.3, -.2]
            for prefix, app, key, denied in (("", self.base, "local.1", 404), (self.prefix, self.edge, remote, 403)):
                with self.subTest(site=key):
                    controls = app.extensions["akealens"]["ptz"]
                    cam = controls.db.camera_by_id(1)

                    def call(action, expected=200, **data):
                        data.setdefault("revision", str(controls.load(cam)["revision"]))
                        reply = self.viewer.post(prefix + "/cameras/1/live/ptz",
                                                 data=dict(data, csrf_token="test", action=action))
                        self.assertEqual(reply.status_code, expected, (action, reply.get_json(silent=True)))
                        return reply.get_json(silent=True)

                    self.fed.db.save_role("user", "user", {key: manage})
                    call("fixed")
                    preset = next(iter(call("save", name="Stop")["presets"]))
                    call("save", preset=preset, name="Gate")
                    call("rename", preset=preset, name="Entry")
                    call("configure", mode="fixed", delay="20", patrol=preset, schedule="21:30")
                    self.assertIn("schedule", call("state"))
                    self.fed.db.save_role("user", "user", {key: control})
                    self.assertNotIn("schedule", call("state"))
                    self.assertEqual(call("state")["presets"][preset]["name"], "Entry")
                    call("move", direction="up")
                    call("stop", token="c" * 32)
                    call("home")
                    call("recall", preset=preset)
                    call("patrol", start="1")
                    call("patrol", start="0")
                    for action in ("set_home", "fixed", "save", "rename", "remove", "configure"):
                        call(action, denied, preset=preset, name="Blocked", mode="fixed", delay="0")
                    self.fed.db.save_role("user", "user", {key: manage})
                    if prefix:
                        self.assertEqual(set(self.change_share(["live"], "control")), set(control))
                        call("save", 403, name="Stale")
                        self.fed.refresh(peer)
                        self.assertEqual(set(self.fed.inventory(self.regular)[0]["grants"]), set(control))
                        self.change_share(["live"], "management")
                        self.fed.refresh(peer)
                    call("configure", patrol="", schedule="")
                    call("remove", preset=preset)
                    self.fed.db.save_role("user", "user", {key: actions(PTZ_LEVELS["management"])})
                    call("move", denied, direction="up")
                    self.assertEqual(self.viewer.get("/settings/roles").status_code, 403)
                    self.assertEqual(self.viewer.get("/settings/federation").status_code, 403)
