"""Camera rights shared by the local HTTP views, Federation and the role editor."""

import json
import re
import uuid

# The original grants remain the defaults on upgrades and for new viewers.
# Explicit remote mutations belong to a particular pairing, never to a backup.
ACTIONS = ("live", "talk", "ptz", "archive", "export")
LOCAL_DEFAULT = ACTIONS + ("delete",)
NEW_CONTROL = ("ptz_recall", "ptz_patrol")
DEFAULT_PREFIX = "user_camera_default:"
PTZ_ACTIONS = ("ptz_home", "ptz_recall", "ptz_manage", "ptz_patrol", "ptz_settings")
LOCAL_ACTIONS = LOCAL_DEFAULT + ("purge",) + PTZ_ACTIONS
BUILTINS = ("user", "admin")


def actions(requested, *, local=False):
    allowed = set(requested).intersection(LOCAL_ACTIONS if local else ACTIONS + PTZ_ACTIONS)
    if "archive" not in allowed:
        allowed.difference_update(("export", "delete", "purge"))
    if "live" not in allowed:
        allowed.difference_update(("talk", "ptz") + PTZ_ACTIONS)
    return sorted(allowed)


def parse_policy(value, *, deletion_rights=True):
    """Reject ambiguous, malformed or dependency-breaking backup grants."""
    def unique(pairs):
        parsed = dict(pairs)
        if len(parsed) != len(pairs):
            raise ValueError("duplicate camera")
        return parsed

    policy = json.loads(value, object_pairs_hook=unique)
    if not isinstance(policy, dict):
        raise ValueError("invalid policy")
    for key, rights in policy.items():
        if (not re.fullmatch(r"(?:local|[a-f0-9]{32})[.][1-9][0-9]{0,18}", key)
                or int(key.partition(".")[2]) >= 2**63 or not isinstance(rights, list)
                or not all(isinstance(v, str) for v in rights)
                or sorted(rights) != actions(rights, local=deletion_rights and key.startswith("local."))):
            raise ValueError("invalid rights")
    return {key: tuple(rights) for key, rights in policy.items()}


def validate_roles(conn, version):
    if version < 24:
        return not conn.execute("SELECT 1 FROM users WHERE role NOT IN ('user','admin')").fetchone()
    builtins = set()
    for role, name, raw in conn.execute("SELECT role,name,policy FROM camera_roles"):
        if not all(isinstance(v, str) for v in (role, name, raw)):
            return False
        policy = parse_policy(raw, deletion_rights=version >= 26)
        if role in BUILTINS:
            if name != role or (role == "admin" and policy):
                return False
            builtins.add(role)
        elif (not re.fullmatch("[a-f0-9]{32}", role) or not 1 <= len(name) <= 80
              or not name.strip() or not name.isprintable()):
            return False
    return builtins == set(BUILTINS) and not conn.execute(
        "SELECT 1 FROM users WHERE role NOT IN (SELECT role FROM camera_roles)").fetchone()


def grant(policy, role, site, cid, *, control=False):
    if role == "admin":
        return LOCAL_ACTIONS if site == "local" else ACTIONS + PTZ_ACTIONS
    default = LOCAL_DEFAULT if site == "local" else ACTIONS
    if control:
        default += NEW_CONTROL
    return policy.get(f"{site}.{cid}", default if role == "user" else ())


def _camera_defaults(conn):
    return {key[len(DEFAULT_PREFIX):]: value == "control" for key, value in conn.execute(
        "SELECT key,value FROM application_meta WHERE key GLOB 'user_camera_default:*'")}


def migrate_deletion_rights(conn):
    """Before schema 26 every local archive viewer could hide recordings."""
    for role, raw in conn.execute("SELECT role,policy FROM camera_roles").fetchall():
        policy = parse_policy(raw, deletion_rights=False)
        changed = False
        for key, rights in policy.items():
            if key.startswith("local.") and "archive" in rights:
                policy[key] = (*rights, "delete")
                changed = True
        if changed:
            conn.execute("UPDATE camera_roles SET policy=? WHERE role=?", (json.dumps(policy), role))


def _import_role(conn, uid, username, policy):
    role = uuid.uuid4().hex
    # Use a stable account number to distinguish similar account names.
    username = "".join(c for c in username if c.isprintable())
    name = f"{username[:46]} · #{uid}"
    while conn.execute("SELECT 1 FROM camera_roles WHERE name=?", (name,)).fetchone():
        name = f"{username[:40]} · {uuid.uuid4().hex[:12]}"
    content = json.dumps(policy)
    parse_policy(content)
    conn.execute("INSERT INTO camera_roles VALUES (?,?,?)", (role, name, content))
    conn.execute("UPDATE users SET role=? WHERE id=?", (role, uid))


def migrate(conn):
    """Preserve old opt-outs and opt-in peer scopes, including offline sites."""
    conn.execute("""CREATE TABLE camera_roles (
        role TEXT PRIMARY KEY NOT NULL,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        policy TEXT NOT NULL
    )""")
    conn.execute("INSERT INTO camera_roles VALUES ('user','user','{}'),('admin','admin','{}')")
    row = conn.execute("SELECT value FROM application_meta WHERE key='federation_v1'").fetchone()
    config = json.loads(row[0]) if row else {}
    peers = config.get("out", {})
    cameras = {r[0] for r in conn.execute("SELECT id FROM cameras")}
    for uid, username, created in conn.execute(
            "SELECT id,username,created_at FROM users WHERE role='user'").fetchall():
        excluded = {r[0] for r in conn.execute(
            "SELECT camera_id FROM user_camera_exclusions WHERE user_id=?", (uid,))}
        if not excluded and not peers:
            continue
        policy = {f"local.{cid}": ACTIONS for cid in cameras - excluded}
        for site, peer in peers.items():
            for cid, rights in peer["grants"].get(f"{uid}@{created}", {}).items():
                policy[f"{site}.{cid}"] = actions(rights)
        _import_role(conn, uid, username, policy)
    conn.execute("DROP TABLE user_camera_exclusions")
    if peers:
        for peer in peers.values():
            peer["grants"] = {}
        conn.execute("UPDATE application_meta SET value=? WHERE key='federation_v1'",
                     (json.dumps(config, separators=(",", ":")),))


