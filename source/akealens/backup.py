"""Portable configuration backups. Never trust member names or extract into live data."""
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import struct
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import __build__, __version__
from .auth_local import valid_password_hash
from .crypto import Vault
from .db import BASE_VERSION, Database, SCHEMA_VERSION
from .runtime_settings import BY_KEY, validate

MAGIC = b"AKEABK1"
MIN_IMPORT_SCHEMA = 25  # Beta 15, including explicit role policies
MAX_UPLOAD = 512 * 1024**2
BLOCK = 128 * 1024
MAX_DATA = 2 * 1024**3 - 1
MAX_CONFIG = 1024**2
DB = "tapo.db"
APP = "application-settings.json"
SCHEDULE = "backup-settings.json"
KEYS = "keys.json"
CATALOG = "receipts.jsonl"
MANIFEST = "manifest.json"
ALLOWED = {DB, APP, SCHEDULE, KEYS, CATALOG, MANIFEST}


class BackupError(ValueError):
    """Only fixed translation keys may cross into the user interface."""


@contextmanager
def _translate(code):
    try:
        yield
    except BackupError:
        raise
    except Exception as exc:
        raise BackupError(code) from exc


def _require(ok, message="backup_invalid"):
    if not ok:
        raise BackupError(message)


def _free(settings, needed):
    reserve = max(64 * 1024**2, int(settings.disk_min_free_gb * 1024**3))
    _require(shutil.disk_usage(settings.data_dir).free >= reserve + needed, "backup_failed")


def _json(data):
    return json.dumps(data, allow_nan=False, separators=(",", ":")).encode()


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _key(password, salt):
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

    # Fixed format parameters. Never accept a work factor from an upload.
    kdf = Argon2id(salt=salt, length=32, iterations=3, lanes=1, memory_cost=32768)
    return kdf.derive(password.encode("utf-8"))


def is_encrypted(stream):
    stream.seek(0)
    header = stream.read(len(MAGIC) + 1)
    stream.seek(0)
    _require(header in (MAGIC + b"\0", MAGIC + b"\1"))
    return bool(header[-1])


def _wrap(source, target, password):
    """Stream AES-256-GCM with authenticated header, or explicit plain ZIP."""
    _require(isinstance(password, str))
    header = MAGIC + bytes([bool(password)])
    if not password:
        target.write(header)
        shutil.copyfileobj(source, target, BLOCK)
        return
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    header += salt + nonce
    encoder = Cipher(algorithms.AES(_key(password, salt)), modes.GCM(nonce)).encryptor()
    encoder.authenticate_additional_data(header)
    target.write(header)
    while chunk := source.read(BLOCK):
        target.write(encoder.update(chunk))
    target.write(encoder.finalize())
    target.write(encoder.tag)


def _unwrap(stream, target, password):
    encrypted = is_encrypted(stream)
    size = stream.seek(0, os.SEEK_END)
    _require(len(MAGIC) + 1 < size <= MAX_UPLOAD)
    stream.seek(0)
    header = stream.read(len(MAGIC) + 1)
    if not encrypted:
        shutil.copyfileobj(stream, target, BLOCK)
        return False
    _require(password and isinstance(password, str), "backup_wrong_key")
    salt, nonce = stream.read(16), stream.read(12)
    start = stream.tell()
    _require(start + 16 < size)
    stream.seek(size - 16)
    tag = stream.read(16)
    stream.seek(start)
    decoder = Cipher(algorithms.AES(_key(password, salt)), modes.GCM(nonce, tag)).decryptor()
    decoder.authenticate_additional_data(header + salt + nonce)
    left = size - start - 16
    while left:
        chunk = stream.read(min(left, BLOCK))
        _require(chunk)
        target.write(decoder.update(chunk))
        left -= len(chunk)
    # The private temporary file cannot be parsed until the tag has passed.
    try:
        target.write(decoder.finalize())
    except InvalidTag:
        raise BackupError("backup_wrong_key") from None
    return True


def _check_zip(stream):
    # Our writer uses no ZIP64, comments or extensions. Cap the central directory
    # before constructing ZipFile to avoid loading an unbounded number of names.
    stream.seek(-22, os.SEEK_END)
    offset = stream.tell()
    magic, disk, cd, here, count, size, start, comment = struct.unpack("<4s4H2IH", stream.read(22))
    _require(magic == b"PK\x05\x06" and disk == cd == comment == 0)
    _require(here == count <= len(ALLOWED) and size <= 4096 and start + size == offset)
    stream.seek(start - 20)
    _require(stream.read(4) != b"PK\x06\x07")
    stream.seek(0)


