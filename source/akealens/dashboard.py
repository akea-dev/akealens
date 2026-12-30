"""Local camera dashboard and optional file view."""
import json
import logging
import re
import time
from urllib.parse import quote

from types import SimpleNamespace

from flask import abort, render_template, request

from .cameras import camera_data_dir
from .pending import list_pending, size_label  # noqa: F401  (size_label is part of this module's API)
from .storage import build, resolve
from .i18n import request_preferences, t

log = logging.getLogger("akealens.web")
PLAYLIST_PREFIX = "Tapo"
def ago(timestamp, now=None):
    """'3 min ago' for an epoch time, 'never' for None."""
    if timestamp is None:
        return t("never")
    seconds = (now if now is not None else time.time()) - timestamp
    if seconds < 60:
        return t("just now")
    if seconds < 3600:
        return t("ago_min", count=int(seconds // 60))
    if seconds < 86400:
        return t("ago_hours", count=int(seconds // 3600))
    days = int(seconds // 86400)
    return t("ago_day") if days == 1 else t("ago_days", count=days)


def recording_order(item):
    # New individual event filenames.
    m = re.search(
        r"\bevent (\d{2})-(\d{2})-(\d{2})",
        item.name
    )
    if m:
        return (
            f"{item.day} {'-'.join(m.groups())}",
            item.name
        )

    return item.modified.replace(":", "-"), item.name


def list_files(storage, camera_id, prefix=PLAYLIST_PREFIX, label="", limit=10, source="", source_id=None, markers=None):
    """The same shape as `list_playlists`, for a destination that keeps plain files: one group per day."""
    groups = []
    for day in storage.days(limit):
        suffix = f"?s={source_id}" if source_id is not None else ""   # the current source needs no selector
        items = storage.list_day(day)
        if markers:
            from .recordings import is_deleted
            items = [item for item in items
                     if not is_deleted(markers, storage._folder(day) / item.name)]

        if storage.kind == "local":
            items = sorted(
                items,
                key=recording_order,
                reverse=True
            )

        videos = [{"kind": "file", "source": source, "ref": f"/media/{camera_id}/{day}/{quote(video.name, safe='')}{suffix}",
                   "title": video.name[:-4] if video.name.endswith((".mp4", ".mov")) else video.name, "thumbnail": None, "watchable": True,
                   "published": video.modified, "url": video.url, "size": size_label(video.size)}
                  for video in items]
        if not videos:
            continue
        groups.append({"id": day, "title": f"{label}{prefix} {day}", "url": None, "videos": videos})
    return groups


def camera_cards(db, supervisor, user_id, now=None):
    from .camera_info import CHECK_MAX_AGE
    cards = []
    # A single read of explicit ONVIF results, without probing any camera.
    checked = {row["camera_id"]: row for row in db._all(
        "SELECT camera_id,fingerprint,result FROM camera_checks WHERE kind='ptz' AND ok=1 AND tested_at>=?",
        (time.time() - CHECK_MAX_AGE,))}
    for camera in db.cameras_for_user(user_id):
        profile = checked.get(camera["id"])
        fixed = bool(profile and profile["fingerprint"] == db.check_fingerprint(camera, None, "ptz")
                     and json.loads(profile["result"]).get("supported") is False)
        live = supervisor.status(camera["id"]) if supervisor else {"running": False, "pending_clips": 0}
        cards.append({
            "id": camera["id"], "name": camera["name"], "grants": camera["grants"], "enabled": bool(camera["enabled"]),
            "manually_disabled": bool(camera.get("manually_disabled")), "fixed": fixed,
            "offline": bool(camera["enabled"] and getattr(supervisor, "offline", lambda _: False)(camera)),
            "status": camera["status"], "running": live["running"],
            "online": camera["status"] == "online" and live["running"],
            "pending_clips": live["pending_clips"],
            "last_motion": ago(camera["last_motion"], now), "last_upload": ago(camera["last_upload"], now),
            "last_error": camera["last_error"],
        })
    return cards


def register(app):
    state = app.extensions["akealens"]
    settings, db, vault = state["settings"], state["db"], state["vault"]
    state.setdefault("supervisor", None)

    @app.get("/")
    @app.login_required
    def home():
        uid = app.current_user()["id"]
        cameras = camera_cards(db, state["supervisor"], uid)
        can_add = app.current_user()["role"] == "admin"
        if request.args.get("view") != "list":
            selected = request.args.get('camera',type=int) or request_preferences(uid).get('camera_id')
            cameras.sort(key=lambda c: c['id'] != selected)  # only owned camera IDs are considered
            fed = state.get("federation")
            remote, paired, _ = fed.inventory_state(uid) if fed and fed.config['out'] else ([],False,False)
            return render_template("timeline.html", cameras=cameras, can_add_camera=can_add,
                                   federation_active=paired,
                                   remote_cameras=remote, local_site=fed.local_name if fed else '')
        cameras = [c for c in cameras if 'archive' in c['grants']]
        from .timeline import archive_zone
        selected = request.args.get('camera',type=int)
        fed = state.get("federation")
        remote = [row for row in fed.inventory(uid)
                  if row.get("files") and "archive" in row["grants"]] if fed and 'legacy' not in request.args else []
        if 'camera' in request.args and selected not in {c['id'] for c in cameras}:
            selected = request.args['camera']
            if not (selected == "all" and remote) and selected not in {f"{c['site']}.{c['id']}" for c in remote}:
                abort(404)
        if 'day' in request.args:
            from datetime import date
            try:
                if date.fromisoformat(request.args['day']).isoformat() != request.args['day']:
                    abort(400)
            except ValueError:
                abort(400)
        if 'legacy' not in request.args:
            return render_template('dashboard.html', cameras=cameras, can_add_camera=can_add,
                                   archive=archive_zone(), selected=selected, day=request.args.get('day',''),
                                   remote_cameras=remote)
        resolved = resolve(settings, db, vault, uid)
        groups, pending, problem = [], [], None
        for camera in db.cameras_for_user(uid, 'archive'):
            ctx = SimpleNamespace(data_dir=camera_data_dir(settings, camera), playlist_prefix=PLAYLIST_PREFIX)
            label = f"{camera['name']} · " if len(cameras) > 1 else ""
            try:
                storage = build(resolved, settings, ctx)
                from .recordings import deletion_rows
                with state['archive_lifecycle_lock']:
                    if db.camera_deletion(camera['id']):
                        continue
                    clips = list_files(storage, camera["id"], label=label, source="Lokal",
                                         markers=deletion_rows(db, camera['id']))
                queued = list_pending(ctx.data_dir / "events", camera["id"], label)
                for group in clips + queued:
                    for video in group['videos']:
                        video['export'] = 'export' in camera['grants']
                groups += clips
                pending += queued
            except (OSError, ValueError):
                problem = "error"
        groups.sort(key=lambda g: g["id"], reverse=True)
        return render_template("dashboard.html", cameras=cameras, can_add_camera=can_add,
                               files={"label":"dem Server", "playlists":groups, "problem":problem}, pending=pending)
