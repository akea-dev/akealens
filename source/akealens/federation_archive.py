"""Scoped delegation to the edge's existing timeline, media, PTZ and export views."""

import hashlib
import http.client
import re
import time
from contextlib import closing
from datetime import datetime, timedelta
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

from flask import Response, abort, g, request, session, url_for
from werkzeug.test import EnvironBuilder
from timeline_metadata import valid_detections

from .federation_transport import FederationError
from .live import SEGMENT
from .ptz_control import ACTIONS as PTZ_COMMANDS
from .roles import PTZ_ACTIONS
from .media import NAME_RE
from .timeline import DETECTION_GAP_SECONDS, visible_detections

PREFIX = "/federation/<site>"
LIVE = PREFIX + "/cameras/<int:camera_id>/live"
EXPORT = PREFIX + "/api/export/<int:camera_id>"


class Lease:
    """No edge login cookies. Renew authority during an active transfer."""

    def __init__(self, camera_id, check):
        self.camera_id = camera_id
        self.check = check
        self.next = 0

    def allowed(self):
        now = time.monotonic()
        if now >= self.next:
            if not self.check():
                return False
            self.next = now + 0.5
        return True


def _range(value):
    if not value:
        return {}
    if not isinstance(value, str) or not re.fullmatch(r"bytes=[0-9]{0,20}-[0-9]{0,20}", value):
        abort(416)
    return {"Range": value}


def _playlist(raw):
    # Never let a remote playlist direct the browser outside its local token.
    lines = raw.decode("ascii").splitlines()
    if not lines or lines[0] != "#EXTM3U":
        abort(502)
    for line in lines:
        if not (
            SEGMENT.fullmatch(line)
            or line == "#EXTM3U"
            or re.fullmatch(r"#EXT-X-(VERSION|TARGETDURATION|MEDIA-SEQUENCE):[0-9]+", line)
            or re.fullmatch(r"#EXTINF:[0-9.]+,", line)
            or line == "#EXT-X-DISCONTINUITY"
        ):
            abort(502)
    return raw


def _recording_link(value, cid, preview=False):
    if not isinstance(value, str):
        abort(502)
    parts = urlsplit(value)
    prefix = f"/api/timeline/{cid}/preview/" if preview else f"/media/{cid}/"
    if parts.scheme or parts.netloc or not parts.path.startswith(prefix):
        abort(502)
    day, _, name = unquote(parts.path[len(prefix) :]).partition("/")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) or not NAME_RE.fullmatch(name):
        abort(502)
    args = {"camera_id": cid, "day": day, "name": name}
    if preview:
        offset = parse_qs(parts.query).get("offset", ["0"])[0]
        if not re.fullmatch(r"[0-9]{1,6}", offset):
            abort(502)
        args["offset"] = offset
    return args


