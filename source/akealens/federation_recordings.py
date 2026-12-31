"""Explicit, one-use Federation archive changes. Neither site retries a mutation."""

import hashlib
import re
import secrets
import threading
import time
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
from datetime import date

from flask import abort, jsonify, request, session
from werkzeug.exceptions import HTTPException

from akealens_storage.base import sidecar_name
from recording_validation import media_identity
from timeline_index import connect_index, current_key, indexed_media, metadata_value
from timeline_metadata import archive_stat, metadata_path, read_metadata, receipt_path

from .federation_transport import FederationError
from .file_view import signature
from .media import NAME_RE
from .recordings import recording_identity
from .archive_time import archive_zone

METHODS = ("delete", "purge")
DIGEST = re.compile("[0-9a-f]{64}")


def proof(identity, device, digest):
    """File View proof without disclosing a filesystem path or device number."""
    return hashlib.sha256(f"{identity}.{device}.".encode() + digest).hexdigest()


def selection(proofs):
    return hashlib.sha256("".join(sorted(proofs)).encode()).hexdigest()


def outcome(count, *, done=0, unknown=0):
    return dict(done=done, failed=count - done - unknown, unknown=unknown, ok=done == count)


@dataclass
class Ticket:
    owner: tuple
    scope: dict
    created: float
    method: str = ""
    result: dict | None = None


class Tickets:
    """A lost response can be queried. Lost state can never authorize another attempt."""

    def __init__(self):
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    def issue(self, owner, scope):
        with self.lock:
            now = time.monotonic()
            while self.entries and next(iter(self.entries.values())).created < now - 600:
                self.entries.popitem(last=False)
            if len(self.entries) >= 2048:
                # Prefer evicting a receipt to refusing a large selection. An
                # evicted token is unknown and can never become a command.
                finished = next((k for k, v in self.entries.items() if v.result is not None), None)
                if not finished:
                    abort(429)
                self.entries.pop(finished)
            token = secrets.token_urlsafe(32)
            self.entries[token] = Ticket(owner, scope, now)
            return token

    def claim(self, token, owner, method, status):
        with self.lock:
            entry = self.entries.get(token) if isinstance(token, str) else None
            if not entry or entry.owner != owner or time.monotonic() - entry.created > 600:
                abort(409)
            if method not in METHODS or method not in entry.scope["actions"]:
                abort(403)
            if entry.method:
                if method != entry.method:
                    abort(409)
                return entry, False
            if status:
                abort(409)
            entry.method = method
            return entry, True


class SourceAccess:
    """Use the pairing owner for attribution and apply the non-admin visibility rules."""

    def __init__(self, fed, peer, cid, viewer, expected=None, *, reviewed=None):
        self.fed, self.peer, self.cid = fed, peer, cid
        self.audit = f"site {peer['site']} viewer {viewer[:16]}"
        self.expected, self.reviewed = expected, reviewed
        self.deadline = time.monotonic() + 10

    def viewer(self):
        if not self.fed.edge_allowed(self.peer, self.cid, "archive"):
            abort(403)
        return {"id": self.peer["owner"], "role": "user"}

    def methods(self):
        return ["archive", *(m for m in METHODS if self.fed.edge_allowed(self.peer, self.cid, m))]

    def authorize_commit(self, action):
        # Runs under the same DB lock as owner revocation and pairing changes.
        self.viewer()
        if action not in METHODS or action not in self.methods() or time.monotonic() > self.deadline:
            abort(403)

    def validate(self, files, index):
        nas = self.fed.state.get("nas")
        proofs = []
        with closing(connect_index(index)) as cache:
            for _, path, key in files:
                marker = receipt_path(path)
                if any(p.is_symlink() for p in (
                    path, *path.parents[:3], metadata_path(path), marker, path.with_name(sidecar_name(path.name))
                )) or current_key(path) != key:
                    abort(409)
                job = nas.row(path) if nas else None
                if job:
                    if job["camera"] != self.cid or job["status"] == "delete":
                        abort(409)
                    nas.verify(job, path, local=path.is_file())
                elif marker.exists():
                    abort(409)
                meta = read_metadata(path)
                # A lost/damaged sidecar must not turn an episode fragment into
                # a standalone clip. An unindexed file may still be publishing.
                row = cache.execute("SELECT episode FROM durations LEFT JOIN episode_parts USING(key) "
                                    "WHERE key=?", (key,)).fetchone()
                if (not row or row[0] != (meta or {}).get("episode_id")
                        or (not meta and metadata_path(path).exists())):
                    abort(409)
                ident = media_identity(archive_stat(path))
                if self.expected is not None:
                    media = indexed_media(cache, key, ident, meta)
                    if not meta or not media or not media.seconds:
                        abort(409)
                proofs.append(proof(recording_identity(path, key), ident[0], signature(metadata_value(meta))))
        self.fingerprint = selection(proofs)
        if any(value is not None and value != self.fingerprint for value in (self.expected, self.reviewed)):
            abort(409)


