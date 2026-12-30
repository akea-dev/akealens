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

from .credential_profiles import CredentialStore, PROFILE_VERSION, migrate as _camera_profiles
from .roles import DEFAULT_PREFIX, RoleStore, migrate as _camera_roles, migrate_deletion_rights

BASE_VERSION = 20
# Each key is the target version. Steps use execute(), never commit or executescript.
def _camera_recording(conn):
    conn.execute("""CREATE TABLE camera_recording (
        camera_id INTEGER PRIMARY KEY REFERENCES cameras(id) ON DELETE CASCADE,
        motion_pre_seconds INTEGER, motion_post_seconds INTEGER, motion_events TEXT
    )""")


def _native_audio(conn):
    conn.execute('ALTER TABLE camera_recording ADD COLUMN native_audio INTEGER CHECK(native_audio = 1)')


def _audio_preferences(conn):
    # Schema 22 allowed only 1 (explicit native) or NULL (no preference).
    # Rebuild just this small table to allow explicit AAC on older SQLite too.
    conn.execute('ALTER TABLE camera_recording RENAME TO camera_recording_22')
    _camera_recording(conn)
    conn.execute('ALTER TABLE camera_recording ADD COLUMN native_audio INTEGER CHECK(native_audio IN (0,1))')
    conn.execute('INSERT INTO camera_recording SELECT * FROM camera_recording_22')
    conn.execute('DROP TABLE camera_recording_22')


def _advanced_diagnostics(conn):
    conn.execute('ALTER TABLE account_preferences ADD COLUMN advanced_diagnostics INTEGER NOT NULL DEFAULT 0 '
                 'CHECK(advanced_diagnostics IN (0,1))')


MIGRATIONS = {21: _camera_recording, 22: _native_audio, 23: _audio_preferences, 24: _camera_roles,
              25: _advanced_diagnostics, 26: migrate_deletion_rights, PROFILE_VERSION: _camera_profiles}
SCHEMA_VERSION = BASE_VERSION + len(MIGRATIONS)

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
    auth_version TEXT NOT NULL DEFAULT '',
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
    created_at REAL NOT NULL,
    ptz_inverted INTEGER NOT NULL DEFAULT 0,
    inherit_local INTEGER NOT NULL DEFAULT 0,
    inherit_tapo INTEGER NOT NULL DEFAULT 0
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
    language TEXT, theme TEXT, camera_id INTEGER, quality TEXT, zoom TEXT,
    play_audio INTEGER NOT NULL DEFAULT 1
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
    checked REAL, recovered REAL, last_verdict TEXT, next_check REAL NOT NULL DEFAULT 0,
    epoch INTEGER, episode INTEGER, interruption INTEGER
);
CREATE INDEX IF NOT EXISTS detection_windows_camera ON detection_windows(camera, id);
CREATE INDEX IF NOT EXISTS detection_windows_due ON detection_windows(next_check, id);
CREATE INDEX IF NOT EXISTS detection_windows_end ON detection_windows(end);
CREATE TABLE IF NOT EXISTS detection_motion_state (
    camera INTEGER PRIMARY KEY REFERENCES cameras(id) ON DELETE CASCADE,
    state TEXT NOT NULL,
    due REAL
);
CREATE TABLE IF NOT EXISTS detection_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, camera INTEGER NOT NULL, received REAL NOT NULL,
    camera_at REAL, -- Legacy audit evidence. New events record only their local receipt.
    topic TEXT NOT NULL, event_type TEXT NOT NULL, state INTEGER,
    kind TEXT NOT NULL, policy TEXT NOT NULL,
    window INTEGER REFERENCES detection_windows(id) ON DELETE SET NULL, reason TEXT,
    epoch INTEGER, receipt_mono REAL, operation TEXT,
    derived INTEGER NOT NULL DEFAULT 1, point INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS detection_events_received ON detection_events(received);
