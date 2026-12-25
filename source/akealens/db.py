"""SQLite storage for the multi-account mode.

Secrets are stored only in `*_enc` columns: the callers encrypt with `Vault` before they get here.
Cameras are installation-wide. The historical cameras.user_id is only an immutable archive namespace.
"""
import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA_VERSION = 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    origin TEXT NOT NULL,
    username TEXT NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL,
    password_hash TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    deactivated_at REAL,
    created_at REAL NOT NULL,
    UNIQUE (origin, username)
);
CREATE TABLE IF NOT EXISTS cameras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL, -- legacy archive namespace, NOT an account owner
    name TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    onvif_port INTEGER NOT NULL,
    stream TEXT NOT NULL,
    username_enc TEXT NOT NULL,
    password_enc TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new',
    last_seen REAL,
    last_motion REAL,
    last_upload REAL,
    last_error TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS camera_deletions (
    camera_id INTEGER PRIMARY KEY REFERENCES cameras(id) ON DELETE CASCADE,
    archive_root TEXT NOT NULL,
    phase TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS user_camera_exclusions (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    PRIMARY KEY(user_id, camera_id)
);
CREATE INDEX IF NOT EXISTS idx_user_camera_exclusions_camera ON user_camera_exclusions(camera_id);
CREATE TABLE IF NOT EXISTS recording_deletions (
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    identity TEXT NOT NULL,
    deleted_at REAL NOT NULL,
    deleted_by INTEGER NOT NULL,
    missing_since REAL,
    PRIMARY KEY(camera_id, path)
);
CREATE INDEX IF NOT EXISTS recording_deletions_path ON recording_deletions(path);
CREATE TABLE IF NOT EXISTS camera_checks (
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    tested_at REAL NOT NULL,
    ok INTEGER NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY(camera_id, kind)
);
CREATE TABLE IF NOT EXISTS camera_talk (
    camera_id INTEGER PRIMARY KEY REFERENCES cameras(id) ON DELETE CASCADE,
    secret_enc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tapo_auth_state (
    host TEXT PRIMARY KEY,
    error TEXT NOT NULL,
    retry_at REAL NOT NULL,
    device_delay INTEGER NOT NULL,
    failures INTEGER NOT NULL,
    requires_manual INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS camera_credential_defaults (
    kind TEXT PRIMARY KEY CHECK(kind IN ('local', 'tapo')),
    username_enc TEXT,
    password_enc TEXT NOT NULL
);
-- Legacy migration input only. Preserve existing data for rollback and upgrades.
CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    local_keep_days INTEGER,
    local_quota_gb REAL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_camera_ts ON events(camera_id, ts DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS account_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    language TEXT, theme TEXT, camera_id INTEGER, quality TEXT, zoom TEXT
);
CREATE TABLE IF NOT EXISTS login_sessions (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    auth_version TEXT NOT NULL,
    created REAL NOT NULL,
    last_seen REAL NOT NULL,
    expires REAL NOT NULL,
    persistent INTEGER NOT NULL,
    device TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_sessions_user ON login_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_login_sessions_expiry ON login_sessions(expires);
CREATE TABLE IF NOT EXISTS system_health_events (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, component TEXT NOT NULL,
    camera INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, duration REAL
);
CREATE INDEX IF NOT EXISTS system_health_at ON system_health_events(at);

CREATE TABLE IF NOT EXISTS detection_windows (
    id INTEGER PRIMARY KEY AUTOINCREMENT, camera INTEGER NOT NULL,
    start REAL NOT NULL, end REAL NOT NULL, active TEXT NOT NULL, last_at REAL NOT NULL,
    segment REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending', reason TEXT,
    end_reason TEXT, availability TEXT NOT NULL DEFAULT 'unknown', evidence TEXT,
    checked REAL, recovered REAL, last_verdict TEXT, next_check REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS detection_windows_camera ON detection_windows(camera, id);
CREATE INDEX IF NOT EXISTS detection_windows_due ON detection_windows(next_check, id);
CREATE INDEX IF NOT EXISTS detection_windows_end ON detection_windows(end);
CREATE TABLE IF NOT EXISTS detection_motion_state (
    camera INTEGER PRIMARY KEY REFERENCES cameras(id) ON DELETE CASCADE,
    state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS detection_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, camera INTEGER NOT NULL, received REAL NOT NULL,
    camera_at REAL, -- Legacy audit evidence. New events record only their local receipt.
    topic TEXT NOT NULL, event_type TEXT NOT NULL, state INTEGER,
    kind TEXT NOT NULL, policy TEXT NOT NULL,
    window INTEGER REFERENCES detection_windows(id) ON DELETE SET NULL, reason TEXT
);
CREATE INDEX IF NOT EXISTS detection_events_received ON detection_events(received);
CREATE INDEX IF NOT EXISTS detection_events_camera_received ON detection_events(camera,received);
CREATE TABLE IF NOT EXISTS integrity_acknowledgements (
    signature TEXT PRIMARY KEY, acknowledged REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS detection_audit_gaps (
    camera INTEGER NOT NULL, start REAL NOT NULL, end REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS detection_gaps_camera ON detection_audit_gaps(camera, end);
CREATE TABLE IF NOT EXISTS recording_removals (
    camera INTEGER NOT NULL, reference TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
    removed_at REAL NOT NULL, PRIMARY KEY(camera, reference)
);
CREATE INDEX IF NOT EXISTS recording_removals_camera_end ON recording_removals(camera, end);

CREATE TABLE IF NOT EXISTS stream_observations (
    id INTEGER PRIMARY KEY, camera INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    at REAL NOT NULL, stage TEXT NOT NULL, duration REAL, delta INTEGER, segments INTEGER NOT NULL,
    selected INTEGER, output INTEGER, sampled REAL, free INTEGER, backlog INTEGER, temperature REAL
);
CREATE TABLE IF NOT EXISTS integrity_periods (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL NOT NULL,
    ended REAL, observed REAL NOT NULL, kind TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nas_jobs (
    path TEXT PRIMARY KEY, camera INTEGER NOT NULL, day TEXT NOT NULL, identity TEXT NOT NULL,
    object TEXT UNIQUE NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL,
    checksum TEXT, attempts INTEGER DEFAULT 0, retry REAL DEFAULT 0, error TEXT, synced REAL);
CREATE INDEX IF NOT EXISTS nas_due ON nas_jobs(status,day,path);
CREATE TABLE IF NOT EXISTS application_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
"""

# the only camera columns set_camera_status may write: it never builds SQL from caller-supplied names
CAMERA_FIELDS = {"name", "host", "port", "onvif_port", "stream", "username_enc", "password_enc", "enabled",
                 "status", "last_seen", "last_motion", "last_upload", "last_error", "ptz_inverted", "inherit_local"}



@dataclass(eq=False)
class MediaAccess:
    user_id: int
    camera_id: int
    session_id: str
    expires: float
    cancelled: threading.Event = field(default_factory=threading.Event)

    def allowed(self):
        return not self.cancelled.is_set() and time.time() < self.expires


class Database:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.RLock()
        self._media_access = set()
        self._hls_grants = {}

    # ----- plumbing -----

    def _run(self, sql, params=()):
        with self._lock:
            cursor = self._conn.execute(sql, params)
            self._conn.commit()
            return cursor

    def _one(self, sql, params=()):
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def _all(self, sql, params=()):
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def migrate(self):
        with self._lock:
            conn = self._conn
            old = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='cameras'").fetchone()
            if old and any(r[2] == 'users' for r in conn.execute('PRAGMA foreign_key_list(cameras)')):
                # Preserve IDs, encrypted credentials, archive paths and all child rows.
                if self.path != ':memory:':
                    backup_path = Path(self.path + '.before-shared-v6')
                    if not backup_path.exists():
                        import os
                        fd = os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                        os.close(fd)
                        try:
                            with sqlite3.connect(backup_path) as backup:
                                conn.backup(backup)
                        except Exception:
                            backup_path.unlink(missing_ok=True)
                            raise
                conn.commit()
                conn.execute('PRAGMA foreign_keys=OFF')
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    definition = SCHEMA.split('CREATE TABLE IF NOT EXISTS cameras (', 1)[1].split(');', 1)[0]
                    conn.execute('CREATE TABLE cameras_shared_new (' + definition + ')')
                    if 'ptz_inverted' in {r[1] for r in conn.execute('PRAGMA table_info(cameras)')}:
                        conn.execute('ALTER TABLE cameras_shared_new ADD COLUMN ptz_inverted INTEGER NOT NULL DEFAULT 0')
                    cols = ','.join(r[1] for r in conn.execute('PRAGMA table_info(cameras_shared_new)'))
                    conn.execute(f'INSERT INTO cameras_shared_new ({cols}) SELECT {cols} FROM cameras')
                    conn.execute('DROP TABLE cameras')
                    conn.execute('ALTER TABLE cameras_shared_new RENAME TO cameras')
                    if conn.execute('PRAGMA foreign_key_check').fetchone():
                        raise RuntimeError('database migration: foreign key check failed')
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.execute('PRAGMA foreign_keys=ON')
            conn.executescript(SCHEMA)
            if 'duration' not in {r[1] for r in conn.execute('PRAGMA table_info(system_health_events)')}:
                conn.execute('ALTER TABLE system_health_events ADD COLUMN duration REAL')
            if 'ptz_inverted' not in {r[1] for r in conn.execute('PRAGMA table_info(cameras)')}:
                conn.execute('ALTER TABLE cameras ADD COLUMN ptz_inverted INTEGER NOT NULL DEFAULT 0')
            columns = {r[1] for r in conn.execute('PRAGMA table_info(cameras)')}
            for field in ('inherit_local', 'inherit_tapo'):
                if field not in columns:
                    conn.execute(f'ALTER TABLE cameras ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0')
            if 'auth_version' not in {r[1] for r in conn.execute('PRAGMA table_info(users)')}:
                conn.execute("ALTER TABLE users ADD COLUMN auth_version TEXT NOT NULL DEFAULT ''")
                conn.execute("UPDATE users SET auth_version=lower(hex(randomblob(16)))")
            for table, fields in {
                'account_preferences': ('play_audio INTEGER NOT NULL DEFAULT 1',),
                'detection_events': ('epoch INTEGER', 'receipt_mono REAL', 'operation TEXT',
                                     'derived INTEGER NOT NULL DEFAULT 1', 'point INTEGER NOT NULL DEFAULT 0'),
                'detection_windows': ('epoch INTEGER', 'episode INTEGER', 'interruption INTEGER'),
                'integrity_periods': ('camera INTEGER', 'checkpoint INTEGER', 'media_resumed REAL'),
                'detection_motion_state': ('due REAL',),
            }.items():
                columns = {row[1] for row in conn.execute(f'PRAGMA table_info({table})')}
                for field in fields:
                    if field.split()[0] not in columns:
                        conn.execute(f'ALTER TABLE {table} ADD COLUMN {field}')
            conn.execute('CREATE INDEX IF NOT EXISTS detection_ledger_unprocessed ON detection_events(epoch,id) WHERE derived=0')
            conn.execute('CREATE INDEX IF NOT EXISTS detection_epoch_due ON detection_windows(epoch,next_check,id)')
            conn.execute('CREATE INDEX IF NOT EXISTS detection_recovery_due ON detection_windows(next_check,id) WHERE interruption IS NOT NULL')
            conn.execute('CREATE INDEX IF NOT EXISTS detection_episode ON detection_windows(epoch,episode)')
            conn.execute('CREATE INDEX IF NOT EXISTS detection_observation_due ON detection_motion_state(due)')
            if conn.execute('SELECT COUNT(*) FROM schema_version').fetchone()[0] == 0:
                conn.execute('INSERT INTO schema_version VALUES (?)', (SCHEMA_VERSION,))
            if conn.execute('SELECT 1 FROM schema_version WHERE version<20').fetchone():
                conn.execute("INSERT OR IGNORE INTO application_meta VALUES ('legacy_retention','1')")
            conn.execute('UPDATE schema_version SET version = ? WHERE version < ?', (SCHEMA_VERSION, SCHEMA_VERSION))
            conn.commit()

    def save_health_events(self, changes):
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO system_health_events (at, component, camera, state, duration) VALUES (?, ?, ?, ?, ?)", changes)

    def initialize_shared_limits(self, settings):
        from .runtime_settings import FACTORY
        # A prior individual override must not silently turn into a stricter global limit.
        with self._lock:
            if self._one("SELECT 1 FROM application_meta WHERE key='legacy_retention'"):
                # A new default must not retroactively expire existing recordings.
                previous = {'local_keep_days': 0, 'disk_min_free_gb': 1}
                keep = {k:v for k,v in previous.items() if k not in settings.explicit_env
                        and k not in settings.overrides and getattr(settings,k) == FACTORY[k]}
                if keep:
                    settings.save(keep)
                self._run("DELETE FROM application_meta WHERE key='legacy_retention'")
            if self._one("SELECT value FROM application_meta WHERE key='shared_limits'"):
                return
            rows = self._all('SELECT local_keep_days, local_quota_gb FROM user_settings')
            changes = {}
            for key in ('local_keep_days', 'local_quota_gb'):
                if any(row[key] is not None and row[key] != getattr(settings, key) for row in rows):
                    changes[key] = 0
            # A previously per-user quota can be smaller than the combined archive.
            if len({c['user_id'] for c in self.all_cameras()}) > 1 and settings.local_quota_gb:
                changes['local_quota_gb'] = 0
            if changes:
                settings.save(changes)
                import logging
                logging.getLogger('akealens.web').warning('Shared archive migration: review global retention limits; conflicting legacy limits disabled.')
            self._run("INSERT INTO application_meta VALUES ('shared_limits','1')")

    def all_cameras(self):
        return self._effective_cameras('SELECT * FROM cameras ORDER BY id')

    def preferences(self, user_id):
        return self._one('SELECT language, theme, camera_id, quality, zoom, play_audio FROM account_preferences WHERE user_id=?', (user_id,)) or {}

    def save_preferences(self, user_id, **values):
        allowed = {'language','theme','camera_id','quality','zoom','play_audio'}
        if not values or not set(values) <= allowed:
            raise ValueError('invalid preferences')
        columns = ','.join(values)
        assignments = ','.join(f'{k}=excluded.{k}' for k in values)
        params = ','.join('?' for _ in values)
        self._run(f'INSERT INTO account_preferences (user_id,{columns}) VALUES (?,{params}) ON CONFLICT(user_id) DO UPDATE SET {assignments}', (user_id,*values.values()))

    def change_password(self, user_id, password_hash):
        with self._lock:
            with self._conn:
                self._conn.execute('UPDATE users SET password_hash=?, auth_version=lower(hex(randomblob(16))) WHERE id=?',
                                   (password_hash, user_id))
                self._conn.execute('DELETE FROM login_sessions WHERE user_id=?', (user_id,))
            self._cancel_media_access(user_id=user_id)

    def manage_user(self, user_id, *, role=None, active=None, display_name=None, delete=False):
        with self._lock:
            with self._conn:
                self._conn.execute('BEGIN IMMEDIATE')
                user = self.user_by_id(user_id)
                if not user or user['origin'] != 'local':
                    raise ValueError('account unavailable')
                if user['role'] == 'admin' and user['active'] and (delete or active is False or role == 'user'):
                    if self._one("SELECT count(*) AS n FROM users WHERE role='admin' AND active=1 AND origin='local'")['n'] <= 1:
                        raise ValueError('last administrator')
                if delete:
                    self._conn.execute('DELETE FROM users WHERE id=?', (user_id,))
                else:
                    if role is not None:
                        self._set_user_role(user_id, role)
                    if display_name is not None:
                        self._conn.execute('UPDATE users SET display_name=? WHERE id=?', (display_name, user_id))
                    if active is not None:
                        self._set_user_active(user_id, active)
            if delete or active is False or (role is not None and role != user['role']):
                self._cancel_media_access(user_id=user_id)

    # ----- login sessions -----

    def create_login_session(self, user, token_hash, sid, persistent, device, now):
        with self._lock:
            self._run('DELETE FROM login_sessions WHERE expires <= ?', (now,))
            # A password change/deactivation racing a login must not issue a valid session.
            self._run('INSERT INTO login_sessions SELECT ?,?,id,auth_version,?,?,?,?,? FROM users '
                      'WHERE id=? AND active=1 AND auth_version=?',
                      (sid, token_hash, now, now, now + (30*86400 if persistent else 86400),
                       int(persistent), device, user['id'], user['auth_version']))

    def authenticate_session(self, sid, token_hash, now):
        with self._lock:
            row = self._one('SELECT s.user_id,s.last_seen,s.persistent FROM login_sessions s JOIN users u ON u.id=s.user_id '
                            'WHERE s.id=? AND s.token_hash=? AND s.expires>? AND u.active=1 AND s.auth_version=u.auth_version',
                            (sid, token_hash, now))
            if not row:
                return None
            if now - row['last_seen'] >= 300:
                self._run('UPDATE login_sessions SET last_seen=? WHERE id=?', (now,sid))
            return self.user_by_id(row['user_id']), bool(row['persistent'])

    def login_sessions(self, uid, now):
        return self._all('SELECT s.id,s.device,s.created,s.last_seen,s.expires,s.persistent FROM login_sessions s '
                         'JOIN users u ON u.id=s.user_id WHERE s.user_id=? AND s.expires>? AND u.active=1 '
                         'AND s.auth_version=u.auth_version ORDER BY s.last_seen DESC', (uid,now))

    def revoke_login_session(self, uid, sid):
        with self._lock:
            if self._run('DELETE FROM login_sessions WHERE user_id=? AND id=?', (uid, sid)).rowcount:
                self._cancel_media_access(user_id=uid, session_id=sid)

    def revoke_login_sessions(self, uid, except_id=None):
        with self._lock:
            with self._conn:
                if except_id is None:
                    self._conn.execute('UPDATE users SET auth_version=lower(hex(randomblob(16))) WHERE id=?', (uid,))
                    self._conn.execute('DELETE FROM login_sessions WHERE user_id=?', (uid,))
                else:
                    self._conn.execute('DELETE FROM login_sessions WHERE user_id=? AND id<>?', (uid, except_id))
            self._cancel_media_access(user_id=uid, except_session_id=except_id)

    # ----- users -----

    def add_user(self, origin, username, display_name, role, password_hash=None):
        cursor = self._run("INSERT INTO users (origin, username, display_name, role, password_hash, created_at, auth_version) "
                           "VALUES (?, ?, ?, ?, ?, ?, lower(hex(randomblob(16))))",
                           (origin, username, display_name, role, password_hash, time.time()))
        return cursor.lastrowid

    def user_by_username(self, origin, username):
        return self._one("SELECT * FROM users WHERE origin = ? AND username = ?", (origin, username))

    def user_by_id(self, user_id):
        return self._one("SELECT * FROM users WHERE id = ?", (user_id,))

    def list_users(self):
        return self._all("SELECT * FROM users ORDER BY id")

    def _set_user_active(self, user_id, active):
        self._conn.execute("UPDATE users SET active=?, deactivated_at=? WHERE id=?",
                           (int(active), None if active else time.time(), user_id))
        if not active:
            self._conn.execute('UPDATE users SET auth_version=lower(hex(randomblob(16))) WHERE id=?', (user_id,))
            self._conn.execute('DELETE FROM login_sessions WHERE user_id=?', (user_id,))

    def set_user_active(self, user_id, active):
        with self._lock:
            with self._conn:
                self._set_user_active(user_id, active)
            if not active:
                self._cancel_media_access(user_id=user_id)

    def _set_user_role(self, user_id, role):
        changed = self._conn.execute(
            "UPDATE users SET role=?, auth_version=lower(hex(randomblob(16))) WHERE id=? AND role<>?",
            (role, user_id, role)).rowcount
        if changed:
            self._conn.execute('DELETE FROM user_camera_exclusions WHERE user_id=?', (user_id,))
            self._conn.execute('DELETE FROM login_sessions WHERE user_id=?', (user_id,))
        return changed

    def set_user_role(self, user_id, role):
        with self._lock:
            with self._conn:
                changed = self._set_user_role(user_id, role)
            if changed:
                self._cancel_media_access(user_id=user_id)

    def delete_user(self, user_id):
        with self._lock:
            self._run("DELETE FROM users WHERE id = ?", (user_id,))
            self._cancel_media_access(user_id=user_id)

    # ----- cameras -----

    def add_camera(self, user_id, name, host, port, onvif_port, stream, username_enc, password_enc, *,
                   inherit_local=False, inherit_tapo=False, tapo_secret=None):
        with self._lock, self._conn:
            self._conn.execute('BEGIN IMMEDIATE')
            if (inherit_local and not self.credential_default('local')) or (inherit_tapo and not self.credential_default('tapo')):
                raise ValueError('credential_defaults_missing')
            cursor = self._conn.execute(
                "INSERT INTO cameras (user_id, name, host, port, onvif_port, stream, username_enc, password_enc, "
                "created_at, inherit_local, inherit_tapo) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, name, host, port, onvif_port, stream, '' if inherit_local else username_enc,
                 '' if inherit_local else password_enc, time.time(), int(inherit_local), int(inherit_tapo)))
            if tapo_secret and not inherit_tapo:
                self._conn.execute('INSERT INTO camera_talk VALUES (?,?)', (cursor.lastrowid, tapo_secret))
            return cursor.lastrowid

    def tapo_auth_state(self, host):
        return self._one('SELECT error,retry_at,device_delay,failures,requires_manual FROM tapo_auth_state WHERE host=?', (host,))

    def save_tapo_auth_state(self, host, error, retry_at, device_delay=False, failures=0, requires_manual=False):
        with self._lock, self._conn:
            self._conn.execute('DELETE FROM tapo_auth_state WHERE requires_manual=0 AND retry_at<?',
                               (time.time() - 7 * 86400,))
            self._conn.execute('INSERT OR REPLACE INTO tapo_auth_state VALUES (?,?,?,?,?,?)',
                               (host, error, retry_at, int(device_delay), failures, int(requires_manual)))

    def clear_tapo_auth_state(self, host):
        self._run('DELETE FROM tapo_auth_state WHERE host=?', (host,))

    def credential_default(self, kind):
        return self._one('SELECT username_enc,password_enc FROM camera_credential_defaults WHERE kind=?', (kind,))

    def inherited_camera_names(self, kind):
        if kind not in ('local', 'tapo'):
            raise ValueError('invalid credentials kind')
        return self._all(f'SELECT id,name FROM cameras WHERE inherit_{kind}=1 ORDER BY name,id')

    def change_credential_default(self, kind, username_enc, secret, source, expected):
        if kind not in ('local', 'tapo'):
            raise ValueError('invalid credentials kind')
        with self._lock, self._conn:
            self._conn.execute('BEGIN IMMEDIATE')
            if {row['id'] for row in self.inherited_camera_names(kind)} != expected:
                raise ValueError('credential_defaults_affected_changed')
            previous = self.credential_default(kind) or {}
            if source is not None:
                camera = self.camera_by_id(source)
                if not camera or camera[f'inherit_{kind}'] or self.camera_deletion(source):
                    raise ValueError('credential_defaults_missing')
                username_enc = camera['username_enc'] if kind == 'local' else None
                secret = camera['password_enc'] if kind == 'local' else self.talk_secret(source)
                if not secret or (kind == 'local' and not username_enc):
                    raise ValueError('credential_defaults_missing')
            else:
                username_enc = username_enc or previous.get('username_enc')
                secret = secret or previous.get('password_enc')
            if not secret or (kind == 'local' and not username_enc):
                raise ValueError('credential_defaults_missing')
            self._conn.execute('INSERT INTO camera_credential_defaults VALUES (?,?,?) '
                               'ON CONFLICT(kind) DO UPDATE SET username_enc=excluded.username_enc, '
                               'password_enc=excluded.password_enc', (kind, username_enc, secret))

    def _effective_cameras(self, sql, params=()):
        with self._lock:
            cameras = self._all(sql, params)
            if any(camera['inherit_local'] for camera in cameras):
                local = self.credential_default('local') or {'username_enc': '', 'password_enc': ''}
                for camera in cameras:
                    if camera['inherit_local']:
                        camera.update(local)
            return cameras

    def camera_by_id(self, camera_id):
        """System camera lookup; request handlers must authenticate before calling."""
        return next(iter(self._effective_cameras('SELECT * FROM cameras WHERE id=?', (camera_id,))), None)

    _CAMERA_USER = "FROM cameras c JOIN users u ON u.id=?"
    _CAMERA_ACCESS = """WHERE u.active=1 AND (u.role='admin' OR NOT EXISTS (
            SELECT 1 FROM user_camera_exclusions e WHERE e.user_id=u.id AND e.camera_id=c.id))"""

    def camera_for_user(self, user_id, camera_id):
        return next(iter(self._effective_cameras('SELECT c.* ' + self._CAMERA_USER + ' ' + self._CAMERA_ACCESS + ' AND c.id=?', (user_id, camera_id))), None)

    def cameras_for_user(self, user_id):
        return self._effective_cameras('SELECT c.* ' + self._CAMERA_USER + ' ' + self._CAMERA_ACCESS + ' ORDER BY c.id', (user_id,))

    def _camera_session_expiry(self, user_id, camera_id, session_id):
        row = self._one('SELECT s.expires ' + self._CAMERA_USER + '''
            JOIN login_sessions s ON s.user_id=u.id AND s.auth_version=u.auth_version
            ''' + self._CAMERA_ACCESS + '''
            AND c.id=? AND s.id=? AND s.expires>?
            AND NOT EXISTS (SELECT 1 FROM camera_deletions d WHERE d.camera_id=c.id)''',
            (user_id, camera_id, session_id, time.time()))
        return row['expires'] if row else None

    def session_can_view_camera(self, user_id, camera_id, session_id):
        return self._camera_session_expiry(user_id, camera_id, session_id) is not None

    def hls_allowed(self, user_id, camera_id, session_id):
        # Only cache positive camera grants for already authenticated requests.
        # Recheck after file I/O, including on a concurrent revocation.
        key = user_id, camera_id, session_id
        with self._lock:
            now = time.monotonic()
            grant = self._hls_grants.get(key)
            if grant and now < grant[0] and time.time() < grant[1]:
                return True
            self._hls_grants.pop(key, None)
            expires = self._camera_session_expiry(*key)
            if expires is None:
                return False
            if len(self._hls_grants) >= 128:
                self._hls_grants.pop(next(iter(self._hls_grants)))
            self._hls_grants[key] = now + 60, expires
            return True

    def open_media_access(self, user_id, camera_id, session_id):
        # Register under the same lock used to commit and signal revocations.
        with self._lock:
            expires = self._camera_session_expiry(user_id, camera_id, session_id)
            if expires is None:
                return None
            access = MediaAccess(user_id, camera_id, session_id, expires)
            self._media_access.add(access)
            return access

    def close_media_access(self, access):
        with self._lock:
            self._media_access.discard(access)

    def _cancel_media_access(self, *, user_id=None, camera_id=None, session_id=None, except_session_id=None):
        # Called with the database lock held after the access change commits.
        # Revocations are rare. Drop all grants to cover every scope including
        # logout, password/role changes, exclusions and camera deletion.
        self._hls_grants.clear()
        for access in self._media_access:
            if ((user_id is None or access.user_id == user_id)
                    and (camera_id is None or access.camera_id == camera_id)
                    and (session_id is None or access.session_id == session_id)
                    and access.session_id != except_session_id):
                access.cancelled.set()

    def permission_rows(self):
        return self._all('SELECT user_id, camera_id FROM user_camera_exclusions')

    def permission_cameras(self):
        return self._all('SELECT id,name FROM cameras WHERE id NOT IN (SELECT camera_id FROM camera_deletions) ORDER BY name,id')

    def users_losing_last_camera(self, camera_id):
        return self._all("""
            SELECT id,username FROM users u WHERE role='user'
            AND EXISTS (SELECT 1 FROM cameras c WHERE c.id=?
                        AND NOT EXISTS (SELECT 1 FROM user_camera_exclusions e WHERE e.user_id=u.id AND e.camera_id=c.id))
            AND NOT EXISTS (
                SELECT 1 FROM cameras c WHERE c.id<>? AND c.id NOT IN (SELECT camera_id FROM camera_deletions)
                AND NOT EXISTS (SELECT 1 FROM user_camera_exclusions e WHERE e.user_id=u.id AND e.camera_id=c.id))
            ORDER BY username""", (camera_id, camera_id))

    def update_camera_permissions(self, changes, *, allow_all=None):
        """Change only explicitly submitted pairs and enforce the last-camera rule in the write transaction."""
        with self._lock:
            with self._conn:
                self._conn.execute('BEGIN IMMEDIATE')
                removed = set()
                if allow_all is not None:
                    if (self.user_by_id(allow_all) or {}).get('role') != 'user':
                        raise PermissionError('camera_permissions_admin')
                    self._conn.execute('DELETE FROM user_camera_exclusions WHERE user_id=?', (allow_all,))
                    return removed
                cameras = {c['id'] for c in self.permission_cameras()}
                for (uid, cid), allowed in changes.items():
                    user = self.user_by_id(uid)
                    if not user or cid not in cameras:
                        raise LookupError()
                    if user['role'] != 'user':
                        raise PermissionError('camera_permissions_admin')
                    if allowed:
                        self._conn.execute('DELETE FROM user_camera_exclusions WHERE user_id=? AND camera_id=?', (uid, cid))
                    elif self._conn.execute('INSERT OR IGNORE INTO user_camera_exclusions VALUES (?,?)', (uid, cid)).rowcount:
                        removed.add((uid, cid))
                for uid in {uid for uid, _ in removed}:
                    excluded = {r['camera_id'] for r in self._all(
                        'SELECT camera_id FROM user_camera_exclusions WHERE user_id=?', (uid,))}
                    if not cameras - excluded:
                        raise ValueError('camera_permissions_last')
            for uid, cid in removed:
                self._cancel_media_access(user_id=uid, camera_id=cid)
            return removed

    def all_enabled_cameras(self):
        return self._effective_cameras("SELECT * FROM cameras WHERE enabled=1 ORDER BY id")

    def set_camera_status(self, camera_id, **fields):
        unknown = set(fields) - CAMERA_FIELDS
        if unknown or not fields:
            raise ValueError(f"cannot set camera fields: {sorted(unknown) or 'none given'}")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self._run(f"UPDATE cameras SET {assignments} WHERE id = ? AND id NOT IN (SELECT camera_id FROM camera_deletions)", (*fields.values(), camera_id))

    def read_turn_checks(self):
        row = self._one("SELECT value FROM application_meta WHERE key='turn_checks'")
        return json.loads(row['value']) if row else {}

    def write_turn_checks(self, record):
        self._run("INSERT OR REPLACE INTO application_meta (key, value) VALUES ('turn_checks', ?)",
                  (json.dumps(record),))

    def talk_secret(self, camera_id):
        row = self._one("""
            SELECT CASE WHEN c.inherit_tapo=1 THEN d.password_enc ELSE t.secret_enc END AS secret_enc
            FROM cameras c LEFT JOIN camera_talk t ON t.camera_id=c.id
            LEFT JOIN camera_credential_defaults d ON d.kind='tapo' WHERE c.id=?
            """, (camera_id,))
        return row['secret_enc'] if row else None

    def _set_talk_secret(self, camera_id, secret, inherit=False):
        if inherit and not self.credential_default('tapo'):
            raise ValueError('credential_defaults_missing')
        self._conn.execute('UPDATE cameras SET inherit_tapo=? WHERE id=?', (int(inherit), camera_id))
        if inherit or secret is None:
            self._conn.execute('DELETE FROM camera_talk WHERE camera_id=?', (camera_id,))
        else:
            self._conn.execute('INSERT INTO camera_talk(camera_id,secret_enc) VALUES (?,?) '
                               'ON CONFLICT(camera_id) DO UPDATE SET secret_enc=excluded.secret_enc', (camera_id, secret))

    def set_talk_secret(self, camera_id, secret, inherit=False):
        with self._lock, self._conn:
            self._conn.execute('BEGIN IMMEDIATE')
            self._set_talk_secret(camera_id, secret, inherit)

    @staticmethod
    def check_fingerprint(camera, secret, kind):
        # Bind the result to the exact stored credentials without storing a second copy.
        parts = [camera['host']]
        if kind == 'tapo':
            parts.append(secret)
        else:
            parts.extend((camera['username_enc'], camera['password_enc']))
        if kind == 'stream':
            parts.extend((camera['port'], camera['onvif_port'], camera['stream']))
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def camera_checks(self, camera, secret, *, stale=None):
        checks = {}
        for row in self._all('SELECT * FROM camera_checks WHERE camera_id=? ORDER BY tested_at DESC', (camera['id'],)):
            kind = row['kind']
            if row['fingerprint'] == self.check_fingerprint(camera, secret, kind):
                checks[kind] = dict(ok=bool(row['ok']), at=row['tested_at'], data=json.loads(row['result']))
            elif stale is not None:
                stale[kind] = row['tested_at']
        return checks

    def save_camera_check(self, camera, secret, kind, ok, data, replacement=None):
        camera_id = camera['id']
        fingerprint = self.check_fingerprint(camera, secret, kind)
        with self._lock, self._conn:
            self._conn.execute('BEGIN IMMEDIATE')
            current = self.camera_by_id(camera_id)
            if not current or self.camera_deletion(camera_id):
                return False
            if self.check_fingerprint(current, self.talk_secret(camera_id), kind) != fingerprint:
                return False
            if replacement is not None:
                if not ok or kind != 'tapo':
                    raise ValueError('Only verified Tapo credentials can replace the saved password')
                self._set_talk_secret(camera_id, replacement)
                fingerprint = self.check_fingerprint(camera, replacement, kind)
            self._conn.execute('INSERT OR REPLACE INTO camera_checks VALUES (?,?,?,?,?,?)',
                               (camera_id, kind, fingerprint, time.time(), int(ok), json.dumps(data)))
            return True

    def camera_count(self):
        return self._one("SELECT COUNT(*) AS n FROM cameras")["n"]

    def begin_camera_deletion(self, camera_id, archive_root):
        with self._lock:
            with self._conn:
                self._conn.execute('INSERT OR IGNORE INTO camera_deletions(camera_id, archive_root) VALUES (?, ?)',
                                   (camera_id, str(archive_root)))
                self._conn.execute("UPDATE cameras SET enabled=0, status='deletion_pending', last_error='deletion_pending' WHERE id=?",
                                   (camera_id,))
            self._cancel_media_access(camera_id=camera_id)
            return self.camera_deletion(camera_id)

    def camera_deletion(self, camera_id):
        return self._one('SELECT * FROM camera_deletions WHERE camera_id=?', (camera_id,))

    def set_archive_phase(self, camera_id, phase):
        self._run('UPDATE camera_deletions SET phase=? WHERE camera_id=?', (phase, camera_id))

    def delete_camera(self, user_id, camera_id):
        with self._lock:
            actor = self.user_by_id(user_id) or {}
            if actor.get("role") != "admin" or not actor.get("active"):
                return False
            if not self._run("DELETE FROM cameras WHERE id = ?", (camera_id,)).rowcount:
                return False
            self._cancel_media_access(camera_id=camera_id)
            return True

    def add_event(self, camera_id, kind, detail, ts=None):
        self._run("INSERT INTO events (camera_id, ts, kind, detail) VALUES (?, ?, ?, ?)",
                  (camera_id, ts if ts is not None else time.time(), kind, detail))

    def events_for_camera(self, camera_id, limit=50):
        return self._all("SELECT * FROM events WHERE camera_id = ? ORDER BY ts DESC, id DESC LIMIT ?", (camera_id, limit))

    def purge_events(self, older_than_days):
        self._run("DELETE FROM events WHERE ts < ?", (time.time() - older_than_days * 86400,))
