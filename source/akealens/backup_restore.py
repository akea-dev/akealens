"""Apply a validated backup only from the process entry point, before opening SQLite."""
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile

from .backup import (APP, CATALOG, DB, KEYS, SCHEDULE, _digest, _free, _json, _require,
                     _snapshot, cleanup_stages)
from .backup_catalog import check_catalog, write_catalog

log = logging.getLogger("akealens.backup")
REVIEW = ".restore-review"
PENDING = ".restore-pending"
JOURNAL = ".restore-transaction"
LOCAL_KEY = "installation.key"
FILES = (DB, APP, LOCAL_KEY, SCHEDULE, "backup-status.json", REVIEW)


def _sync(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def inventory(path):
    result = {}
    for item in path.iterdir():
        _require(item.is_file() and not item.is_symlink())
        if item.name != "inventory.json":
            result[item.name] = _digest(item)
    return result


def verify(root):
    _require(not root.is_symlink())
    files = inventory(root)
    _require(DB in files and files == json.loads((root / "inventory.json").read_bytes()))


def _copy_file(source, dest):
    # Independent directory entries and inodes keep rollback copies immutable
    # even when Akealens opens and subsequently modifies the new database.
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".restoring-")
    try:
        with os.fdopen(fd, "wb") as output, source.open("rb") as stream:
            shutil.copyfileobj(stream, output, 128 * 1024)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _replace(root, source):
    # Only called without an active database connection. A pre-existing WAL
    # was included in the rollback snapshot and must not attach to another DB.
    for suffix in ("-wal", "-shm", "-journal"):
        (root / (DB + suffix)).unlink(missing_ok=True)
    for name in FILES:
        if (source / name).is_file():
            _copy_file(source / name, root / name)
        else:
            (root / name).unlink(missing_ok=True)
    _sync(root)


def _checkpoint(root):
    rollback = root / (".restore-rollback-" + secrets.token_hex(12))
    rollback.mkdir(mode=0o700)
    for name in FILES:
        entry = root / name
        _require(not entry.is_symlink())
        if name == DB:
            _snapshot(entry, rollback / name)
        elif entry.is_file():
            _copy_file(entry, rollback / name)
    (rollback / "inventory.json").write_bytes(_json(inventory(rollback)))
    for path in rollback.iterdir():
        _sync(path)
    _sync(rollback)
    _sync(root)
    verify(rollback)
    return rollback


def _protect_archive(settings, staged, rollback):
    """An older snapshot may not remove newer restrictions or recycle camera IDs."""
    with closing(sqlite3.connect(staged / DB)) as out, closing(sqlite3.connect(rollback / DB)) as old:
        cameras = dict(out.execute("SELECT id,user_id FROM cameras"))
        current = dict(old.execute("SELECT id,user_id FROM cameras"))
        _require(not old.execute("SELECT 1 FROM camera_deletions LIMIT 1").fetchone())
        _require(all(current[cid] == cameras[cid] for cid in cameras.keys() & current.keys()))
        with out:
            old_seq = old.execute("SELECT seq FROM sqlite_sequence WHERE name='cameras'").fetchone()
            if old_seq:
                if not out.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='cameras'", old_seq).rowcount:
                    out.execute("INSERT INTO sqlite_sequence(name,seq) VALUES ('cameras',?)", old_seq)
            for row in old.execute("SELECT * FROM recording_deletions"):
                if row[0] in cameras:
                    out.execute("INSERT OR REPLACE INTO recording_deletions VALUES (?,?,?,?,?,?)", row)
            for origin, user, camera in old.execute(
                    "SELECT origin,username,camera_id FROM user_camera_exclusions JOIN users ON user_id=id"):
                if camera in cameras:
                    out.execute("INSERT OR IGNORE INTO user_camera_exclusions SELECT id,? FROM users "
                                "WHERE origin=? AND username=?", (camera, origin, user))

            # Never replay an older remote-delete request or send stale local
            # files to the NAS. The normal indexer rediscovers pending uploads.
            out.execute("DELETE FROM nas_jobs WHERE status IN ('delete','waiting')")
            if current:
                def location(c):
                    row = c.execute("SELECT value FROM application_meta WHERE key='nas'").fetchone()
                    cfg = json.loads(row[0]) if row else {}
                    return tuple(cfg.get(k) for k in ("host", "share", "folder", "namespace"))

                if old.execute("SELECT 1 FROM nas_jobs LIMIT 1").fetchone() or out.execute(
                        "SELECT 1 FROM nas_jobs LIMIT 1").fetchone():
                    _require(location(old) == location(out), "backup_incompatible")
                    # For an existing NAS the current catalog owns all newer
                    # receipts and deletions. Do not revive a missing remote job.
                    out.execute("DELETE FROM nas_jobs")
                    for row in old.execute("SELECT * FROM nas_jobs WHERE status NOT IN ('delete','waiting')"):
                        if row[1] in cameras:
                            out.execute("INSERT INTO nas_jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", row)
                    out.commit()
                    (staged / CATALOG).unlink()
                    write_catalog(settings, staged / DB, staged / CATALOG)