def protect_restored_roles(out, old, *, legacy=False):
    """A restored account must not gain camera rights over a more restrictive current policy."""
    def policies(conn):
        return {role: parse_policy(raw) for role, raw in conn.execute(
            "SELECT role,policy FROM camera_roles")}

    restored = policies(out)
    current = policies(old)
    saved_defaults, active_defaults = _camera_defaults(out), _camera_defaults(old)
    existing = {(origin, name): role for origin, name, role in old.execute(
        "SELECT origin,username,role FROM users")}
    local = {f"local.{r[0]}" for r in out.execute("SELECT id FROM cameras")}
    for uid, origin, username, role in out.execute(
            "SELECT id,origin,username,role FROM users WHERE role<>'admin'").fetchall():
        previous = existing.get((origin, username), "admin")
        if previous == "admin" and not legacy:
            continue
        saved, active = restored[role], current[previous]
        # Before roles, backups omitted all Federation grants. Do not infer access
        # to any remote site when a pre-24 backup is paired after restoration.
        changed = legacy or (role == "user" and previous not in BUILTINS)
        merged = {}
        for key in local | saved.keys() | active.keys() | saved_defaults.keys() | active_defaults.keys():
            site, _, cid = key.partition(".")
            before = set(grant(saved, role, site, cid, control=saved_defaults.get(key)))
            allowed = before.intersection(grant(active, previous, site, cid, control=active_defaults.get(key)))
            if legacy and site != "local":
                allowed.clear()
            if before != allowed:
                changed = True
            if allowed:
                merged[key] = actions(allowed, local=site == "local")
        if changed:
            _import_role(out, uid, username, merged)


class RoleStore:
    """Cache immutable policy snapshots. Writes and lease revocation share the database lock."""

    def role_names(self):
        return {r["role"]: r["name"] for r in self._all("SELECT role,name FROM camera_roles ORDER BY name")}

    def role_policy(self, role):
        if role == "admin":
            return {}
        with self._lock:
            if role not in self._policies:
                row = self._one("SELECT policy FROM camera_roles WHERE role=?", (role,))
                if not row:
                    return {}
                self._policies[role] = parse_policy(row["policy"])
            return self._policies[role]

    def camera_defaults(self):
        with self._lock:
            if self._camera_defaults is None:
                self._camera_defaults = _camera_defaults(self._conn)
            return self._camera_defaults

    def remember_camera_defaults(self, site, cameras):
        """Pin first discovery. Refreshing or re-pairing never expands an earlier default."""
        with self._lock:
            known = self.camera_defaults()
            additions = {f"{site}.{cid}": control for cid, control in cameras.items()
                         if f"{site}.{cid}" not in known}
            if additions:
                with self._conn:
                    self._conn.executemany("INSERT INTO application_meta VALUES (?,?)",
                        [(DEFAULT_PREFIX + key, "control" if enabled else "legacy")
                         for key, enabled in additions.items()])
                self._camera_defaults = {**known, **additions}

    def rights(self, role, cid, site="local", *, default=False):
        control = role == "user" and self.camera_defaults().get(f"{site}.{cid}")
        return grant({} if default else self.role_policy(role), role, site, cid, control=control)

    def save_role(self, role, name, policy, *, delete=False, paired_write=None):
        """Create (role=None), replace or remove a role and invalidate affected streams."""
        if role == "admin" or (role == "user" and (delete or name != "user")):
            raise ValueError("fixed role")
        if not delete and (not 1 <= len(name) <= 80 or not name.isprintable() or not name.strip()):
            raise ValueError("invalid role")
        content = json.dumps({k: actions(v, local=k.startswith("local.")) for k, v in policy.items()},
                             separators=(",", ":"))
        replacement = parse_policy(content)
        with self._lock:
            before = self.role_policy(role) if role else {}
            losses = {}
            for key in before.keys() | replacement.keys():
                site, _, cid = key.partition(".")
                control = role == "user" and self.camera_defaults().get(key)
                removed = set(grant(before, role, site, cid, control=control)) - set(
                    grant(replacement, role, site, cid, control=control))
                if removed:
                    losses[site, int(cid)] = removed
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                members = [u["id"] for u in self._all("SELECT id FROM users WHERE role=?", (role,))]
                if role is None:
                    role = uuid.uuid4().hex
                    self._conn.execute("INSERT INTO camera_roles VALUES (?,?,?)", (role, name, content))
                elif delete:
                    if members:
                        raise ValueError("assigned role")
                    if not self._conn.execute("DELETE FROM camera_roles WHERE role=?", (role,)).rowcount:
                        raise ValueError("unknown role")
                elif not self._conn.execute("UPDATE camera_roles SET name=?,policy=? WHERE role=?",
                                            (name, content, role)).rowcount:
                    raise ValueError("unknown role")
                if paired_write:
                    paired_write(self._conn, role)
            self._policies.pop(role, None)
            # A rename or additional grant must not interrupt existing streams.
            if losses:
                self._media_grants.clear()
                for (site, cid), removed in losses.items():
                    if site == "local" and removed.intersection(("archive", "export")):
                        for uid in members:
                            self._cancel_media_access(user_id=uid, camera_id=cid)
            return role, members, losses
