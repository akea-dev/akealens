"""Role-based archive mutations; pending/recorder files are never touched."""
import hashlib
from pathlib import Path
import logging
import os
import re
import sqlite3
from contextlib import closing
import time
from datetime import date
from types import SimpleNamespace

from flask import abort, jsonify, request
from akealens_storage.base import ARCHIVE_NAME_SLOTS, PENDING_NAME, sidecar_name
from timeline_index import connect_index, current_key, discard_media
from timeline_metadata import archive_exists, file_key, metadata_path, read_metadata
from .cameras import camera_data_dir
from .storage import build, resolve
from .integrity import mark_removal, restore_removal

log = logging.getLogger('akealens.archive')


def recording_actions(grants, role, hidden):
    if 'archive' not in grants:
        return ()
    if hidden:
        return ('restore', 'purge') if role == 'admin' else ()
    return tuple(action for action in ('delete', 'purge') if action in grants)


def recording_identity(path, key=None):
    return hashlib.sha256((key if key is not None else file_key(path)).encode()).hexdigest()


def deletion_rows(db, cid):
    return {row['path']: row for row in db._all(
        'SELECT * FROM recording_deletions WHERE camera_id=?', (cid,))}


def deletion_identity(path, key):
    # Keep the exact selection fingerprint. Size also survives file-level
    # restores where the inode and modification time can both change.
    return f"v2:{key.rsplit('|', 3)[2]}:{recording_identity(path, key)}"


def is_deleted(rows, path, key=None):
    row = rows.get(str(path))
    if not row:
        return False
    # Do not grant access on ambiguous identity changes. Pre-12 markers
    # contain only an opaque digest. A different length proves replacement
    # for new markers. This visibility rule never authorizes a mutation.
    marker = row['identity']
    if not marker.startswith('v2:'):
        return True
    key = key or file_key(path)
    return marker.split(':', 2)[1] == key.rsplit('|', 3)[2]


def prune_markers(db, cid, storage, now):
    """Expire orphan markers only after repeated absence on an available archive.
    Rotation clears exact markers immediately; a temporary mount outage must not
    resurrect deleted clips. Camera deletion cascades.
    """
    if not storage.root.is_dir() or storage.root.is_symlink():
        return
    for row in deletion_rows(db, cid).values():
        path = Path(row['path'])
        if path.parent.parent != storage.root:
            continue
        try:
            missing = not archive_exists(path) or not is_deleted({str(path): row}, path)
        except OSError:
            continue
        if not missing and row['missing_since'] is not None:
            db._run('UPDATE recording_deletions SET missing_since=NULL WHERE camera_id=? AND path=?',
                    (cid, str(path)))
        elif missing and row['missing_since'] is None:
            db._run('UPDATE recording_deletions SET missing_since=? WHERE camera_id=? AND path=?',
                    (now, cid, str(path)))
        elif missing and now - row['missing_since'] > 30*86400:
            db._run('DELETE FROM recording_deletions WHERE camera_id=? AND path=? AND identity=?',
                    (cid, str(path), row['identity']))


def episode_files(index, storage, episode, limit=None):
    """Resolve index hints against this camera's current archive under the lifecycle lock."""
    from .media import NAME_RE
    with closing(connect_index(index)) as cache:
        cursor = cache.execute(
            'SELECT key,part,final FROM episode_parts WHERE episode=? ORDER BY part', (episode,))
        last = None
        count = 0
        for key, part, final in cursor:
            path = Path(key.rsplit('|', 3)[0])
            day = path.parent.name[-10:]
            if (not NAME_RE.fullmatch(path.name) or date.fromisoformat(day).isoformat() != day
                    or path.parent != storage._folder(day)):
                raise ValueError('stale path')
            actual = current_key(path)
            if actual != key:
                # A restored archive may still have a second hint for the old inode.
                # Require the exact same part at this path under its current key.
                if cache.execute('SELECT 1 FROM episode_parts WHERE key=? AND episode=? AND part=? AND final=?',
                                 (actual, episode, part, final)).fetchone():
                    continue
                raise ValueError('stale path')
            count += 1
            if limit and count > limit:
                raise ValueError('too many files')
            metadata = read_metadata(path)
            if (not metadata or metadata.get('episode_id') != episode or metadata['part'] != part
                    or metadata['final'] != bool(final) or (last and (last[1] or last[0]+1 != part))):
                raise ValueError('incomplete episode')
            last = part, final
            yield day, path, key
        if not last or not last[1]:
            raise ValueError('episode still open')


