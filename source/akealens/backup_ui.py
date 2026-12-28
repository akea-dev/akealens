"""Administrator-only downloads, bounded uploads and offline restore requests."""
from datetime import datetime
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

from flask import abort, flash, redirect, render_template, request, send_file, session, url_for

from . import backup, nas
from .auth_local import LoginLimiter, verify_password
from .backup_i18n import bt
from .backup_schedule import Scheduler, password_from
from .i18n import t

CHUNK = 512 * 1024
ERRORS = ('backup_invalid', 'backup_incompatible', 'backup_wrong_key', 'backup_busy',
          'backup_failed', 'mismatch', 'needs_password', 'confirm_clear', 'stale', 'separate')


def error_message(error):
    code = str(error)
    if code in nas.ERRORS:
        return t(code)
    return bt(code if code in ERRORS else 'backup_failed')


class Upload:
    """One unlinked private upload per server. Never trust a client filename."""

    def __init__(self, settings):
        self.settings = settings
        self.stream = self.timer = self.owner = None
        self.lock = threading.Lock()

    def _close(self):
        if self.timer:
            self.timer.cancel()
        if self.stream:
            self.stream.close()
        self.stream = self.owner = self.timer = None

    def _expire(self):
        with self.lock:
            if threading.current_thread() is self.timer:
                self._close()

    def append(self, sid, token, offset, total, chunk):
        if not (0 < len(chunk) <= CHUNK and 0 <= offset < offset + len(chunk) <= total <= backup.MAX_UPLOAD):
            raise ValueError('backup_invalid')
        with self.lock:
            if not offset:
                if self.owner and self.owner[0] != sid:
                    raise ValueError('backup_busy')
                self._close()
                token = secrets.token_hex(16)
                self.stream = tempfile.TemporaryFile(dir=self.settings.data_dir)
                self.owner = (sid, token, total)
            if self.owner != (sid, token, total) or self.stream.tell() != offset:
                raise ValueError('backup_invalid')
            try:
                reserve = max(64 * 1024**2, self.settings.disk_min_free_gb * 1024**3)
                if shutil.disk_usage(self.settings.data_dir).free < reserve + len(chunk):
                    raise ValueError('backup_failed')
                if self.timer:
                    self.timer.cancel()
                self.stream.write(chunk)
                self.timer = threading.Timer(600, self._expire)
                self.timer.daemon = True
                self.timer.start()
            except Exception:
                self._close()
                raise
            return token

    def take(self, sid, token):
        with self.lock:
            if not self.owner or self.owner[:2] != (sid, token) or self.stream.tell() != self.owner[2]:
                raise ValueError('backup_invalid')
            stream, self.stream = self.stream, None
            self._close()
            stream.seek(0)
            return stream


