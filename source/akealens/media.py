"""Serve local recordings to authenticated users without copying them into /tmp."""
import logging
import re
from types import SimpleNamespace

from flask import Response, abort, g, request, send_file, session

from akealens_storage.base import DAY_RE

from .cameras import camera_data_dir
from .storage import build, resolve

log = logging.getLogger("akealens.web")
NAME_RE = re.compile(r"^[A-Za-z0-9 ._()-]+\.(?:mp4|mov)$")
PREFIX = "Tapo"


def _access(db, user_id, camera_id):
    lease = g.get('federation_media_lease')
    if lease is not None:
        return lease if lease.camera_id == camera_id and lease.allowed() else None
    action = 'export' if request.args.get('download') == '1' or request.endpoint == 'export_download' else 'archive'
    return db.open_media_access(user_id, camera_id, session.get('sid'), action)


def media_type(path):
    return "video/quicktime" if path.suffix == ".mov" else "video/mp4"


def video_response(path, *, db, user_id, camera_id, download_name=None, inline_name=None):
    """Stream from the file descriptor while retaining Werkzeug byte-range handling."""
    # Do not serve a symlink or a non-regular file. Parent paths are constructed
    # from the database and validated date, not a user-supplied filesystem path.
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        abort(404)
    access = _access(db, user_id, camera_id)
    if access is None:
        abort(404)
    try:
        response = send_file(path.absolute(), mimetype=media_type(path), conditional=True,
                             as_attachment=download_name is not None,
                             download_name=download_name or inline_name or path.name)
    except BaseException as err:
        db.close_media_access(access)
        if isinstance(err, OSError):
            log.warning("Cannot open recording: %s", err.strerror or type(err).__name__)
            abort(404)
        raise

    original = response.response

    def authorized_chunks():
        for chunk in original:
            if not access.allowed():
                return
            yield chunk

    def close_access():
        try:
            original.close()
        finally:
            db.close_media_access(access)

    response.response = authorized_chunks()
    response.direct_passthrough = False
    response.call_on_close(close_access)
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "private, no-store"
    return response


def recording_response(state, path, user_id, camera_id, visible):
    """Resolve under the lifecycle lock. Defer remote I/O and conversion."""
    db = state['db']
    attachment = request.args.get('download') == '1'
    if path.suffix == '.mov' and request.args.get('compatible') == '1':
        from recording_validation import media_identity
        from timeline_metadata import archive_stat

        try:
            identity = media_identity(archive_stat(path))
        except OSError:
            abort(404)

        def send(file):
            name = path.with_suffix('.mp4').name
            return video_response(file, db=db, user_id=user_id, camera_id=camera_id,
                                  download_name=name if attachment else None, inline_name=name)

        def convert():
            access = _access(db, user_id, camera_id)
            if access is None:
                abort(404)
            try:
                return state['exports'].playback.serve(path, camera_id, identity, access, visible, send)
            finally:
                db.close_media_access(access)

        return convert
    if not path.is_file():
        return lambda: network_response(state['nas'], path, user_id, camera_id, attachment)
    return video_response(path, db=db, user_id=user_id, camera_id=camera_id,
                          download_name=path.name if attachment else None)


def register(app):
    state = app.extensions["akealens"]
    settings, db, vault = state["settings"], state["db"], state["vault"]

    @app.get("/media/<int:camera_id>/<day>/<name>")
    @app.login_required
    def media(camera_id, day, name):
        with state['archive_lifecycle_lock']:
            result = media_locked(camera_id, day, name)
        return result() if callable(result) and not isinstance(result, Response) else result

    def media_locked(camera_id, day, name):
        from .recordings import deletion_rows, is_deleted
        camera = db.camera_for_user(app.current_user()['id'], camera_id,
                                    'export' if request.args.get('download') == '1' else 'archive')
        if camera is None or db.camera_deletion(camera_id):
            abort(404)
        if not DAY_RE.fullmatch(day) or not NAME_RE.fullmatch(name):
            abort(404)
        if request.args.get("s") is not None:
            abort(404)
        resolved = resolve(settings, db, vault, camera["user_id"])
        ctx = SimpleNamespace(data_dir=camera_data_dir(settings, camera), playlist_prefix=PREFIX)
        storage = build(resolved, settings, ctx, state["resolver"])
        path = storage.root / f"{storage.prefix} {day}" / name
        if path.parent.is_symlink() or path.is_symlink() or storage.root.is_symlink():
            abort(404)

        def visible():
            return app.current_user()['role'] == 'admin' or not is_deleted(deletion_rows(db, camera_id), path)

        if not visible():
            abort(404)
        if not path.is_file():
            from timeline_metadata import archive_exists
            if not archive_exists(path):
                abort(404)
        response = recording_response(state, path, app.current_user()['id'], camera_id, visible)
        monitor = state.get('integrity')
        if request.method == 'GET' and monitor and monitor.enabled:
            stream = monitor.streams.get(camera_id)
            if stream:
                stream.media_request = monitor.clock()
        return response


def network_response(manager, path, uid, cid, attachment=False):
    from .nas import download
    from werkzeug.exceptions import RequestedRangeNotSatisfiable
    access = _access(manager.db, uid, cid)
    if access is None:
        abort(404)
    chunks = None

    def cleanup():
        if chunks is not None:
            chunks.close()
        manager.db.close_media_access(access)

    try:
        cfg, job = manager.reader(path)
        size = job['size']
        partial = 'Range' in request.headers and request.method != 'HEAD'
        span = (0, size)
        if partial:
            span = request.range and request.range.range_for_length(size)
            if not span:
                raise RequestedRangeNotSatisfiable(length=size)
        start, end = span
        response = Response(status=206 if partial else 200, mimetype=media_type(path))
        if attachment:
            response.headers.set('Content-Disposition', 'attachment', filename=path.name)
        response.headers.update({'Accept-Ranges': 'bytes', 'Cache-Control': 'private, no-store',
                                 'Content-Length': str(end-start)})
        if partial:
            response.headers['Content-Range'] = f'bytes {start}-{end-1}/{size}'
        if request.method != 'HEAD':
            disconnected = request.environ.get('waitress.client_disconnected')

            def check():
                if not access.allowed() or (disconnected and disconnected()):
                    raise ConnectionAbortedError('cancelled')

            chunks = download(cfg, job['object'], size, start, end-start, check=check)
            first = next(chunks)

            def stream():
                if access.allowed():
                    yield first
                try:
                    for block in chunks:
                        if not access.allowed():
                            break
                        yield block
                except ConnectionAbortedError:
                    # Disconnected or revoked while waiting for a stalled reader.
                    return
            response.response = stream()
        response.call_on_close(cleanup)
        return response
    except BaseException as exc:
        cleanup()
        if isinstance(exc, (OSError, StopIteration)):
            abort(503)
        raise
