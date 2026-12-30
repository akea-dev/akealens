"""Opt-in Home Assistant token scoped to local cameras, media and controls."""

import hashlib
import hmac
import json
import secrets
import threading
import time
from contextlib import closing
from urllib.parse import urlencode
from urllib.request import Request

from flask import abort, g, render_template, request
from itsdangerous import BadSignature, Signer, URLSafeSerializer
from werkzeug.test import EnvironBuilder

from .cameras import safe_context
from .federation import gateway_answer, local_offer
from .federation_archive import Lease, _recording_link
from .federation_live import negotiate
from .federation_transport import FederationError
from .gateway import BASE, OPENER, validate_offer
from .live_source import diagnostics

KEY = "home_assistant_v1"
ROOT = "/api/ha/v1"
from .roles import PTZ_ACTIONS
from .ptz_control import ACTIONS as PTZ_COMMANDS

SCOPES = ("control", "media", "ptz", *PTZ_ACTIONS)


def _grant_changes(form, cameras, before):
    """An absent checkbox leaves its previous value. Unsharing explicitly removes all scopes."""
    def checked(field, default):
        values = form.getlist(field)
        if not values:
            return default
        if len(values) != 1 or values[0] not in ("on", "1", "0"):
            abort(400)
        return values[0] != "0"

    result = {}
    for camera in cameras:
        key = str(camera["id"])
        if checked(f"monitor-{key}", key in before):
            result[key] = [
                scope for scope in SCOPES if checked(f"{scope}-{key}", scope in before.get(key, ()))
            ]
        elif any(checked(f"{scope}-{key}", False) for scope in SCOPES):
            abort(400)
    return result


def _generation(cid):
    feed = diagnostics(f"camera-{cid}")
    return None if feed.get("writer_errors") else feed.get("copy_generation")


def snapshot(state, camera, *, width=960):
    gateway = state.get("gateway")
    if not gateway or not gateway.enabled or not camera["enabled"]:
        abort(503)
    try:
        ctx = safe_context(camera, state["vault"], state["settings"], resolver=state["resolver"])
        # Only the recorder feed is allowed. Only the requested key
        # frame is converted to JPEG. Do not expose the gateway URL or token.
        profile = "hd" if camera["stream"] == "stream1" else "sd"
        name = gateway.source(ctx, camera["id"], profile, recorder_only=True)
        query = urlencode({"src": name, "timeout": "5s", "width": width})
        with OPENER.open(Request(BASE + "/api/frame.jpeg?" + query), timeout=7) as res:
            jpg = res.read(2097153)
        if len(jpg) > 2097152 or not jpg.startswith(b"\xff\xd8") or not jpg.endswith(b"\xff\xd9"):
            abort(502)
        return jpg
    except (ValueError, RuntimeError, OSError):
        abort(503)


