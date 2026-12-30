"""Synchronise only recording defaults covered by a confirmed site handover."""

import hashlib
import json
import math
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone

from flask import abort, flash, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .federation_modes import manager
from .federation_transport import FederationError
from .impact import estimate
from .retention import GB, _free_bytes
from .runtime_settings import BY_KEY, validate

SHARED = ("motion_events", "motion_pre_seconds", "motion_post_seconds", "motion_state_timeout",
          "motion_sync_enabled", "max_clip_seconds", "native_audio", "rec_enabled", "local_keep_days")
EXCEPTIONS = ("motion_events", "motion_pre_seconds", "motion_post_seconds", "native_audio")
KEEP = "local_keep_days"
SEGMENT = "buffer_segment_seconds"
STORAGE_LIMITS = ("disk_min_free_gb", "local_quota_gb")
POLL = 60
ERRORS = {"clip_dependency", "nas_days_error", "impact_incomplete", "settings_write_error", "impact_space"}


def selected(values):
    return {key: values[key] for key in SHARED}


def _storage_limits(settings, policy):
    limits = {k: settings[k] for k in STORAGE_LIMITS}
    if policy["mode"] == "archive":
        limits["nas_days"] = policy["days"]
    return limits


def _read_limits(values):
    """Optional numeric hints only. Never store arbitrary peer-provided fields."""
    limits = {}
    if isinstance(values, dict):
        for key in (*STORAGE_LIMITS, SEGMENT):
            value = values.get(key)
            types = (int,) if key == SEGMENT else (int, float)
            if type(value) in types and BY_KEY[key].low <= value <= BY_KEY[key].high:
                limits[key] = value
        days = values.get("nas_days")
        if type(days) is int and 1 <= days <= 36500:
            limits["nas_days"] = days
    return limits


