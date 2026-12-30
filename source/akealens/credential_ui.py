"""Administrator-only camera account forms. Probes run outside shared locks."""
from concurrent.futures import ThreadPoolExecutor
import re
import sqlite3

from flask import abort, flash, g, has_request_context, redirect, render_template, request, url_for

from .credential_profiles import KINDS, same_secret
from .crypto import VaultError
from .i18n import t


def _id(raw):
    if not re.fullmatch('[1-9][0-9]{0,17}', raw):
        raise ValueError('credential_profile_invalid')
    return int(raw)


def _password(value):
    if len(value) > 512 or '\x00' in value:
        raise ValueError('credential_profile_invalid')
    return '' if value == '••••••••' else value


def mode_for(db, camera, kind):
    if not camera:
        if db.credential_default(kind):
            return 'default'
        return 'none' if kind == 'tapo' else 'individual'
    if camera[f'inherit_{kind}']:
        return 'default'
    if camera[f'{kind}_profile']:
        return f"profile:{camera[f'{kind}_profile']}"
    if kind == 'tapo' and not (camera['has_tapo'] if 'has_tapo' in camera else db.talk_secret(camera['id'])):
        return 'none'
    return 'individual'


def assignments(db, vault, form, camera=None):
    """Parse both independent choices. Blank password preserves only an existing individual secret."""
    values = {}
    for kind in KINDS:
        field = 'camera_password' if kind == 'local' else 'tapo_password'
        password = _password(form.get(field, ''))
        user = form.get('camera_user', '').strip() if kind == 'local' else ''
        old_mode = mode_for(db, camera, kind)
        mode = form.get(f'{kind}_mode', 'individual' if not camera and (user or password) else old_mode)
        if mode.startswith('profile:'):
            profile_id = _id(mode[8:])
        elif mode in ('default', 'individual') or (kind == 'tapo' and mode == 'none'):
            profile_id = None
        else:
            raise ValueError('credential_profile_invalid')
        if form.get(f'save_{kind}_default') == '1' and (camera or mode != 'individual'):
            raise ValueError('credential_profile_invalid')
        values[f'{kind}_mode'] = mode
        values[f'{kind}_profile'] = profile_id
        selected = db.profile(kind, mode == 'default', profile_id)
        if selected:
            secret = selected['password_enc']
            username = selected['username_enc']
        elif mode == 'none':
            secret = None
        else:
            # Blank fields can keep only an individual login. For an explicit
            # match, reuse this site's effective tokens even when detaching
            # from a profile. PTZ targets and checks are bound to those tokens.
            keep = camera and old_mode == 'individual'
            if kind == 'local':
                if keep and 'camera_user' not in form:
                    try:
                        user = vault.decrypt(camera['username_enc'])
                    except VaultError:
                        raise ValueError('credential_defaults_missing') from None
                if not user or len(user) > 512 or '\x00' in user or (not keep and not password):
                    raise ValueError("Enter the camera account username and password (created in the Tapo app).")
                old = camera['username_enc'] if camera else None
                username = vault.encrypt(user)
                if same_secret(vault, old, username):
                    username = old
                old = camera['password_enc'] if camera else None
            else:
                old = db.talk_secret(camera['id']) if camera else None
                if not password and (camera or 'tapo_mode' in form) and not (keep and old):
                    raise ValueError('credential_defaults_missing')
            secret = vault.encrypt(password) if password else old
            if same_secret(vault, old, secret):
                secret = old
        if kind == 'local':
            values.update(username_enc=username, password_enc=secret)
        else:
            values.update(tapo_secret=secret)
    return values


def revoke(state, ids):
    if gateway := state.get('gateway'):
        for cid in ids:
            gateway.revoke(camera_id=cid)


def check_connection(state, camera, *, activate=True, reactivate=False, before_save=None):
    from .cameras import ProbeResult, safe_context
    from .security import UnsafeHost

    def require_access():
        if before_save:
            before_save()
        elif has_request_context() and getattr(g, 'managed_check', None) and not g.managed_check():
            abort(403)

    db, supervisor = state['db'], state.get('supervisor')
    try:
        ctx = safe_context(camera, state['vault'], state['settings'], resolver=state['resolver'])
        evidence = supervisor.rtsp_evidence(camera, ctx) if supervisor and hasattr(supervisor, 'rtsp_evidence') else None
        result = state['probe'](ctx, recorder_evidence=evidence) if evidence else state['probe'](ctx)
    except UnsafeHost as err:
        result = ProbeResult(False, False, False, f"That address is not allowed: {err}.")
    except VaultError:
        result = ProbeResult(False, False, False, 'The stored camera credentials cannot be read.')
    except (ValueError, OSError):
        result = ProbeResult(False, False, False, 'The connection test failed.')
    ptz_setup = None
    if (result.ok and activate and not camera['enabled'] and getattr(result, 'ptz_services', None)
            and db.needs_ptz_setup(camera['id'])):
        from .ptz_position import setup_home
        # The preceding probe may have outlived the grant. Discovery is
        # another camera request, and must also run outside shared locks.
        require_access()
        ptz_setup = setup_home(ctx, result.ptz_services)
    # Grant changes use the same lock. Keep the final check and activation
    # together, after all camera I/O has finished.
    with db._lock:
        require_access()
        saved = db.save_camera_check(camera, None, 'stream', result.ok,
                                     {'rtsp': result.rtsp, 'onvif': result.onvif, 'tcp': result.tcp,
                                      'rtsp_diagnostic': result.rtsp_diagnostic, 'video': getattr(result, 'video', '')},
                                     activation_error=(result.detail or '') if activate else None,
                                     reactivate=reactivate, ptz_setup=ptz_setup)
    if saved and result.ok and activate and supervisor and not camera['enabled']:
        supervisor.wake.set()
    return result, saved


