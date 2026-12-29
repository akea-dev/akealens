"""Read-only settings review. No archive lock or disk mutation."""
from datetime import datetime, timedelta
from pathlib import Path
import time

from akealens_storage.base import VIDEO_SUFFIXES, sidecar_stem
from .retention import GB, _free_bytes, local_storages, recording_order
from .runtime_settings import RECORD_KEYS, RESTART_KEYS

STORAGE = ('local_keep_days', 'local_quota_gb', 'disk_min_free_gb')
EVENT = ('motion_pre_seconds', 'motion_post_seconds', 'motion_events', 'motion_state_timeout')


def effects(before, after, startup):
    changes = {}
    warnings = set()
    for key, value in after.items():
        if before[key] == value:
            continue
        if key in RECORD_KEYS:
            hint = 'impact_restart'
            warnings.add(hint)
        elif key == 'native_audio':
            hint = 'hint_native_audio'
            warnings.add(hint)
        elif key in EVENT:
            hint = 'impact_event'
        elif key in STORAGE:
            hint = 'impact_space'
        elif key in RESTART_KEYS:
            hint = 'settings_restart_pending' if value != startup[key] else 'settings_saved'
            if value != startup[key]:
                warnings.add(hint)
        elif key == 'max_clip_seconds':
            hint = 'impact_rotate'
        elif key == 'daily_export_retention_minutes' and value < before[key]:
            hint = 'impact_temp'
            warnings.add(hint)
        elif key == 'live_video_copy' and not value:
            hint = 'impact_cpu'
            warnings.add(hint)
        else:
            hint = 'hint_' + key
        if key in ('turn_enabled', 'go2rtc_enabled') and not value:
            warnings.add('impact_remote')
        changes[key] = hint
    return changes, sorted(warnings)


def simulate(rows, policy, used, free, today):
    days, quota, reserve = (policy[k] for k in STORAGE)
    cutoff = (today - timedelta(days=days)).isoformat() if days else None
    total = count = 0
    oldest = newest = None
    for day, size in rows:
        if not ((cutoff and day < cutoff) or (quota and used-total > int(quota*GB))
                or (free is not None and free+total < int(reserve*GB))):
            break
        oldest = oldest or day
        newest = day
        total += size
        count += 1
    return dict(count=count, total=total, oldest=oldest, newest=newest)


def estimate(state, before, after):
    settings = state['settings']
    root = Path(settings.local_root)
    free = _free_bytes(root if root.exists() else settings.data_dir)
    result = dict(free=free, used=None, incomplete=True, pause=free is None or
                  free <= max(1, after['disk_min_free_gb'])*GB)
    if state.get('nas') and state['nas'].active:
        # A local-only eviction simulation cannot predict remote success.
        result['network'] = state['nas'].config['mode']
        return result
    deadline = time.monotonic() + 1.5
    budget = 50000
    def visit():
        nonlocal budget
        budget -= 1
        if budget < 0 or time.monotonic() > deadline:
            raise TimeoutError
    extra = []
    used = 0
    records = []
    try:
        for storage in local_storages(settings, state['db'], state['vault'], state['resolver'], {'id': 0}):
            visit()
            sizes = {}
            items, _, size = storage.inventory(unresolved=extra.append, visit=visit, sizes=sizes)
            used += size
            for item in items:
                stem = sidecar_stem(item.name)
                size = item.size + sum(sizes.get((item.day, stem+suffix), 0)
                                       for suffix in ('.chapters.txt', '.timeline.json'))
                records.append((recording_order((item, storage)), size))
        records.sort()
        visit()
    except (OSError, ValueError, OverflowError):
        return result
    rows = [(order[0], size) for order,size in records]
    today = datetime.now().date()
    old, new = (simulate(rows, policy, used-sum(extra), free, today) for policy in (before, after))
    result.update(used=used, incomplete=free is None, due=old, risk=new,
                  additional=max(0, new['total']-old['total']))
    return result


def sample_rate(settings, camera):
    """Read at most 24 recent, current duration entries without creating an index."""
    import sqlite3
    from contextlib import closing
    from timeline_metadata import file_key
    from .cameras import camera_data_dir

    index = camera_data_dir(settings, camera) / 'timeline-index.sqlite3'
    archive = Path(settings.local_root) / str(camera['user_id']) / f"camera-{camera['id']}"
    total = seconds = 0
    try:
        if index.is_symlink() or not index.is_file():
            return None
        with closing(sqlite3.connect(index.absolute().as_uri() + '?mode=ro', uri=True, timeout=.02)) as db:
            rows = db.execute('SELECT key,value FROM durations ORDER BY checked DESC LIMIT 24').fetchall()
        for key, duration in rows:
            path = Path(key.rsplit('|', 3)[0])
            if (not duration or not 5 <= duration <= 7200 or path.parent.parent != archive
                    or path.suffix not in VIDEO_SUFFIXES or path.is_symlink() or path.parent.is_symlink()):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_mtime < time.time()-7*86400 or file_key(path, stat) != key or not stat.st_size:
                continue
            total += stat.st_size
            seconds += duration
    except (ValueError, OSError, TypeError, sqlite3.Error):
        return None
    return total / seconds if seconds >= 60 else None


def continuous_forecast(state, selected=None):
    """Advisory continuous archive growth only. Never used by retention."""
    settings = state['settings']
    all_continuous = selected is None or settings.motion_events == 'Continuous'
    cameras = {c['id']: c for c in state['db'].all_enabled_cameras()
               if all_continuous or c.get('recording', {}).get('motion_events') == 'Continuous'}
    if selected is not None and not selected.get('manually_disabled'):
        cameras[selected['id']] = selected
    samples = {cid: sample_rate(settings, c) for cid, c in cameras.items()}
    assumed = 3000000 / 8 * 86400 / GB
    growth = sum(rate * 86400 / GB if rate else assumed for rate in samples.values())
    reserve = max(1, settings.disk_min_free_gb)

    def usable(root):
        free = _free_bytes(root)
        return None if free is None else max(0, free/GB - reserve)

    archive = usable(Path(settings.local_root))
    work = usable(settings.data_dir)
    estimate = {}
    if selected is not None and selected['id'] in samples:
        sample = samples[selected['id']]
        estimate.update(camera_daily=sample * 86400 / GB if sample else assumed, historical=bool(sample),
                        fallback_daily=assumed, stream=selected['stream'])
    return dict(names=[c['name'] for c in cameras.values()], assumed=sum(v is None for v in samples.values()), **estimate,
                daily=growth, archive=archive, work=work, reserve=reserve,
                quota=settings.local_quota_gb, age=settings.local_keep_days,
                network=bool(state.get('nas') and state['nas'].active))
