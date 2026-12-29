"""Quarantine accounting and explicitly opted-in cleanup of failed recordings."""
import json
import logging
import re
import shutil
import threading
from pathlib import Path
from recorder.journal import saved_id

log = logging.getLogger("akealens")
LOCK = threading.RLock()
GB = 1024 ** 3
EVENT_ID = re.compile(r"\d{1,18}")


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
            if journal.is_symlink():
                return 0
            data = json.loads(journal.read_text())
            pending = data["pending"]
            if not isinstance(pending, list):
                return 0
            if data.get("active") is not None:
                pending = pending + [data["active"]]
            protected = {str(saved_id(item)) for item in pending}
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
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
                shutil.rmtree(folder)
            except OSError:
                log.warning("quarantine cleanup failed for %s", folder.name)
                continue
            used -= size
            removed += 1
            log.warning("quarantine event %s removed by configured retention", folder.name)
        return removed