def reconnect_results(state, ids, *, invalidate=True, before_save=None):
    """Return (outcome, name) per camera. Use None when no check was saved.

    Bound parallel probes to two per change. No timers or periodic credential lookups.
    """
    db = state['db']
    if supervisor := state.get('supervisor'):
        supervisor.credentials_changed(ids)
    if invalidate:
        state['live_manager'].invalidate(ids)

    def verify(cid):
        # Give the old stream time to release its RTSP slot without blocking
        # any unrelated camera or holding the shared access lock.
        if supervisor and (draining := getattr(supervisor, 'stopping', {}).get(cid)):
            draining.join(timeout=6)
        with state['live_manager'].camera_lock(cid):
            camera = db.camera_by_id(cid)
            if not camera or not camera['resume_after_check'] or db.camera_deletion(cid):
                return None, None
            result, saved = check_connection(state, camera, before_save=before_save)
            return result.ok if saved else None, camera['name']

    if len(ids) == 1:
        return [verify(ids[0])]
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix='verify-camera') as pool:
        return list(pool.map(verify, ids))


def reconnect(state, ids, *, invalidate=True):
    results = reconnect_results(state, ids, invalidate=invalidate)
    failed = [name for ok, name in results if ok is False]
    if failed:
        flash(t('credential_check_failed') + ' ' + ', '.join(failed)[:800], 'danger')
    return not failed


def register(app):
    state = app.extensions['akealens']
    db, vault = state['db'], state['vault']

    @app.template_global()
    def credential_mode(camera, kind):
        return mode_for(db, camera, kind)

    @app.template_global()
    def credential_profiles(kind):
        if (app.current_user() or {}).get('role') != 'admin':
            return []
        result = []
        for p in db.profiles(kind).values():
            item = dict(id=p['id'], name=p['name'], is_default=p['is_default'])
            result.append(item)
            if request.endpoint != 'admin_credentials':
                continue
            try:
                user = vault.decrypt(p['username_enc']) if kind == 'local' else ''
            except VaultError:
                user = ''
            item.update(username=user, cameras=[c for c in g.credential_sources
                                               if c[f'{kind}_profile'] == p['id']
                                               or p['is_default'] and c[f'inherit_{kind}']])
        return result

    @app.get('/admin/credentials')
    @app.admin_required
    def admin_credentials():
        g.credential_sources = db._all("""SELECT id,name,inherit_local,inherit_tapo,local_profile,tapo_profile,
                                         EXISTS(SELECT 1 FROM camera_talk WHERE camera_id=c.id) AS has_tapo
                                         FROM cameras c ORDER BY name,id""")
        return render_template('admin_credentials.html', credential_sources=g.credential_sources,
                               credential_states={kind: (bool(db.credential_default(kind)),
                                                         [c for c in g.credential_sources if c[f'inherit_{kind}']])
                                                  for kind in KINDS})

    @app.post('/settings/camera-credentials/<kind>')
    @app.admin_required
    def camera_defaults_save(kind):
        return save(kind, 'legacy')

    @app.post('/admin/credentials/<kind>')
    @app.admin_required
    def admin_credential_save(kind):
        action = request.form.get('action')
        if action not in ('save', 'delete', 'default', 'unset'):
            abort(400)
        return save(kind, action)

    def save(kind, action):
        form = request.form
        if kind not in KINDS or form.get('confirm') != 'yes':
            abort(400)
        username = form.get('username', '').strip()
        if len(username) > 512 or '\x00' in username or (kind == 'tapo' and username):
            abort(400)
        try:
            password = _password(form.get('password', ''))
            source = _id(form['source']) if form.get('source') else None
            profile_id = _id(form['profile_id']) if form.get('profile_id') else None
            expected = {_id(value) for value in form.getlist('affected')}
            with state['camera_access_lock']:
                if (app.current_user(refresh=True) or {}).get('role') != 'admin':
                    abort(403)
                changed = db.edit_profile(kind, action, profile_id, expected, vault,
                                          name=form.get('name', '').strip(),
                                          username_enc=vault.encrypt(username) if username else None,
                                          password_enc=vault.encrypt(password) if password else None, source=source)
                revoke(state, changed)
        except sqlite3.IntegrityError:
            flash('credential_profile_invalid', 'danger')
        except ValueError as exc:
            flash(str(exc), 'danger')
        else:
            if not changed or kind != 'local' or reconnect(state, changed):
                flash('credential_defaults_saved', 'success')
        return redirect(url_for('admin_credentials'))