def target(data):
    day, name, identity, episode = (data.get(k) for k in ("day", "name", "identity", "episode"))
    if (not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
            or not isinstance(name, str) or len(name) > 255 or not NAME_RE.fullmatch(name)
            or not isinstance(identity, str) or not DIGEST.fullmatch(identity)
            or episode is not None and (not isinstance(episode, str) or not re.fullmatch("[0-9a-f]{32}", episode))):
        abort(400)
    try:
        date.fromisoformat(day)
    except ValueError:
        abort(400)
    return day, name, identity, episode


def confirmed(data):
    if (data.get("action") not in METHODS or data.get("confirm") is not True
            or data["action"] == "purge" and data.get("permanent") is not True):
        abort(400)
    return data["action"]


class RemoteRecordings:
    def __init__(self, app, fed):
        self.app, self.fed = app, fed
        self.source, self.controller = Tickets(), Tickets()
        fed.handler("recordings")(self.edge)
        app.add_url_rule("/federation/<site>/api/recordings/<int:camera_id>/<day>/<name>",
                         "federation_recording", app.login_required(self.view), methods=["POST"])

    def edge(self, peer, cid, data):
        """Only the authenticated v1 dispatcher can reach this handler."""
        op, viewer = data.get("operation"), data.get("viewer")
        if not isinstance(viewer, str) or not DIGEST.fullmatch(viewer) or data.get("source") != self.fed.config["site"]:
            abort(403)
        if op == "files":
            from .file_view import shared_files
            return shared_files(self.fed.state, cid, data)
        day, name, identity, episode = target(data)
        owner = (peer["site"], peer["auth"], cid, viewer, day, name, identity, episode)
        apply = self.fed.state["apply_recording"]
        if op == "scope":
            expected = data.get("proof")
            if expected is not None and (not isinstance(expected, str) or not DIGEST.fullmatch(expected)):
                abort(400)
            access = SourceAccess(self.fed, peer, cid, viewer, expected)
            response = apply(cid, day, name, dict(action="scope", identity=identity, episode=episode), remote=access)
            if isinstance(response, tuple):
                abort(409)
            scope = response.get_json()
            token = self.source.issue(owner, dict(scope, proof=expected, fingerprint=access.fingerprint))
            return dict(scope, token=token, timezone=archive_zone())
        if op not in ("commit", "status"):
            abort(400)
        method = confirmed(data)
        if not self.fed.edge_allowed(peer, cid, method):
            abort(403)
        token = data.get("token")
        entry, first = self.source.claim(token, owner, method, op == "status")
        count = entry.scope["count"]
        if first:
            raw = dict(action=method, confirm=True, identity=identity, episode=episode, scope_token=entry.scope["token"])
            access = SourceAccess(self.fed, peer, cid, viewer, entry.scope["proof"],
                                  reviewed=entry.scope["fingerprint"])
            try:
                response = apply(cid, day, name, raw, remote=access)
                done = response[0].get_json().get("completed", 0) if isinstance(response, tuple) else count
                entry.result = outcome(count, done=done)
            except HTTPException as error:
                entry.result = outcome(count)
                entry.result["error"] = error.code
        return dict(entry.result or outcome(count, unknown=count), token=token)

    def credentials(self, site, cid, action):
        with self.fed.lock, self.fed.db._lock:
            user = self.app.current_user(refresh=True)
            if not user:
                abort(403)
            peer = self.fed.authorize(user["id"], site, cid, action, user=user)
            camera = self.fed._snapshot(peer).get(cid)
            if not camera or not camera.get("files"):
                abort(403)
            binding = (session["sid"], user["id"], user["created_at"], user["role"], peer["auth"])
            viewer = hashlib.sha256(repr(binding).encode()).hexdigest()
            return peer, camera, viewer

    def view(self, site, camera_id, day, name):
        raw = request.get_json(silent=True)
        if not isinstance(raw, dict) or type(raw.get("status", False)) is not bool:
            abort(400)
        return self.perform(site, camera_id, day, name, raw)

    def perform(self, site, cid, day, name, raw, *, proof=None):
        try:
            result = self.request(site, cid, day, name, raw, proof=proof)
        except FederationError as error:
            abort(error.status)
        if result.get("unknown"):
            return jsonify(result), 202
        return jsonify(result)

    def request(self, site, cid, day, name, raw, *, proof=None):
        method = raw.get("action")
        preview = method == "scope"
        if not preview:
            confirmed(raw)
        peer, camera, viewer = self.credentials(site, cid, "archive" if preview else method)
        methods = [m for m in METHODS if m in self.fed._grants(self.app.current_user(), peer, camera)]
        if not methods:
            abort(403)
        data = dict(source=site, viewer=viewer, day=day, name=name,
                    identity=raw.get("identity"), episode=raw.get("episode"))
        owner = (site, cid, viewer, peer["name"], camera["name"], *target(data))

        def check():
            if self.credentials(site, cid, "archive" if preview else method)[2] != viewer:
                abort(403)

        if preview:
            scope = self.fed.post(peer, cid, "recordings", dict(data, operation="scope", proof=proof))
            check()
            if (type(scope.get("count")) is not int or not 0 < scope["count"] <= 10000
                    or not isinstance(scope.get("token"), str)
                    or not re.fullmatch("[A-Za-z0-9_-]{43}", scope["token"])
                    or not isinstance(scope.get("actions"), list) or scope.get("camera") != camera["name"]):
                abort(409)
            available = [m for m in methods if m in scope["actions"]]
            if not available:
                abort(403)
            token = self.controller.issue(owner, dict(token=scope["token"], count=scope["count"], actions=available))
            return dict(scope, token=token, actions=available, camera=peer["name"] + " · " + camera["name"])

        entry, first = self.controller.claim(raw.get("scope_token"), owner, method, raw.get("status") is True)
        if entry.result is not None:
            return entry.result
        count, token = entry.scope["count"], entry.scope["token"]
        # A repeat, even after a timeout before receipt, is always read-only.
        payload = dict(data, operation="commit" if first else "status", token=token, action=method,
                       confirm=True, permanent=method == "purge")
        try:
            reply = self.fed.post(peer, cid, "recordings", payload, before_send=check)
        except FederationError as error:
            if first and error.status in (400, 403, 404, 409, 429):
                abort(error.status)
            return outcome(count, unknown=count)
        check()
        if (reply.get("token") != token or any(type(reply.get(k)) is not int or reply[k] < 0
                                                for k in ("done", "failed", "unknown"))
                or reply["done"] + reply["failed"] + reply["unknown"] != count or reply["unknown"]
                or reply.get("ok") is not (reply["done"] == count)):
            return outcome(count, unknown=count)
        if reply.get("error") in (400, 403, 404, 409):
            abort(reply["error"])
        entry.result = outcome(count, done=reply["done"])
        return entry.result
