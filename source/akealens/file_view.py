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

from flask import abort, jsonify, request, session
from werkzeug.exceptions import HTTPException

from recording_validation import media_identity
from timeline_index import connect_index, current_key, indexed_media, metadata_value
from timeline_metadata import archive_stat, read_metadata
from .cameras import camera_data_dir
from .media import NAME_RE
from .recordings import deletion_rows, is_deleted, recording_actions, recording_identity
from .timeline import archive_zone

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

    def collect(self, db, settings, camera, lo, hi, storage):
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
            scope.append(dict(camera=names[cid], start=stamp(start), end=stamp(stop), count=n))
        self.ticket = secrets.token_urlsafe()
        self.action = action
        self.results = dict(done=0, skipped=0, failed=0)
        return jsonify(ticket=self.ticket, scope=scope, **summary)

    def execute(self, body, apply):
        if (not self.ticket or body.get('ticket') != self.ticket or body.get('confirm') is not True
                or body.get('action') != self.action or
                (self.action == 'purge' and body.get('permanent') is not True)):
            abort(409)
        self.ticket = None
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
                response = apply(cid, path.parent.name[-10:], path.name, raw, {r['key']: r for r in group}, self.hidden)
                if isinstance(response, tuple):
                    complete = response[0].get_json().get('completed', 0)
                    self.results['done'] += complete
                    self.results['failed'] += len(group)-complete
                else:
                    self.results['done'] += len(group)
            except HTTPException:
                self.results['skipped'] += len(group)
            if len(group) > 1:
                break
        if self.sql.execute('SELECT 1 FROM clips WHERE queued=1').fetchone():
            self.ticket = secrets.token_urlsafe()
        return jsonify(ticket=self.ticket, **self.results)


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
        if op == 'open':
            camera = body.get('camera')
            if camera is not None and (type(camera) is not int or camera not in names):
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
                    if camera in (None, cid):
                        current = db.camera_for_user(user['id'], cid, 'archive')
                        if not current:
                            abort(403)
                        from types import SimpleNamespace
                        from .storage import build, resolve
                        settings = state['settings']
                        storage = build(resolve(settings, db, state['vault'], current['user_id']), settings,
                                        SimpleNamespace(data_dir=camera_data_dir(settings, current), playlist_prefix='Tapo'))
                        snap.collect(db, settings, current, lo, hi, storage)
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
            if op != 'open' and snap.version != body.get('version'):
                abort(409)
            if op in ('select', 'prepare', 'execute'):
                snap.preflight()
            if op == 'select':
                snap.select(body)
            elif op == 'prepare':
                return snap.prepare(body, names, methods)
            elif op == 'execute':
                return snap.execute(body, apply)
            elif op == 'cancel':
                snap.ticket = None
            elif op not in ('open','page'):
                abort(400)
            return jsonify(key=key, **snap.page(body.get('page',0), body.get('sort','new'), names, exportable, methods))
