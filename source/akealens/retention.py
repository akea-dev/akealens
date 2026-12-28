"""Global rotation of finalized archives, once per camera. Pending clips are retained."""
import logging
import re
import shutil
import sqlite3
from collections import defaultdict
from timeline_index import discard_media
from timeline_metadata import file_key, read_metadata
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from akealens_storage.base import StorageError
from akealens_storage.local import LocalStorage

from .cameras import camera_data_dir
from .storage import build, resolve
from .integrity import mark_removal

log = logging.getLogger("akealens.web")
GB = 1024 ** 3
PREFIX = "Tapo"
NEARLY_FULL = 0.95


def local_storages(settings, db, vault, resolver, user):
    """One local archive per system camera, using its existing archive namespace."""
    destinations = [resolve(settings, db, vault, user["id"])]
    found, seen = [], set()
    for resolved in destinations:
        if resolved.kind != "local":
            continue
        for camera in db.all_cameras():
            ctx = SimpleNamespace(data_dir=camera_data_dir(settings, camera), playlist_prefix=PREFIX)
            try:
                storage = build(resolved, settings, ctx, resolver)
            except StorageError:
                continue
            if isinstance(storage, LocalStorage) and str(storage.root) not in seen:
                seen.add(str(storage.root))
                found.append(storage)
    return found


def _free_bytes(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _remove(storage, item):
    """Delete one video; returns the bytes freed (None if only part may have succeeded)."""
    try:
        return storage.remove(item.day, item.name)
    except (OSError, StorageError) as err:
        log.warning("could not delete %s: %s", item.name, err)
        return None


_EVENT = re.compile(r'\bevent (\d{2})-(\d{2})-(\d{2})(?:_(\d{1,18}))?\.(?:mp4|mov)$')


def recording_order(pair):
    """Keep local day expiry ordered, using receipt time within repeated hours."""
    item, storage = pair
    match = _EVENT.search(item.name)
    micros = 0
    if match:
        try:
            local = datetime.fromisoformat(item.day).replace(
                hour=int(match[1]), minute=int(match[2]), second=int(match[3]))
            # Legacy names have no fold information. Use the first occurrence.
            micros = int(local.timestamp()) * 1_000_000
            if match[4]:
                stamp = int(match[4])
                # Disregard corrupt suffixes but tolerate a changed archive zone.
                if abs(stamp - micros) <= 86400 * 1_000_000:
                    micros = stamp
        except (ValueError, OverflowError, OSError):
            pass
    return item.day, micros, item.name, str(storage.root)


def run_local_retention(settings, db, vault, resolver, now, free_bytes=_free_bytes, *, integrity=None):
    """Apply the three rules once. Returns the state the pages use for their warnings:
    {"disk_low": bool, "free_gb": float | None, "shared": {"used", "limit", "full", "trimmed", "keep_days"}}."""
    state = {"disk_low": False, "free_gb": None}
    everyone = local_storages(settings, db, vault, resolver, {'id': 0})
    keep_days, quota_gb = settings.local_keep_days, settings.local_quota_gb
    limit = int(quota_gb * GB)
    minimum = int(settings.disk_min_free_gb * GB)
    volume = Path(settings.local_root) if Path(settings.local_root).exists() else settings.data_dir
    free = free_bytes(volume) if minimum > 0 else None
    low = free is not None and free < minimum
    cutoff = (now.date() - timedelta(days=keep_days)).isoformat() if keep_days else None
    records = []
    used = 0
    unresolved = 0
    def account_extra(size):
        nonlocal unresolved
        unresolved += size

    for storage in everyone:
        items, _, size = storage.inventory(include_videos=bool(cutoff or limit or low),
                                           unresolved=account_extra if limit else None)
        records.extend((item, storage) for item in items)
        used += size
    uncertain = False
    trimmed = 0
    removed_keys = defaultdict(list)
    nas = vars(db).get('nas')
    if nas and nas.active:
        nas.used = used - unresolved
        nas.wake.set()
    # Keep accounting above unconditional. Only parse timestamps (including
    # repeated local hours) when at least one eviction rule can apply.
    elif low or (limit and used - unresolved > limit) or (cutoff and any(item.day < cutoff for item, _ in records)):
        records.sort(key=recording_order)
        for item, storage in records:
            expired = cutoff and item.day < cutoff
            over_quota = not uncertain and limit and used - unresolved > limit
            if not (expired or over_quota or (free is not None and free < minimum)):
                break
            path = storage._folder(item.day) / item.name
            try:
                key = file_key(path)
            except OSError:
                uncertain = True
                continue
            if nas and nas.config.get('secret') and (job := nas.row(path)):
                # Disabling pauses network work. Never orphan a receipt or an in-flight upload.
                if job['status'] != 'expired':
                    continue
                db._run("DELETE FROM nas_jobs WHERE path=? AND status='expired'", (str(path),))
            evidence = read_metadata(path) if integrity is None or integrity.enabled else None
            freed = _remove(storage, item)
            if freed is None or freed < item.size:
                # The recording may already be gone. Suspend quota decisions until
                # the next pass, but still honor independent age/reserve rules.
                uncertain = True
            else:
                used -= freed
            removed = not path.exists()
            if removed:
                mark_removal(db, int(storage.root.name.rsplit('-', 1)[-1]), item.day, item.name,
                             evidence, now.timestamp())
                db._run('DELETE FROM recording_deletions WHERE path=?', (str(path),))
                removed_keys[storage.root].append(key)
            if over_quota and not expired and removed:
                trimmed += 1
            if free is not None and free < minimum:
                free = free_bytes(volume)
    for root, keys in removed_keys.items():
        index = settings.data_dir / 'users' / root.parent.name / root.name / 'timeline-index.sqlite3'
        try:
            discard_media(index, keys)
        except (OSError, sqlite3.Error):
            log.warning('Could not prune optional recording index during retention')
    if uncertain:
        # At most one additional inventory even with many sidecar failures.
        unresolved = 0
        used = sum(storage.inventory(include_videos=False, unresolved=account_extra)[2]
                   for storage in everyone)
    if unresolved:
        log.warning('Archive contains %d bytes outside finalized recordings', unresolved)
    state['shared'] = {'used': used, 'unresolved': unresolved, 'limit': limit,
                       'full': bool(limit and (trimmed or used - unresolved >= NEARLY_FULL * limit)),
                       'trimmed': trimmed, 'keep_days': keep_days}
    # Preserve a known warning if the final sample failed. Never evict on unknown space.
    state['disk_low'] = low if free is None else free < minimum
    state['free_gb'] = None if free is None else round(free / GB, 2)
    return state