def register(app):
    state = app.extensions["akealens"]
    db = state["db"]
    lock = threading.Lock()
    slots = threading.BoundedSemaphore(2)
    last_command = {}
    frames = {}
    last_contact = None
    revision_signer = Signer(app.secret_key, salt="ha-access-review")
    signer = URLSafeSerializer(app.secret_key, salt="ha-recordings-v1")

    def config():
        row = db._one("SELECT value FROM application_meta WHERE key=?", (KEY,))
        return json.loads(row["value"]) if row else {}

    def owner(cfg):
        if not cfg.get("digest"):
            return None
        user = db.user_by_id(cfg["owner"])
        if user and user["role"] == "admin" and user["active"] and user["auth_version"] == cfg["version"]:
            return user

    def status(cfg, admin):
        contact = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(last_contact)) if last_contact else None
        return dict(configured=bool(admin), has_token=bool(cfg.get("digest")),
                    owner_name=admin["display_name"] if admin else None, contact=contact,
                    recent=bool(last_contact and time.time() - last_contact < 30))

    @app.get("/settings/integrations")
    @app.admin_required
    def integration_settings():
        fed = state["federation"]
        with lock:
            cfg = config()
            info = status(cfg, owner(cfg))
        with fed.lock:
            outgoing = [(peer["name"], fed.connection_status(site), fed.last_contact("out", site))
                        for site, peer in fed.config["out"].items()]
            sharing = [(peer["name"], fed.last_contact("in", site))
                       for site, peer in fed.config["in"].items()]
        return render_template("integrations.html", outgoing=outgoing, sharing=sharing,
                               count=len(cfg.get("grants", {})), relay=state["turn_checks"].summary(), **info)

    @app.route("/settings/home-assistant", methods=["GET", "POST"])
    @app.admin_required
    def ha_settings():
        nonlocal last_contact
        token = None

        def stamp(*items):
            return revision_signer.get_signature(json.dumps(items, sort_keys=True).encode()).decode()

        with lock:
            actor = app.current_user(refresh=True)
            if not actor or actor["role"] != "admin":
                abort(403)
            cameras = db.permission_cameras()
            cfg = config()
            previous = cfg.get("grants", {})
            admin = owner(cfg)

            def page(**extra):
                return render_template(
                    "home_assistant.html", settings_tab="integrations", grants=cfg.get("grants", {}),
                    rows=cameras, scopes=SCOPES, token=token, **status(cfg, admin),
                    transfer=bool(cfg.get("digest") and (not admin or actor["id"] != admin["id"])),
                    revision=stamp(actor["id"], admin is not None, cfg, cameras), **extra,
                )

            if request.method == "GET":
                return page()

            form = request.form
            revision = stamp(actor["id"], admin is not None, cfg, cameras)
            if not form.get("revision"):
                abort(400)
            if form["revision"] != revision:
                return page(error="role_stale"), 409
            operation = form.get("operation")
            if operation == "disable":
                grants = {}
            elif operation in ("save", "rotate"):
                grants = _grant_changes(form, cameras, previous)
                if not grants:
                    return page(error="ha_required"), 400
            else:
                abort(400)

            replace = operation == "rotate" or not admin or actor["id"] != cfg.get("owner")
            if cfg.get("digest") and (replace or operation == "disable" or previous != grants):
                # Never send the current token, its digest or the old form to the client.
                approval = stamp(revision, operation, grants)
                if form.get("approval") != approval:
                    return page(review=operation, proposed=grants, approval=approval)

            site = cfg.get("id") or secrets.token_hex(16)
            if operation == "disable":
                cfg = {"id": site}
            else:
                if replace:
                    token = secrets.token_urlsafe(32)
                    cfg = {
                        "id": site,
                        "digest": hashlib.sha256(token.encode()).hexdigest(),
                        "owner": actor["id"],
                        "version": actor["auth_version"],
                    }
                cfg["grants"] = grants
            db._run(
                "INSERT OR REPLACE INTO application_meta(key,value) VALUES (?,?)",
                (KEY, json.dumps(cfg, separators=(",", ":"))),
            )
            frames.clear()
            last_command.clear()
            if replace or operation == "disable":
                last_contact = None
            admin = owner(cfg)
            return page(saved=True)

    def grant(cid=None, action=None):
        scheme, _, value = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or len(value) != 43:
            abort(401)
        cfg = config()
        digest = hashlib.sha256(value.encode()).hexdigest()
        actor = owner(cfg)
        if not actor or not hmac.compare_digest(digest, cfg["digest"]):
            abort(401)
        if cid is not None:
            actions = cfg["grants"].get(str(cid))
            if (
                actions is None
                or (action and action not in actions)
                or not db.camera_by_id(cid)
                or db.camera_deletion(cid)
            ):
                abort(403)
        return cfg, actor

    @app.get(ROOT + "/state")
    def ha_state():
        nonlocal last_contact
        from .ha_monitor import monitor

        cfg, _ = grant()
        result = monitor(state, [int(k) for k in cfg["grants"]])
        for row in result["cameras"]:
            rights = cfg["grants"][str(row["id"])]
            if "media" not in rights:
                row.pop("latest", None)
            elif row.get("latest"):
                item = row["latest"]
                item["id"] = signer.dumps([cfg["id"], row["id"], item["day"], item.pop("name")])
            if "ptz_recall" in rights or "ptz_manage" in rights:
                cfg_ptz = state["ptz"].load(db.camera_by_id(row["id"]))
                row["presets"] = {key: value["name"] for key, value in cfg_ptz["presets"].items()}
                row["ptz_recall"] = "ptz_recall" in rights
                row["ptz_revision"] = cfg_ptz["revision"]
            gateway = state.get("gateway")
            feed = diagnostics(f"camera-{row['id']}") if row["enabled"] and "media" in rights else {}
            row.update(
                control="control" in rights,
                media="media" in rights,
                ptz="ptz" in rights,
                webrtc=bool(
                    gateway and gateway.enabled and gateway.lan_ip and feed and not feed.get("writer_errors")
                ),
            )
        result.update(id=cfg["id"], name="Akealens")
        with lock:
            if config() != cfg:
                abort(403)
            last_contact = time.time()
        return result

    def live_answer(cid, cfg, offer):
        gateway = state.get("gateway")
        if not gateway or not gateway.enabled or not gateway.lan_ip:
            abort(503)
        if not validate_offer(offer, False):
            abort(400)
        try:
            offer = local_offer(offer)
        except ValueError:
            abort(400)
        camera = db.camera_by_id(cid)
        if not camera or not camera["enabled"]:
            abort(409)
        fingerprint = db.check_fingerprint(camera, None, "stream")
        generation = _generation(cid)
        if generation is None:
            abort(503)

        def allowed():
            current = db.camera_by_id(cid)
            return (
                current
                and current["enabled"]
                and not db.camera_deletion(cid)
                and db.check_fingerprint(current, None, "stream") == fingerprint
                and state.get("gateway") is gateway
                and _generation(cid) == generation
                and owner(cfg)
                and config() == cfg
            )

        if not slots.acquire(False):
            abort(429)
        try:
            ctx = safe_context(camera, state["vault"], state["settings"], resolver=state["resolver"])
            profile = "hd" if camera["stream"] == "stream1" else "sd"
            name = gateway.source(ctx, cid, profile, recorder_only=True)
            key = (cfg["owner"], cid, "ha-" + cfg["id"])
            answer = negotiate(gateway, name, offer, key, allowed)
            return {"sdp": gateway_answer(answer, gateway.lan_ip)}
        except FederationError as exc:
            abort(exc.status)
        except (OSError, RuntimeError, ValueError):
            abort(503)
        finally:
            slots.release()

    @app.post(ROOT + "/cameras/<int:cid>/<operation>")
    def ha_command(cid, operation):
        from .ha_monitor import set_mode, trigger

        if operation == "position":
            cfg, _ = grant(cid)
            if request.mimetype != "application/json" or not 0 < (request.content_length or 0) <= 2048:
                abort(400)
            data = request.get_json()
            if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
                abort(400)
            action = data.get("action")
            if action not in PTZ_COMMANDS:
                abort(400)
            if "media" not in cfg["grants"][str(cid)]:
                data.pop("previews", None)

            def allowed(right, source=None):
                return (source is None and config() == cfg and owner(cfg)
                        and (right in cfg["grants"][str(cid)] or right == "live" and
                             any(r.startswith("ptz") for r in cfg["grants"][str(cid)])))

            result = state["control_ptz"](db.camera_by_id(cid), data, allowed, manual=False)
            if config() != cfg or not owner(cfg):
                abort(403)
            return result
        if operation not in ("mode", "trigger", "ptz", "webrtc"):
            abort(404)
        scope = {"ptz": "ptz", "webrtc": "media"}.get(operation, "control")
        cfg, _ = grant(cid, scope)
        if operation == "webrtc" and state["turn_remote"]():
            abort(403)
        limit = 81920 if operation == "webrtc" else 1024
        if request.mimetype != "application/json" or not 0 < (request.content_length or 0) <= limit:
            abort(400)
        data = request.get_json()
        field = {
            "mode": "mode",
            "trigger": "label",
            "ptz": "direction",
            "webrtc": "sdp",
        }[operation]
        if not isinstance(data, dict) or data.keys() - {field}:
            abort(400)
        if operation == "webrtc":
            return live_answer(cid, cfg, data.get("sdp"))
        if operation == "ptz":
            direction = data.get("direction")
            if direction not in ("left", "right", "up", "down"):
                abort(400)
            camera = db.camera_by_id(cid)
            if not camera or not camera["enabled"]:
                abort(409)
            grant(cid, scope)
            return state["perform_ptz"](camera, direction, lambda right, source=None:
                right == "ptz" and config() == cfg and bool(owner(cfg)))
        with lock:
            grant(cid, "control")
            now = time.monotonic()
            key = cid, operation
            if now - last_command.get(key, -10) < 0.5:
                abort(429)
            last_command[key] = now
            try:
                if operation == "trigger":
                    label = data.get("label", "Home Assistant")
                    if not isinstance(label, str) or len(label) > 64 or not label.isprintable():
                        abort(400)
                    ok = trigger(state, cid, label)
                else:
                    mode = data.get("mode")
                    if not isinstance(mode, str):
                        abort(400)
                    ok = set_mode(state, cid, mode)
            except ValueError:
                abort(400)
        if not ok:
            abort(409)
        return {"ok": True}

    @app.get(ROOT + "/cameras/<int:cid>/snapshot")
    def ha_snapshot(cid):
        cfg, _ = grant(cid, "media")
        cam = db.camera_by_id(cid)
        if not cam or not cam["enabled"]:
            abort(409)
        fingerprint = db.check_fingerprint(cam, None, "stream")
        generation = _generation(cid)
        key = cid, fingerprint, generation

        def valid():
            granted, _ = grant(cid, "media")
            camera = db.camera_by_id(cid)
            return (
                granted == cfg
                and _generation(cid) == generation
                and camera
                and camera["enabled"]
                and db.check_fingerprint(camera, None, "stream") == fingerprint
            )

        if not slots.acquire(False):
            abort(429)
        try:
            with lock:
                stamp, jpg = frames.get(key, (float("-inf"), None))
            if time.monotonic() - stamp > 1:
                jpg = snapshot(state, cam)
                if not valid():
                    abort(409)
                with lock:
                    if len(frames) >= 8:
                        frames.pop(next(iter(frames)))
                    frames[key] = time.monotonic(), jpg
            if not valid():
                abort(409)
            return app.response_class(jpg, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})
        finally:
            slots.release()

    def media_view(cid, clip=None):
        cfg, user = grant(cid, "media")
        user["role"] = "user"

        def active():
            return config() == cfg and owner(cfg) and db.camera_by_id(cid) and not db.camera_deletion(cid)

        lease = Lease(cid, active)
        if clip:
            try:
                key, cam, day, name = signer.loads(clip)
            except (BadSignature, ValueError, TypeError):
                abort(404)
            if key != cfg["id"] or cam != cid:
                abort(403)
        headers = {"Range": request.headers["Range"]} if clip and "Range" in request.headers else {}
        query = {"day": request.args["day"]} if not clip and "day" in request.args else {}
        if clip:
            # HA's authenticated recording proxy promises MP4 even for a native MOV.
            query = {"compatible": "1"}
        with (
            closing(
                EnvironBuilder(
                    path="/",
                    base_url="https://localhost",
                    method=request.method,
                    query_string=query,
                    environ_overrides={"waitress.client_disconnected": request.environ.get(
                        "waitress.client_disconnected"
                    )},
                    headers=headers,
                )
            ) as builder,
            app.app_context(),
            app.request_context(builder.get_environ()),
        ):
            g.user = user
            g.federation_media_lease = lease
            if clip:
                return app.view_functions["media"](camera_id=cid, day=day, name=name)
            response = app.make_response(app.view_functions["timeline_data"](camera_id=cid))
            if response.status_code != 200 or not lease.allowed():
                abort(403)
            data = response.get_json()
        clips = []
        seen = set()
        for e in data.get("events", []):
            if not e.get("url") or e.get("deleted") or e["url"] in seen:
                continue
            seen.add(e["url"])
            match = _recording_link(e["url"], cid)
            ref = signer.dumps([cfg["id"], cid, match["day"], match["name"]])
            clips.append(
                {
                    "id": ref,
                    "title": e["title"],
                    "start": e["start"],
                    "triggers": e.get("triggers", []),
                }
            )
        return {
            "day": data["day"],
            "days": data["days"],
            "clips": clips,
            "timezone": data["timezone"],
        }

    @app.get(ROOT + "/cameras/<int:cid>/recordings")
    def ha_recordings(cid):
        return media_view(cid)

    @app.get(ROOT + "/cameras/<int:cid>/recordings/<clip>")
    def ha_recording(cid, clip):
        if len(clip) > 1024:
            abort(404)
        return media_view(cid, clip)
