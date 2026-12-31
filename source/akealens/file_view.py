"""Short-lived, session-bound file lists. No client-supplied filesystem paths."""
from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import os
import secrets
import shutil
import sqlite3
import threading
import time
import weakref
from urllib.parse import quote
from zoneinfo import ZoneInfo

from flask import abort, jsonify, request, session, url_for
from werkzeug.exceptions import HTTPException

from recording_validation import media_identity
from timeline_index import connect_index, current_key, indexed_media, metadata_value
from timeline_metadata import archive_stat, read_metadata
from .cameras import camera_data_dir
from .federation_transport import FederationError
from .media import NAME_RE
from .recordings import deletion_rows, is_deleted, recording_actions, recording_identity
from .archive_time import archive_zone

PAGE = 40
BATCH = 16
SORT = {'new': 'start DESC,id DESC', 'old': 'start,id', 'large': 'bytes DESC,id DESC', 'small': 'bytes,id'}


def boundary(value, end, zone):
    if not value:
        return 1e12 if end else -1e12
    wall = datetime.fromisoformat(value)
    if wall.tzinfo or len(value) not in (10, 16):
        raise ValueError
    if end and len(value) == 10:
        wall += timedelta(days=1)
    stamps = [wall.replace(tzinfo=zone, fold=n).timestamp() for n in (0, 1)]
    valid = [s for s in stamps if datetime.fromtimestamp(s, zone).replace(tzinfo=None) == wall]
    return (max if end else min)(valid)


def stamp(seconds):
    return datetime.fromtimestamp(seconds, ZoneInfo(archive_zone())).strftime('%Y-%m-%d %H:%M:%S %z')


def signature(metadata):
    return sha256(metadata.encode()).digest()


def verify(index, files, expected, hidden, markers):
    """Called inside the existing mutation lock, before committing any markers."""
    if {k for _, _, k in files} != set(expected):
        abort(409)
    with closing(connect_index(index)) as cache:
        for _, path, key in files:
            row = expected[key]
            meta = read_metadata(path)
            identity = media_identity(archive_stat(path))
            if (not meta or current_key(path) != key or identity[0] != row['device']
                    or signature(metadata_value(meta)) != row['digest']
                    or meta.get('episode_id') != row['episode']
                    or hidden != is_deleted(markers, path, key)):
                abort(409)
            media = indexed_media(cache, key, identity, meta)
            if not media or not media.seconds:
                abort(409)


MIB = 1024**2
VIEW_LIMIT = 64*MIB
TOTAL_LIMIT = 192*MIB
allocations = {}
budget_lock = threading.Lock()


def spill_directory():
    # Mirror SQLite's Unix temporary-directory preference, including explicit
    # deployment overrides. SQLite still owns its anonymous, delete-on-close file.
    for candidate in (os.getenv('SQLITE_TMPDIR'), os.getenv('TMPDIR'), '/var/tmp', '/usr/tmp', '/tmp', '.'):
        if candidate and os.path.isdir(candidate) and os.access(candidate, os.W_OK | os.X_OK):
            return candidate
    abort(413)


