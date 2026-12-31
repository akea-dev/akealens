"""The multi-account web app: server-rendered pages, sessions, CSRF protection and local login."""
import hmac
import hashlib
import time
import threading
from datetime import timedelta
import secrets
from pathlib import Path
import socket
from functools import wraps
from urllib.parse import urlsplit

from flask import Flask, abort, g, redirect, render_template, request, session, url_for

from .auth_local import LoginLimiter, verify_password
from .config import Settings
from .crypto import Vault
from .db import Database
from .i18n import request_preferences, save_preferences, COOKIE, LANGUAGES, language, t, pending_title, pending_group, LANGUAGE_OPTIONS, browser_locale, ui_messages


def create_app(settings: Settings, db: Database = None):
    from .runtime_settings import RuntimeSettings
    if not isinstance(settings, RuntimeSettings):
        settings = RuntimeSettings(settings)
    settings.validate_for_web()
    from .turn import TurnConfig
    turn = TurnConfig.from_env()
    if turn:
        turn.validate_deployment(settings.public_url)
    # One content address covers relative CSS dependencies, translations,
    # server-rendered URLs and the signalling contract. No request-time scans.
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for folder in ('static', 'templates', 'locales', '.'):
        for path in sorted((root / folder).glob('*.py' if folder == '.' else '**/*')):
            if path.is_file():
                digest.update(path.relative_to(root).as_posix().encode() + b'\0')
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    build = digest.hexdigest()[:24]
    app = Flask(__name__, static_url_path='/static/' + build)
    from . import __version__, __build__
    app.jinja_env.globals.update(release_version=__version__, release_build=__build__)
    app.jinja_env.globals['frontend_build'] = build

    @app.get('/static/<path:filename>')
    def legacy_asset(filename):
        # Old pages may still request /static/file.js?v=... . Never substitute
        # current bytes for a retired fingerprint.
        return app.send_static_file(filename)

    @app.get('/api/frontend-build')
    def frontend_version():
        return {'build': build}

    app.config.update(
        SECRET_KEY=settings.secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(turn or settings.public_url.startswith("https://")),
        MAX_CONTENT_LENGTH=1024 * 1024,
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    # The WSGI server validates the immediate proxy peer and sets the WSGI
    # scheme/address/host. Never trust raw forwarded headers in Flask.
    if db is None:
        db = Database(settings.data_dir / "tapo.db")
        db.migrate()
    db.initialize_shared_limits(settings)
    app.extensions["akealens"] = {"settings": settings, "db": db, "vault": Vault(settings.encryption_key),
                              "limiter": LoginLimiter(), "resolver": socket.getaddrinfo, "turn": turn,
                              "camera_access_lock": threading.RLock()}

    from .health import SystemHealth
    state = app.extensions["akealens"]
    state["health"] = SystemHealth(state)
    from .ping_history import PingHistory
    state["ping_history"] = PingHistory(settings)
    from .recorder_incidents import Incidents
    state["incidents"] = Incidents(state)
    from .integrity import RecordingIntegrity
    state["integrity"] = RecordingIntegrity(state)

    # ----- helpers available to every page -----

    def current_user(*, refresh=False):
        if getattr(g, "managed_check", None):
            return g.managed_check()
        if refresh or "user" not in g:
            sid, token = session.get('sid'), session.get('session_token')
            result = None
            if isinstance(sid, str) and isinstance(token, str):
                result = db.authenticate_session(sid, hashlib.sha256(token.encode()).hexdigest(), time.time())
            g.user = result[0] if result and (not result[1] or request.is_secure) else None
            if not g.user and ('sid' in session or 'user_id' in session):
                session.clear()
        return g.user

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    app.jinja_env.globals.update(preferences=lambda: request_preferences(current_user()["id"]) if current_user() else {}, csrf_token=csrf_token, current_user=current_user, settings=settings, t=t, ui_language=language, ui_languages=LANGUAGE_OPTIONS, ui_locale=browser_locale, ui_messages=ui_messages, pending_title=pending_title, pending_group=pending_group)

    @app.context_processor
    def local_warnings():
        """Warnings for every page: the disk is nearly full (everybody), or this person's space on the server is."""
        user = current_user()
        state = getattr(app.extensions["akealens"].get("supervisor"), "local_state", None) or {}
        notes = []
        if user and state.get("disk_low"):
            free = state.get("free_gb")
            notes.append(t('low_disk', free=t('free_gb', gb=f'{free:g}') if free is not None else ''))
        mine = state.get("shared") if user else None
        if mine and mine.get("full") and mine.get("limit"):
            gb = 1024 ** 3
            charged = mine['used'] - mine.get('unresolved', 0)
            key = 'quota_trimmed' if mine.get('trimmed') else 'quota_full'
            notes.append(t(key, used=f"{charged / gb:.2f}", limit=f"{mine['limit'] / gb:.2f}"))
        return {"local_warnings": notes}

    @app.before_request
    def protect_forms():
        # Peer requests do not authenticate through a browser session.
        if request.endpoint in ('federation_edge', 'ha_command'):
            return
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
            expected = session.get("csrf", "")
            # both must be non-empty: two empty strings compare equal and would let a bare POST through
            if not sent or not expected or not hmac.compare_digest(sent, expected):
                abort(400, "invalid or missing CSRF token")

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                                    "frame-src 'none'; media-src 'self' blob:")
        if request.endpoint == 'static' and response.status_code in (200, 206, 304):
            response.headers['Cache-Control'] = 'private, max-age=31536000, immutable'
        elif request.endpoint in ('legacy_asset', 'frontend_version', 'access_mode', 'turn_credentials',
                                  'webrtc_offer', 'live_start'):
            response.headers['Cache-Control'] = 'private, no-store'
        # Translate only user-facing error fields at the HTTP boundary; SDP, state and filenames stay untouched.
        if response.is_json and request.endpoint in ('webrtc_offer', 'turn_credentials', 'talk_settings_save', 'live_start', 'live_ptz', 'export_start', 'export_status'):
            payload = response.get_json(silent=True)
            if isinstance(payload, dict) and isinstance(payload.get('error'), str):
                payload['error'] = t(payload['error'])
                response.set_data(app.json.dumps(payload))
        if response.mimetype in ('text/html', 'application/json'):
            response.vary.add('Cookie')
            response.headers.setdefault('Content-Language', language())
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def login_required(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if current_user() is None:
                return redirect(url_for("login", next=request.full_path.rstrip("?")))
            return view(*args, **kwargs)
        return wrapper

    def admin_required(view):
        @wraps(view)
        @login_required
        def wrapper(*args, **kwargs):
            if current_user()["role"] != "admin":
                abort(403)
            return view(*args, **kwargs)
        return wrapper

    app.login_required, app.admin_required, app.current_user = login_required, admin_required, current_user

    def safe_next(target):
        """Only a path on this site: never send someone to another host after login."""
        if not target:
            return "/"
        # browsers treat a backslash like a slash ("/\host" means "//host") and drop tabs and newlines
        if "\\" in target or "%5c" in target.lower() or any(ord(char) < 32 or ord(char) == 127 for char in target):
            return "/"
        parts = urlsplit(target)
        if parts.scheme or parts.netloc or not target.startswith("/") or target.startswith("//"):
            return "/"
        return target

    def remember_available():
        return request.is_secure and app.config['SESSION_COOKIE_SECURE']

    def device_label(agent):
        # A display hint, not an authentication factor. Never store the full User-Agent.
        browser = next((name for marker,name in [('Edg/','Edge'),('EdgiOS/','Edge'),('OPR/','Opera'),
            ('CriOS/','Chrome'),('FxiOS/','Firefox'),('Firefox/','Firefox'),('Chrome/','Chrome'),('Safari/','Safari')] if marker in agent), '')
        platform = next((name for marker,name in [('iPhone','iPhone'),('iPad','iPad'),('Android','Android'),
            ('Windows','Windows'),('Macintosh','macOS'),('Linux','Linux')] if marker in agent), '')
        return ' · '.join(part for part in (browser,platform) if part)

    def revoke_session(uid, sid):
        with state['camera_access_lock']:
            db.revoke_login_session(uid, sid)
            state['revoke_webrtc'](uid, session_id=sid)

    app.revoke_session = revoke_session

    def sign_in(user, remember=False):
        old = current_user()
        if old and session.get('sid'):
            revoke_session(old['id'], session['sid'])
        session.clear()
        persistent = bool(remember and remember_available())
        sid, token = secrets.token_hex(16), secrets.token_urlsafe(32)
        db.create_login_session(user, hashlib.sha256(token.encode()).hexdigest(), sid, persistent,
                                device_label(request.user_agent.string), time.time())
        session.permanent = persistent
        session['sid'], session['session_token'] = sid, token
        csrf_token()
        g.pop('user', None)

    app.jinja_env.globals['remember_available'] = remember_available
    app.jinja_env.filters['audit_date'] = lambda value: time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(value))
    app.jinja_env.filters['session_date'] = lambda value: time.strftime('%Y-%m-%d %H:%M', time.localtime(value))

    app.sign_in, app.safe_next = sign_in, safe_next

    # ----- routes -----

    @app.post('/language')
    def set_language():
        choice = request.form.get('language')
        if choice not in LANGUAGES:
            abort(400)
        if current_user():
            save_preferences(current_user()["id"], language=choice)
        target = safe_next(request.form.get('next', '/'))
        # The selector also appears on POST-only result pages. Only redirect to a GET route.
        from werkzeug.exceptions import HTTPException
        try:
            app.url_map.bind_to_environ(request.environ).match(urlsplit(target).path, method='GET')
        except (HTTPException, ValueError):
            target = '/'
        response = redirect(target)
        response.set_cookie(COOKIE, choice, max_age=365*24*3600, httponly=True,
                            secure=app.config['SESSION_COOKIE_SECURE'], samesite='Lax')
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get("/healthz")
    def healthz():
        # Minimal liveness/readiness check; never disclose infrastructure or user data.
        try:
            db._one("SELECT 1 AS ok")
        except Exception:
            return "unavailable\n", 503, {"Cache-Control": "no-store"}
        return "ok\n", 200, {"Cache-Control": "no-store"}

    @app.get("/login")
    def login():
        if current_user():
            return redirect("/")
        return render_template("login.html", next=request.args.get("next", ""))

    @app.post("/login")
    def login_post():
        username = request.form.get("username", "").strip()
        key = (request.remote_addr, username.lower())
        limiter = app.extensions["akealens"]["limiter"]
        if limiter.blocked(key):
            return render_template("login.html", error="Too many attempts. Wait a minute and try again.",
                                   next=request.form.get("next", "")), 429
        user = db.user_by_username("local", username)
        if user and user["active"] and verify_password(request.form.get("password", ""), user["password_hash"]):
            limiter.reset(key)
            sign_in(user, request.form.get("remember") == "1")
            return redirect(safe_next(request.form.get("next", "")))
        if not user:
            verify_password(request.form.get("password", ""), None)  # same cost as a real check
        limiter.fail(key)
        return render_template("login.html", error="Wrong username or password.",
                               next=request.form.get("next", "")), 401

    @app.post("/logout")
    def logout():
        user = current_user()
        if user and session.get('sid'):
            revoke_session(user['id'], session['sid'])
        session.clear()
        g.user = None
        return redirect(url_for("login"))

    from .turn import register as register_turn
    register_turn(app)
    from .storage_page import register as register_storage
    register_storage(app)
    from .media import register as register_media
    register_media(app)
    from .pending import register as register_pending
    register_pending(app)
    from .cameras import register as register_cameras
    register_cameras(app)
    from .capacity import register as register_capacity
    register_capacity(app)
    from .camera_info import register as register_camera_info
    register_camera_info(app)
    from .live import register as register_live
    register_live(app)
    from .gateway import register as register_gateway
    register_gateway(app)
    from .timeline import register as register_timeline
    register_timeline(app)
    from .recordings import register as register_recordings
    register_recordings(app)
    from .dashboard import register as register_dashboard
    register_dashboard(app)
    from .daily_export import register as register_export
    register_export(app)
    from .admin import register as register_admin
    register_admin(app)

    from .settings_page import register as register_settings
    register_settings(app)

    from .accounts import register as register_accounts
    register_accounts(app)
    from .nas import register as register_nas
    register_nas(app)

    from . import backup_ui
    backup_ui.register(app)
    from . import federation_sites
    federation_sites.register(app)
    from . import federation_live
    federation_live.register(app)
    from . import home_assistant
    home_assistant.register(app)

    return app