def _has_pending_source(events, files):
    """Check every possible publication name, even if a crash lost the binding or sidecar."""
    days = {}
    for day, path, _ in files:
        match = re.fullmatch(
            r'Tapo \d{4}-\d{2}-\d{2} event (\d{2}-\d{2}-\d{2})(?:_(\d{1,18}))?\.(mp4|mov)', path.name)
        if match:
            clock, stamp, ext = match.groups()
            stamps = days.setdefault(day, {}).setdefault((clock.replace('-', ''), ext), set())
            stamps.add(int(stamp) if stamp else None)
    # One directory pass per affected day, without probing each possible offset.
    for day, targets in days.items():
        try:
            entries = os.scandir(events / day.replace('-', ''))
        except FileNotFoundError:
            continue
        with entries:
            for entry in entries:
                match = PENDING_NAME.fullmatch(entry.name)
                if not match:
                    continue
                clock, stamp, ext = match.groups()
                stamps = targets.get((clock, ext), ())
                if stamp is None:
                    if None in stamps:
                        return True
                else:
                    origin = int(stamp)
                    if any(n is not None and 0 <= n - origin < ARCHIVE_NAME_SLOTS for n in stamps):
                        return True
    return False


def action_scope(camera, index, files, settings):
    """Resolve the entire episode even when playback only shows part of a day."""
    from datetime import datetime
    from .timeline import _intervals
    from .runtime_settings import env_default

    pre = max(0, int(getattr(settings, 'legacy_pre_seconds', env_default('motion_pre_seconds'))))
    bounds = []
    with closing(connect_index(index)) as cache:
        for day, path, key in files:
            row = cache.execute('SELECT value FROM durations WHERE key=?', (key,)).fetchone()
            meta = read_metadata(path)
            ranges = _intervals(path, day, row[0], pre, meta) if row and row[0] else []
            if not ranges:
                bounds.append(None)
                continue
            bounds.append((min(r[0] for r in ranges), max(r[0]+r[1] for r in ranges),
                           any(r[3] for r in ranges)))
    token = hashlib.sha256(repr(([key for _, _, key in files], bounds)).encode()).hexdigest()
    result = dict(camera=camera['name'], count=len(files), token=token, title=files[0][1].name)
    if all(bounds):
        def stamp(t):
            return datetime.fromtimestamp(t).astimezone().isoformat(sep=' ', timespec='seconds')
        result.update(start=stamp(min(r[0] for r in bounds)), end=stamp(max(r[1] for r in bounds)),
                      approximate=any(r[2] for r in bounds))
    return result