def _unpack(settings, stream, root):
    _check_zip(stream)
    with zipfile.ZipFile(stream) as archive:
        names = set(archive.namelist())
        _require({DB, KEYS, MANIFEST} <= names <= ALLOWED and len(names) == len(archive.infolist()))
        size = sum(entry.file_size for entry in archive.infolist())
        _require(size <= MAX_DATA)
        _free(settings, size + archive.getinfo(DB).file_size)
        for entry in archive.infolist():
            _require(entry.orig_filename == entry.filename and not entry.flag_bits & 1)
            _require(stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG))
            _require(entry.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED))
            _require(entry.filename in (DB, CATALOG) or entry.file_size <= MAX_CONFIG)
            with archive.open(entry) as src, (root / entry.filename).open("xb") as dst:
                shutil.copyfileobj(src, dst, BLOCK)
                _require(dst.tell() == entry.file_size)
    manifest = json.loads((root / MANIFEST).read_bytes())
    _require(manifest["format"] == 1, "backup_incompatible")
    expected = {n: _digest(root / n) for n in names - {MANIFEST}}
    _require(manifest["files"] == expected)
    datetime.fromisoformat(manifest["created_at"])
    _require(all(isinstance(manifest[k], str) and len(manifest[k]) <= 100 for k in ("version", "build")))
    return manifest


def _snapshot(path, target):
    deadline = time.monotonic() + 120

    def progress(status, remaining, total):
        _require(time.monotonic() < deadline and total <= max_pages, "backup_busy")

    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as src, \
            closing(sqlite3.connect(target)) as dest:
        max_pages = MAX_DATA // src.execute("PRAGMA page_size").fetchone()[0]
        src.backup(dest, pages=128, progress=progress, sleep=.05)
        dest.execute("PRAGMA journal_mode=DELETE")
        _require(dest.execute("PRAGMA quick_check").fetchone() == ("ok",))


