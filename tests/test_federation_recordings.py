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
        peer = self.pair(("archive", *BOTH))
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
