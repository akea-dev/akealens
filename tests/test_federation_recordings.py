"""Isolated controller and source, actual signed HTTPS and disposable media."""

from datetime import datetime
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))

import test_federation_sites as sites
from akealens.cameras import camera_data_dir
from akealens.federation_transport import FederationError
from akealens.recordings import recording_identity
from recording_validation import Media, media_identity
from timeline_index import store_duration
from timeline_metadata import file_key, write_metadata

HEADERS = {"X-CSRF-Token": "test"}
BOTH = ("delete", "purge")


class RemoteDeletion(unittest.TestCase):
    setUp = sites.FederationTest.setUp
    node = sites.FederationTest.node
    browser = sites.FederationTest.browser
    pair = sites.FederationTest.pair

    @property
    def site(self):
        return self.remote.config["site"]

    def publish(self, path=None, origin=None, **kwargs):
        path, origin = path or self.clip, origin or self.remote
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"disposable")
        work = camera_data_dir(origin.state["settings"], origin.db.camera_by_id(1))
        work.mkdir(exist_ok=True, parents=True)
        index = work / "timeline-index.sqlite3"
        start = datetime.fromisoformat(self.day + "T10:00").timestamp()
        meta = dict(version=1, start=start, motion=start, requested_end=start + 3, **kwargs)
        write_metadata(path, meta)
        self.assertTrue(store_duration(index, path, file_key(path), Media(3, ()), meta, media_identity(path.stat())))
        return work

    def assign(self, methods=BOTH, role="admin"):
        peer = self.fed.config["out"][self.site]
        removals = dict(peer.get("removals", {}))
        removals[role] = {"1": list(methods)}
        self.fed.change("out", self.site, dict(peer, removals=removals))

    def start(self):
        self.pair(("archive", *BOTH))
        self.assign()
        self.work = self.publish()
        self.event = self.client.get(self.timeline).json["events"][0]
        self.url = self.event["action_url"]
        self.data = dict(action="scope", identity=self.event["identity"])

    def post(self, data, status=200, client=None, url=None):
        response = (client or self.client).post(url or self.url, json=data, headers=HEADERS)
        self.assertEqual(response.status_code, status, response.text[:120])
        return response.json

    def confirm(self, method="delete"):
        scope = self.post(self.data)
        self.assertIn(method, scope["actions"])
        self.assertEqual(scope["camera"], "Thailand · edge camera")
        return dict(self.data, action=method, scope_token=scope["token"], confirm=True, permanent=method == "purge")

    def test_two_explicit_grants_and_recovery(self):
        self.publish()
        self.pair(("archive", *BOTH))
        self.assertNotIn("action_url", self.client.get(self.timeline).json["events"][0])
        self.assertNotIn("action_url", self.viewer.get(self.timeline).json["events"][0])
        for role, client in (("admin", self.client), ("user", self.viewer)):
            for rights in [(), ("delete",), ("purge",), BOTH]:
                self.assign(rights, role)
                event = client.get(self.timeline).json["events"][0]
                self.assertEqual("action_url" in event, bool(rights))
                self.url = self.prefix + "/api/recordings/1/" + self.day + "/" + self.clip.name
                self.data = dict(action="scope", identity=event["identity"])
                result = self.post(self.data, 200 if rights else 403, client)
                if rights:
                    self.assertEqual(result["actions"], list(rights))
                    for denied in set(BOTH) - set(rights):
                        self.post(dict(self.data, action=denied, confirm=True, permanent=True,
                                       scope_token=result["token"]), 403, client)
        command = self.confirm()
        self.post(command, 409, self.viewer)
        self.post(command, 409, self.browser(self.base, self.admin))
        self.assertTrue(self.post(command)["ok"])
        self.assertEqual(self.client.get(self.timeline).json["events"], [])
        self.assertEqual(self.client.get(self.media).status_code, 404)
        self.assertTrue(self.clip.is_file())
        self.post(self.data, 404)
        self.post(dict(command, action="restore"), 400)
        src = self.issuer.get("/api/timeline/1?day=" + self.day).json["events"][0]
        self.assertTrue(src["deleted"])
        self.post(dict(self.data, action="restore", confirm=True), client=self.issuer, url=src["action_url"])
        self.assertTrue(self.post(command)["ok"])  # duplicate receipt, no second mutation
        self.assertEqual(self.client.get(self.media).data, self.clip.read_bytes())
        self.assertEqual(self.remote.db._all("SELECT * FROM recording_deletions"), [])
        command = self.confirm("purge")
        self.post(dict(command, permanent=False), 400)
        self.assertTrue(self.post(command)["ok"])
        self.assertFalse(self.clip.exists())
        self.assertEqual(self.client.get(self.timeline).json["events"], [])
        self.assertTrue(self.post(command)["ok"])
        self.assertEqual(self.remote.db._all("SELECT * FROM recording_deletions"), [])

    def test_mixed_file_snapshot(self):
        self.start()
        local = self.tmp / "base" / self.clip.relative_to(self.tmp / "edge")
        self.publish(local, self.fed)
        self.assertEqual(self.client.get("/?view=list&camera=" + self.site + ".1").status_code, 200)
        self.post(dict(op="open", camera="all", hidden=True), 403, url="/api/files")
        self.assertEqual(self.post(dict(op="open"), url="/api/files")["total"], 1)
        data = self.post(dict(op="open", camera="all"), url="/api/files")
        self.assertEqual(len(data["rows"]), 2)
        self.assertTrue(any(row["url"].startswith(self.prefix) for row in data["rows"]))
        view = dict(key=data["key"], version=0)
        selected = self.post(dict(view, op="select", ids="all", value=True), url="/api/files")
        self.assertEqual(selected["actions"], list(BOTH))
        view.update(version=1, action="purge")
        plan = self.post(dict(view, op="prepare"), url="/api/files")
        self.assertEqual(plan["count"], 2)
        self.assertIn("Thailand · edge camera", [r["camera"] for r in plan["scope"]])
        ticket = plan["ticket"]
        while ticket:
            result = self.post(dict(view, op="execute", ticket=ticket, confirm=True, permanent=True), url="/api/files")
            ticket = result["ticket"]
        self.assertEqual(result["done"], 2)
        self.assertFalse(local.exists() or self.clip.exists())

    def test_response_lost_status_only(self):
        self.start()
        command = self.confirm("purge")
        post, history = self.fed.post, []

        def lost(peer, cid, action, data, **kwargs):
            history.append(data["operation"])
            result = post(peer, cid, action, data, **kwargs)
            if data["operation"] == "commit":
                raise FederationError()
            return result

        with patch.object(self.fed, "post", side_effect=lost):
            self.assertEqual(self.post(command, 202)["unknown"], 1)
            self.assertFalse(self.clip.exists())
            self.publish()
            self.assertTrue(self.post(dict(command, status=True))["ok"])
            self.assertTrue(self.post(command)["ok"])
            self.assertTrue(self.clip.exists())
        self.assertEqual(history, ["commit", "status"])

    def test_controller_session_and_role_rechecked_after_tls_connect(self):
        from akealens import federation_transport
        self.start()
        connect = federation_transport.connection
        for revoke in (lambda: self.assign(()), lambda: self.fed.db.revoke_login_sessions(self.admin)):
            command = self.confirm("purge")

            def during_handshake(peer):
                connection = connect(peer)
                revoke()
                return connection

            with patch.object(federation_transport, "connection", side_effect=during_handshake):
                self.post(command, 403)
            self.assertTrue(self.clip.is_file())
            self.assign()
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))

    def test_source_withdraws_at_commit_and_no_upgrade_on_replay(self):
        self.start()
        source = self.remote
        site = self.fed.config["site"]
        grant = source.config["in"][site]
        for replacement in (dict(grant, grants={"1": ["archive", "purge"]}), None):
            command = self.confirm()

            def withdraw(*args):
                source.change("in", site, replacement)
                return False

            with patch("akealens.recordings._has_pending_source", side_effect=withdraw) as pending:
                self.post(command, 403)
            pending.assert_called_once()
            self.assertTrue(self.clip.is_file())
            self.assertFalse(source.db._all("SELECT * FROM recording_deletions"))
            source.change("in", site, grant)
            self.post(dict(command, action="purge", permanent=True), 409)
            self.post(command, 403)
            self.assertTrue(self.clip.is_file())

    def test_old_grants_and_missing_extension(self):
        self.start()
        peer = self.fed.config["out"][self.site]
        data = self.remote.describe(self.remote.config["in"][self.fed.config["site"]])
        del data["recordings"]
        with patch.object(self.fed, "post", return_value=data):
            self.fed.refresh(peer)
        self.assertEqual(self.fed.inventory(self.admin)[0]["grants"], ["archive"])
        self.assertNotIn("action_url", self.client.get(self.timeline).json["events"][0])
        self.assertEqual(self.client.get(self.media).data, self.clip.read_bytes())
        self.post(self.data, 403)
        self.post(dict(op="open", camera=self.site + ".1"), 404, url="/api/files")
        self.fed.refresh(peer)
        self.fed.change("out", self.site, None)
        self.remote.change("in", self.fed.config["site"], None)
        self.pair(("archive", *BOTH))
        self.post(self.data, 403)

    def test_pending_replaced_missing_and_ambiguous_scope(self):
        from timeline_metadata import metadata_path, read_metadata
        self.start()
        command = self.confirm("purge")
        pending = self.work / "events" / "20241001" / "100000.mp4"
        pending.parent.mkdir(parents=True)
        pending.write_bytes(b"pending")
        self.assertEqual(self.post(command)["failed"], 1)
        pending.unlink()
        self.assertEqual(self.post(command)["failed"], 1)
        self.assertTrue(self.clip.is_file())
        command = self.confirm()
        self.post(dict(command, identity="b" * 64), 409)
        self.post(dict(command, episode="c" * 32), 409)
        self.post(command, 409, url=self.url.replace("10-00", "11-00"))
        self.post(command, 403, url=self.url.replace("/1/", "/2/"))
        self.post(command, 403, url=self.url.replace(self.site, "f" * 32))
        write_metadata(self.clip, dict(read_metadata(self.clip), requested_end=1234567890.0 + 10**9))
        self.post(command, 409)
        sidecar = metadata_path(self.clip)
        sidecar.unlink()
        untouched = self.tmp / "another.json"
        untouched.write_bytes(b"unrelated")
        sidecar.symlink_to(untouched)
        self.post(self.data, 409)
        self.assertEqual(untouched.read_bytes(), b"unrelated")
        sidecar.unlink()
        command = self.confirm("purge")
        self.clip.write_bytes(b"new content")
        self.post(command, 409)
        self.assertEqual(self.clip.read_bytes(), b"new content")
        self.clip.unlink()
        self.post(self.data, 404)
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))

    def test_stale_nas_copy_has_no_authority_to_remove_the_current_object(self):
        import json
        self.start()
        db = self.remote.db
        db._run("""INSERT INTO nas_jobs(path,camera,day,identity,object,size,status)
                   VALUES(?,1,?,?,'disposable',10,'copy')""", (str(self.clip), self.day, "[1,2,3,4]"))
        self.post(self.data, 409)
        self.assertEqual(self.remote.state["nas"].row(self.clip)["status"], "copy")
        db._run("UPDATE nas_jobs SET identity=?", (json.dumps(media_identity(self.clip.stat())),))
        command = self.confirm("purge")
        self.assertTrue(self.post(command)["ok"])
        self.assertEqual(self.remote.state["nas"].row(self.clip)["status"], "delete")

    def test_remote_file_reconciliation_stops_at_first_uncertain_result(self):
        self.start()
        sibling = self.clip.with_name(self.clip.name.replace("10-00", "10-02"))
        self.publish(sibling)
        view = self.post(dict(op="open", camera=self.site + ".1"), url="/api/files")
        self.assertEqual(view["total"], 2)
        data = dict(key=view["key"], version=0)
        self.post(dict(data, op="select", ids="all", value=True), url="/api/files")
        data.update(version=1, action="delete")
        plan = self.post(dict(data, op="prepare"), url="/api/files")
        data.update(ticket=plan["ticket"], confirm=True)
        send = self.fed.post

        def lost(peer, cid, action, payload, **kwargs):
            result = send(peer, cid, action, payload, **kwargs)
            if payload["operation"] == "commit":
                raise FederationError()
            return result

        with patch.object(self.fed, "post", side_effect=lost):
            result = self.post(dict(data, op="execute"), 202, url="/api/files")
            self.assertEqual((result["unknown"], result["skipped"], result["ticket"]), (1, 1, None))
            self.post(dict(data, op="execute"), 409, url="/api/files")
            result = self.post(dict(data, op="status"), url="/api/files")
            self.assertEqual((result["unknown"], result["done"], result["skipped"]), (0, 1, 1))
        self.assertEqual(len(self.remote.db._all("SELECT * FROM recording_deletions")), 1)
        self.assertTrue(self.clip.exists() and sibling.exists())

    def test_direct_missing_and_copied_scope_against_source(self):
        self.start()
        peer = self.fed.config["out"][self.site]
        body = dict(operation="scope", source=self.site, viewer="1" * 64, day=self.day,
                    name=self.clip.name, identity=recording_identity(self.clip))
        scope = self.fed.post(peer, 1, "recordings", body)
        commit = dict(body, operation="commit", action="purge", token=scope["token"], confirm=True, permanent=True)
        for changes in ({"viewer": ""}, {"viewer": "2" * 64}, {"source": "3" * 32},
                        {"token": ""}, {"identity": "4" * 64}, {"permanent": 1},
                        {"day": "2024-10-02"}, {"name": "../" + self.clip.name}):
            with self.assertRaises(FederationError):
                self.fed.post(peer, 1, "recordings", dict(commit, **changes))
        self.assertTrue(self.fed.post(peer, 1, "recordings", commit)["ok"])
        self.publish()
        self.assertTrue(self.fed.post(peer, 1, "recordings", commit)["ok"])
        self.assertTrue(self.clip.is_file())
        self.remote.recordings.source.entries.clear()
        with self.assertRaises(FederationError):
            self.fed.post(peer, 1, "recordings", commit)
        self.assertTrue(self.clip.is_file())

    def test_receiver_forms_commit_atomically_and_reset_without_admin_inheritance(self):
        from akealens.auth_local import hash_password
        from akealens.federation_sites import Federation
        self.pair(("archive", *BOTH))
        db, url = self.fed.db, "/settings/roles"
        db._run("UPDATE users SET password_hash=? WHERE id=?", (hash_password("lab-only"), self.admin))

        def form(role, rights, operation="save", name=""):
            review = self.client.get(url + "?role=" + role).text
            revision = re.search('name="revision" value="([a-f0-9]+)"', review)[1]
            return dict(role=role, operation=operation, name=name, admin_confirm_password="lab-only",
                        csrf_token="test", revision=revision, **{"camera-" + self.site + ".1": rights})

        def save(data):
            self.assertEqual(self.client.post(url, data=data).status_code, 302)

        stale = form("admin", ["delete"])
        save(form("admin", ["purge"]))
        save(stale)
        self.assertEqual(self.fed.inventory(self.admin)[0]["grants"], ["archive", "purge"])
        self.assertEqual(self.fed.inventory(self.regular)[0]["grants"], ["archive"])
        self.assertIn("delete", db.rights("admin", 1))
        save(form("new", ["archive", "delete"], name="Helpers"))
        role, = [key for key, name in db.role_names().items() if name == "Helpers"]
        copy = self.client.get(url + "?role=" + role + "&copy=1").text
        self.assertNotRegex(copy, r'value="(delete|purge)" data-right[^>]*checked')
        save(form(role, ["archive"], operation="copy", name="Copy"))
        copied, = [key for key, name in db.role_names().items() if name == "Copy"]
        rights = self.fed.config["out"][self.site]["removals"]
        self.assertEqual(rights[role], {"1": ["delete"]})
        self.assertNotIn(copied, rights)
        self.assertEqual(db.rights(copied, 1, self.site), ("archive",))
        with patch.object(Federation, "_snapshot", return_value={}):
            restarted = Federation(self.fed.state)
            self.assertEqual(restarted.config["out"][self.site]["removals"], rights)
        db._run("""CREATE TRIGGER reject_test BEFORE INSERT ON application_meta
                   WHEN NEW.key='federation_v1' BEGIN SELECT RAISE(ABORT,'unavailable'); END""")
        save(form(role, [], name="Failed write"))
        self.assertEqual(db.role_names()[role], "Helpers")
        self.assertEqual(self.fed.config["out"][self.site]["removals"], rights)
        self.assertEqual(db.rights(role, 1, self.site), ("archive",))
        db._run("DROP TRIGGER reject_test")
        save(form("user", ["archive", "purge"]))
        self.assertEqual(self.fed.inventory(self.regular)[0]["grants"], ["archive", "purge"])
        save(form("user", [], operation="reset"))
        self.assertEqual(self.fed.inventory(self.regular)[0]["grants"], ["archive"])
        save(form(role, ["delete", "purge"], name="No archive"))
        self.assertNotIn(role, self.fed.config["out"][self.site]["removals"])

    def test_source_limits_all_compatibility_combinations(self):
        self.start()
        site = self.fed.config["site"]
        grant = self.remote.config["in"][site]
        for source in ((), ("delete",), ("purge",), BOTH):
            rights = ["archive", *source]
            self.remote.change("in", site, dict(grant, grants={"1": rights}))
            self.fed.refresh(self.fed.config["out"][self.site])
            for role, uid in (("admin", self.admin), ("user", self.regular)):
                for controller in ((), ("delete",), ("purge",), BOTH):
                    self.assign(controller, role)
                    expected = {"archive"} | (set(source) & set(controller))
                    self.assertEqual(set(self.fed.inventory(uid)[0]["grants"]), expected)
        self.assign(BOTH)
        command = self.confirm("purge")
        self.remote.change("in", site, dict(grant, grants={"1": ["archive", "delete"]}))
        self.post(command, 403)
        self.assertTrue(self.clip.is_file())
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))

    def test_whole_episode_across_midnight_and_pending_tail(self):
        from timeline_metadata import metadata_path
        self.pair(("archive", *BOTH))
        self.assign()
        episode = "d" * 32
        fields = dict(episode_version=1, episode_id=episode,
                      episode_start=datetime.fromisoformat(self.day + "T10:00").timestamp())
        work = self.publish(part=0, final=False, **fields)
        self.data = dict(action="scope", identity=recording_identity(self.clip), episode=episode)
        self.url = self.prefix + "/api/recordings/1/" + self.day + "/" + self.clip.name
        self.post(self.data, 409)
        tail = self.clip.parent.parent / "Tapo 2024-10-02" / "Tapo 2024-10-02 event 00-00-00.mp4"
        self.publish(tail, part=1, final=True, **fields)
        scope = self.post(self.data)
        self.assertEqual(scope["count"], 2)
        pending = work / "events/20241002/000000.mp4"
        pending.parent.mkdir(parents=True)
        pending.write_bytes(b"pending")
        self.assertEqual(self.post(self.confirm("purge"))["failed"], 2)
        self.assertTrue(self.clip.exists() and tail.exists())
        pending.unlink()
        command = self.confirm("purge")
        metadata_path(tail).unlink()
        self.assertEqual(self.post(command)["failed"], 2)
        self.post(dict(action="scope", identity=recording_identity(tail)), 409,
                  url=self.prefix + "/api/recordings/1/2024-10-02/" + tail.name)
        self.assertTrue(self.clip.exists() and tail.exists())
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))

    def test_status_before_receipt_and_lost_approval_never_executes(self):
        self.start()
        command = self.confirm("purge")
        self.post(dict(command, status=True), 409)
        self.post(dict(command, status="true"), 400)
        self.post(dict(command, status=1), 400)
        with patch.object(self.fed, "post", side_effect=FederationError()):
            self.assertEqual(self.post(command, 202)["unknown"], 1)
        self.assertEqual(self.post(command, 202)["unknown"], 1)
        self.assertEqual(self.post(dict(command, status=True), 202)["unknown"], 1)
        self.assertTrue(self.clip.is_file())
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))

    def test_forged_commit_reply_does_not_signal_success(self):
        self.start()
        command = self.confirm()
        forged = dict(token="unrelated", ok=True, done=1, failed=0, unknown=0)
        with patch.object(self.fed, "post", return_value=forged):
            self.assertFalse(self.post(command, 202)["ok"])
        self.assertTrue(self.clip.is_file())
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))

    def test_no_common_file_method_and_source_revoke_after_preview(self):
        self.start()
        local = self.tmp / "base" / self.clip.relative_to(self.tmp / "edge")
        self.publish(local, self.fed)
        self.assign(("purge",), "user")

        def api(data, status=200):
            return self.post(data, status, client=self.viewer, url="/api/files")

        data = api(dict(op="open", camera="all"))
        view = dict(key=data["key"], version=0)
        selected = api(dict(view, op="select", ids="all", value=True))
        self.assertEqual(selected["actions"], [])
        for method in BOTH:
            api(dict(view, version=1, op="prepare", action=method), 403)
        self.assign(("delete",), "user")
        data = api(dict(op="open", camera="all"))
        view = dict(key=data["key"], version=0)
        selected = api(dict(view, op="select", ids="all", value=True))
        self.assertEqual(selected["actions"], ["delete"])
        view.update(version=1, action="delete")
        ticket = api(dict(view, op="prepare"))["ticket"]
        incoming = self.fed.config["site"]
        grant = self.remote.config["in"][incoming]
        self.remote.change("in", incoming, dict(grant, grants={"1": ["archive"]}))
        while ticket:
            result = api(dict(view, op="execute", ticket=ticket, confirm=True))
            ticket = result["ticket"]
        self.assertEqual((result["done"], result["skipped"]), (1, 1))
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))
        self.assertEqual(len(self.fed.db._all("SELECT * FROM recording_deletions")), 1)
        self.assertTrue(local.exists() and self.clip.exists())

    def test_unreachable_and_large_file_selections_are_never_truncated(self):
        self.start()
        self.publish(self.clip.with_name(self.clip.name.replace("10-00", "10-02")))
        files = dict(op="open", camera="all")
        with patch("akealens.file_view.REMOTE_LIMIT", 1):
            self.post(files, 413, url="/api/files")
        with patch.object(self.fed, "post", side_effect=FederationError()):
            self.post(files, 503, url="/api/files")
            self.fed.refresh(self.fed.config["out"][self.site])
        self.post(files, 503, url="/api/files")
        self.post(dict(op="open"), url="/api/files")
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))

    def test_media_replaced_during_pending_scan_keeps_replacement_and_sidecars(self):
        from timeline_metadata import metadata_path
        self.start()
        command = self.confirm("purge")

        def external_replacement(*_):
            self.clip.write_bytes(b"replacement")
            return False

        with patch("akealens.recordings._has_pending_source", side_effect=external_replacement):
            self.post(command, 409)
        self.assertEqual(self.clip.read_bytes(), b"replacement")
        self.assertTrue(metadata_path(self.clip).is_file())
        self.assertFalse(self.remote.db._all("SELECT * FROM recording_deletions"))
