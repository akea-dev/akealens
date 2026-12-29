"""Quarantine accounting and explicitly opted-in cleanup of failed recordings."""
import logging
import os
import re
import shutil
import stat
import threading
from pathlib import Path

from durable_files import ensure_dir, sync_dir, sync_file, write_json
from recorder.journal import read_journal, saved_id

log = logging.getLogger("akealens")
LOCK = threading.RLock()
GB = 1024 ** 3
EVENT_ID = re.compile(r"\d{1,18}")
RECOVERY_BYTES = 2 * GB
RECOVERY_FILES = 4096
RECOVERY_SETS = 32


def _inventory(root):
    """Return (directory, logical bytes, completion time) without following links."""
    if root.is_symlink() or not root.is_dir():
        return []
    entries = []
    for folder in root.iterdir():
        if not EVENT_ID.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        try:
            size = sum(p.stat().st_size for p in folder.iterdir()
                       if not p.is_symlink() and p.is_file())
            marker = folder / "event.json"
            completed = marker.stat().st_mtime if not marker.is_symlink() and marker.is_file() else None
            entries.append((folder, size, completed))
        except FileNotFoundError:
            continue
    return entries


def quarantine_usage(work):
    with LOCK:
        entries = _inventory(Path(work) / "buffer" / "quarantine")
        return len(entries), sum(size for _, size, _ in entries)


def _link(source, target):
    try:
        os.link(source, target, follow_symlinks=False)
    except FileExistsError:
        if target.is_symlink() or not target.samefile(source):
            raise OSError('Conflicting recording recovery file')


def preserve_recovery(work, primary, others, reason):
    """Pin closed files without copying payloads. Caller holds LOCK until handoff.

    Use a separate range from epoch-microsecond clip IDs. A crash and retry
    with the same primary inode must find the same links. Refuse to overwrite
    other evidence or prune the rolling buffer when protection fails.
    """
    root = work / 'buffer' / 'quarantine'
    if root.is_symlink() or root.parent.is_symlink():
        raise OSError('Unsafe recovery directory')
    identity = str(9 * 10**17 + primary.lstat().st_ino % 10**17)
    folder = root / identity
    if folder.is_symlink():
        raise OSError('Unsafe recovery directory')
    retained = [row for row in _inventory(root) if row[0] != folder and row[0].name.startswith('9')
                and len(row[0].name) == 18]
    size = sum(row[1] for row in retained)
    files = [primary]
    for path in others:
        if len(files) >= RECOVERY_FILES:
            raise OSError('Too many uncertain recording files for automatic recovery')
        files.append(path)
    for path in files:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError('Invalid recording recovery input')
        size += info.st_size
    if len(retained) >= RECOVERY_SETS or size > RECOVERY_BYTES:
        raise OSError('Recording recovery limit reached. Inspect buffer/quarantine before retrying')
    ensure_dir(folder)
    for path in files:
        _link(path, folder / path.name)
        sync_file(path)
    if reason == 'journal':
        # Retain the historical diagnostics path until opted-in cleanup.
        _link(primary, work / f'motion-journal.corrupt-{identity}.json')
        sync_dir(work)
    write_json(folder / 'event.json', dict(reason=reason, files=len(files)))
    return folder


def prune_quarantine(work, now, *, keep_days=0, quota_gb=0):
    """Only remove completed events, never pending journal entries.

    Defaults are intentionally non-destructive. Limits are per camera; byte
    accounting is logical (shared hardlinks may overstate physical usage).
    Incomplete quarantines are retained for manual recovery.
    """
    if not (keep_days or quota_gb):
        return 0
    work = Path(work)
    with LOCK:
        journal = work / "motion-journal.json"
        try:
            data = read_journal(journal)
            pending = data["pending"]
            if not isinstance(pending, list):
                return 0
            if data.get("active") is not None:
                pending = pending + [data["active"]]
            protected = {str(saved_id(item)) for item in pending}
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            return 0  # uncertain journal: preserve every recovery candidate
        entries = _inventory(work / "buffer" / "quarantine")
        used = sum(size for _, size, _ in entries)
        limit = int(quota_gb * GB)
        removed = 0
        for folder, size, completed in sorted(entries, key=lambda item: item[2] or 0):
            if completed is None or folder.name in protected:
                continue
            expired = bool(keep_days and now - completed >= keep_days * 86400)
            over = bool(quota_gb and used > limit)
            if not (expired or over):
                continue
            try:
                alias = work / f'motion-journal.corrupt-{folder.name}.json'
                original = folder / 'motion-journal.json'
                if original.is_file() and not original.is_symlink() and original.samefile(journal):
                    continue
                if (not alias.is_symlink() and not original.is_symlink() and alias.is_file()
                        and original.is_file() and alias.samefile(original)):
                    alias.unlink()
                shutil.rmtree(folder)
            except OSError:
                log.warning("quarantine cleanup failed for %s", folder.name)
                continue
            used -= size
            removed += 1
            log.warning("quarantine event %s removed by configured retention", folder.name)
        return removed
