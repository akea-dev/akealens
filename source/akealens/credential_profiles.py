"""Encrypted, typed camera credentials. Assignments and default changes commit together."""
from contextlib import contextmanager

from .crypto import VaultError

PROFILE_VERSION = 27
KINDS = ('local', 'tapo')


def migrate(conn):
    conn.execute("""CREATE TABLE credential_profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK(kind IN ('local', 'tapo')),
        name TEXT NOT NULL COLLATE NOCASE CHECK(length(name) BETWEEN 1 AND 60),
        is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0,1)),
        username_enc TEXT,
        password_enc TEXT NOT NULL,
        CHECK((kind='local')=(username_enc IS NOT NULL)),
        UNIQUE(kind,name)
    )""")
    conn.execute("CREATE UNIQUE INDEX credential_default ON credential_profiles(kind) WHERE is_default=1")
    conn.execute("""INSERT INTO credential_profiles(kind,name,is_default,username_enc,password_enc)
                    SELECT kind,'Default',1,username_enc,password_enc FROM camera_credential_defaults""")
    conn.execute("DROP TABLE camera_credential_defaults")
    for kind in KINDS:
        conn.execute(f"""ALTER TABLE cameras ADD COLUMN {kind}_profile INTEGER
                         REFERENCES credential_profiles(id)
                         CHECK({kind}_profile IS NULL OR inherit_{kind}=0)""")
    conn.execute("""ALTER TABLE cameras ADD COLUMN manually_disabled INTEGER NOT NULL DEFAULT 0
                    CHECK(manually_disabled IN (0,1) AND (manually_disabled=0 OR enabled=0))""")
    conn.execute("""ALTER TABLE cameras ADD COLUMN resume_after_check INTEGER NOT NULL DEFAULT 0
                    CHECK(resume_after_check IN (0,1) AND
                          (resume_after_check=0 OR (enabled=0 AND manually_disabled=0)))""")


def same_secret(vault, left, right):
    if left == right:
        return True
    if not left or not right or not vault:
        return False
    try:
        return vault.decrypt(left) == vault.decrypt(right)
    except VaultError:
        return False


def same_account(vault, left, right):
    return all(same_secret(vault, left.get(k), right.get(k)) for k in ('username_enc', 'password_enc'))


def check_profiles(conn):
    """Foreign keys check existence, also check the type and exclusive ownership."""
    for kind in KINDS:
        if conn.execute(f"""SELECT 1 FROM cameras c WHERE
                (c.inherit_{kind}=1 AND NOT EXISTS (
                    SELECT 1 FROM credential_profiles WHERE kind=? AND is_default=1))
                OR (c.{kind}_profile IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM credential_profiles p WHERE p.id=c.{kind}_profile AND p.kind=?))
                LIMIT 1""", (kind, kind)).fetchone():
            return False
    if conn.execute("""SELECT 1 FROM cameras c JOIN camera_talk t ON t.camera_id=c.id
                      WHERE c.inherit_tapo=1 OR c.tapo_profile IS NOT NULL LIMIT 1""").fetchone():
        return False
    return all(cid > 0 and isinstance(name, str) and name.strip() and name.isprintable()
               for cid, name in conn.execute("SELECT id,name FROM credential_profiles"))