def register(app, fed):
    state = fed.state

    def delegate(peer, cid, action, view, **options):
        """Re-use only the named read/control views under a non-admin scope.

        The nested context has no cookies or browser-provided identity. Hidden
        recordings and restoration stay at the source. The controller adds
        links only for explicitly authorized actions.
        """
        owner = fed._owner(peer)
        if not owner:
            abort(403)
        args = options.pop("args", {"camera_id": cid})
        viewer = options.pop("viewer", "")
        # Export job ownership includes the controller session and pairing.
        if viewer:
            owner["auth_version"] = hashlib.sha256(
                (owner["auth_version"] + peer["auth"] + viewer).encode()
            ).hexdigest()
        owner["role"] = "user"
        download = options.pop("download", False)
        lease = Lease(cid, lambda: fed.edge_allowed(peer, cid, action) and (
            not download or (state["settings"].daily_export_enabled and fed.edge_allowed(peer, cid, "export"))
        ))
        if not lease.allowed():
            abort(403)
        with (
            closing(EnvironBuilder(path="/", base_url="https://localhost", **options)) as builder,
            app.app_context(),
            app.request_context(builder.get_environ()),
        ):
            g.user = owner
            g.federation_media_lease = lease
            return app.make_response(app.view_functions[view](**args))

    @fed.handler("archive")
    def archive(peer, cid, data):
        op = data["operation"]
        if op == "timeline":
            response = delegate(
                peer,
                cid,
                "archive",
                "timeline_data",
                query_string={key: data[key] for key in ("day", "known") if data.get(key)},
            )
            payload = response.get_json()
            payload["camera"]["offline_ids"] = []
            payload["camera"].pop("grants", None)
            payload.pop("remote_access", None)
            if payload.get("detections"):
                payload["detection_gap_seconds"] = DETECTION_GAP_SECONDS
            for item in payload.get("events", []) + payload.get("unplaced", []):
                item.pop("action_url", None)
            return payload
        if op in ("media", "preview"):
            args = {"camera_id": cid, "day": data["day"], "name": data["name"]}
            if op == "media":
                return delegate(
                    peer, cid, "archive", "media", args=args, headers=_range(data.get("range")),
                    download=data.get("download") is True,
                    query_string={"compatible": "1"} if data.get("compatible") is True else {},
                    environ_overrides={"waitress.client_disconnected": request.environ.get(
                        "waitress.client_disconnected"
                    )},
                )
            return delegate(
                peer,
                cid,
                "archive",
                "timeline_preview",
                args=args,
                query_string={"offset": data.get("offset", "0")},
            )
        abort(404)

    def edge_ptz(peer, cid, data):
        # An old controller sends only a direction. It cannot acquire
        # any new privilege, including implicit updates in last mode.
        rights = data.get("rights", ["ptz"])
        if not isinstance(rights, list) or any(not isinstance(r, str) for r in rights):
            abort(400)
        expires = data.get("expires")
        if expires is None and "rights" not in data:
            # Legacy requests support only a single bounded direction command.
            expires = time.time() + 10
        if type(expires) not in (int, float):
            abort(403)

        def allowed(right, source=None):
            return (source is None and time.time() < expires and right in rights
                    and fed.edge_allowed(peer, cid, right))

        return state["control_ptz"](fed.db.camera_by_id(cid), data, allowed)

    for action in ("ptz", "ptz_state", "ptz_gesture", *PTZ_ACTIONS):
        fed.handler(action)(edge_ptz)

    @fed.handler("hls")
    def hls(peer, cid, data):
        if data["operation"] == "start":
            return delegate(
                peer,
                cid,
                "live",
                "live_start",
                method="POST",
                data={"profile": data.get("profile", "SD"), "probe": data.get("probe", "")},
            )
        name, token = data["name"], data["token"]
        if not re.fullmatch("[0-9a-f]{32}", token) or not (
            name == "index.m3u8" or SEGMENT.fullmatch(name)
        ):
            abort(404)
        raw, status = state["live_manager"].get(cid, token, name)
        if status != 200:
            return {"ready": False}, status
        return Response(
            raw, mimetype="application/vnd.apple.mpegurl" if name == "index.m3u8" else "video/mp2t"
        )

    @fed.handler("export")
    def export(peer, cid, data):
        op, viewer = data["operation"], data["viewer"]
        if not isinstance(viewer, str) or not re.fullmatch("[0-9a-f]{64}", viewer):
            abort(403)
        if op == "start":
            return delegate(
                peer, cid, "export", "export_start", viewer=viewer, method="POST", json=data["selection"]
            )
        if op not in ("status", "download"):
            abort(404)
        manager = state["exports"]
        jid = data["jid"]
        with manager.lock:
            if manager.jobs.get(jid, {}).get("cid") != cid:
                abort(404)
        return delegate(
            peer,
            cid,
            "export",
            "export_" + op,
            args={"jid": jid},
            viewer=viewer,
            headers=_range(data.get("range")),
        )

    def access(site, cid, action, download=False):
        uid = app.current_user()["id"]
        peer = fed.authorize(uid, site, cid, action, user=app.current_user())
        sid = session["sid"]

        def allowed():
            viewer = fed.db.viewer_session(uid, sid)
            return (
                viewer
                and fed.allowed(uid, site, cid, action, user=viewer)
                and (not download or fed.allowed(uid, site, cid, "export", user=viewer))
                and fed.config["out"].get(site, {}).get("auth") == peer["auth"]
            )

        return peer, Lease(cid, allowed)

    def call(site, cid, action, data, kind=None):
        peer, lease = access(site, cid, action, data.get("download"))
        if data.get("download") and not lease.allowed():
            abort(403)
        try:
            if not kind:
                payload = fed.post(peer, cid, action, data)
                if not lease.allowed():
                    abort(403)
                return payload
            upstream = fed.stream(peer, cid, action, data)
        except FederationError as error:
            abort(error.status)

        try:
            if not lease.allowed():
                abort(403)
            if upstream.status == 202 and action == "hls":
                upstream.close()
                return {"ready": False}, 202
            if upstream.getheader("Content-Type", "").split(";")[0].lower() != kind.lower():
                abort(502)
            if kind == "application/vnd.apple.mpegurl":
                with upstream:
                    body = upstream.read(65537)
                    if len(body) > 65536:
                        abort(502)
                    response = Response(_playlist(body), mimetype=kind)
            else:

                def body():
                    try:
                        while lease.allowed():
                            block = upstream.read(65536)
                            if not block or not lease.allowed():
                                break
                            yield block
                    finally:
                        upstream.close()

                response = Response(body(), status=upstream.status, mimetype=kind)
                response.call_on_close(upstream.close)
                if upstream.length is not None:
                    response.content_length = upstream.length
                if kind in ("video/mp4", "video/quicktime"):
                    response.headers["Accept-Ranges"] = "bytes"
                    if upstream.status == 206:
                        span = upstream.getheader("Content-Range", "")
                        if not re.fullmatch(r"bytes [0-9]+-[0-9]+/[0-9]+", span):
                            abort(502)
                        response.headers["Content-Range"] = span
                    if action == "export":
                        response.headers["Content-Disposition"] = (
                            f'attachment; filename="Akealens-{cid}-{data["jid"]}.mp4"'
                        )
            response.headers["Cache-Control"] = "private, no-store"
            return response
        except (ValueError, OSError, http.client.HTTPException):
            upstream.close()
            abort(502)
        except BaseException:
            upstream.close()
            raise

    @app.get(PREFIX + "/api/timeline/<int:camera_id>")
    @app.login_required
    def federation_timeline(site, camera_id):
        uid = app.current_user()["id"]
        if not fed.allowed(uid, site, camera_id, "archive"):
            peer = fed.authorize(uid, site, camera_id, "live")
            cam = fed._snapshot(peer).get(camera_id)
            zone = fed.snapshots.get(site, {}).get("timezone")
            if not cam or not zone:
                abort(403)
            today = datetime.now(ZoneInfo(zone)).date()
            start = datetime.combine(today, datetime.min.time(), ZoneInfo(zone))
            payload = {
                "day": today.isoformat(),
                "today": today.isoformat(),
                "now": time.time(),
                "camera": {
                    "id": camera_id,
                    "name": cam["name"],
                    "status": cam["status"],
                    "enabled": cam["enabled"],
                    "offline_ids": [],
                },
                "start": start.timestamp(),
                "end": (start + timedelta(days=1)).timestamp(),
                "timezone": zone,
                "events": [],
                "days": [],
                "indexing": 0,
                "errors": 0,
                "provisional": [],
                "unplaced": [],
                "revision": "live-only",
            }
        else:
            payload = call(
                site,
                camera_id,
                "archive",
                {
                    "operation": "timeline",
                    "day": request.args.get("day"),
                    "known": request.args.get("known"),
                },
            )
            try:
                # Older sources sent individual person markers. Use only the
                # ranges they shared, never infer receipts inside an old group.
                if payload.get("detections") and payload.pop("detection_gap_seconds", None) != DETECTION_GAP_SECONDS:
                    if not valid_detections(payload["detections"]):
                        abort(502)
                    payload["detections"] = visible_detections(payload["events"], payload["detections"])
                payload["camera"]["offline_ids"] = []
                can_manage = any(fed.allowed(uid, site, camera_id, method)
                                 for method in ("delete", "purge"))
                for item in payload.get("events", []) + payload.get("unplaced", []):
                    item.pop("action_url", None)
                    link = _recording_link(item["url"], camera_id)
                    item["url"] = url_for("federation_media", site=site, **link)
                    if can_manage and not item.get("deleted"):
                        item["action_url"] = url_for("federation_recording", site=site, **link)
                    if item.get("preview"):
                        item["preview"] = url_for(
                            "federation_preview",
                            site=site,
                            **_recording_link(item["preview"], camera_id, True),
                        )
            except (ValueError, TypeError, AttributeError, KeyError):
                abort(502)
        payload["remote_access"] = state["turn_remote"]()
        return payload

    @app.get(PREFIX + "/api/timeline/<int:camera_id>/preview/<day>/<name>")
    @app.login_required
    def federation_preview(site, camera_id, day, name):
        return call(
            site,
            camera_id,
            "archive",
            {"operation": "preview", "day": day, "name": name, "offset": request.args.get("offset", "0")},
            "image/jpeg",
        )

    @app.get(PREFIX + "/media/<int:camera_id>/<day>/<name>")
    @app.login_required
    def federation_media(site, camera_id, day, name):
        if not NAME_RE.fullmatch(name):
            abort(404)
        compatible = request.args.get("compatible") == "1" and name.endswith(".mov")
        download = request.args.get("download") == "1"
        kind = "video/quicktime" if name.endswith(".mov") and not compatible else "video/mp4"
        response = call(
            site,
            camera_id,
            "archive",
            {"operation": "media", "day": day, "name": name, "range": request.headers.get("Range"),
             "compatible": compatible, "download": download},
            kind,
        )
        if download:
            filename = name[:-4] + ".mp4" if compatible else name
            response.headers.set("Content-Disposition", "attachment", filename=filename)
        return response

    @app.post(LIVE + "/ptz")
    @app.login_required
    def federation_ptz(site, camera_id):
        data = request.form.to_dict()
        command = data.get("action", "move")
        action = PTZ_COMMANDS.get(command)
        if not action:
            abort(400)
        if action == "live":
            action = "ptz_state"
        elif action == "ptz" and (command != "move" or data.get("fine") == "1" or data.get("hold") == "1"):
            # A 1.0 edge turns every "ptz" payload into a direction-only
            # coarse tap. Unknown handlers are rejected before any movement.
            action = "ptz_gesture"
        uid, sid = app.current_user()["id"], session["sid"]
        peer, lease = access(site, camera_id, action)

        def permitted():
            user = fed.db.viewer_session(uid, sid)
            return [r for r in ("live", "ptz", *PTZ_ACTIONS)
                    if user and fed.allowed(uid, site, camera_id, r, user=user)]

        data.pop("csrf_token", None)
        data["rights"] = permitted()
        session_row = fed.db._one("SELECT expires FROM login_sessions WHERE id=? AND user_id=?", (sid, uid))
        if not session_row:
            abort(403)
        data["expires"] = session_row["expires"]

        def current():
            if not lease.allowed() or data["rights"] != permitted():
                raise FederationError(403)

        try:
            result = fed.post(peer, camera_id, action, data, before_send=current)
            current()
            return result
        except FederationError as error:
            return {"error": "ptz_unconfirmed"}, error.status

    @app.post(LIVE + "/start")
    @app.login_required
    def federation_hls_start(site, camera_id):
        result = call(
            site,
            camera_id,
            "hls",
            {
                "operation": "start",
                "profile": request.form.get("profile", "SD"),
                "probe": request.form.get("probe", ""),
            },
        )
        match = re.fullmatch(
            rf"/cameras/{camera_id}/live/([0-9a-f]{{32}})/index.m3u8", result.get("playlist", "")
        )
        if not match:
            abort(502)
        result["playlist"] = url_for(
            "federation_hls_file", site=site, camera_id=camera_id, token=match[1], name="index.m3u8"
        )
        return result

    @app.get(LIVE + "/<token>/<name>")
    @app.login_required
    def federation_hls_file(site, camera_id, token, name):
        return call(
            site,
            camera_id,
            "hls",
            {"operation": "file", "token": token, "name": name},
            "application/vnd.apple.mpegurl" if name == "index.m3u8" else "video/mp2t",
        )

    def viewer():
        return hashlib.sha256(session["sid"].encode()).hexdigest()

    @app.post(EXPORT)
    @app.login_required
    def federation_export_start(site, camera_id):
        payload = call(
            site,
            camera_id,
            "export",
            {"operation": "start", "viewer": viewer(), "selection": request.get_json()},
        )
        match = re.fullmatch(r"/api/export/status/([a-f0-9]{32})", payload.get("status_url", ""))
        if not match:
            abort(502)
        return {
            "status_url": url_for(
                "federation_export_status", site=site, camera_id=camera_id, jid=match[1]
            )
        }, 202

    @app.get(EXPORT + "/status/<jid>")
    @app.login_required
    def federation_export_status(site, camera_id, jid):
        payload = call(site, camera_id, "export", {"operation": "status", "viewer": viewer(), "jid": jid})
        if payload.get("download"):
            payload["download"] = url_for(
                "federation_export_download", site=site, camera_id=camera_id, jid=jid
            )
        return payload

    @app.get(EXPORT + "/download/<jid>")
    @app.login_required
    def federation_export_download(site, camera_id, jid):
        if not re.fullmatch("[a-f0-9]{32}", jid):
            abort(404)
        return call(
            site,
            camera_id,
            "export",
            {
                "operation": "download",
                "viewer": viewer(),
                "jid": jid,
                "range": request.headers.get("Range"),
            },
            "video/mp4",
        )