def reserve(slot, size):
    with budget_lock:
        try:
            free = shutil.disk_usage(spill_directory()).free
        except OSError:
            abort(413)
        growth = max(0, size-allocations.get(slot, 0))
        if (size > VIEW_LIMIT or sum(allocations.values()) + growth > TOTAL_LIMIT
                or free < growth + max(4*MIB, size//2)):
            abort(413)
        allocations[slot] = size


def release(sql, slot):
    try:
        sql.close()
    finally:
        with budget_lock:
            allocations.pop(slot, None)


class Snapshot:
    def __init__(self, owner, hidden):
        self.owner = owner
        self.hidden = hidden
        self.lock = threading.Lock()
        self.expiry = time.monotonic() + 600
        self.ticket = None
        self.version = 0
        self.destinations = {}
        self.previous = None
        self.uncertain = None
        # Private temporary database, spills to disk and disappears on close.
        self.sql = sqlite3.connect('', check_same_thread=False)
        # Eviction may overlap another request holding this snapshot. Keep
        # its temporary database open until the final reference is gone.
        self.slot = object()
        weakref.finalize(self, release, self.sql, self.slot)
        reserve(self.slot, MIB)
        self.page_size = self.sql.execute('PRAGMA page_size').fetchone()[0]
        self.sql.execute(f'PRAGMA max_page_count={VIEW_LIMIT//self.page_size}')
        self.sql.row_factory = sqlite3.Row
        self.sql.executescript("""
          PRAGMA cache_size=-512;
          CREATE TABLE clips(id INTEGER PRIMARY KEY,cid INTEGER,key TEXT,device INTEGER,
             digest BLOB,start REAL,stop REAL,bytes INTEGER,episode TEXT,
             selected INTEGER DEFAULT 0,queued INTEGER DEFAULT 0);
          CREATE INDEX siblings ON clips(cid,episode);
          CREATE INDEX selection ON clips(selected);
          CREATE INDEX queue ON clips(queued);
        """)

    def preflight(self, extra=MIB):
        size = self.sql.execute('PRAGMA page_count').fetchone()[0]*self.page_size
        limit = min(VIEW_LIMIT, size+extra)
        reserve(self.slot, limit)
        self.sql.execute(f'PRAGMA max_page_count={limit//self.page_size}')

    def collect(self, db, settings, camera, lo, hi, storage, *, limit=None):
        cid = camera['id']
        index = camera_data_dir(settings, camera) / 'timeline-index.sqlite3'
        if not index.is_file() or db.camera_deletion(cid):
            return
        markers = deletion_rows(db, cid)
        with closing(connect_index(index)) as cache:
            cache.create_function('digest', 1, signature)
            cursor = cache.execute("""
              SELECT key,device,digest(metadata),start,end,episode
              FROM coverage_media JOIN export_media USING(key) JOIN durations USING(key)
              LEFT JOIN episode_parts p USING(key)
              WHERE start<? AND end>? AND value>0 AND metadata!='null'
                AND (episode IS NULL OR EXISTS
                  (SELECT 1 FROM episode_parts f WHERE f.episode=p.episode AND f.final=1))
            """, (hi, lo))
            while batch := cursor.fetchmany(512):
                rows = []
                for key, device, digest, start, stop, episode in batch:
                    name, _, size, _ = key.rsplit('|', 3)
                    if self.hidden != is_deleted(markers, name, key):
                        continue
                    path = Path(name)
                    day = path.parent.name[-10:]
                    try:
                        if date.fromisoformat(day).isoformat() != day:
                            continue
                    except ValueError:
                        continue
                    if (not NAME_RE.fullmatch(path.name) or path.parent != storage._folder(day)
                            or not 0 < start < stop < 253402214400 or int(size) <= 0):
                        continue
                    rows.append((cid, key, device, digest, start, stop, int(size), episode))
                self.preflight()
                self.sql.executemany("""INSERT INTO clips(cid,key,device,digest,start,stop,bytes,episode)
                                        VALUES(?,?,?,?,?,?,?,?)""", rows)
                if limit and self.sql.total_changes > limit:
                    return
                if self.sql.total_changes > 150000:
                    abort(413)

    def collect_remote(self, service, cid, camera, lo, hi):
        from .federation_recordings import DIGEST, target

        site, remote_id = camera["site"], camera["id"]
        peer, _, viewer = service.credentials(site, remote_id, "archive")
        try:
            data = service.fed.post(peer, remote_id, "recordings",
                                    dict(operation="files", source=site, viewer=viewer, lo=lo, hi=hi))
        except FederationError as exc:
            abort(exc.status)
        if data.get("large"):
            abort(413)
        if (data.get("name") != camera["name"] or data.get("cid") != remote_id
                or not isinstance(data.get("rows"), list) or len(data["rows"]) > REMOTE_LIMIT):
            abort(409)
        if service.credentials(site, remote_id, "archive")[2] != viewer:
            abort(403)
        self.destinations[cid] = (site, remote_id, viewer, camera["site_name"], camera["name"])
        seen = set()
        for offset in range(0, len(data["rows"]), 512):
            rows = []
            for row in data["rows"][offset:offset+512]:
                if not isinstance(row, dict):
                    abort(502)
                day, name, identity, episode = target(row)
                start, stop, size, digest = (row.get(k) for k in ("start", "stop", "size", "proof"))
                if (type(start) not in (int, float) or type(stop) not in (int, float)
                        or not 0 < start < stop < 253402214400 or start >= hi or stop <= lo
                        or type(size) is not int or not 0 < size < 2**63
                        or not isinstance(digest, str) or not DIGEST.fullmatch(digest)
                        or (day, name) in seen):
                    abort(502)
                seen.add((day, name))
                # An opaque digest replaces the local inode. Never interpret this key on disk.
                key = f"{day}/{name}|{identity}|{size}|0"
                rows.append((cid, key, 0, digest, start, stop, size, episode))
            self.preflight()
            self.sql.executemany("INSERT INTO clips(cid,key,device,digest,start,stop,bytes,episode) "
                                 "VALUES(?,?,?,?,?,?,?,?)", rows)
            if self.sql.total_changes > 150000:
                abort(413)

    def totals(self, column='selected'):
        return dict(self.sql.execute(f'SELECT count(*) AS count,coalesce(sum(bytes),0) AS bytes '
                                     f'FROM clips WHERE {column}=1').fetchone())

    def page(self, page, order, names, exportable, methods):
        if type(page) is not int or not 0 <= page <= 3750 or order not in tuple(SORT):
            abort(400)
        rows = []
        for row in self.sql.execute(f'SELECT * FROM clips ORDER BY {SORT[order]} LIMIT ? OFFSET ?',
                                    (PAGE, PAGE * page)):
            path = Path(row['key'].rsplit('|', 3)[0])
            day = date.fromisoformat(path.parent.name[-10:])
            cid = row['cid']
            rows.append(dict(id=row['id'], camera=names[cid], export=cid in exportable, actions=methods[cid],
                             name=path.name, size=row['bytes'],
                             start=stamp(row['start']), selected=bool(row['selected']),
                             url=f'/media/{cid}/{day}/{quote(path.name)}'))
            if cid in self.destinations:
                site, remote_id = self.destinations[cid][:2]
                rows[-1].update(site=site, url=url_for("federation_media", site=site, camera_id=remote_id,
                                                       day=day.isoformat(), name=path.name))
        # Intersect the permissions of the entire selection, including other
        # pages. Never split a mixed selection into different operations.
        selected = self.totals()
        common = set()
        if selected['count']:
            common = set.intersection(*(set(methods[cid]) for cid, in self.sql.execute(
                'SELECT DISTINCT cid FROM clips WHERE selected=1')))
        return dict(rows=rows, total=self.sql.execute('SELECT count(*) FROM clips').fetchone()[0],
                    page=page, limit=PAGE, version=self.version, actions=sorted(common), **selected)


    def select(self, body):
        ids = body.get('ids')
        value = body.get('value')
        if type(value) is not bool:
            abort(400)
        if ids == 'all':
            self.sql.execute('UPDATE clips SET selected=?', (value,))
        elif isinstance(ids, list) and len(ids) <= PAGE and all(type(i) is int and 0<i<=150000 for i in ids):
            self.sql.executemany('UPDATE clips SET selected=? WHERE id=?', [(value, i) for i in ids])
        else:
            abort(400)
        self.version += 1
        self.ticket = None

    def prepare(self, body, names, methods):
        action = body.get('action')
        if action not in (('restore' if self.hidden else 'delete'), 'purge'):
            abort(400)
        self.ticket = None
        self.sql.execute('UPDATE clips SET queued=0 WHERE queued=1')
        if 'id' in body:
            if type(body['id']) is not int:
                abort(400)
            self.sql.execute('UPDATE clips SET queued=1 WHERE id=?', (body['id'],))
        else:
            self.sql.execute('UPDATE clips SET queued=1 WHERE selected=1')
        # Whole episodes only. Never pull in any candidate outside this snapshot.
        self.sql.execute("""UPDATE clips SET queued=1 WHERE (cid,episode) IN
            (SELECT cid,episode FROM clips WHERE queued=1 AND episode IS NOT NULL)""")
        summary = self.totals('queued')
        if not summary['count']:
            abort(400)
        scope = []
        for cid, start, stop, n in self.sql.execute(
                'SELECT cid,min(start),max(stop),count(*) FROM clips WHERE queued=1 GROUP BY cid'):
            if action not in methods[cid]:
                abort(403)
            scope.append(dict(camera=names[cid], start=stamp(start), end=stamp(stop), count=n,
                              site=self.destinations[cid][0] if cid in self.destinations else None))
        self.ticket = secrets.token_urlsafe()
        self.action = action
        self.previous = self.uncertain = None
        self.results = dict(done=0, skipped=0, failed=0, unknown=0)
        return jsonify(ticket=self.ticket, scope=scope, **summary)

    def reconcile(self, body, service):
        if not self.previous or body.get("ticket") != self.previous or body.get("action") != self.action:
            abort(409)
        if self.uncertain:
            args, raw = self.uncertain
            try:
                result = service.request(*args, dict(raw, status=True))
            except (FederationError, HTTPException):
                pass
            else:
                if not result["unknown"]:
                    self.uncertain = None
                    self.results["unknown"] = 0
                    for key in ("done", "failed"):
                        self.results[key] += result[key]
        return jsonify(ticket=self.ticket, **self.results), 202 if self.uncertain else 200

    def execute_remote(self, service, group, path):
        from .federation_recordings import selection

        first = group[0]
        site, remote_id, viewer, site_name, camera_name = self.destinations[first["cid"]]
        args = site, remote_id, path.parent.name, path.name
        item = dict(episode=first["episode"], identity=first["key"].rsplit("|", 3)[1])
        try:
            peer, camera, current = service.credentials(site, remote_id, self.action)
            if (current, peer["name"], camera["name"]) != (viewer, site_name, camera_name):
                abort(403)
            scope = service.request(*args, dict(item, action="scope"), proof=selection(r["digest"] for r in group))
            if scope["count"] != len(group) or self.action not in scope["actions"]:
                abort(409)
            raw = dict(item, action=self.action, confirm=True, permanent=self.action == "purge",
                       scope_token=scope["token"])
            result = service.request(*args, raw)
        except FederationError as error:
            # No command is sent when the source refuses a preview.
            key = "skipped" if error.status in (403, 404, 409) else "failed"
            self.results[key] += len(group)
            return
        for key in ("done", "failed", "unknown"):
            self.results[key] += result[key]
        if result["unknown"]:
            self.uncertain = args, raw
            self.results["skipped"] += self.totals("queued")["count"]
            self.sql.execute("UPDATE clips SET queued=0 WHERE queued=1")

    def execute(self, body, apply, service):
        if (not self.ticket or body.get('ticket') != self.ticket or body.get('confirm') is not True
                or body.get('action') != self.action or
                (self.action == 'purge' and body.get('permanent') is not True)):
            abort(409)
        self.previous, self.ticket = self.ticket, None
        for _ in range(BATCH):
            row = self.sql.execute('SELECT * FROM clips WHERE queued=1 LIMIT 1').fetchone()
            if not row:
                break
            cid, episode = row['cid'], row['episode']
            group = [row]
            if episode:
                group = self.sql.execute('SELECT * FROM clips WHERE queued=1 AND cid=? AND episode=? LIMIT 257',
                                         (cid, episode)).fetchall()
            self.sql.executemany('UPDATE clips SET queued=0 WHERE id=?', [(r['id'],) for r in group])
            if len(group) > 256:
                self.results['skipped'] += len(group)
                continue
            path = Path(row['key'].rsplit('|', 3)[0])
            raw = dict(action=self.action, confirm=True, episode=episode, identity=recording_identity(path, row['key']))
            try:
                if cid in self.destinations:
                    self.execute_remote(service, group, path)
                    break  # at most one pair of network requests per browser step
                response = apply(cid, path.parent.name[-10:], path.name, raw, {r['key']: r for r in group}, self.hidden)
                if isinstance(response, tuple):
                    complete = response[0].get_json().get('completed', 0)
                    self.results['done'] += complete
                    self.results['failed'] += len(group)-complete
                else:
                    self.results['done'] += len(group)
            except HTTPException:
                self.results['skipped'] += len(group)
                if cid in self.destinations:
                    break
            if len(group) > 1:
                break
        if self.sql.execute('SELECT 1 FROM clips WHERE queued=1').fetchone():
            self.ticket = secrets.token_urlsafe()
        return jsonify(ticket=self.ticket, **self.results), 202 if self.uncertain else 200


REMOTE_LIMIT = 10000


def collect_local(snap, state, camera, lo, hi, *, limit=None):
    from types import SimpleNamespace
    from .storage import build, resolve
    db, settings = state['db'], state['settings']
    storage = build(resolve(settings, db, state['vault'], camera['user_id']), settings,
                    SimpleNamespace(data_dir=camera_data_dir(settings, camera), playlist_prefix='Tapo'))
    snap.collect(db, settings, camera, lo, hi, storage, limit=limit)


def shared_files(state, cid, data):
    """Return bounded, indexed, visible rows only. No absolute keys or hidden media."""
    from .federation_recordings import proof
    lo, hi = data.get("lo"), data.get("hi")
    if type(lo) not in (int, float) or type(hi) not in (int, float) or not -1e12 <= lo < hi <= 1e12:
        abort(400)
    camera = state["db"].camera_by_id(cid)
    if not camera:
        abort(404)
    snap = Snapshot(None, False)
    collect_local(snap, state, camera, lo, hi, limit=REMOTE_LIMIT)
    if snap.sql.execute("SELECT count(*) FROM clips").fetchone()[0] > REMOTE_LIMIT:
        return {"large": True}
    rows = []
    for row in snap.sql.execute("SELECT * FROM clips"):
        path = Path(row["key"].rsplit("|", 3)[0])
        identity = recording_identity(path, row["key"])
        rows.append(dict(day=path.parent.name[-10:], name=path.name, identity=identity,
                         start=row["start"], stop=row["stop"], size=row["bytes"], episode=row["episode"],
                         proof=proof(identity, row["device"], row["digest"])))
    return dict(name=camera["name"], cid=cid, rows=rows)


def register_files(app, apply):
    state = app.extensions['akealens']
    db = state['db']
    sessions = {}
    guard = threading.Lock()

    @app.post('/api/files')
    @app.login_required
    def files_api():
        try:
            return file_request()
        except sqlite3.OperationalError as err:
            if getattr(err, 'sqlite_errorcode', None) == sqlite3.SQLITE_FULL:
                abort(413)
            raise

    def schedule_expiry():
        if sessions:
            deadline = min(entry.expiry for entry in sessions.values())
            timer = threading.Timer(max(.1, deadline-time.monotonic()), expire)
            timer.daemon = True
            timer.start()

    def expire():
        with guard:
            for key, entry in list(sessions.items()):
                if entry.expiry <= time.monotonic():
                    sessions.pop(key)
            schedule_expiry()

    def file_request():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400)
        user = app.current_user()
        cameras = db.cameras_for_user(user['id'], 'archive')
        names = {c['id']: c['name'] for c in cameras}
        exportable = {c['id'] for c in cameras if 'export' in c['grants']}
        # Bind previews and continuation tickets to the rights already loaded
        # by cameras_for_user. A permission edit invalidates stale selections.
        owner = (user['id'], user['role'], session['sid'],
                 [(c['id'], c['name'], c['grants']) for c in cameras])
        op, key = body.get('op'), body.get('key')
        fed = state["federation"]
        if op == 'open':
            camera = body.get('camera')
            remote = []
            if isinstance(camera, str):
                if body.get("hidden") is True:
                    abort(403)
                with fed.lock:
                    visible = fed.inventory(user["id"])
                    if camera == "all" and any(fed.connection_status(site) != "Online"
                                               for site in fed._visible_sites(user)):
                        abort(503)
                remote = [c for c in visible if c.get("files") and "archive" in c["grants"]
                          and camera in ("all", f"{c['site']}.{c['id']}")]
                if not remote:
                    abort(404)
            elif camera is not None and (type(camera) is not int or camera not in names):
                abort(404)
            hidden = body.get('hidden') is True
            if hidden and user['role'] != 'admin':
                abort(403)
            try:
                zone = ZoneInfo(archive_zone())
                lo, hi = [boundary(body.get(k), k == 'end', zone) for k in ('start','end')]
                if lo >= hi:
                    abort(400)
            except (ValueError, TypeError, OverflowError):
                abort(400)
            key = secrets.token_urlsafe()
            snap = Snapshot(owner, hidden)
            with snap.sql:
                for cid in sorted(names):
                    if camera in (None, cid, "all"):
                        current = db.camera_for_user(user['id'], cid, 'archive')
                        if not current:
                            abort(403)
                        collect_local(snap, state, current, lo, hi)
                for slot, row in enumerate(remote, 1):
                    snap.collect_remote(fed.recordings, -slot, row, lo, hi)
                # Reserve space before both index builds. SQLite also enforces
                # the per-view high-water mark while statements are running.
                snap.preflight(4*MIB + snap.sql.total_changes*64)
                snap.sql.executescript('CREATE INDEX dates ON clips(start,id); CREATE INDEX sizes ON clips(bytes,id);')
                snap.preflight()
            with guard:
                if len(sessions) >= 12:
                    sessions.pop(next(iter(sessions)))
                sessions[key] = snap
                if len(sessions) == 1:
                    schedule_expiry()
        else:
            with guard:
                snap = sessions.get(key) if isinstance(key, str) else None
            if not snap or snap.owner != owner or snap.expiry < time.monotonic():
                abort(409)
        with snap.lock, snap.sql:
            methods = {c['id']: recording_actions(c['grants'], user['role'], snap.hidden) for c in cameras}
            for slot, (site, remote_id, viewer, site_name, camera_name) in snap.destinations.items():
                if op in ("execute", "status"):
                    # Recheck in the operation itself, preserving earlier batch counts.
                    continue
                peer, cam, current = fed.recordings.credentials(site, remote_id, "archive")
                if (current, peer["name"], cam["name"]) != (viewer, site_name, camera_name):
                    abort(403)
                grants = fed._grants(user, peer, cam)
                names[slot] = peer["name"] + " · " + cam["name"]
                methods[slot] = recording_actions(grants, "user", False)
                if "export" in grants:
                    exportable.add(slot)
            if op != 'open' and snap.version != body.get('version'):
                abort(409)
            if op in ('select', 'prepare', 'execute'):
                snap.preflight()
            if op == 'select':
                snap.select(body)
            elif op == 'prepare':
                return snap.prepare(body, names, methods)
            elif op == 'execute':
                return snap.execute(body, apply, fed.recordings)
            elif op == 'status':
                return snap.reconcile(body, fed.recordings)
            elif op == 'cancel':
                snap.ticket = None
            elif op not in ('open','page'):
                abort(400)
            return jsonify(key=key, **snap.page(body.get('page',0), body.get('sort','new'), names, exportable, methods))
