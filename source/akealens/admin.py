"""System-wide administrators manage local user accounts; never own recordings."""
from contextlib import contextmanager
import sqlite3
from flask import abort, flash, redirect, render_template, request, url_for
from .auth_local import hash_password, verify_password, LoginLimiter

from .i18n import t
from .roles import BUILTINS
from .role_ui import register_roles


def register(app):
    state=app.extensions['akealens']; db=state['db']
    access_lock = state['camera_access_lock']

    @contextmanager
    def account_change():
        # Password verification can overlap a sign-out or administrator removal.
        with access_lock:
            actor = app.current_user(refresh=True)
            if not actor or actor["role"] != "admin":
                abort(403)
            yield

    def back():
        return redirect(url_for('admin', selected=request.view_args.get('user_id')))

    def revoke(user_id, camera_id=None):
        state['revoke_webrtc'](user_id, camera_id)
        state['exports'].invalidate(camera_id, user_id=user_id)

    def role_names():
        return {key: t(key) if key in BUILTINS else name for key, name in db.role_names().items()}

    app.jinja_env.globals['role_names'] = role_names
    register_roles(app, role_names)
    stepup_limiter = LoginLimiter()

    @app.before_request
    def confirm_account_management():
        if request.method != 'POST' or request.endpoint not in {
            'admin_create_user','admin_edit_user','admin_set_active','admin_set_role',
            'admin_password','admin_delete_user','admin_revoke_sessions',
            'admin_role_save'}:
            return
        next_page = url_for('admin_roles') if request.endpoint == 'admin_role_save' else None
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
        users = db.list_users()
        selected_id = request.args.get('selected', type=int)
        selected = next((u for u in users if u['id'] == selected_id), users[0] if users else None)
        return render_template('admin.html', users=users, selected=selected, names=role_names())
    @app.post('/admin/users/new')
    @app.admin_required
    def admin_create_user():
        username=request.form.get('username','').strip()
        name=request.form.get('display_name','').strip() or username
        role=request.form.get('role','user'); password=request.form.get('password','')
        if not username or len(username)>80 or any(c.isspace() or ord(c)<32 for c in username) or len(name)>120 or role not in db.role_names() or not 8<=len(password)<=512 or password!=request.form.get('confirm',''):
            return fail()
        try:
            password_hash = hash_password(password)
            with account_change():
                if role not in db.role_names():
                    return fail()
                user_id = db.add_user('local', username, name, role, password_hash)
        except sqlite3.IntegrityError:
            return fail('username_exists')
        flash('account_created', 'success')
        return redirect(url_for('admin', selected=user_id))
    @app.post('/admin/users/<int:user_id>/edit')
    @app.admin_required
    def admin_edit_user(user_id):
        target(user_id); name=request.form.get('display_name','').strip(); role=request.form.get('role')
        if not name or len(name)>120 or role not in db.role_names(): return fail()
        with account_change():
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
        with account_change():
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
        if role not in db.role_names(): abort(400)
        with account_change():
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
        with account_change():
            db.change_password(user_id, password_hash)
            revoke(user_id)
        if user_id==app.current_user()['id']: app.sign_in(db.user_by_id(user_id))
        flash('password_saved','success'); return back()
    @app.post('/admin/users/<int:user_id>/sessions/revoke')
    @app.admin_required
    def admin_revoke_sessions(user_id):
        target(user_id)
        with account_change():
            db.revoke_login_sessions(user_id)
            revoke(user_id)
        return redirect(url_for('login')) if user_id==app.current_user()['id'] else back()

    @app.post('/admin/users/<int:user_id>/delete')
    @app.admin_required
    def admin_delete_user(user_id):
        target(user_id)
        if request.form.get('confirm')!='yes': abort(400)
        if user_id==app.current_user()['id']: return fail('cannot_delete_self')
        with account_change():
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