CREATE INDEX IF NOT EXISTS detection_events_camera_received ON detection_events(camera,received);
CREATE INDEX IF NOT EXISTS detection_ledger_unprocessed ON detection_events(epoch,id) WHERE derived=0;
CREATE INDEX IF NOT EXISTS detection_epoch_due ON detection_windows(epoch,next_check,id);
CREATE INDEX IF NOT EXISTS detection_recovery_due ON detection_windows(next_check,id) WHERE interruption IS NOT NULL;
CREATE INDEX IF NOT EXISTS detection_episode ON detection_windows(epoch,episode);
CREATE INDEX IF NOT EXISTS detection_observation_due ON detection_motion_state(due);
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
    ended REAL, observed REAL NOT NULL, kind TEXT NOT NULL,
    camera INTEGER, checkpoint INTEGER, media_resumed REAL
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


class Database(RoleStore, CredentialStore):
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.RLock()
        self._media_access = set()
        self._media_grants = {}
        self._viewer_sessions = {}
        self._policies = {}
        self._camera_defaults = None
        self._recording = {}

    def close(self):
        """Release the connection after its owner has stopped using the database."""
        with self._lock:
            self._conn.close()

    # ----- plumbing -----

    def _run(self, sql, params=()):
        with self._lock:
            # Only the owner closes a transaction, including on constraint or commit failure.
            if self._conn.in_transaction:
                return self._conn.execute(sql, params)
            with self._conn:
                return self._conn.execute(sql, params)

    def _one(self, sql, params=()):
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def _all(self, sql, params=()):
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def migrate(self):
        """Install the public baseline or atomically advance a supported database."""
        conn = self._conn
        with self._lock, conn:
            conn.execute('BEGIN IMMEDIATE')
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not tables:
                version = BASE_VERSION
            else:
                if 'schema_version' not in tables:
                    raise RuntimeError('Unversioned database. Expected Akealens schema 20 or later.')
                versions = [row[0] for row in conn.execute('SELECT version FROM schema_version')]
                if len(versions) != 1 or versions[0] not in range(BASE_VERSION, SCHEMA_VERSION + 1):
                    raise RuntimeError(f'Unsupported database schema. Expected {BASE_VERSION} to {SCHEMA_VERSION}.')
                version = versions[0]

            # Keep baseline index repair. executescript would commit before running DDL.
            # Later versions may intentionally retire baseline tables or indexes.
            if version == BASE_VERSION:
                for statement in SCHEMA.split(';'):
                    if statement.strip():
                        conn.execute(statement)
            if not tables:
                conn.execute('INSERT INTO schema_version VALUES (?)', (version,))
                conn.execute("INSERT INTO application_meta VALUES ('shared_limits','1')")

            for target in range(version + 1, SCHEMA_VERSION + 1):
                MIGRATIONS[target](conn)
                if conn.execute('PRAGMA foreign_key_check').fetchone():
                    raise RuntimeError(f'Foreign key violation after migration to {target}')
                conn.execute('UPDATE schema_version SET version = ?', (target,))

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
            # A v20 database can still be awaiting its first web startup.
            rows = []
            if self._one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_settings'"):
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
        return self._one('SELECT language, theme, camera_id, quality, zoom, play_audio, advanced_diagnostics FROM account_preferences WHERE user_id=?', (user_id,)) or {}

    def save_preferences(self, user_id, **values):
        allowed = {'language','theme','camera_id','quality','zoom','play_audio','advanced_diagnostics'}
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
                if user['role'] == 'admin' and user['active'] and (delete or active is False or (role is not None and role != 'admin')):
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
            row = self._one('SELECT u.*,s.last_seen,s.persistent FROM login_sessions s JOIN users u ON u.id=s.user_id '
                            'WHERE s.id=? AND s.token_hash=? AND s.expires>? AND u.active=1 AND s.auth_version=u.auth_version',
                            (sid, token_hash, now))
            if not row:
                return None
            if now - row.pop('last_seen') >= 300:
                self._run('UPDATE login_sessions SET last_seen=? WHERE id=?', (now,sid))
            persistent = bool(row.pop('persistent'))
            return row, persistent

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
        with self._lock:
            if role not in ('admin','user') and role not in self.role_names():
                raise ValueError('unknown role')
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

    def _set_user_role(self, user_id, role):
        if role not in self.role_names():
            raise ValueError("unknown role")
        changed = self._conn.execute(
            "UPDATE users SET role=?, auth_version=lower(hex(randomblob(16))) WHERE id=? AND role<>?",
            (role, user_id, role)).rowcount
        if changed:
            self._conn.execute('DELETE FROM login_sessions WHERE user_id=?', (user_id,))
        return changed

    # ----- cameras -----

    def add_camera(self, user_id, name, host, port, onvif_port, stream, username_enc, password_enc, *,
                   inherit_local=False, inherit_tapo=False, tapo_secret=None, local_profile=None,
                   tapo_profile=None, save_local_default=False, save_tapo_default=False):
        with self.profile_transaction():
            if save_local_default:
                self._first_default('local', username_enc, password_enc)
                inherit_local = True
            if save_tapo_default:
                self._first_default('tapo', None, tapo_secret)
                inherit_tapo = True
            local = self.profile('local', inherit_local, local_profile)
            tapo = self.profile('tapo', inherit_tapo, tapo_profile)
            cursor = self._conn.execute(
                "INSERT INTO cameras (user_id, name, host, port, onvif_port, stream, username_enc, password_enc, "
                "created_at, inherit_local, inherit_tapo) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, name, host, port, onvif_port, stream, '' if local else username_enc,
                 '' if local else password_enc, time.time(), int(inherit_local), int(inherit_tapo)))
            if local_profile or tapo_profile:
                self._conn.execute("UPDATE cameras SET local_profile=?,tapo_profile=? WHERE id=?",
                                   (local_profile, tapo_profile, cursor.lastrowid))
            if tapo_secret and not tapo:
                self._conn.execute('INSERT INTO camera_talk VALUES (?,?)', (cursor.lastrowid, tapo_secret))
            # Only cameras created here receive the new default. Existing rows,
            # including older backups with no explicit User policy, stay unchanged.
            self._conn.execute("INSERT INTO application_meta VALUES (?, 'control')",
                               (f"{DEFAULT_PREFIX}local.{cursor.lastrowid}",))
            self._camera_defaults = None
            # No marker is added to existing cameras during an upgrade or restore.
            self._conn.execute("INSERT INTO application_meta VALUES (?, 'pending')",
                               (f"ptz-setup:{cursor.lastrowid}",))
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

    def recording_options(self, camera_id):
        # Publish a new dictionary only after commit. No SQL on the ONVIF path.
        if camera_id not in self._recording:
            with self._lock:
                row = self._one('SELECT * FROM camera_recording WHERE camera_id=?', (camera_id,)) or {}
                self._recording.setdefault(camera_id, {k: v for k, v in row.items()
                                                       if k != 'camera_id' and v is not None})
        return self._recording[camera_id]

    def save_recording_options(self, camera_id, changes, *, stream=None):
        """Return whether a recording or stream change was committed."""
        with self._lock:
            previous = self.recording_options(camera_id)
            options = {k: v for k, v in {**previous, **changes}.items() if v is not None}
            if options == previous and stream is None:
                return False
            # Pause for verification in the same transaction as both preferences.
            # A supervisor tick must never see a new format on the old stream.
            with self._conn:
                self._conn.execute('BEGIN IMMEDIATE')
                if stream is not None:
                    self._conn.execute('UPDATE cameras SET stream=? WHERE id=?', (stream, camera_id))
                    self.require_check(camera_id)
                if options.get('motion_events') != previous.get('motion_events'):
                    # Keep inheritance distinct from an explicit person-only
                    # override, even across restarts in continuous mode.
                    key = f'event_rule:{camera_id}'
                    if options.get('motion_events') == 'Continuous':
                        self._conn.execute('INSERT OR REPLACE INTO application_meta VALUES (?,?)',
                                           (key, previous.get('motion_events', 'inherit')))
                    else:
                        self._conn.execute('DELETE FROM application_meta WHERE key=?', (key,))
                if options != previous:
                    self._conn.execute("""INSERT OR REPLACE INTO camera_recording
                        (camera_id, motion_pre_seconds, motion_post_seconds, motion_events, native_audio)
                        VALUES (?, ?, ?, ?, ?)""",
                        (camera_id, options.get('motion_pre_seconds'), options.get('motion_post_seconds'),
                         options.get('motion_events'), options.get('native_audio')))
            self._recording[camera_id] = options
            return True

    def _effective_cameras(self, sql, params=()):
        with self._lock:
            cameras = self._all(sql, params)
            for camera in cameras:
                local = self.profile('local', camera['inherit_local'], camera['local_profile'])
                if local:
                    camera.update(username_enc=local['username_enc'], password_enc=local['password_enc'])
                camera['recording'] = self.recording_options(camera['id'])
            return cameras

    def camera_by_id(self, camera_id):
        """System camera lookup; request handlers must authenticate before calling."""
        return next(iter(self._effective_cameras('SELECT * FROM cameras WHERE id=?', (camera_id,))), None)

    _CAMERA_USER = "FROM cameras c JOIN users u ON u.id=?"
    _CAMERA_ACCESS = "WHERE u.active=1"

    def _authorized_cameras(self, user_id, camera_id=None, action=None):
        sql = 'SELECT c.*,u.role AS viewer_role ' + self._CAMERA_USER + ' ' + self._CAMERA_ACCESS
        suffix, args = (' ORDER BY c.id', (user_id,)) if camera_id is None else (' AND c.id=?', (user_id, camera_id))
        with self._lock:
            result = []
            for camera in self._effective_cameras(sql + suffix, args):
                rights = self.rights(camera.pop('viewer_role'), camera['id'])
                if rights and (action is None or action in rights):
                    camera['grants'] = sorted(rights)
                    result.append(camera)
            return result

    def camera_for_user(self, user_id, camera_id, action=None):
        return next(iter(self._authorized_cameras(user_id, camera_id, action)), None)

    def cameras_for_user(self, user_id, action=None):
        return self._authorized_cameras(user_id, action=action)

    def camera_session_expiry(self, user_id, camera_id, session_id, action="live", *, require_enabled=False):
        row = self._one('SELECT s.expires,u.role ' + self._CAMERA_USER + '''
            JOIN login_sessions s ON s.user_id=u.id AND s.auth_version=u.auth_version
            ''' + self._CAMERA_ACCESS + '''
            AND c.id=? AND s.id=? AND s.expires>? AND (? OR c.manually_disabled=0)
            AND (? OR c.enabled=1)
            AND NOT EXISTS (SELECT 1 FROM camera_deletions d WHERE d.camera_id=c.id)''',
            (user_id, camera_id, session_id, time.time(), action in ('archive', 'export'), not require_enabled))
        return row['expires'] if row and action in self.rights(row['role'], camera_id) else None

    def session_can_view_camera(self, user_id, camera_id, session_id):
        return self.camera_session_expiry(user_id, camera_id, session_id) is not None

    def viewer_session(self, user_id, session_id):
        """Revalidate an already authenticated Federation stream without polling every viewer."""
        key = user_id, session_id
        with self._lock:
            now = time.time()
            cached = self._viewer_sessions.get(key)
            if cached and now < cached[0]:
                return cached[1]
            self._viewer_sessions.pop(key, None)
            user = self._one("""SELECT u.id,u.role,u.active,s.expires FROM login_sessions s
                                  JOIN users u ON s.user_id=u.id AND u.auth_version=s.auth_version
                                  WHERE u.active=1 AND u.id=? AND s.id=? AND s.expires>?""",
                             (user_id, session_id, now))
            if user:
                if len(self._viewer_sessions) >= 128:
                    self._viewer_sessions.pop(next(iter(self._viewer_sessions)))
                self._viewer_sessions[key] = min(now + 60, user.pop("expires")), user
            return user

    def hls_allowed(self, user_id, camera_id, session_id):
        with self._lock:
            return self._grant_expiry(user_id, camera_id, session_id, "live") is not None

    def _grant_expiry(self, user_id, camera_id, session_id, action):
        # Only positive grants for authenticated requests. Role, session and
        # camera revocations synchronously flush this bounded cache.
        key = user_id, camera_id, session_id, action
        now = time.monotonic()
        grant = self._media_grants.get(key)
        if grant and now < grant[0] and time.time() < grant[1]:
            return grant[1]
        self._media_grants.pop(key, None)
        expires = self.camera_session_expiry(*key)
        if expires is not None:
            if len(self._media_grants) >= 128:
                self._media_grants.pop(next(iter(self._media_grants)))
            self._media_grants[key] = now + 60, expires
        return expires

    def open_media_access(self, user_id, camera_id, session_id, action="archive"):
        # Register under the same lock used to commit and signal revocations.
        with self._lock:
            expires = self._grant_expiry(user_id, camera_id, session_id, action)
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
        # logout, password/role changes and camera deletion.
        self._media_grants.clear()
        self._viewer_sessions.clear()
        for access in self._media_access:
            if ((user_id is None or access.user_id == user_id)
                    and (camera_id is None or access.camera_id == camera_id)
                    and (session_id is None or access.session_id == session_id)
                    and access.session_id != except_session_id):
                access.cancelled.set()

    def permission_cameras(self):
        return self._all('SELECT id,name FROM cameras WHERE id NOT IN (SELECT camera_id FROM camera_deletions) ORDER BY name,id')

    def users_losing_last_camera(self, camera_id):
        cameras = {c['id'] for c in self.permission_cameras()}
        return [u for u in self._all("SELECT id,username,role FROM users WHERE role<>'admin' ORDER BY username")
                if {cid for cid in cameras if self.rights(u['role'], cid)} == {camera_id}]

    def all_enabled_cameras(self):
        return self._effective_cameras("SELECT * FROM cameras WHERE enabled=1 ORDER BY id")

    def set_camera_status(self, camera_id, **fields):
        unknown = set(fields) - CAMERA_FIELDS
        if unknown or not fields:
            raise ValueError(f"cannot set camera fields: {sorted(unknown) or 'none given'}")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        guard = " AND manually_disabled=0" if "status" in fields or "enabled" in fields else ""
        self._run(f"UPDATE cameras SET {assignments} WHERE id = ? AND id NOT IN (SELECT camera_id FROM camera_deletions){guard}",
                  (*fields.values(), camera_id))

    def read_turn_checks(self):
        row = self._one("SELECT value FROM application_meta WHERE key='turn_checks'")
        return json.loads(row['value']) if row else {}

    def write_turn_checks(self, record):
        self._run("INSERT OR REPLACE INTO application_meta (key, value) VALUES ('turn_checks', ?)",
                  (json.dumps(record),))

    def talk_secret(self, camera_id):
        with self._lock:
            row = self._one("""SELECT inherit_tapo,tapo_profile,secret_enc FROM cameras
                               LEFT JOIN camera_talk ON camera_id=id WHERE id=?""", (camera_id,))
            if row:
                p = self.profile('tapo', row['inherit_tapo'], row['tapo_profile'])
                return p['password_enc'] if p else row['secret_enc']

    def _set_talk_secret(self, camera_id, secret, inherit=False, profile_id=None):
        p = self.profile('tapo', inherit, profile_id)
        self._conn.execute('UPDATE cameras SET inherit_tapo=?,tapo_profile=? WHERE id=?',
                           (int(inherit), profile_id, camera_id))
        if p or secret is None:
            self._conn.execute('DELETE FROM camera_talk WHERE camera_id=?', (camera_id,))
        else:
            self._conn.execute('INSERT INTO camera_talk(camera_id,secret_enc) VALUES (?,?) '
                               'ON CONFLICT(camera_id) DO UPDATE SET secret_enc=excluded.secret_enc', (camera_id, secret))

    def save_connection(self, camera_id, data, require_check):
        with self._lock, self._conn:
            self._conn.execute('BEGIN IMMEDIATE')
            if self.camera_deletion(camera_id):
                raise ValueError('deletion_pending')
            inherit = data['local_mode'] == 'default'
            shared = self.profile('local', inherit, data['local_profile'])
            self._conn.execute("""UPDATE cameras SET name=?,host=?,stream=?,inherit_local=?,local_profile=?,
                                username_enc=?,password_enc=? WHERE id=?""",
                               (data['name'], data['host'], data['stream'], int(inherit), data['local_profile'],
                                '' if shared else data['username_enc'], '' if shared else data['password_enc'], camera_id))
            self._set_talk_secret(camera_id, data['tapo_secret'], data['tapo_mode'] == 'default', data['tapo_profile'])
            if require_check:
                self.require_check(camera_id)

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
        if kind == 'ptz':
            parts.append(camera['onvif_port'])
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

    def needs_ptz_setup(self, cid):
        return bool(self._one("SELECT 1 FROM application_meta WHERE key=?", (f'ptz-setup:{cid}',)))

    def save_camera_check(self, camera, secret, kind, ok, data, replacement=None, *,
                          activation_error=None, reactivate=False, ptz_setup=None):
        camera_id = camera['id']
        fingerprint = self.check_fingerprint(camera, secret, kind)
        with self._lock, self._conn:
            self._conn.execute('BEGIN IMMEDIATE')
            current = self.camera_by_id(camera_id)
            if (not current or self.camera_deletion(camera_id)
                    or current['manually_disabled'] != camera['manually_disabled']
                    or (current['manually_disabled'] and not reactivate)):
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
            if kind == 'stream' and activation_error is not None and not current['enabled'] and not camera['enabled']:
                if ok:
                    # Consume once in the activation transaction, after checking the fingerprint.
                    if self._conn.execute("DELETE FROM application_meta WHERE key=?",
                                          (f'ptz-setup:{camera_id}',)).rowcount and ptz_setup:
                        cfg = dict(ptz_setup, device=self.check_fingerprint(current, None, 'ptz'))
                        self._conn.execute("INSERT OR IGNORE INTO application_meta VALUES (?, ?)",
                                           (f'ptz:{camera_id}', json.dumps(cfg)))
                    self._conn.execute("""UPDATE cameras SET enabled=1,manually_disabled=0,resume_after_check=0,
                                         status='ready',last_error=NULL WHERE id=?""", (camera_id,))
                else:
                    self._conn.execute("""UPDATE cameras SET status=CASE WHEN manually_disabled=1 THEN 'disabled'
                                         ELSE 'unreachable' END,last_error=? WHERE id=?""",
                                       (activation_error[:300], camera_id))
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
            self._run('DELETE FROM application_meta WHERE key=?', (f'event_rule:{camera_id}',))
            self._run('DELETE FROM application_meta WHERE key IN (?, ?)', (f'ptz:{camera_id}', f'ptz-setup:{camera_id}'))
            self._run('DELETE FROM application_meta WHERE key GLOB ?', (f'ptz_preview:{camera_id}:*',))
            self._recording.pop(camera_id, None)
            self._cancel_media_access(camera_id=camera_id)
            return True

    def add_event(self, camera_id, kind, detail, ts=None):
        self._run("INSERT INTO events (camera_id, ts, kind, detail) VALUES (?, ?, ?, ?)",
                  (camera_id, ts if ts is not None else time.time(), kind, detail))

    def events_for_camera(self, camera_id, limit=50):
        return self._all("SELECT * FROM events WHERE camera_id = ? ORDER BY ts DESC, id DESC LIMIT ?", (camera_id, limit))

    def purge_events(self, older_than_days):
        self._run("DELETE FROM events WHERE ts < ?", (time.time() - older_than_days * 86400,))