def _check_db(path, vault, *, imported=False):
    with closing(sqlite3.connect(path)) as c:
        deadline = time.monotonic() + 180
        c.set_progress_handler(lambda: time.monotonic() >= deadline, 50000)
        c.execute("PRAGMA trusted_schema=OFF")
        c.execute("PRAGMA temp_store=FILE")
        c.execute("PRAGMA secure_delete=ON")
        c.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 * 1024**2)
        if not imported:
            # Local snapshots can still include abandoned pre-release storage
            # integrations and their credentials. Never modify the live database
            # or execute schema cleanup on a file supplied by the browser.
            with c:
                for name in ("storage_sources", "storage_configs", "youtube_links", "quota"):
                    c.execute(f'DROP TABLE IF EXISTS "{name}"')
        if imported:
            _require(not c.execute("SELECT 1 FROM sqlite_master WHERE type NOT IN ('index','table') "
                                   "OR length(sql)>65536 LIMIT 1").fetchone(), "backup_incompatible")
            _require(c.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] < 512)
        version, = c.execute("SELECT version FROM schema_version LIMIT 2").fetchall()
        minimum = MIN_IMPORT_SCHEMA if imported else BASE_VERSION
        _require(minimum <= version[0] <= SCHEMA_VERSION, "backup_incompatible")
        # Disallow foreign schema objects before migration or the first write.
        _check_schema(c, version[0])
        from .roles import validate_roles
        _require(validate_roles(c, version[0]), "backup_incompatible")
        _require(c.execute("PRAGMA quick_check").fetchone() == ("ok",))
        _require(not c.execute("PRAGMA foreign_key_check").fetchone())
        # Do not replace a working installation with accounts that cannot
        # authenticate, particularly the admin needed to finish review.
        _require(c.execute("SELECT 1 FROM users WHERE active=1 AND role='admin' AND origin='local' LIMIT 1").fetchone())
        for username, active, hashed in c.execute("SELECT username,active,password_hash FROM users WHERE origin='local'"):
            _require(isinstance(username, str) and username.strip() and username == username.strip()
                     and active in (0, 1) and valid_password_hash(hashed))
        _require(not c.execute("SELECT 1 FROM camera_deletions LIMIT 1").fetchone(), "backup_busy")
        _require(not c.execute("SELECT 1 FROM cameras WHERE typeof(user_id) != 'integer' OR user_id < 0 OR id <= 0 "
                               "OR inherit_local NOT IN (0,1) OR inherit_tapo NOT IN (0,1) LIMIT 1").fetchone())
        from .credential_profiles import PROFILE_VERSION, check_profiles
        if version[0] >= PROFILE_VERSION:
            _require(check_profiles(c))
            profiles = 'credential_profiles'
            individual = 'inherit_local=0 AND local_profile IS NULL'
        else:
            profiles = 'camera_credential_defaults'
            individual = 'inherit_local=0'
            _require(not c.execute("SELECT 1 FROM cameras c JOIN camera_talk t ON t.camera_id=c.id "
                                   "WHERE c.inherit_tapo=1 LIMIT 1").fetchone())
            for kind in ("local", "tapo"):
                if c.execute(f"SELECT 1 FROM cameras WHERE inherit_{kind}=1 LIMIT 1").fetchone():
                    _require(c.execute("SELECT 1 FROM camera_credential_defaults WHERE kind=?", (kind,)).fetchone())
        # Shared local credentials replace both encrypted camera fields.
        # Reject stale, unvalidated secrets hidden behind an assignment.
        _require(not c.execute(f"SELECT 1 FROM cameras WHERE NOT ({individual}) "
                               "AND (username_enc<>'' OR password_enc<>'') LIMIT 1").fetchone())
        if version[0] >= 22:
            _require(not c.execute("SELECT 1 FROM camera_recording WHERE native_audio IS NOT NULL "
                                   "AND (typeof(native_audio) != 'integer' OR native_audio NOT IN (?,1)) LIMIT 1",
                                   (0 if version[0] >= 23 else 1,)).fetchone())
        if version[0] >= 21:
            fields = ("motion_events", "motion_pre_seconds", "motion_post_seconds")
            for row in c.execute("SELECT motion_events,motion_pre_seconds,motion_post_seconds FROM camera_recording"):
                for name, value in zip(fields, row):
                    if value is not None:
                        _require(validate(BY_KEY[name], value) == value)
        for sql in (f"SELECT username_enc,password_enc FROM cameras WHERE {individual}",
                    "SELECT secret_enc FROM camera_talk",
                    f"SELECT username_enc,password_enc FROM {profiles}"):
            for row in c.execute(sql):
                for v in row:
                    if v is not None:
                        vault.decrypt(v)
        nas = c.execute("SELECT value FROM application_meta WHERE key='nas'").fetchone()
        if nas:
            data = json.loads(nas[0])
            _require(data["mode"] in ("local", "backup", "archive", "primary"))
            _require(type(data["days"]) is int and 1 <= data["days"] <= 36500)
            if "secret" in data:
                _require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", data["host"]))
                folder = data["folder"]
                _require(len(folder) <= 220)
                for part in [data["share"]] + (folder.split("/") if folder else []):
                    _require(re.fullmatch(r"[\w-][\w .()-]{0,100}\$?", part) and not part.endswith("."))
                _require(re.fullmatch(r"[0-9a-f]{32}", data["namespace"]))
                _require({"user", "password"} <= json.loads(vault.decrypt(data["secret"])).keys())
            else:
                _require(data["mode"] == "local")
        # Include neither active sessions nor live links to other sites. VACUUM
        # also purges free pages and bytes left over from earlier updates.
        with c:
            c.execute("DELETE FROM login_sessions")
            c.execute("DELETE FROM application_meta WHERE key IN ('federation_v1','home_assistant_v1')")
            c.execute("DELETE FROM application_meta WHERE key GLOB 'managed_defaults:*'")
            # This is the private snapshot, never the running installation.
            c.execute("DELETE FROM nas_jobs WHERE status='delete'")
            c.execute("DELETE FROM application_meta WHERE key GLOB 'restore_copy:*' OR key GLOB 'ptz_preview:*'")
            if imported:
                c.execute("UPDATE users SET auth_version=lower(hex(randomblob(16)))")
        if not imported:
            c.execute("VACUUM")
        return dict(schema=version[0], users=c.execute("SELECT count(*) FROM users").fetchone()[0],
                    cameras=c.execute("SELECT count(*) FROM cameras").fetchone()[0])