def register(app):
    state = app.extensions['akealens']
    settings = state['settings']
    uploads = Upload(settings)
    download_attempts = LoginLimiter()
    scheduler = state['backup_scheduler'] = Scheduler(state)
    app.jinja_env.globals.update(bt=bt, backup_error=error_message, backup_status=scheduler.snapshot,
                                 backup_hold=lambda: backup.review_required(settings))

    def home():
        return redirect(url_for('backup_settings'))

    def check_admin():
        who = app.current_user(refresh=True)
        if not who or who['role'] != 'admin':
            abort(403)
        return who

    def render(preview=None, token=None, restarting=False):
        return render_template('backup/settings.html', report=scheduler.snapshot(), preview=preview,
                               token=token, restarting=restarting, zone=time.strftime('%Z'),
                               reuse=bool(state['nas'].config.get('secret')), limit=backup.MAX_UPLOAD)

    @app.get('/admin/backup')
    @app.admin_required
    def backup_settings():
        return render()

    @app.post('/admin/backup/download')
    @app.admin_required
    def backup_download():
        try:
            # Serialize the memory-intensive password checks as well as the snapshots.
            with scheduler.exclusive(), tempfile.TemporaryDirectory(dir=settings.data_dir) as folder:
                who = check_admin()
                uid = who['id']
                if download_attempts.blocked(uid):
                    flash('Too many attempts. Wait a minute and try again.', 'danger')
                    return home()
                supplied = request.form.get('admin_confirm_password')
                if not supplied or not verify_password(supplied, who['password_hash']):
                    download_attempts.fail(uid)
                    flash('password_wrong', 'danger')
                    return home()
                download_attempts.reset(uid)
                password = password_from(request.form)
                name = datetime.now().strftime('akealens-backup-%Y-%m-%d_%H-%M-%S.akeabackup')
                path = Path(folder) / name
                backup.create_backup(settings, path, password)
                current = check_admin()
                if current['id'] != uid or current['password_hash'] != who['password_hash']:
                    abort(403)
                scheduler._save(manual=time.time(), manual_encrypted=bool(password))
                # The container runs on Linux. The response owns the open file
                # descriptor, so its on-disk name can be removed immediately.
                stream = path.open('rb')
                try:
                    response = send_file(stream, as_attachment=True, download_name=name,
                                         mimetype='application/octet-stream', conditional=False)
                    response.content_length = path.stat().st_size
                    response.headers['Cache-Control'] = 'private, no-store'
                    response.headers['Referrer-Policy'] = 'no-referrer'
                    return response
                except Exception:
                    stream.close()
                    raise
        except (OSError, ValueError) as exc:
            flash(error_message(exc), 'danger')
            return home()

    @app.post('/admin/backup/schedule')
    @app.admin_required
    def backup_schedule():
        action = request.form.get('action')
        try:
            with scheduler.exclusive():
                if backup.review_required(settings):
                    raise ValueError('backup_busy')
                if action == 'pause':
                    scheduler.pause()
                elif action == 'run':
                    scheduler.request_run()
                elif action in ('save', 'test'):
                    scheduler.configure(request.form, test=action == 'test')
                else:
                    abort(400)
                if action == 'test' and request.accept_mimetypes.best == 'application/json':
                    return {'message': t('nas_test_ok')}
                flash(t('nas_test_ok') if action == 'test' else bt('queued') if action == 'run' else t('settings_saved'), 'success')
        except (ValueError, OSError, KeyError) as exc:
            if action == 'test' and request.accept_mimetypes.best == 'application/json':
                return {'message': error_message(exc)}, 400
            flash(error_message(exc), 'danger')
        return home()

    @app.post('/admin/backup/upload')
    @app.admin_required
    def backup_upload():
        if request.mimetype != 'application/octet-stream' or not (0 < (request.content_length or 0) <= CHUNK):
            abort(400)
        try:
            with scheduler.exclusive():
                ident = uploads.append(session['sid'], request.headers.get('X-Upload-Id'),
                                       int(request.headers.get('X-Upload-Offset', '')),
                                       int(request.headers.get('X-Upload-Size', '')), request.get_data())
            return {'id': ident}
        except (ValueError, OSError) as exc:
            return {'error': error_message(exc)}, 400

    @app.post('/admin/backup/validate')
    @app.admin_required
    def backup_validate():
        try:
            with scheduler.exclusive(), uploads.take(session['sid'], request.form.get('upload')) as stream:
                old = session.pop('backup_preview', None)
                if old:
                    backup.discard_stage(settings, old)
                token = secrets.token_hex(16)
                password = request.form.get('backup_password', '') if backup.is_encrypted(stream) else ''
                manifest = backup.validate_backup(settings, stream, password, token)
                check_admin()
                session['backup_preview'] = token
                return render(manifest, token)
        except (ValueError, OSError) as exc:
            flash(error_message(exc), 'danger')
            return home()

    @app.post('/admin/backup/restore')
    @app.admin_required
    def backup_restore():
        try:
            with scheduler.exclusive():
                token = session.get('backup_preview')
                action = request.form.get('action')
                if action != 'resume' and (not token or request.form.get('token') != token):
                    abort(400)
                if action == 'cancel':
                    session.pop('backup_preview', None)
                    backup.discard_stage(settings, token)
                    return home()
                if not request.form.get('confirm') or not state.get('restart_for_restore'):
                    raise ValueError('backup_invalid')
                check_admin()
                if action == 'restore':
                    backup.queue_restore(settings, token)
                    scheduler.stop.set()
                    scheduler.wake.set()
                elif action == 'resume' and backup.review_required(settings):
                    backup.finish_review(settings)
                else:
                    abort(400)
                session.clear()
                state['restart_for_restore']()
                return render(restarting=True)
        except (ValueError, OSError) as exc:
            flash(error_message(exc), 'danger')
            return home()