class CredentialStore:
    """Database mixin. Cache ciphertext only, never decrypted passwords."""

    _profiles = None

    def profiles(self, kind):
        if kind not in KINDS:
            raise ValueError('credential_profile_invalid')
        with self._lock:
            if self._profiles is None:
                items = self._all('SELECT * FROM credential_profiles ORDER BY name,id')
                self._profiles = {k: {p['id']: p for p in items if p['kind'] == k} for k in KINDS}
            return self._profiles[kind]

    def credential_default(self, kind):
        return next((p for p in self.profiles(kind).values() if p['is_default']), None)

    def profile(self, kind, inherit, profile_id):
        if inherit and profile_id is not None:
            raise ValueError('credential_profile_invalid')
        if not inherit and profile_id is None:
            return None
        selected = self.credential_default(kind) if inherit else self.profiles(kind).get(profile_id)
        if not selected:
            raise ValueError('credential_defaults_missing')
        return selected

    def inherited_camera_names(self, kind):
        if kind not in KINDS:
            raise ValueError('credential_profile_invalid')
        return self._all(f'SELECT id,name FROM cameras WHERE inherit_{kind}=1 ORDER BY name,id')

    def profile_cameras(self, kind, profile):
        if kind not in KINDS:
            raise ValueError('credential_profile_invalid')
        return self._all(f"""SELECT id,name FROM cameras WHERE {kind}_profile=?
                            OR (? AND inherit_{kind}=1) ORDER BY name,id""",
                         (profile['id'], profile['is_default']))

    def _profile_values(self, kind, previous, username_enc, password_enc, source, vault):
        if source is not None:
            camera = self.camera_by_id(source)
            if (not camera or camera[f'inherit_{kind}'] or camera[f'{kind}_profile']
                    or self.camera_deletion(source) or username_enc or password_enc):
                raise ValueError('credential_defaults_missing')
            username_enc = camera['username_enc'] if kind == 'local' else None
            password_enc = camera['password_enc'] if kind == 'local' else self.talk_secret(source)
        else:
            username_enc = username_enc or previous.get('username_enc')
            password_enc = password_enc or previous.get('password_enc')
        if not password_enc or bool(username_enc) != (kind == 'local'):
            raise ValueError('credential_defaults_missing')
        # Keep randomized tokens stable on an unchanged edit. These are also
        # used to bind saved test results to a particular account.
        return tuple(previous[key] if key in previous and same_secret(vault, previous[key], value) else value
                     for key, value in [('username_enc', username_enc), ('password_enc', password_enc)])

    def _new_profile(self, kind, name, default, user, password):
        if not name or len(name) > 60 or not name.isprintable():
            raise ValueError('credential_profile_invalid')
        self._conn.execute("""INSERT INTO credential_profiles(kind,name,is_default,username_enc,password_enc)
                             VALUES (?,?,?,?,?)""", (kind, name, int(default), user, password))
        self._profiles = None

    def _first_default(self, kind, user, password):
        if not password or (kind == 'local' and not user) or self.profiles(kind):
            raise ValueError('credential_profile_invalid')
        self._new_profile(kind, 'Default', True, user, password)

    def change_credential_default(self, kind, username_enc, secret, source, expected, *, vault=None):
        # Keep the Beta 15 API subject to the same affected-camera check.
        # Any additional explicit assignment invalidates a legacy preview.
        return self.edit_profile(kind, 'legacy', None, expected, vault, username_enc=username_enc,
                                 password_enc=secret, source=source)

    @contextmanager
    def profile_transaction(self):
        with self._lock:
            try:
                with self._conn:
                    self._conn.execute('BEGIN IMMEDIATE')
                    yield
            finally:
                # Includes rollback of a failed commit.
                self._profiles = None

    def edit_profile(self, kind, action, profile_id, expected, vault, *,
                     name='', username_enc=None, password_enc=None, source=None):
        with self.profile_transaction():
            return self._edit_profile(kind, action, profile_id, expected, vault,
                                      name, username_enc, password_enc, source)

    def _edit_profile(self, kind, action, profile_id, expected, vault, name, username_enc, password_enc, source):
        default = self.credential_default(kind)
        profile = self.profiles(kind).get(profile_id)
        legacy = action == 'legacy'
        if legacy:
            action, profile = 'save', default
            name = default['name'] if default else 'Default'
        elif not profile and (action != 'save' or profile_id is not None):
            raise ValueError('credential_profile_invalid')
        if action in ('default', 'unset'):
            cameras = self.inherited_camera_names(kind)
        else:
            cameras = self.profile_cameras(kind, profile) if profile else []
        if {c['id'] for c in cameras} != expected:
            raise ValueError('credential_defaults_affected_changed')
        if action == 'delete':
            if profile['is_default'] or cameras:
                raise ValueError('credential_profile_in_use')
            self._conn.execute("DELETE FROM credential_profiles WHERE id=?", (profile_id,))
            return []
        if action == 'unset':
            if default != profile or cameras:
                raise ValueError('credential_profile_in_use')
            self._conn.execute("UPDATE credential_profiles SET is_default=0 WHERE id=?", (profile_id,))
            return []
        if action == 'default':
            self._conn.execute("UPDATE credential_profiles SET is_default=0 WHERE kind=? AND is_default=1", (kind,))
            self._conn.execute("UPDATE credential_profiles SET is_default=1 WHERE id=?", (profile_id,))
            changed = not same_account(vault, default or {}, profile)
        elif action == 'save':
            if not name.strip() or len(name) > 60 or not name.isprintable():
                raise ValueError('credential_profile_invalid')
            user, password = self._profile_values(kind, profile or {}, username_enc, password_enc, source, vault)
            if not profile:
                self._new_profile(kind, name, legacy, user, password)
                return []
            self._conn.execute("""UPDATE credential_profiles SET name=?, username_enc=?, password_enc=?
                                  WHERE id=?""", (name, user, password, profile['id']))
            changed = (user, password) != (profile['username_enc'], profile['password_enc'])
        else:
            raise ValueError('credential_profile_invalid')
        if not changed:
            return []
        if kind == 'local':
            for cid in expected:
                self.require_check(cid)
        return sorted(expected)

    def require_check(self, cid):
        """Remember activation intent through failed checks, never through an explicit stop."""
        self._run("""UPDATE cameras SET enabled=0, status='changed', last_error=NULL,
                    resume_after_check=CASE WHEN enabled=1 THEN 1 ELSE resume_after_check END
                    WHERE id=? AND manually_disabled=0 AND id NOT IN (SELECT camera_id FROM camera_deletions)""", (cid,))

    def deactivate(self, cid):
        with self._lock:
            changed = self._run("""UPDATE cameras SET enabled=0, manually_disabled=1, resume_after_check=0,
                                  status='disabled', last_error=NULL WHERE id=? AND manually_disabled=0
                                  AND id NOT IN (SELECT camera_id FROM camera_deletions)""", (cid,))
            self._media_grants.clear()
            return bool(changed.rowcount)
