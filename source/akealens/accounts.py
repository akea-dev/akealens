"""Personal preferences and password changes, independent of system configuration."""
import time
from flask import abort, flash, redirect, render_template, request, session, url_for
from .auth_local import hash_password, verify_password
from .i18n import LANGUAGES, request_preferences, save_preferences


def register(app):
    state = app.extensions['akealens']
    db = state['db']

    @app.get('/profile')
    @app.login_required
    def profile():
        return render_template('profile.html', prefs=request_preferences(app.current_user()['id']), cameras=db.cameras_for_user(app.current_user()['id']),
                               sessions=db.login_sessions(app.current_user()['id'],time.time()), current_sid=session.get('sid'))

    @app.post('/profile')
    @app.login_required
    def profile_save():
        language, theme, quality, zoom = (request.form.get(k) for k in ('language','theme','quality','zoom'))
        camera = request.form.get('camera_id', '')
        audio = request.form.get('play_audio')
        if audio is not None and audio not in ('0', '1'):
            abort(400)
        if language not in LANGUAGES or theme not in ('light','dark','auto') or quality not in ('hd','sd') or zoom not in ('24','6','1','0.25'):
            abort(400)
        try:
            camera_id = int(camera) if camera else None
        except ValueError:
            abort(400)
        if camera_id is not None and not db.camera_for_user(app.current_user()['id'], camera_id):
            abort(400)
        save_preferences(app.current_user()['id'], language=language,theme=theme,quality=quality,zoom=zoom,camera_id=camera_id,
                         **({'play_audio': int(audio)} if audio is not None else {}))
        flash('profile_saved','success')
        return redirect(url_for('profile'))

    @app.post('/profile/theme')
    @app.login_required
    def profile_theme():
        theme=request.form.get('theme')
        if theme not in ('light','dark','auto'): abort(400)
        save_preferences(app.current_user()['id'],theme=theme)
        return '',204

    @app.post('/profile/sessions/revoke')
    @app.login_required
    def profile_revoke_session():
        uid = app.current_user()['id']
        sid = request.form.get('sid','')
        if sid == 'others':
            with state['camera_access_lock']:
                db.revoke_login_sessions(uid, except_id=session['sid'])
                state['revoke_webrtc'](uid, except_id=session['sid'])
        else:
            app.revoke_session(uid, sid)
            if sid == session.get('sid'):
                session.clear()
                return redirect(url_for('login'))
        return redirect(url_for('profile')+'#sessions')

    @app.post('/profile/password')
    @app.login_required
    def profile_password():
        user=app.current_user()
        password=request.form.get('password','')
        if not verify_password(request.form.get('current',''),user['password_hash']):
            flash('password_wrong','danger')
        elif password!=request.form.get('confirm','') or not 8<=len(password)<=512:
            flash('password_invalid','danger')
        else:
            password_hash = hash_password(password)
            with state['camera_access_lock']:
                if app.current_user(refresh=True) is None:
                    abort(401)
                db.change_password(user['id'], password_hash)
                state['revoke_webrtc'](user['id'])
                app.sign_in(db.user_by_id(user['id']))
            flash('password_saved','success')
        return redirect(url_for('profile'))