def compatible_clip(requested, local, remote):
    """Both sites require whole segments, at least five and at most 1800 seconds."""
    step = math.lcm(local, remote)
    minimum = max(requested, 5 * local, 5 * remote)
    return min(math.ceil(minimum / step), 1800 // step) * step


def checked(values):
    """No environment names, credentials, paths, coercions or extra fields on the wire."""
    if not isinstance(values, dict) or set(values) != set(SHARED):
        raise ValueError("invalid defaults")
    for key, value in values.items():
        field = BY_KEY[key]
        if type(value) is not type(field.default) or validate(field, value) != value:
            raise ValueError(key)
    return values


def editable(fed, fields):
    if not manager(fed):
        return fields
    if set(request.form).intersection(SHARED):
        abort(403)
    return [field for field in fields if field.key not in SHARED]


def _binding(peer):
    # Discard receipts from a previous pairing even if both sites kept their IDs.
    return hashlib.sha256(peer["auth"].encode()).hexdigest()


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class ManagedDefaults:
    def __init__(self, fed):
        self.fed = fed
        self.state = fed.state
        self.wake = threading.Event()
        self.reviews = {}
        self.last = {}
        self.pending = set()
        self.running = set()
        self.warm_until = 0
        self.warming = {}

    @property
    def settings(self):
        # Offline upgrade and restore checks can inspect legacy pairings with
        # only a database and vault. Only a managed exchange needs settings.
        return self.state["settings"]

    def _read(self, direction, peer):
        key = f"managed_defaults:{direction}:{peer['site']}"
        row = self.fed.db._one("SELECT value FROM application_meta WHERE key=?", (key,))
        if row:
            saved = json.loads(row["value"])
            if saved["pair"] == _binding(peer):
                return saved
        return {"pair": _binding(peer), "revision": 0}

    def _write(self, direction, peer, value):
        key = f"managed_defaults:{direction}:{peer['site']}"
        self.fed.db._run("INSERT OR REPLACE INTO application_meta(key,value) VALUES (?,?)",
                         (key, json.dumps(value, separators=(",", ":"))))

    def _outgoing(self, peer, operation):
        with self.fed.lock:
            current = self.fed.config["out"].get(peer["site"])
            if (not current or current.get("mode") != "managed" or current["auth"] != peer["auth"]):
                raise FederationError(403)
            values = checked(selected(self.settings.snapshot()))
            record = self._read("out", peer)
            if record.get("desired") != values:
                if operation != "apply":
                    raise FederationError(409)
                record.update(revision=record["revision"] + 1, desired=values)
                self._write("out", peer, record)
            return record

    def exchange(self, peer, operation="apply", token=None):
        record = self._outgoing(peer, operation)
        data = dict(operation=operation, revision=record["revision"], values=record["desired"])
        if token:
            data["token"] = token
        result = self.fed.post(peer, 0, "defaults", data)
        if result["revision"] != record["revision"]:
            raise FederationError(409)
        limits = _read_limits(result.get("limits"))
        if operation == "preview":
            return dict(result, limits=limits)
        actual = checked(result["applied"])
        rejected = result["rejected"]
        if not isinstance(rejected, dict) or any(k not in SHARED or v not in ERRORS for k, v in rejected.items()):
            raise FederationError(409)
        with self.fed.lock:
            current = self._outgoing(peer, operation)
            if current["revision"] != record["revision"]:
                raise FederationError(409)
            # A pending review can never supersede the confirmation of that revision.
            if current.get("applied") == current["desired"] and actual != current["desired"]:
                raise FederationError(409)
            updated = dict(current, applied=actual, rejected=rejected, review=result.get("review") is True,
                           confirmed_revision=record["revision"])
            if limits:
                updated["limits"] = limits
            else:
                updated.pop("limits", None)
            if updated != current:
                updated["confirmed"] = _stamp()
                self._write("out", peer, updated)
            self.last[peer["site"]] = (_binding(peer), _stamp())
            warming = result.get("warming")
            self.warming[peer["site"]] = time.monotonic() + (
                warming if type(warming) is int and 0 <= warming <= 120 else 0)
            self.pending.discard(peer["site"])
        return updated

    def sync(self, peer):
        site = peer["site"]
        with self.fed.lock:
            if peer.get("mode") != "managed" or site in self.running:
                return
            self.running.add(site)
        try:
            self.exchange(peer)
        except (FederationError, TypeError, ValueError, KeyError, OSError, sqlite3.Error):
            self.pending.add(site)
        finally:
            with self.fed.lock:
                self.running.discard(site)

    def start(self, stop):
        def run():
            while not stop.is_set():
                self.wake.wait(POLL)
                self.wake.clear()
                for peer in self.fed.config["out"].values():
                    if stop.is_set():
                        return
                    self.sync(peer)
        threading.Thread(target=run, name="managed-defaults", daemon=True).start()

    def status(self, peer):
        record = self._read("out", peer)
        last = self.last.get(peer["site"])
        if last and last[0] == _binding(peer):
            record["confirmed"] = last[1]
        current = self.settings.snapshot()
        target = selected(current)
        unconfirmed = target != record.get("desired") or record["revision"] != record.get("confirmed_revision")
        if unconfirmed:
            # A previous rejection says nothing about the new request during an outage.
            record.pop("rejected", None)
            record.pop("limits", None)
        segment = record.get("limits", {}).get(SEGMENT)
        if segment and record.get("rejected", {}).get("max_clip_seconds") == "clip_dependency":
            record["compatible_clip"] = compatible_clip(target["max_clip_seconds"], current[SEGMENT], segment)
        warming = max(0, math.ceil(self.warming.get(peer["site"], 0) - time.monotonic()))
        return dict(record, target=target, warming=warming,
                    pending=unconfirmed or peer["site"] in self.pending or "applied" not in record)

    def _check_revision(self, peer, revision, desired, *, apply=False):
        if not self.fed.managed(peer):
            abort(403)
        record = self._read("in", peer)
        if (revision < record["revision"] or revision == record["revision"] and record["desired"] != desired
                or revision > record["revision"] and not apply):
            abort(409)
        if revision > record["revision"]:
            # Fence older requests *before* publishing settings. An interrupted save
            # can safely retry the same payload after restart or a lost response.
            record.update(revision=revision, desired=desired)
            self._write("in", peer, record)
            self.reviews.clear()

    def _review(self, peer, revision, desired, operation, token):
        before = self.settings.snapshot()
        nas = self.state["nas"]
        policy = nas.config
        if not 0 < desired[KEEP] or before[KEEP] and desired[KEEP] >= before[KEEP]:
            abort(409)
        # A local eviction estimate is an upper bound only. An active NAS still
        # needs its own archive checks and can defer local release.
        preview = estimate(dict(self.state, nas=None), before, dict(before, **{KEEP: desired[KEEP]}))
        preview["network"] = nas.active
        signature = (_binding(peer), revision, before[KEEP], nas.policy_revision(policy),
                     {k: v for k, v in preview.items() if k not in ("used", "free")},
                     sorted((cam["id"], cam["name"]) for cam in self.fed.db.permission_cameras()))
        with self.fed.lock:
            self._check_revision(peer, revision, desired)
            if preview["incomplete"] or before is not self.settings.snapshot() or policy is not nas.config:
                abort(409)
            if operation == "preview":
                challenge = secrets.token_urlsafe(32)
                self.reviews.clear()
                self.reviews[challenge] = (time.monotonic() + 300, signature)
                return dict(revision=revision, previous=before[KEEP], days=desired[KEEP],
                            preview=preview, token=challenge, limits=_storage_limits(before, policy))
            prior = self.reviews.pop(token, None)
            if not prior or prior[0] < time.monotonic() or prior[1] != signature:
                abort(409)

    def receive(self, peer, data):
        operation = data["operation"]
        revision = data["revision"]
        desired = checked(data["values"])
        if (operation not in ("apply", "preview", "confirm") or type(revision) is not int
                or not 0 < revision < 2**63 or set(data) != (
                    {"operation", "revision", "values", "token"} if operation == "confirm"
                    else {"operation", "revision", "values"})):
            abort(400)
        with self.fed.lock:
            self._check_revision(peer, revision, desired, apply=operation == "apply")
        if operation == "preview":
            return self._review(peer, revision, desired, operation, None)
        with self.state["archive_lifecycle_lock"]:
            if operation == "confirm":
                self._review(peer, revision, desired, operation, data["token"])
            with self.fed.lock, self.settings.lock:
                self._check_revision(peer, revision, desired)
                before = self.settings.snapshot()
                if self.settings.load_error:
                    abort(409)
                # Pin even matching ENV defaults so a restart during an outage
                # or a subsequent release preserves the accepted values.
                changes = {k: v for k, v in desired.items() if before[k] != v or k not in self.settings.overrides}
                rejected = {}
                limits = {}
                review = False
                if KEEP in changes:
                    policy = self.state["nas"].config
                    days = desired[KEEP]
                    if policy["mode"] == "archive" and not 0 < days < policy["days"]:
                        rejected[KEEP] = "nas_days_error"
                    elif days and (not before[KEEP] or days < before[KEEP]):
                        review = operation != "confirm"
                    elif days != before[KEEP]:
                        root = Path(self.settings.local_root)
                        free = _free_bytes(root if root.exists() else self.settings.data_dir)
                        if free is None or free <= max(1, before["disk_min_free_gb"]) * GB:
                            rejected[KEEP] = "impact_space"
                    if rejected:
                        limits = _storage_limits(before, policy)
                    if review or rejected:
                        changes.pop(KEEP)
                try:
                    self.settings._effective(self.settings.defaults, {**self.settings.overrides, **changes})
                except ValueError:
                    changes.pop("max_clip_seconds")
                    rejected["max_clip_seconds"] = "clip_dependency"
                    limits[SEGMENT] = before[SEGMENT]
                if changes:
                    self.settings.save(changes)
                    if self.settings.motion_pre_seconds > before["motion_pre_seconds"]:
                        self.warm_until = time.monotonic() + self.settings.motion_pre_seconds
                    if "rec_enabled" in changes:
                        self.state["incidents"].configure(desired["rec_enabled"])
                    if supervisor := self.state.get("supervisor"):
                        supervisor.wake.set()
                    self.wake.set()
                result = dict(revision=revision, applied=selected(self.settings.snapshot()),
                              warming=max(0, math.ceil(self.warm_until - time.monotonic())),
                              rejected=rejected, review=review)
                if limits:
                    result["limits"] = limits
                return result


def register(app, fed):
    signer = URLSafeTimedSerializer(app.secret_key, salt="managed-retention")

    @app.context_processor
    def managed_context():
        owner = manager(fed)
        enabled = owner or any(peer.get("mode") == "managed" for peer in fed.config["out"].values())
        return dict(shared_keys=SHARED if enabled else (), managed_keys=SHARED if owner else (),
                    manager_name=owner["name"] if owner else "", defaults_status=fed.defaults.status)

    @app.post("/settings/federation/<site>/retention")
    @app.admin_required
    def managed_retention(site):
        actor = app.current_user(refresh=True)
        peer = fed.config["out"].get(site)
        if not actor or actor["role"] != "admin" or not peer or peer.get("mode") != "managed":
            abort(403)
        target = url_for("federation_settings")
        operation = request.form["operation"]
        try:
            identity = [site, _binding(peer), hashlib.sha256(session["sid"].encode()).hexdigest()]
            if operation == "preview":
                result = fed.defaults.exchange(peer, "preview")
                ticket = signer.dumps([identity, result["token"]])
                return render_template("managed_retention.html", peer=peer, report=result, ticket=ticket)
            if operation != "confirm" or request.form.get("accept") != "yes":
                abort(400)
            binding, challenge = signer.loads(request.form["ticket"], max_age=300)
            if binding != identity:
                abort(403)
            result = fed.defaults.exchange(peer, "confirm", challenge)
            if result["applied"][KEEP] != result["desired"][KEEP]:
                raise FederationError(409)
        except FederationError as exc:
            flash("impact_incomplete" if operation == "preview" and exc.status == 409 else "impact_stale", "danger")
        except (BadSignature, KeyError, TypeError, ValueError, OSError):
            flash("impact_stale", "danger")
        else:
            flash("settings_saved", "success")
        return redirect(target, code=303)
