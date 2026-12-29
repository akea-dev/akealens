"""Local usage and storage settings."""
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from flask import redirect, render_template, request
from .retention import local_storages
from .quarantine import quarantine_usage
from .cameras import camera_data_dir
from .pending import size_label
from .i18n import t
from .settings_form import editor


def register(app):
    state = app.extensions['akealens']
    settings, db, vault = state['settings'], state['db'], state['vault']

    @app.get('/storage')
    @app.admin_required
    def storage_legacy():
        return redirect('/settings/storage')

    @app.get('/settings/storage')
    @app.admin_required
    def storage_page():
        if request.args.get('tab') == 'settings':
            # Policy edits need no archive enumeration or duration lookups.
            return render_template('storage.html', **editor(settings, app.secret_key, 'storage'))
        user = app.current_user()
        keep, quota = settings.local_keep_days, settings.local_quota_gb
        path = Path(settings.local_root)
        disk = None
        try:
            disk = shutil.disk_usage(path if path.exists() else settings.data_dir)
        except OSError:
            pass
        cameras, count, usage, today_bytes, oldest = [], 0, 0, 0, None
        from datetime import date
        today = date.today().isoformat()
        problem = False
        unresolved = 0

        def account_extra(size):
            nonlocal unresolved
            unresolved += size

        duration_seconds, indexed_count = 0, 0
        for storage in local_storages(settings, db, vault, state['resolver'], user):
            try:
                items, keys, used = storage.inventory(include_keys=True, unresolved=account_extra)
                count += len(items)
                usage += used
                today_bytes += sum(item.size or 0 for item in items if item.day == today)
                if items:
                    first_day = min(item.day for item in items)
                    oldest = min(oldest or first_day, first_day)
                camera = db.camera_by_id(int(storage.root.name.split('-')[-1]))
                cameras.append({'name': camera['name'] if camera else storage.root.name, 'count': len(items), 'used': size_label(used), 'bytes': used})
                index = camera_data_dir(settings, camera) / 'timeline-index.sqlite3' if camera else None
                if index and index.is_file() and not index.is_symlink():
                    try:
                        with closing(sqlite3.connect(index.resolve().as_uri()+'?mode=ro', uri=True, timeout=.2)) as cache:
                            if cache.execute('PRAGMA user_version').fetchone()[0] < 1:
                                continue  # pre-validation duration cache
                            for offset in range(0, len(keys), 500):
                                batch = keys[offset:offset + 500]
                                marks = ','.join('?' for _ in batch)
                                total, count_indexed = cache.execute(
                                    f'SELECT SUM(value), COUNT(*) FROM durations WHERE value>0 AND key IN ({marks})',
                                    batch).fetchone()
                                duration_seconds += total or 0
                                indexed_count += count_indexed
                    except sqlite3.Error:
                        pass  # missing/locked optional index must not break storage settings
            except (OSError, ValueError):
                problem = True
        quarantine_count, quarantine_bytes = 0, 0
        for camera in db.all_cameras():
            try:
                n, size = quarantine_usage(camera_data_dir(settings, camera))
                quarantine_count += n
                quarantine_bytes += size
            except OSError:
                problem = True
        for camera in cameras:
            camera['share'] = round(100 * camera['bytes'] / usage, 1) if usage else None
        return render_template('storage.html', quarantine_count=quarantine_count,
                               extra=size_label(unresolved) if unresolved and not problem else None,
                               quarantine_size=size_label(quarantine_bytes), disk=disk, disk_percent=round(100 * disk.used / disk.total, 1) if disk and disk.total else None,
                               disk_total=size_label(disk.total) if disk else '–', disk_used=size_label(disk.used) if disk else '–',
                               disk_free=size_label(disk.free) if disk else '–', usage=size_label(usage), count=count, oldest=oldest,
                               today_bytes=size_label(today_bytes), cameras=cameras, path=str(path), problem=problem,
                               duration_label=t("duration_hm", hours=int(duration_seconds)//3600, minutes=(int(duration_seconds)%3600)//60), indexed_count=indexed_count,
                               keep=keep, quota=quota,
                               is_admin=user['role']=='admin')

    @app.post('/storage/local')
    @app.admin_required
    def storage_local():
        # Legacy endpoint must not mutate retired per-account limits.
        return redirect('/settings')