def register(app):
    from .media import NAME_RE
    state = app.extensions['akealens']
    db, settings, vault = state['db'], state['settings'], state['vault']

    @app.post('/api/recordings/<int:camera_id>/<day>/<name>')
    @app.login_required
    def recording_action(camera_id, day, name):
        return apply_action(camera_id, day, name, request.get_json(silent=True))

    def apply_action(camera_id, day, name, raw, expected=None, hidden=False, *, remote=None):
        completed = 0
        if not isinstance(raw, dict):
            abort(400)
        action = raw.get('action')
        if action != 'scope' and (action not in ('delete', 'restore', 'purge') or raw.get('confirm') is not True):
            abort(400)
        try:
            if date.fromisoformat(day).isoformat() != day or not NAME_RE.fullmatch(name):
                abort(404)
        except ValueError:
            abort(404)
        with state['archive_lifecycle_lock']:
            user = remote.viewer() if remote else app.current_user(refresh=True)
            if not user or (action == 'restore' and user['role'] != 'admin'):
                abort(403)
            if remote:
                camera = db.camera_by_id(camera_id)
                if camera:
                    camera['grants'] = remote.methods()
            else:
                camera = db.camera_for_user(user['id'], camera_id, 'archive')
            if not camera or db.camera_deletion(camera_id):
                abort(404)
            methods = recording_actions(camera['grants'], user['role'], False)
            if not methods or (action in ('delete', 'purge') and action not in methods):
                abort(403)
            storage = build(resolve(settings, db, vault, camera['user_id']), settings,
                            SimpleNamespace(data_dir=camera_data_dir(settings, camera), playlist_prefix='Tapo'))
            path = storage._folder(day) / name
            try:
                if storage.root.is_symlink() or path.parent.is_symlink() or path.is_symlink() or not archive_exists(path):
                    abort(404)
                key = file_key(path)
                identity = recording_identity(path, key)
                if raw.get('identity') != identity:
                    abort(409)  # stale browser selection or replaced file
                metadata = read_metadata(path) or {}
                episode = metadata.get('episode_id')
                index = camera_data_dir(settings, camera) / 'timeline-index.sqlite3'
                if remote and raw.get('episode') != episode:
                    abort(409)
                if episode:
                    if raw.get('episode') != episode:
                        abort(409)
                    files = list(episode_files(index, storage, episode, 256 if expected is not None else 10000))
                    if (day, path, key) not in files:
                        abort(409)
                else:
                    files = [(day, path, key)]
                markers = deletion_rows(db, camera_id)
                # A previous identity is not a license to purge hidden footage.
                if user['role'] != 'admin' and any(is_deleted(markers, p, k) for _, p, k in files):
                    abort(404)
                if action == 'scope' or 'scope_token' in raw:
                    scope = action_scope(camera, index, files, settings)
                    if action == 'scope':
                        if remote:
                            remote.validate(files, index)
                        scope['actions'] = recording_actions(camera['grants'], user['role'],
                                                             is_deleted(markers, path, key))
                        return jsonify(scope)
                    if raw['scope_token'] != scope['token']:
                        abort(409)
                if expected is not None:
                    if any(side.is_symlink() for _, target, _ in files for side in
                           (metadata_path(target), target.with_name(sidecar_name(target.name)))):
                        abort(409)
                    from .file_view import verify
                    verify(index, files, expected, hidden, markers)
                for day, path, key in files:
                    if is_deleted(markers, path, key) != (action == 'restore') and action != 'purge':
                        abort(409)
                if (action != 'restore' or expected is not None) and _has_pending_source(
                        camera_data_dir(settings, camera) / 'events', files):
                    return jsonify(error='recording_action_failed'), 409
                if remote:
                    # Recheck the signed selection after the pending-directory scan.
                    remote.validate(files, index)
                # Commit visibility for the entire selection before irreversible I/O.
                with db._lock, db._conn:
                    # A session can be revoked while reading episode metadata.
                    # Check it before the commit, under the same lock as role writes.
                    actor = remote.viewer() if remote else app.current_user(refresh=True)
                    if not actor or actor['id'] != user['id'] or actor['role'] != user['role']:
                        abort(403)
                    if remote:
                        remote.authorize_commit(action)
                    elif action != 'restore' and action not in db.rights(actor['role'], camera_id):
                        abort(403)
                    for _, path, key in files:
                        identity = deletion_identity(path, key)
                        if action == 'restore':
                            db._conn.execute('DELETE FROM recording_deletions WHERE camera_id=? AND path=? AND identity=?',
                                             (camera_id, str(path), markers[str(path)]['identity']))
                        else:
                            db._conn.execute("""INSERT INTO recording_deletions
                                (camera_id,path,identity,deleted_at,deleted_by) VALUES (?,?,?,?,?)
                                ON CONFLICT(camera_id,path) DO UPDATE SET identity=excluded.identity,
                                deleted_at=excluded.deleted_at,deleted_by=excluded.deleted_by,missing_since=NULL
                                WHERE recording_deletions.identity!=excluded.identity""",
                                (camera_id, str(path), identity, time.time(), user['id']))
                state['invalidate_archive'](camera_id)
                state['exports'].invalidate(camera_id)
                for day, path, key in files:
                    name = path.name
                    identity = recording_identity(path, key)
                    if state['integrity'].enabled:
                        if action == 'restore':
                            restore_removal(db, camera_id, day, name)
                        else:
                            mark_removal(db, camera_id, day, name, read_metadata(path))
                    if action == 'purge':
                        # Only the selected finalized video and its exact sidecars.
                        # Unlink sidecars first so an I/O failure remains retryable.
                        for sidecar in (path.with_name(sidecar_name(name)), metadata_path(path)):
                            if sidecar.is_symlink():
                                raise OSError('unexpected sidecar symlink')
                            sidecar.unlink(missing_ok=True)
                        if recording_identity(path) != identity:
                            abort(409)
                        if state.get('nas') and state['nas'].row(path):
                            state['nas'].purge(path)
                        path.unlink(missing_ok=True)
                        # Duration and preview caches are rebuildable. Explicitly
                        # discard matching entries without touching other videos.
                        index = camera_data_dir(settings, camera) / 'timeline-index.sqlite3'
                        try:
                            discard_media(index, [key])
                        except (OSError, sqlite3.Error):
                            log.warning('Could not prune optional recording index for camera %s', camera_id)
                        db._run('DELETE FROM recording_deletions WHERE camera_id=? AND path=? AND identity=?',
                                (camera_id, str(path), deletion_identity(path, key)))
                        try:
                            path.parent.rmdir()
                        except OSError:
                            pass
                    completed += 1
                    actor_label = remote.audit if remote else f'account {user["id"]}'
                    db.add_event(camera_id, 'recording_' + action, f'{actor_label}: {day}/{name}')
            except (OSError, ValueError, sqlite3.Error):
                log.warning('Recording %s failed for camera %s: %s', action, camera_id, name)
                return jsonify(error='recording_action_failed', completed=completed), 409
            return jsonify(ok=True)

    state["apply_recording"] = apply_action
    from .file_view import register_files
    register_files(app, apply_action)