def _prepare(settings, staged, rollback):
    root = settings.data_dir
    keys = json.loads((staged / KEYS).read_bytes())
    if settings.encryption_key or settings.secret_key:
        _require(keys["encryption"] == settings.encryption_key and keys["secret"] == settings.secret_key)
        if (root / LOCAL_KEY).exists():
            _copy_file(root / LOCAL_KEY, staged / LOCAL_KEY)
    else:
        secret = keys["secret"]
        # Externally supplied cookie secrets can have a different encoding.
        # Login sessions were invalidated, so the destination can rotate it.
        if not re.fullmatch("[a-fA-F0-9]{64}", secret):
            secret = secrets.token_hex(32)
        (staged / LOCAL_KEY).write_text(secret + "\n" + keys["encryption"] + "\n", encoding="ascii")
    _protect_archive(settings, staged, rollback)
    check_catalog(settings, staged / DB, staged / CATALOG)
    (staged / CATALOG).rename(staged / REVIEW)


def commit_startup(settings):
    """Only retire the journal after the new database and app opened successfully."""
    root = settings.data_dir
    if (root / JOURNAL).exists():
        (root / JOURNAL).unlink()
        _sync(root)


def rollback_startup(settings):
    root = settings.data_dir
    journal = root / JOURNAL
    if not journal.exists():
        return
    name = journal.read_text(encoding="ascii")
    _require(re.fullmatch(r"\.restore-rollback-[a-f0-9]{24}", name))
    previous = root / name
    verify(previous)
    _replace(root, previous)
    # Never reapply a failed restore on the next restart.
    if (root / PENDING).exists():
        shutil.rmtree(root / PENDING)
    commit_startup(settings)
    log.error("Interrupted restore rolled back before startup")


def begin_startup(settings):
    """Call with the raw (pre-installation-key) Settings before opening the DB."""
    root = settings.data_dir
    rollback_startup(settings)
    cleanup_stages(settings, startup=True)
    pending = root / PENDING
    if not pending.exists():
        return
    try:
        verify(pending)
        _require(not (root / REVIEW).exists())
        _free(settings, 2 * ((root / DB).stat().st_size + (pending / DB).stat().st_size))
        previous = _checkpoint(root)
        _prepare(settings, pending, previous)
        # Write-ahead marker. A power interruption at any point after the
        # marker becomes durable restores the entire previous set next boot.
        stamp = pending / "rollback"
        stamp.write_text(previous.name, encoding="ascii")
        _sync(stamp)
        os.replace(stamp, root / JOURNAL)
        _sync(root)
        _replace(root, pending)
        shutil.rmtree(pending)
        _sync(root)
    except Exception:
        if (root / JOURNAL).exists():
            rollback_startup(settings)
        elif pending.is_dir() and not pending.is_symlink():
            shutil.rmtree(pending)
        else:
            raise
        log.error("Restore failed, keeping the previous installation")


def finish(settings):
    """Only an administrator who has reviewed the destination may resume work."""
    root = settings.data_dir
    check_catalog(settings, root / DB, root / REVIEW, publish=True)
    (root / REVIEW).unlink()
    _sync(root)


def install_restart(app):
    import signal
    import threading

    # Some container entrypoints inherit SIGINT ignored from the launching shell.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    restart = threading.Event()

    def request_restart():
        if not restart.is_set():
            restart.set()
            # Return the confirmation page before entering the existing shutdown
            # path. A fresh interpreter drops every previous database handle.
            timer = threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGINT))
            timer.daemon = True
            timer.start()

    app.extensions["akealens"]["restart_for_restore"] = request_restart
    return restart


def restrict_review(app):
    from flask import abort, redirect, request, url_for

    @app.before_request
    def review_gate():
        if request.endpoint in {"login", "login_post", "logout", "healthz", "static", "frontend_version"}:
            return
        who = app.current_user()
        if who is None:
            return redirect(url_for("login"))
        if who["role"] != "admin":
            abort(403)
        # No unattended or interactive live/media operations on an archive
        # whose ownership and retention settings have not yet been accepted.
        if request.endpoint in {"backup_settings", "backup_restore", "admin", "storage_page"}:
            return
        if request.endpoint and request.endpoint.startswith("admin_"):
            return
        if request.method == "GET" and request.path.startswith("/settings/"):
            return
        if request.method == "GET":
            return redirect(url_for("backup_settings"))
        abort(403)