def _check_schema(conn, version):
    from .db import SCHEMA, MIGRATIONS

    def normalized(sql):
        # SQLite inserts a space before the comma and closes the last column
        # differently after ALTER TABLE ADD COLUMN (the first public schema).
        # Compare the actual declarations without comments or punctuation gaps.
        sql = re.sub(r"--[^\n]*", "", sql)
        sql = sql.replace('CREATE TABLE "cameras"', 'CREATE TABLE cameras')
        return re.sub(r"\s*([(),])\s*", r"\1", " ".join(sql.split())).lower()

    def objects(c):
        return {(kind, name): normalized(sql)
                for kind, name, sql in c.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL")
                if name not in ("sqlite_sequence", "sqlite_stat1", "sqlite_stat4")}

    reference = Database(":memory:")
    try:
        reference._conn.executescript(SCHEMA)
        for step in range(BASE_VERSION + 1, version + 1):
            MIGRATIONS[step](reference._conn)
        actual = objects(conn)
        if ("table", "user_settings") in actual:
            # Beta 7 retained these per-user limits for the one-time shared
            # archive migration. Preserve the exact table, including its FK.
            reference._conn.execute("""CREATE TABLE user_settings (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                local_keep_days INTEGER,
                local_quota_gb REAL
            )""")
        expected = objects(reference._conn)
        _require(actual == expected, "backup_incompatible")
    finally:
        reference.close()


def _check_settings(settings, root, vault):
    from .backup_schedule import validate_settings

    if (root / APP).exists():
        raw = json.loads((root / APP).read_bytes())
        _require(raw["version"] == 1)
        # Work only on the private staging copy after validating its manifest.
        if "ram_buffer_mib" in raw["values"]:
            del raw["values"]["ram_buffer_mib"]
            (root / APP).write_bytes(_json(raw))
        values = {k: validate(BY_KEY[k], v) for k, v in raw["values"].items()}
        settings._effective(settings.defaults, values)
    if (root / SCHEDULE).exists():
        data = (root / SCHEDULE).read_bytes()
        validate_settings(data)
        credentials = json.loads(vault.decrypt(json.loads(data)["secret"]))
        _require(all(isinstance(credentials[k], str) and credentials[k] for k in ("user", "password")))


def _settings_copy(settings, root):
    from .backup_schedule import export_settings

    _require(not settings.load_error, "backup_failed")
    if settings.path.exists():
        _require(not settings.path.is_symlink() and settings.path.stat().st_size <= MAX_CONFIG)
        (root / APP).write_bytes(settings.path.read_bytes())
    schedule = export_settings(settings)
    if schedule is not None:
        (root / SCHEDULE).write_bytes(schedule)
    (root / KEYS).write_bytes(_json({"secret": settings.secret_key, "encryption": settings.encryption_key}))


def _pack(settings, root, password):
    from .backup_catalog import write_catalog
    db = settings.data_dir / DB
    _require(db.is_file() and not db.is_symlink())
    _free(settings, db.stat().st_size * 3)
    vault = Vault(settings.encryption_key)
    # Keep the settings lock out of the SQLite backup loop. If an override
    # changed meanwhile the caller should retry with a new consistent pair.
    with settings.lock:
        initial = settings.overrides
        _settings_copy(settings, root)
    _snapshot(db, root / DB)
    with settings.lock:
        _require(initial is settings.overrides, "backup_busy")
    _check_settings(settings, root, vault)
    info = _check_db(root / DB, vault)
    write_catalog(settings, root / DB, root / CATALOG)
    files = {f.name: _digest(f) for f in root.iterdir()}
    _require(sum(f.stat().st_size for f in root.iterdir()) + MAX_CONFIG <= MAX_DATA)
    manifest = dict(format=1, created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    version=__version__, build=__build__, files=files, encrypted=bool(password),
                    overrides=APP in files, defaults=dict(settings.defaults),
                    archive_root=str(settings.local_root), **info)
    (root / MANIFEST).write_bytes(_json(manifest))
    return manifest


class _DigestSink:
    def __init__(self):
        self.hash = hashlib.sha256()

    def write(self, data):
        self.hash.update(data)


