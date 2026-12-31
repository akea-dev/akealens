"""Two-sided grants, explicit pairing and bounded site discovery."""

import hmac
import json
import re
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import abort, jsonify, redirect, render_template, request, session, url_for
from itsdangerous import Signer

from . import __build__, __version__
from .crypto import VaultError
from . import federation_modes as modes
from .integration_status import contact
from .federation_transport import (
    MAX_REQUEST,
    PATH,
    FederationError,
    destination,
    read_json,
    send,
)
from .i18n import t
from . import managed_defaults
from .permission_groups import read_row
from .roles import LOCAL_ACTIONS, BUILTINS, actions as _actions
from .runtime_settings import BY_KEY, validate
from .archive_time import archive_zone

CONFIG = "federation_v1"
LIMIT = 12
POLL = 30
TTL = 75


def _name(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 64 or not value.isprintable():
        raise ValueError("invalid name")
    return value.strip()


def _scope(action):
    return {"ptz_state": "live", "ptz_gesture": "ptz", "hls": "live",
            "media": "archive", "recordings": "archive"}.get(action, action)


def _actor(user):
    # A deleted local user id can be reused by SQLite.
    return f"{user['id']}@{user['created_at']}"


class Federation:
    def __init__(self, state):
        self.state = state
        self.db, self.vault = state["db"], state["vault"]
        self.lock = threading.RLock()
        self.handlers = {}
        self.pairing = None
        self.pending = None
        self.connecting = set()
        self.seen = OrderedDict()
        self.snapshots = {}
        self.contacts = {}
        self.checking = set()
        self.slots = threading.BoundedSemaphore(8)
        self.defaults = managed_defaults.ManagedDefaults(self)
        row = self.db._one("SELECT value FROM application_meta WHERE key=?", (CONFIG,))
        self.config = (
            json.loads(row["value"])
            if row
            else {"site": uuid.uuid4().hex, "name": "Akealens", "in": {}, "out": {}}
        )
        for peer in self.config["out"].values():
            self._snapshot(peer)

    @property
    def local_name(self):
        return self.config["name"]

    def save(self, **changes):
        # Locked copy-on-write snapshots keep the previous config on SQL errors.
        updated = {**self.config, **changes}
        # Publication and the last archive authorization check share the DB lock.
        with self.db._lock:
            self.db._run(
                "INSERT OR REPLACE INTO application_meta(key,value) VALUES (?,?)",
                (CONFIG, json.dumps(updated, separators=(",", ":"))),
            )
            self.config = updated

    def change(self, kind, site, replacement):
        peers = self.config[kind].copy()
        if replacement:
            if len(peers) >= LIMIT and site not in peers:
                raise ValueError("site limit")
            peers[site] = replacement
        else:
            peers.pop(site, None)
        self.save(**{kind: peers})
        self.contacts.pop((kind, site), None)

    def note_contact(self, kind, peer):
        with self.lock:
            if self.config[kind].get(peer["site"]) is peer:
                self.contacts[kind, peer["site"]] = time.time()

    def last_contact(self, kind, site):
        # This must never refresh the inventory or prolong a grant.
        verified = self.contacts.get((kind, site), 0)
        if kind == "out":
            verified = max(verified, self.snapshots.get(site, {}).get("at") or 0)
        return contact(verified)

    def handler(self, action):
        def register(handler):
            self.handlers[action] = handler
            return handler

        return register

    def issue(self, owner, name, share, mode="legacy"):
        if (not share and mode != "managed") or not owner["active"] or owner["role"] != "admin":
            raise ValueError("no grants")
        code = secrets.token_urlsafe(32)
        with self.lock:
            if mode not in (*modes.MODES, "legacy") or (mode == "managed" and modes.manager(self)):
                raise ValueError("invalid scope")
            self.save(name=_name(name))
            self.pairing = (code, time.monotonic() + 300, owner["id"], _actor(owner), share, mode, {})
        return code

    def conflicts(self, site):
        """Under lock, reserve a managed direction even during the network exchange."""
        return bool(modes.manager(self) or site in self.connecting
                    or self.config.get("staged", {}).get(site, {}).get("mode") == "managed"
                    or self.config["out"].get(site, {}).get("mode") == "managed")

    def accept(self, data):
        with self.lock:
            code, site = data.get("code"), data.get("site")
            if (
                not self.pairing
                or self.pairing[1] < time.monotonic()
                or not isinstance(code, str)
                or not code.isascii()
                or not hmac.compare_digest(code, self.pairing[0])
                or not isinstance(site, str)
                or not re.fullmatch("[0-9a-f]{32}", site)
                or site == self.config["site"]
            ):
                abort(403)
            _, _, owner, actor, grants, mode, proposal = self.pairing
            managed = mode == "managed"
            if site in self.config["in"] and not managed:
                abort(403)
            if proposal.get("candidate"):
                abort(409)  # The code has already been exchanged for a key.
            if managed and self.conflicts(site):
                abort(409)
            if data["action"] == "identify":
                if managed:
                    name = _name(data.get("name"))
                    if proposal and (site, name) != (proposal["site"], proposal["name"]):
                        abort(403)
                    if not proposal:
                        proposal.update(site=site, name=name, approved=False, before=self.config["in"].get(site))
                names = [dict(name=c["name"], grants=grants[str(c["id"])])
                         for c in self.db.permission_cameras() if str(c["id"]) in grants]
                return {"api": 1, "site": self.config["site"], "name": self.local_name,
                        "mode": mode, "scope": names, "ack": mode in modes.MODES}
            if data.get("expected", self.config["site"]) != self.config["site"]:
                abort(403)
            staged = mode in modes.MODES and data.get("ack") is True
            if staged and (data.get("mode") != mode or data.get("expected") != self.config["site"]):
                abort(403)
            if managed and (not staged or not proposal.get("approved")
                            or self.config["in"].get(site) != proposal.get("before")
                            or (site, data.get("name")) != (proposal["site"], proposal["name"])):
                abort(403)
            secret = secrets.token_urlsafe(32)
            peer = {
                "name": _name(data.get("name")),
                "site": site,
                "owner": owner,
                "actor": actor,
                "grants": grants,
                "mode": mode,
                "auth": self.vault.encrypt(secret),
            }
            if not self._owner(peer):
                abort(403)
            if staged:
                if site not in self.config["in"] and len(self.config["in"]) >= LIMIT:
                    abort(409)
                # No active grant until the controller proves durable possession.
                proposal.update(candidate=peer)
            else:
                self.change("in", site, peer)
                self.pairing = None
            return {"api": 1, "site": self.config["site"], "name": self.local_name,
                    "secret": secret, "mode": mode, "ack": staged}

    def acknowledge(self, raw, data, authorization):
        with self.lock:
            site = data.get("site")
            if data.get("expected") != self.config["site"] or not isinstance(site, str):
                abort(403)
            proposal = self.pairing[6] if self.pairing and self.pairing[1] > time.monotonic() else {}
            candidate = proposal.get("candidate")
            if candidate and candidate["site"] == site:
                peer = self.authenticate(raw, data, authorization, candidate=candidate)
                if (data.get("mode") != peer["mode"]
                        or self.config["in"].get(site) != proposal.get("before")
                        or peer["mode"] == "managed" and self.conflicts(site)):
                    abort(409)
                self.change("in", site, peer)
                self.pairing = None
            else:
                # The first signed response may have been lost. Revalidate the
                # active key and owner without recreating revoked grants.
                peer = self.authenticate(raw, data, authorization)
                if data.get("mode") != peer.get("mode"):
                    abort(403)
            return {"api": 1, "site": self.config["site"], "mode": peer["mode"]}

    def prepare(self, endpoint, code):
        """Keep the pairing code out of the confirmation page and session cookie."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", code):
            raise ValueError("invalid code")
        result = read_json(
            send(endpoint, {"site": self.config["site"], "code": code, "action": "identify", "name": self.local_name})
        )
        site = result.get("site")
        mode = result.get("mode", "legacy")
        if (
            result.get("api") != 1
            or not isinstance(site, str)
            or not re.fullmatch("[a-f0-9]{32}", site)
            or site == self.config["site"]
            or mode not in (*modes.MODES, "legacy")
            or site in self.config.get("staged", {})
            or mode == "managed" and result.get("ack") is not True
            or (site in self.config["out"] and mode != "managed")
            or (mode == "managed" and (modes.manager(self) or {}).get("site") == site)
        ):
            raise FederationError()
        review = dict(ticket=secrets.token_urlsafe(32), name=_name(result["name"]), site=site, mode=mode, scope=result.get("scope", []), **endpoint)
        with self.lock:
            self.pending = (
                session["sid"],
                time.monotonic() + 300,
                review["ticket"],
                (None, endpoint, code, site, mode, self.config["out"].get(site, {}).get("auth"),
                 mode in modes.MODES and result.get("ack") is True),
            )
        return review

    def confirm(self, ticket, *, cancel=False, allowed=None):
        with self.lock:
            if (
                not self.pending
                or self.pending[0] != session["sid"]
                or self.pending[1] < time.monotonic()
                or not ticket.isascii()
                or not hmac.compare_digest(ticket, self.pending[2])
            ):
                abort(403)
            args = self.pending[3]
            self.pending = None
        if not cancel:
            self.connect(*args, allowed=allowed)

    def connect(self, name, endpoint, code, expected=None, reviewed="legacy", previous=None,
                staged=False, *, allowed=None):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", code):
            raise ValueError("invalid code")
        with self.lock:
            if (expected and self.config["out"].get(expected, {}).get("auth") != previous
                    or reviewed == "managed" and (modes.manager(self) or {}).get("site") == expected):
                raise FederationError(409)
            if expected in self.connecting or expected in self.config.get("staged", {}):
                raise FederationError(409)
            if not previous and len(self.config["out"].keys() | self.config.get("staged", {}).keys()) >= LIMIT:
                raise ValueError("site limit")
            if name is not None:
                self.save(name=_name(name))
            local, local_name = self.config["site"], self.local_name
            self.connecting.add(expected)
        try:
            self.exchange(endpoint, code, expected, reviewed, previous, staged, local, local_name, allowed)
        finally:
            with self.lock:
                self.connecting.discard(expected)

    def exchange(self, endpoint, code, expected, reviewed, previous, staged, local, local_name, allowed):
        request_data = {"site": local, "name": local_name, "code": code, "action": "pair"}
        if expected:
            request_data.update(expected=expected, mode=reviewed)
        if staged:
            request_data["ack"] = True
        result = read_json(send(endpoint, request_data))
        site = result.get("site")
        mode = result.get("mode", "legacy")
        if (
            result.get("api") != 1
            or not isinstance(site, str)
            or not re.fullmatch("[a-f0-9]{32}", site)
            or site == local
            or (expected and site != expected)
            or mode != reviewed
            or staged != (result.get("ack") is True)
            or not isinstance(result.get("secret"), str)
            or not re.fullmatch("[a-zA-Z0-9_-]{43}", result["secret"])
        ):
            raise FederationError()
        peer = dict(
            endpoint,
            site=site,
            name=_name(result.get("name")),
            auth=self.vault.encrypt(result["secret"]),
            grants={}, mode=mode, converted=bool(previous),
        )
        with self.lock:
            if self.config["out"].get(site, {}).get("auth") != previous:
                raise ValueError("site already paired")
            if staged:
                if allowed and not allowed():
                    abort(403)
                waiting = self.config.get("staged", {}).copy()
                if not previous and len(self.config["out"].keys() | waiting.keys()) >= LIMIT:
                    raise FederationError(409)
                waiting[site] = dict(peer, previous=previous)
                self.save(staged=waiting)
            else:
                self.change("out", site, peer)
                self.snapshots.pop(site, None)
        if staged:
            self.finish_pair(site, waiting[site], allowed)
        else:
            self.refresh(peer)

    def finish_pair(self, site, candidate, allowed):
        """Only an explicit administrator action may finish a pending handover."""
        with self.lock:
            if (self.config.get("staged", {}).get(site) is not candidate
                    or self.config["out"].get(site, {}).get("auth") != candidate["previous"]
                    or candidate["mode"] == "managed" and (modes.manager(self) or {}).get("site") == site):
                raise FederationError(409)
            if allowed and not allowed():
                abort(403)
            payload = {"action": "pair_ack", "site": self.config["site"],
                       "expected": site, "mode": candidate["mode"]}
        secret = self.vault.decrypt(candidate["auth"])
        result = read_json(send(candidate, payload, secret))
        if result != {"api": 1, "site": site, "mode": candidate["mode"]}:
            raise FederationError()
        with self.lock:
            waiting = self.config.get("staged", {}).copy()
            if (waiting.pop(site, None) is not candidate
                    or self.config["out"].get(site, {}).get("auth") != candidate["previous"]):
                raise FederationError(409)
            peer = dict(candidate)
            peer.pop("previous")
            self.save(out={**self.config["out"], site: peer}, staged=waiting)
            self.snapshots.pop(site, None)
            self.contacts.pop(("out", site), None)
        self.refresh(peer)

    def authenticate(self, raw, data, authorization, *, candidate=None):
        site, nonce, stamp = data.get("site"), data.get("nonce"), data.get("time")
        if (
            not isinstance(site, str)
            or not isinstance(nonce, str)
            or not re.fullmatch("[a-f0-9]{32}", nonce)
            or type(stamp) is not int
            or abs(stamp - time.time()) > 60
        ):
            abort(403)
        peer = candidate or self.config["in"].get(site)
        if not peer or not self._owner(peer):
            abort(403)
        key = self.vault.decrypt(peer["auth"]).encode()
        expected = "Akealens " + hmac.digest(key, raw, "sha256").hex()
        if not authorization.isascii() or not hmac.compare_digest(expected, authorization):
            abort(403)
        with self.lock:
            now = time.monotonic()
            while self.seen and next(iter(self.seen.values())) < now:
                self.seen.popitem(last=False)
            if (site, nonce) in self.seen or len(self.seen) >= 8192:
                abort(403)
            self.seen[site, nonce] = now + 121
        return peer

    def _owner(self, peer):
        user = self.db.user_by_id(peer["owner"])
        return (
            user
            if (user and user["active"] and user["role"] == "admin" and _actor(user) == peer["actor"])
            else None
        )

    def managed(self, peer):
        current = modes.manager(self)
        return bool(current and current["site"] == peer["site"] and current["auth"] == peer["auth"]
                    and self._owner(current))

    def edge_allowed(self, peer, cid, action):
        current = self.config["in"].get(peer["site"])
        cam = self.db.camera_by_id(cid)
        return bool(
            current
            and current["auth"] == peer["auth"]
            and self._owner(current)
            and _scope(action) in _actions(modes.scope(current, cid), local=True)
            and cam
            and not self.db.camera_deletion(cid)
            and (cam["enabled"] or _scope(action) in ("archive", "export", "delete", "purge"))
        )

    def describe(self, peer):
        cameras = []
        health = self.state["health"].current["cameras"]
        for cam in self.db.all_cameras():
            cid = cam["id"]
            grants = list(modes.scope(peer, cid))
            if not grants or self.db.camera_deletion(cid):
                continue
            if not self.db.talk_secret(cid) and "talk" in grants:
                grants.remove("talk")
            checks = health.get(cid, {})
            segment = checks.get("segment", checks.get("camera", {})).get("state", "initializing")
            cameras.append(
                {
                    "id": cid,
                    "name": cam["name"],
                    "enabled": bool(cam["enabled"]),
                    "status": cam["status"],
                    "grants": grants,
                    "control_default": self.db.camera_defaults().get(f"local.{cid}", False),
                    "export_enabled": self.state["settings"].daily_export_enabled,
                    "export_hours": self.state["settings"].max_export_hours,
                    "segment": segment,
                    **({"exceptions": {k: v for k, v in cam["recording"].items()
                                       if k in managed_defaults.EXCEPTIONS}}
                       if peer.get("mode") == "managed" else {}),
                }
            )
        try:
            free = shutil.disk_usage(self.state["settings"].local_root).free
        except OSError:
            free = 0
        return {
            "site": self.config["site"],
            "name": self.local_name,
            "api": 1,
            "cameras": cameras,
            "recordings": 1,
            "mode": peer.get("mode", "legacy"),
            "timezone": archive_zone(),
            "version": f"{__version__} {__build__}",
            "free": free,
        }

    def stream(self, peer, cid, action, payload, *, before_send=None):
        current = self.config["out"].get(peer["site"])
        if not current or current["auth"] != peer["auth"]:
            raise FederationError(403)
        try:
            return send(
                peer,
                {"site": self.config["site"], "cid": cid, "action": action, "data": payload},
                self.vault.decrypt(peer["auth"]),
                before_send=before_send,
            )
        except VaultError as err:
            raise FederationError(403) from err

    def post(self, peer, cid, action, payload, **kwargs):
        result = read_json(self.stream(peer, cid, action, payload, **kwargs))
        if action != "inventory":  # refresh() validates the inventory first
            self.note_contact("out", peer)
        return result

    def refresh(self, peer):
        site = peer["site"]
        start = time.monotonic()
        try:
            data = self.post(peer, 0, "inventory", {})
            if (
                data.get("api") != 1
                or data.get("site") != site
                or data.get("mode", "legacy") != peer.get("mode", "legacy")
                or not isinstance(data.get("cameras"), list)
            ):
                raise FederationError(409)
            ZoneInfo(_name(data["timezone"]))
            recordings = type(data.get("recordings")) is int and data["recordings"] == 1
            cameras = {}
            defaults = {}
            for cam in data["cameras"][:256]:
                cid = cam["id"]
                if type(cid) is not int or not 0 < cid < 2**63 or cid in cameras:
                    raise ValueError("invalid camera")
                defaults[cid] = (cam.get("control_default") is True
                                 or not peer.get("converted") and peer.get("mode") in ("live", "recordings", "managed"))
                cameras[cid] = {
                    "id": cid,
                    "name": _name(cam["name"]),
                    "enabled": cam["enabled"] is True,
                    "status": _name(cam["status"]),
                    "files": recordings,
                    "grants": _actions(cam["grants"], local=recordings),
                    "exceptions": {k: validate(BY_KEY[k], v) for k, v in cam.get("exceptions", {}).items()
                                   if peer.get("mode") == "managed" and k in managed_defaults.EXCEPTIONS},
                    "export_enabled": cam.get("export_enabled", True) is True,
                    "export_hours": cam.get("export_hours") if type(cam.get("export_hours")) is int
                    and 1 <= cam["export_hours"] <= 24 else None,
                    "segment": _name(cam.get("segment", "initializing")),
                }
            snap = {
                "ok": True,
                "at": time.time(),
                "valid": start + TTL,
                "next": start + POLL,
                "version": _name(data["version"]),
                "timezone": _name(data["timezone"]),
                "free": max(0, int(data["free"])),
                "latency": round((time.monotonic() - start) * 1000),
                "cameras": cameras,
            }
        except (
            FederationError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OverflowError,
            ZoneInfoNotFoundError,
        ) as exc:
            previous = self.snapshots.get(site, {})
            delay = min(300, previous.get("delay", POLL // 2) * 2)
            snap = {
                "ok": False,
                "at": previous.get("at"),
                "valid": 0,
                "cameras": {},
                "error": getattr(exc, "status", 503),
                "delay": delay,
                "next": time.monotonic() + delay,
            }
        with self.lock:
            if self.config["out"].get(site, {}).get("auth") == peer["auth"]:
                if snap["ok"]:
                    self.db.remember_camera_defaults(site, defaults)
                self.snapshots[site] = snap
            self.checking.discard(site)
        if snap["ok"] and peer.get("mode") == "managed":
            self.defaults.sync(peer)

    def _snapshot(self, peer):
        # Never let a slow site block the local dashboard or recorder.
        with self.lock:
            site = peer["site"]
            snap = self.snapshots.get(site, {})
            now = time.monotonic()
            if snap.get("next", 0) <= now and site not in self.checking:
                self.checking.add(site)
                threading.Thread(
                    target=self.refresh, args=(peer,), name="federation-status", daemon=True
                ).start()
            return snap["cameras"] if snap.get("valid", 0) > now else {}

    def connection_status(self, site):
        """Management pages show cached evidence only. Refresh is an explicit action."""
        snap = self.snapshots.get(site, {})
        if snap.get("valid", 0) > time.monotonic() and snap.get("ok"):
            return "Online"
        return "offline" if snap.get("error") else "integration_unverified"

    def _grants(self, user, peer, camera):
        if not user or not user["active"] or not camera:
            return []
        role, cid = user["role"], camera["id"]
        assigned = set(self.db.rights(role, cid, peer["site"]))
        if camera.get("files") and "archive" in assigned:
            assigned.update(self.deletion_rights(peer, role, cid))
        return _actions(assigned.intersection(camera["grants"]), local=True)

    @staticmethod
    def deletion_rights(peer, role, cid):
        # A fresh pairing has none, even for administrators and the User role.
        return {"delete", "purge"}.intersection(
            peer.get("removals", {}).get(role, {}).get(str(cid), ())
        )

    def _visible_sites(self, user):
        if not user or not user["active"]:
            return {}
        if user["role"] in BUILTINS:
            return self.config["out"]
        sites = {key.partition(".")[0] for key, rights in self.db.role_policy(user["role"]).items() if rights}
        return {site: peer for site, peer in self.config["out"].items() if site in sites}

    def inventory_state(self, uid):
        """Collect the visible cameras and refresh state in a single snapshot.

        Background workers publish under this same lock, so a refresh started
        here cannot finish between an empty inventory and the pending flag.
        """
        user = self.db.user_by_id(uid)
        rows = []
        with self.lock:
            sites = self._visible_sites(user)
            for site, peer in sites.items():
                for cam in self._snapshot(peer).values():
                    grants = self._grants(user, peer, cam)
                    if grants:
                        rows.append(dict(cam, site=site, site_name=peer["name"], grants=grants,
                                         managed=peer.get("mode") == "managed" and user["role"] == "admin"))
            return rows, bool(sites), not self.checking.isdisjoint(sites)

    def inventory(self, uid):
        return self.inventory_state(uid)[0]

    def allowed(self, uid, site, cid, action, *, user=None):
        peer = self.config["out"].get(site)
        if user and user["id"] != uid:
            return False
        return bool(
            peer
            and _scope(action)
            in self._grants(user or self.db.user_by_id(uid), peer, self._snapshot(peer).get(cid))
        )

    def authorize(self, uid, site, cid, action, *, user=None):
        peer = self.config["out"].get(site)
        if not peer or not self.allowed(uid, site, cid, action, user=user):
            abort(403)
        return peer


def register(app):
    from .federation_archive import register as register_archive
    from .federation_labels import labels
    from .federation_recordings import RemoteRecordings

    state = app.extensions["akealens"]
    fed = state["federation"] = Federation(state)
    managed_defaults.register(app, fed)
    fed.recordings = RemoteRecordings(app, fed)
    register_archive(app, fed)
    from . import managed_controller, managed_edge
    managed_edge.register_edge(app, fed)
    managed_controller.register(app, fed)

    @app.get("/api/federation/inventory")
    @app.login_required
    def federation_inventory():
        rows, active, pending = fed.inventory_state(app.current_user()["id"])
        return {
            "active": active,
            "pending": pending,
            "cameras": [
                {
                    "id": str(row["id"]),
                    "site": row["site"],
                    "siteName": row["site_name"],
                    "name": row["name"],
                    "enabled": row["enabled"],
                    "grants": row["grants"],
                    "exportEnabled": row.get("export_enabled", True),
                    "exportHours": row.get("export_hours"),
                    "files": row.get("files", False),
                    "managed": row.get("managed", False),
                }
                for row in rows
            ],
        }

    @app.post(PATH)
    def federation_edge():
        # This route never accepts cookie auth. It has its own one-use pairing
        # code or signed request with a bounded validity and replay cache.
        if not request.is_secure or request.mimetype != "application/json":
            abort(403)
        if not request.content_length or request.content_length > MAX_REQUEST:
            abort(413)
        raw = request.get_data()
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("api") != 1:
                abort(409)
            action = data.get("action")
            if action in ("identify", "pair"):
                return jsonify(fed.accept(data))
            if action == "pair_ack":
                return jsonify(fed.acknowledge(raw, data, request.headers.get("Authorization", "")))
            peer = fed.authenticate(raw, data, request.headers.get("Authorization", ""))
            if action in ('defaults','manage'):
                if not fed.managed(peer) or not isinstance(data.get('data'), dict):
                    abort(403)
                if not fed.slots.acquire(blocking=False):
                    abort(429)
                try:
                    if action == 'manage':
                        result = fed.management(peer, data.get('cid'), data['data'])
                    else:
                        if type(data.get('cid')) is not int or data['cid'] != 0:
                            abort(403)
                        result = fed.defaults.receive(peer, data['data'])
                    if not fed.managed(peer):
                        abort(403)
                    fed.note_contact('in', peer)
                    return jsonify(result)
                except (OSError, sqlite3.Error):
                    abort(503)
                finally:
                    fed.slots.release()
            if action == "inventory":
                inventory = fed.describe(peer)
                if fed.config["in"].get(peer["site"]) is not peer or not fed._owner(peer):
                    abort(403)
                fed.note_contact("in", peer)
                return jsonify(inventory)
            cid = data.get("cid")
            if (
                type(cid) is not int
                or not 0 < cid < 2**63
                or not isinstance(action, str)
                or action not in fed.handlers
                or not isinstance(data.get("data"), dict)
                or not fed.edge_allowed(peer, cid, action)
            ):
                abort(403)
            if not fed.slots.acquire(blocking=False):
                abort(429)
            streaming = False
            try:
                reply = app.make_response(fed.handlers[action](peer, cid, data["data"]))
                if not fed.edge_allowed(peer, cid, action):
                    reply.close()
                    abort(403)
                if 200 <= reply.status_code < 300:
                    fed.note_contact("in", peer)
                if reply.is_streamed:
                    reply.call_on_close(fed.slots.release)
                    streaming = True
                reply.headers["Cache-Control"] = "private, no-store"
                return reply
            finally:
                if not streaming:
                    fed.slots.release()
        except (TypeError, ValueError, OverflowError, RecursionError, KeyError, VaultError):
            abort(400)
        except FederationError as err:
            abort(err.status)

    access_signer = Signer(app.secret_key, salt="site-access-revision")

    @app.route("/settings/federation", methods=["GET", "POST"])
    @app.admin_required
    def federation_settings():
        code = None
        review = None
        error = None
        cameras = fed.db.permission_cameras()
        options = modes.choices(fed.db, cameras)

        def revision():
            state = [session["sid"], fed.config, fed.pairing, options]
            return access_signer.get_signature(json.dumps(state, sort_keys=True).encode()).decode()

        def grants(before):
            # Keep entries outside the current camera list unchanged.
            result = dict(before)
            for row in cameras:
                cid = str(row["id"])
                if request.form.get("grouped") == "1":
                    chosen = read_row(request.form, cid, before.get(cid, ()))
                    if chosen:
                        result[cid] = sorted(chosen)
                    else:
                        result.pop(cid, None)
                    continue
                add = set(request.form.getlist(f"camera-{cid}"))
                remove = set(request.form.getlist(f"off-camera-{cid}"))
                if add.intersection(remove):
                    abort(400)
                actions = _actions((set(before.get(cid, ())) | add) - remove, local=True)
                if actions:
                    result[cid] = actions
                else:
                    result.pop(cid, None)
            return result

        if request.method == "POST":
            form = request.form
            op = form["operation"]
            site = form.get("site")
            try:
                actor = app.current_user(refresh=True)
                if not actor or actor["role"] != "admin":
                    abort(403)

                def allowed():
                    user = app.current_user(refresh=True)
                    return user and user["role"] == "admin" and _actor(user) == _actor(actor)

                # Keep network calls outside the lock. A resumed confirmation
                # uses exactly the durable, previously reviewed candidate.
                if op == "prepare":
                    peer = destination(
                        form["ip"], form.get("host", ""), form.get("pin", ""), form.get("port") or 443
                    )
                    review = fed.prepare(peer, form["code"].strip())
                elif op in ("pair", "cancel_review"):
                    fed.confirm(form["ticket"], cancel=op == "cancel_review", allowed=allowed)
                elif op == "resume_pair":
                    with fed.lock:
                        if form["revision"] != revision() or site in fed.connecting:
                            abort(409)
                        candidate = fed.config["staged"][site]
                        fed.connecting.add(site)
                    try:
                        fed.finish_pair(site, candidate, allowed)
                    finally:
                        with fed.lock:
                            fed.connecting.discard(site)
                elif op == "refresh":
                    fed.refresh(fed.config["out"][site])
                else:
                    with fed.lock:
                        if form["revision"] != revision():
                            error = "role_stale"
                        elif op == "rename":
                            fed.save(name=_name(form["name"]))
                            fed.pending = None
                        elif op == "issue":
                            mode = form.get("mode")
                            code = fed.issue(actor, fed.local_name, modes.selection(form, mode, options), mode)
                        elif op == "approve":
                            if (not fed.pairing or fed.pairing[5] != "managed" or not fed.pairing[6]
                                    or fed.pairing[3] != _actor(actor) or fed.pairing[1] <= time.monotonic()
                                    or fed.pairing[6]["site"] != site):
                                abort(403)
                            fed.pairing[6]["approved"] = True
                        elif op == "cancel":
                            fed.pairing = None
                        elif op == "forget_pair":
                            if site in fed.connecting:
                                abort(409)
                            waiting = fed.config["staged"].copy()
                            del waiting[site]
                            fed.save(staged=waiting)
                        elif op in ("disconnect", "revoke"):
                            kind = "out" if op == "disconnect" else "in"
                            if kind == "out" and (site in fed.connecting or site in fed.config.get("staged", {})):
                                abort(409)
                            if fed.config[kind][site].get("mode") == "managed" and kind == "in":
                                modes.reauthenticate(state, actor, form.get("admin_confirm_password", ""))
                            fed.change(kind, site, None)
                            if kind == "in":
                                fed.pairing = None
                            if kind == "out":
                                fed.snapshots.pop(site, None)
                        elif op == "share":
                            peer = fed.config["in"][site]
                            mode = peer.get("mode", "legacy")
                            if mode == "managed":
                                abort(403)
                            rights = grants(peer["grants"]) if mode == "legacy" else modes.selection(form, mode, options, peer["grants"])
                            fed.change("in", site, dict(peer, grants=rights))
                        else:
                            abort(400)
                if not code and not review and not error:
                    return redirect(url_for("federation_settings"))
            except (FederationError, ValueError, KeyError, VaultError, sqlite3.Error):
                error = "failure"
        with fed.lock:
            config = fed.config
            stamp = revision()
            snapshots = fed.snapshots.copy()
            statuses = {site: fed.connection_status(site) for site in config["out"]}
            contacts = {(kind, site): fed.last_contact(kind, site)
                        for kind in ("out", "in") for site in config[kind]}
        owners = {site: fed._owner(peer) for site, peer in config["in"].items()}
        unavailable = {}
        if owners:
            enabled = {row["id"] for row in fed.db._all("SELECT id FROM cameras WHERE enabled=1")}
            for site, peer in config["in"].items():
                unavailable[site] = []
                for camera in cameras:
                    cid = camera["id"]
                    configured = set(peer["grants"].get(str(cid), ()))
                    available = configured.copy() if owners[site] else set()
                    if cid not in enabled:
                        available.intersection_update(("archive", "export", "delete", "purge"))
                    if "talk" in available and not fed.db.talk_secret(cid):
                        available.remove("talk")
                    if configured != available:
                        unavailable[site].append((camera["name"], sorted(configured - available)))
        return render_template(
            "federation.html",
            fed=fed,
            config=config,
            revision=stamp,
            snapshots=snapshots, contacts=contacts,
            statuses=statuses,
            owners=owners,
            unavailable=unavailable,
            rows=cameras, options=options, manager=modes.manager(fed),
            actions=LOCAL_ACTIONS,
            code=code,
            review=review,
            proposal=(fed.pairing[6] if fed.pairing and fed.pairing[5] == "managed"
                      and fed.pairing[1] > time.monotonic() else None),
            f=dict(labels(), delete=t("recording_delete"), purge=t("recording_purge")),
            error=error,
        ), 409 if error == "role_stale" else 400 if error else 200

    return fed
