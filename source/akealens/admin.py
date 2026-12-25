"""System-wide administrators manage local user accounts; never own recordings."""
import sqlite3
from flask import abort, flash, redirect, render_template, request, url_for
from .auth_local import hash_password, verify_password, LoginLimiter

ROLES = ('admin','user')


def register(app):
    state=app.extensions['akealens']; db=state['db']
    access_lock = state['camera_access_lock']

    def back():
        return redirect(url_for('admin', selected=request.view_args.get('user_id')))

    def revoke(user_id, camera_id=None):
        state['revoke_webrtc'](user_id, camera_id)
        state['exports'].invalidate(camera_id, user_id=user_id)

    def permissions_context():
        users = db.list_users()
        cameras = db.permission_cameras()
        excluded = {(r['user_id'], r['camera_id']) for r in db.permission_rows()}
        counts = {u['id']: sum(u['role'] == 'admin' or (u['id'], c['id']) not in excluded
                               for c in cameras) for u in users}
        return users, cameras, excluded, counts

    app.jinja_env.globals['permissions_context'] = permissions_context
    stepup_limiter = LoginLimiter()

    @app.before_request
    def confirm_account_management():
        if request.method != 'POST' or request.endpoint not in {
            'admin_create_user','admin_edit_user','admin_set_active','admin_set_role',
            'admin_password','admin_delete_user','admin_revoke_sessions',
            'admin_user_permissions','admin_camera_permissions'}:
            return
        next_page = (url_for('camera_view', camera_id=request.view_args['camera_id'], _anchor='permissions')
                     if request.endpoint == 'admin_camera_permissions' else None)
        user = app.current_user()
        if not user or user['role'] != 'admin':
            return  # existing route decorators enforce authorization
        key = (request.remote_addr, user['id'])
        if stepup_limiter.blocked(key):
            flash('Too many attempts. Wait a minute and try again.','danger')
            return redirect(next_page) if next_page else back()
        if not verify_password(request.form.get('admin_confirm_password',''),user['password_hash']):
            stepup_limiter.fail(key)
            flash('password_wrong','danger')
            return redirect(next_page) if next_page else back()
        stepup_limiter.reset(key)
    def target(uid):
        user=db.user_by_id(uid)
        if not user: abort(404)
        if user['origin']!='local': abort(403)
        return user
    def fail(key='account_invalid'):
        flash(key,'danger'); return back()
    @app.get('/admin')
    @app.admin_required
    def admin_legacy(): return back()
    @app.get('/settings/users')
    @app.admin_required
    def admin():
        users, cameras, excluded, counts = permissions_context()
        selected_id = request.args.get('selected', type=int)
        selected = next((u for u in users if u['id'] == selected_id), users[0] if users else None)
        return render_template('admin.html', users=users, selected=selected, permission_cameras=cameras,
                               excluded=excluded, permission_counts=counts)
    @app.post('/admin/users/new')
    @app.admin_required
    def admin_create_user():
        username=request.form.get('username','').strip()
        name=request.form.get('display_name','').strip() or username
        role=request.form.get('role','user'); password=request.form.get('password','')
        if not username or len(username)>80 or any(c.isspace() or ord(c)<32 for c in username) or len(name)>120 or role not in ROLES or not 8<=len(password)<=512 or password!=request.form.get('confirm',''):
            return fail()
        try:
            user_id = db.add_user('local', username, name, role, hash_password(password))
        except sqlite3.IntegrityError:
            return fail('username_exists')
        flash('account_created', 'success')
        return redirect(url_for('admin', selected=user_id))
    @app.post('/admin/users/<int:user_id>/edit')
    @app.admin_required
    def admin_edit_user(user_id):
        target(user_id); name=request.form.get('display_name','').strip(); role=request.form.get('role')
        if not name or len(name)>120 or role not in ROLES: return fail()
        with access_lock:
            old = target(user_id)
            try:
                db.manage_user(user_id, role=role, display_name=name)
            except ValueError:
                return fail('last_admin')
            if role != old['role']:
                revoke(user_id)
        flash('account_saved','success'); return back()
    @app.post('/admin/users/<int:user_id>/active')
    @app.admin_required
    def admin_set_active(user_id):
        target(user_id); active=request.form.get('active')
        if active not in ('0','1'): abort(400)
        with access_lock:
            try:
                db.manage_user(user_id, active=active == '1')
            except ValueError:
                return fail('last_admin')
            if active == '0':
                revoke(user_id)
        flash('account_saved','success'); return back()
    @app.post('/admin/users/<int:user_id>/role')
    @app.admin_required
    def admin_set_role(user_id):
        target(user_id); role=request.form.get('role')
        if role not in ROLES: abort(400)
        with access_lock:
            old = target(user_id)
            try:
                db.manage_user(user_id, role=role)
            except ValueError:
                return fail('last_admin')
            if role != old['role']:
                revoke(user_id)
        return back()
    @app.post('/admin/users/<int:user_id>/password')
    @app.admin_required
    def admin_password(user_id):
        target(user_id); password=request.form.get('password','')
        if not 8<=len(password)<=512 or password!=request.form.get('confirm',''): return fail('password_invalid')
        password_hash = hash_password(password)
        with access_lock:
            db.change_password(user_id, password_hash)
            revoke(user_id)
        if user_id==app.current_user()['id']: app.sign_in(db.user_by_id(user_id))
        flash('password_saved','success'); return back()
    @app.post('/admin/users/<int:user_id>/sessions/revoke')
    @app.admin_required
    def admin_revoke_sessions(user_id):
        target(user_id)
        with access_lock:
            db.revoke_login_sessions(user_id)
            revoke(user_id)
        return redirect(url_for('login')) if user_id==app.current_user()['id'] else back()

    @app.post('/admin/users/<int:user_id>/delete')
    @app.admin_required
    def admin_delete_user(user_id):
        target(user_id)
        if request.form.get('confirm')!='yes': abort(400)
        if user_id==app.current_user()['id']: return fail('cannot_delete_self')
        with access_lock:
            try:
                db.manage_user(user_id, delete=True)
            except ValueError:
                return fail('last_admin')
            revoke(user_id)
        flash('account_deleted','success'); return back()
    @app.post('/admin/users/<int:user_id>/local-quota')
    @app.admin_required
    def admin_set_local_quota(user_id):
        return redirect(url_for('settings_page'))


    def save_permissions(user_id=None, camera_id=None):
        if user_id is not None:
            if target(user_id)['role'] != 'user':
                abort(403)
        elif not db.camera_for_user(app.current_user()['id'], camera_id):
            abort(404)
        allowed = request.form.getlist('allowed', type=int)
        shown = request.form.getlist('shown', type=int)
        previously_allowed = request.form.getlist('previously_allowed', type=int)
        if any(len(ids) != len(request.form.getlist(field)) or any(i < 1 or i >= 2**63 for i in ids)
               for field, ids in (('allowed', allowed), ('shown', shown), ('previously_allowed', previously_allowed))):
            abort(400)
        if (set(allowed) | set(previously_allowed)) - set(shown):
            abort(400)
        changes = {(user_id, key) if camera_id is None else (key, camera_id): key in allowed
                   for key in set(allowed) ^ set(previously_allowed)}
        if request.form.get('allow_all') == '1':
            if user_id is None:
                abort(400)
            allow_all = user_id
        else:
            allow_all = None
        # Camera deletion and changes initiated from either editor share the same transaction boundary.
        with state['archive_lifecycle_lock'], access_lock:
            actor = app.current_user(refresh=True)
            if not actor or actor['role'] != 'admin':
                abort(403)
            try:
                removed = db.update_camera_permissions(changes, allow_all=allow_all)
            except LookupError:
                abort(404)
            except PermissionError:
                abort(403)
            except ValueError:
                flash('camera_permissions_last', 'danger')
            else:
                for uid, cid in removed:
                    revoke(uid, cid)
                flash('account_saved', 'success')
        return (redirect(url_for('camera_view', camera_id=camera_id, _anchor='permissions'))
                if camera_id is not None else back())

    @app.post('/admin/users/<int:user_id>/camera-permissions')
    @app.admin_required
    def admin_user_permissions(user_id):
        return save_permissions(user_id=user_id)

    @app.post('/admin/cameras/<int:camera_id>/user-permissions')
    @app.admin_required
    def admin_camera_permissions(camera_id):
        return save_permissions(camera_id=camera_id)
