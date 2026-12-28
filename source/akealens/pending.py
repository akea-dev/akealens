"""Clips that wait for local archiving: available to authenticated users.

They sit on the server as `events/YYYYMMDD/HHMMSS.mp4 or HHMMSS.mov`. The route never takes a path: the day and the name must
match a strict pattern, a link is never followed, and every request checks authentication.
"""
import re
import time

from flask import Response, abort, request

from .cameras import camera_data_dir
from .media import recording_response
from recording_validation import validated_duration

DAY_DIR_RE = re.compile(r"^\d{8}$")
CLIP_RE = re.compile(r"^\d{6}(?:_\d{1,18})?\.(?:mp4|mov)$")
STILL_WRITING_SECONDS = 120  # the recorder is still adding to a file touched more recently than this
GROUP_TITLE = "Ausstehende lokale Speicherung"


def list_pending(events_dir, camera_id, label="", now=None):
    """One group with the finished, not yet archived clips (newest first), or [] when none waits."""
    if not events_dir.is_dir():
        return []
    now = now if now is not None else time.time()
    videos = []
    for day in events_dir.iterdir():
        if not DAY_DIR_RE.fullmatch(day.name) or day.is_symlink() or not day.is_dir():
            continue
        for path in day.iterdir():
            if not CLIP_RE.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                continue
            info = path.stat()
            if now - info.st_mtime <= STILL_WRITING_SECONDS:
                continue
            try:
                validated_duration(path)
            except (OSError, ValueError):
                continue
            stamp = f"{day.name[:4]}-{day.name[4:6]}-{day.name[6:]} {path.name[:2]}:{path.name[2:4]}"
            videos.append((day.name + path.name, {
                "kind": "file", "ref": f"/pending/{camera_id}/{day.name}/{path.name}", "title": f"Motion at {path.name[:2]}:{path.name[2:4]}",
                "thumbnail": None, "watchable": True, "pending": True, "published": stamp, "url": None,
                "size": size_label(info.st_size)}))
    if not videos:
        return []
    videos.sort(key=lambda entry: entry[0], reverse=True)
    return [{"id": f"pending-{camera_id}", "title": f"{label}{GROUP_TITLE}", "url": None, "videos": [v for _, v in videos]}]


def size_label(size):
    if size is None:
        return ""
    value = float(size)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024:
            return f"{value:.0f} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB"


def register(app):
    state = app.extensions["akealens"]
    settings, db = state["settings"], state["db"]

    @app.get("/pending/<int:camera_id>/<day>/<name>")
    @app.login_required
    def pending_clip(camera_id, day, name):
        with state['archive_lifecycle_lock']:
            result = pending_locked(camera_id, day, name)
        return result() if callable(result) and not isinstance(result, Response) else result

    def pending_locked(camera_id, day, name):
        camera = db.camera_for_user(app.current_user()['id'], camera_id,
                                    'export' if request.args.get('download') == '1' else 'archive')
        if camera is None or db.camera_deletion(camera_id):
            abort(404)
        if not DAY_DIR_RE.fullmatch(day) or not CLIP_RE.fullmatch(name):
            abort(404)
        folder = camera_data_dir(settings, camera) / "events" / day
        path = folder / name
        if folder.is_symlink() or path.is_symlink() or not path.is_file():
            abort(404)
        try:
            validated_duration(path)
        except (ValueError, OSError):
            abort(404)
        return recording_response(state, path, app.current_user()['id'], camera_id, path.is_file)