def create_backup(settings, destination, password):
    """Publish only after validating the snapshot, archive CRCs and encryption."""
    destination = Path(destination)
    _require(not destination.exists() and not destination.is_symlink(), "backup_busy")
    with _translate("backup_failed"), tempfile.TemporaryDirectory(dir=settings.data_dir, prefix=".snapshot-") as tmp:
        root = Path(tmp)
        manifest = _pack(settings, root, password)
        with tempfile.TemporaryFile(dir=root) as packed:
            with zipfile.ZipFile(packed, "w", compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=3, allowZip64=False) as z:
                for name in (*manifest["files"], MANIFEST):
                    z.write(root / name, name)
            _require(packed.tell() + 52 <= MAX_UPLOAD, "backup_failed")
            _check_zip(packed)
            with zipfile.ZipFile(packed) as z:
                _require(z.testzip() is None)
            packed.seek(0)
            # The caller owns the final destination. Never clobber existing files.
            fd, part = tempfile.mkstemp(dir=destination.parent, prefix=".backup-")
            try:
                with os.fdopen(fd, "wb") as out:
                    _wrap(packed, out, password)
                    out.flush()
                    os.fsync(out.fileno())
                packed.seek(0)
                sink = _DigestSink()
                with open(part, "rb") as wrapped:
                    _require(_unwrap(wrapped, sink, password) == bool(password))
                _require(sink.hash.digest() == hashlib.file_digest(packed, "sha256").digest())
                os.link(part, destination)
            finally:
                os.unlink(part)
    return manifest


def _stage(settings, token):
    _require(isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token))
    return settings.data_dir / (".restore-preview-" + token)


def discard_stage(settings, token):
    path = _stage(settings, token)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)


def cleanup_stages(settings, *, startup=False):
    for path in settings.data_dir.glob(".restore-preview-*"):
        if re.fullmatch(r"\.restore-preview-[0-9a-f]{32}", path.name) and not path.is_symlink():
            if startup or time.time() - path.stat().st_mtime > 3600:
                shutil.rmtree(path, ignore_errors=True)
    if startup:
        # A forced restart can interrupt TemporaryDirectory's cleanup.
        for path in settings.data_dir.glob(".snapshot-*"):
            if (re.fullmatch(r"\.snapshot-[a-z0-9_]{8}", path.name) and not path.is_symlink()
                    and (path / KEYS).is_file() and all(item.name in ALLOWED for item in path.iterdir())):
                shutil.rmtree(path, ignore_errors=True)


def _external(settings):
    # External keys may take precedence over a stale generated file.
    key = settings.data_dir / "installation.key"
    return (not key.is_file() or key.is_symlink() or
            key.read_text(encoding="ascii").splitlines() != [settings.secret_key, settings.encryption_key])


def validate_backup(settings, stream, password, token):
    from .backup_catalog import check_catalog
    from .backup_restore import inventory, preview_compatibility

    root = _stage(settings, token)
    _require(not review_required(settings), "backup_busy")
    cleanup_stages(settings)
    root.mkdir(mode=0o700)
    try:
        with _translate("backup_invalid"):
            _free(settings, stream.seek(0, os.SEEK_END))
            with tempfile.TemporaryFile(dir=root) as packed:
                encrypted = _unwrap(stream, packed, password)
                manifest = _unpack(settings, packed, root)
            _require(manifest["encrypted"] is encrypted and manifest["overrides"] is (root / APP).exists())
            keys = json.loads((root / KEYS).read_bytes())
            secret, encryption = keys["secret"], keys["encryption"]
            _require(isinstance(secret, str) and secret and isinstance(encryption, str))
            if _external(settings):
                _require(settings.secret_key == secret and settings.encryption_key == encryption, "backup_wrong_key")
            vault = Vault(encryption)
            _check_settings(settings, root, vault)
            info = _check_db(root / DB, vault, imported=True)
            _require(all(manifest[k] == v for k, v in info.items()))
            db = Database(root / DB)
            try:
                db.migrate()
            finally:
                db.close()
            preview_compatibility(settings, root / DB)
            check_catalog(settings, root / DB, root / CATALOG)
            (root / MANIFEST).unlink()
            # Only our own inventory authenticates staged files at the commit point.
            (root / "inventory.json").write_bytes(_json(inventory(root)))
            return manifest
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def queue_restore(settings, token):
    from .backup_restore import verify

    root = _stage(settings, token)
    _require(root.is_dir() and not root.is_symlink())
    _require(time.time() - root.stat().st_mtime <= 3600, "backup_invalid")
    with _translate("backup_invalid"):
        verify(root)
        pending = settings.data_dir / ".restore-pending"
        _require(not pending.exists() and not review_required(settings), "backup_busy")
        root.rename(pending)


def review_required(settings):
    return (settings.data_dir / ".restore-review").exists()


def finish_review(settings):
    from .backup_restore import finish

    _require(review_required(settings))
    with _translate("backup_failed"):
        finish(settings)
