"""Admin-only, on-demand Tapo information and narrowly scoped detection controls."""
from .runtime_settings import INTEGRITY_DEFAULT
import hmac
import ipaddress
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

from flask import abort, flash, g, make_response, redirect, render_template, request, session, url_for
from . import tapo_restart
from .tapo_dispatch import guarded_worker
from .integrity_alerts import digest
from .i18n import t
from .camera_controls import CONTROLS, DETECTORS
from .tapo_panel import edits, tracking_status
from .tapo_patrol import DIRECTIONS
from .security import checked_host, UnsafeHost
from .tapo_local.errors import safe_retry_delay


# One control operation at a time; no network work in the recorder or background polling.
CONTROL_LOCK = threading.Lock()
PASSWORD_MASK = '••••••••'
AUTH_LABELS = {'camera': 'setup_auth_camera', 'tapo': 'Tapo-Kontopasswort'}
CHECK_MAX_AGE = 30 * 86400
PRIVATE_V4 = tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


WORKER_ERRORS = {
    'tapo_denied',
    'camera_info_failed', 'camera_info_dependency', 'camera_info_timeout',
    'camera_info_connectivity', 'camera_info_protocol', 'camera_info_auth_failed',
    'camera_info_lockout', 'camera_info_unavailable',
}


def sanitized_error(data):
    key = data.get('error')
    result = {'error': key if isinstance(key, str) and key in WORKER_ERRORS else 'camera_info_failed'}
    if result['error'] == 'camera_info_lockout':
        delay = safe_retry_delay(data.get('retry_after'))
        if delay is not None:
            result['retry_after'] = delay
    return result


def device_error(data, mode):
    """Show the attempted account and a safe next step in the viewer's language."""
    key = data.get('error')
    if key not in (*WORKER_ERRORS, 'camera_info_manual_retry', 'camera_info_retry_interrupted',
                   'camera_info_busy', 'camera_info_local_only', 'setup_changed', 'camera_edit_stale'):
        key = 'camera_info_failed'
    if key == 'camera_info_busy':
        return t(key)
    parts = [t('camera_info_tapo_account' if mode == 'tapo' else 'camera_info_local_account')]
    if key != 'camera_info_manual_retry':
        parts.append(t(key))
    if key in ('camera_info_auth_failed', 'camera_info_lockout', 'camera_info_manual_retry'):
        parts.append(t('credential_device_retry'))
    for delay, label in (('retry_after', 'camera_info_retry_after'), ('app_retry_after', 'camera_info_app_retry_after')):
        if type(data.get(delay)) is int and data[delay] > 0:
            parts.append(t(label, seconds=data[delay]))
    return ' · '.join(parts)


def control(payload, *, authorize=None):
    interpreter = Path('/opt/akealens-camera/bin/python')
    if not interpreter.is_file():
        interpreter = Path(sys.executable)
    source_dir = Path(__file__).resolve().parents[1]
    # Credentials are passed on stdin, never in argv, logs or browser data.
    env = {k: v for k, v in os.environ.items()
           if k in ('PATH', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'SSL_CERT_FILE', 'SSL_CERT_DIR')}
    env['PYTHONUNBUFFERED'] = '1'
    env['NO_PROXY'] = '*'
    try:
        args = [str(interpreter), '-m', 'akealens.tapo_camera_worker']
        if authorize:
            result = guarded_worker(args, payload, authorize, env, source_dir)
        else:
            done = subprocess.run(args, input=json.dumps(payload), stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, timeout=35, check=True,
                                  env=env, cwd=source_dir)
            result = json.loads(done.stdout)
        if not isinstance(result, dict):
            return {'error': 'camera_info_failed'}
        return sanitized_error(result) if result.get('error') else result
    except subprocess.TimeoutExpired:
        return {'error': 'camera_info_timeout'}
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {'error': 'camera_info_failed'}


def active_auth_method(checks):
    # Keep the existing behavior: a successful explicit test enables its method.
    return max((mode for mode in AUTH_LABELS if checks.get(mode, {}).get('ok')),
               key=lambda mode: checks[mode]['at'], default=None)


def setup_status_rows(camera, setup):
    """Describe only fingerprint-valid stored checks and configuration flags.

    The stream result contains independent outcomes; an API alternate is
    sufficient if either valid authentication method worked. Configuration is
    not evidence of operational success. Missing outcomes are not failures.
    """
    checks = setup['checks']
    rows = []

    def row(key, label, port, state, status, check=None, detail=None):
        rows.append(dict(key=key, label=label, port=port, state=state,
                         status=status, at=check['at'] if check else None, detail=detail))

    stream = checks.get('stream')
    for key, label, port, failure in (
        ('rtsp', 'RTSP', camera['port'], 'setup_rtsp_error'),
        ('onvif', 'ONVIF', camera['onvif_port'], 'setup_onvif_error'),
    ):
        outcome = stream['data'].get(key) if stream else None
        diagnostic = stream['data'].get('rtsp_diagnostic') if stream and key == 'rtsp' else None
        if outcome is True:
            row(key, label, port, 'ok', 'setup_verified', stream,
                'setup_onvif_scope' if key == 'onvif' else diagnostic)
        elif diagnostic == 'setup_rtsp_unverified_busy':
            row(key, label, port, 'untested', 'setup_untested', stream, diagnostic)
        elif outcome is False:
            row(key, label, port, 'failed', 'setup_failed', stream, failure)
        else:
            row(key, label, port, 'untested', 'setup_untested')

    api = [checks[k] for k in AUTH_LABELS if k in checks]
    mode = active_auth_method(checks)
    if mode:
        row('api', 'Tapo API', 443, 'ok', 'setup_authenticated', checks[mode], AUTH_LABELS[mode])
    elif api:
        latest = max(api, key=lambda check: check['at'])
        row('api', 'Tapo API', 443, 'failed', 'setup_failed', latest,
            latest['data'].get('error') or 'camera_info_failed')
    else:
        row('api', 'Tapo API', 443, 'untested', 'setup_untested')
    row('talkback', 'setup_talkback_credentials', None,
        'configured' if setup['configured'] else 'optional',
        'setup_credentials_configured' if setup['configured'] else 'setup_credentials_optional')
    row('recording', 'settings_category_recording', None,
        'configured' if camera['enabled'] else 'disabled',
        'setup_recording_configured' if camera['enabled'] else 'setup_recording_disabled')
    return rows



def dated_checks(camera, setup, cutoff):
    """Apply the same freshness rule in Diagnostics and the camera editor."""
    rows = setup_status_rows(camera, setup)
    stale = setup['stale']
    for row in rows:
        key = row['key']
        invalidated = stale.get('stream') if key in ('rtsp', 'onvif') else (
            max((stale[mode] for mode in AUTH_LABELS if mode in stale), default=None) if key == 'api' else None)
        if row['at'] is not None and row['at'] < cutoff:
            row.update(state='stale', status='setup_stale')
        elif row['at'] is None and invalidated:
            row.update(state='stale', status='setup_stale', at=invalidated, detail='setup_changed')
    return rows


TRANSIENT_ERRORS = {'camera_info_timeout', 'camera_info_connectivity'}


class AuthGuard:
    """Persist an API-only retry gate by the resolved camera address."""
    def __init__(self, db, clock=None):
        self.db = db
        self.clock = clock or time.time

    def status(self, host, *, manual=False):
        record = self.db.tapo_auth_state(host)
        if not record:
            return None
        delay = math.ceil(record['retry_at'] - self.clock())
        if delay > 0:
            key = 'retry_after' if record['device_delay'] else 'app_retry_after'
            return {'error': record['error'], key: delay}
        if record['requires_manual'] and not manual:
            return {'error': 'camera_info_manual_retry'}
        return None

    def run(self, host, manual, operation):
        blocked = self.status(host, manual=manual)
        if blocked:
            return blocked, False
        previous = self.db.tapo_auth_state(host) or {}
        self.db.save_tapo_auth_state(host, 'camera_info_retry_interrupted', self.clock() + 40, requires_manual=True)
        result = operation()
        error = result.get('error')
        if error == 'camera_info_lockout':
            delay = safe_retry_delay(result.get('retry_after'))
            self.db.save_tapo_auth_state(host, error, self.clock() + (delay or 900),
                                         device_delay=delay is not None, requires_manual=True)
            if delay is None:
                result['app_retry_after'] = 900
        elif error == 'camera_info_auth_failed':
            self.db.save_tapo_auth_state(host, error, self.clock() + 30, requires_manual=True)
            result['app_retry_after'] = 30
        elif error in TRANSIENT_ERRORS:
            recent = self.clock() - previous.get('retry_at', 0) < 60
            count = min(6, previous.get('failures', 0) + 1) if recent else 1
            delay = min(60, 2 ** count)
            self.db.save_tapo_auth_state(host, error, self.clock() + delay, failures=count,
                                         requires_manual=bool(previous.get('requires_manual')))
            result['app_retry_after'] = delay
        elif previous.get('requires_manual') and error not in (None, 'camera_info_unavailable'):
            self.db.save_tapo_auth_state(host, error, self.clock() + 30, requires_manual=True)
            result['app_retry_after'] = 30
        else:
            self.db.clear_tapo_auth_state(host)
        return result, True


def register(app):
    state = app.extensions['akealens']
    db, vault, settings = state['db'], state['vault'], state['settings']
    state.setdefault('tapo_control', control)
    guard = state['tapo_auth_guard'] = AuthGuard(db)

    def query_camera(camera, mode, secret, candidate, change, manual, authorize=None):
        host = checked_host(camera['host'], settings.allow_private_hosts, state['resolver'])
        ip = ipaddress.ip_address(host)
        # This integration is for directly reachable local Tapo cameras only.
        if not any(ip in network for network in PRIVATE_V4):
            raise UnsafeHost('local IPv4 required')
        def query():
            if mode == 'tapo':
                password = candidate or vault.decrypt(secret)
                credentials = {'user': 'admin', 'password': password, 'cloud_password': password}
            else:
                credentials = {'user': vault.decrypt(camera['username_enc']),
                               'password': vault.decrypt(camera['password_enc'])}
            payload = {'host': host, **credentials, **change}
            if change:
                data = state['tapo_control'](payload, authorize=authorize)
            else:
                data = state['tapo_control'](payload)
            if not isinstance(data.get('info'), dict) or not data['info'] or data.get('error'):
                return sanitized_error(data)
            return data

        data, attempted = guard.run(host, manual, query)
        return data, (200 if 'error' not in data else 403 if data['error']=='tapo_denied'
                      else 502 if attempted else 429), attempted

    def tapo_revision(camera, secret):
        # Bind the action to the exact source described to this administrator.
        # No candidate or stored credential travels back to the browser.
        profile = (db.credential_default('tapo') if camera['inherit_tapo']
                   else db.profiles('tapo').get(camera['tapo_profile']))
        bound = [camera['id'], camera['name'], camera['host'], camera['inherit_tapo'],
                 camera['tapo_profile'], profile and (profile['id'], profile['name']), secret]
        return hmac.digest(app.secret_key.encode(), json.dumps(bound).encode(), 'sha256').hex()

    def setup_for(camera):
        return setup_snapshot(camera, db.talk_secret(camera['id']))

    def setup_snapshot(camera, secret):
        stale = {}
        checks = db.camera_checks(camera, secret, stale=stale)
        mode = active_auth_method(checks)
        check = checks.get(mode)
        consent = None
        if tapo_restart.available(camera, check, tapo_restart.previous(db, camera['id']), time.time()):
            consent = tapo_restart.ticket(app.secret_key, session.get('sid'), camera, check)
        return {'checks': checks, 'stale': stale, 'mode': mode, 'configured': bool(secret),
                'restart_ticket': consent, 'recovery': tapo_restart.recovery(state, camera),
                'auth_block': guard.status(camera['host']), 'revision': tapo_revision(camera, secret)}

    def automation(camera):
        from .ptz_control import home
        cfg = state['ptz'].load(camera)
        channel = state['ptz'].channel(camera['id'])
        return bool(home(cfg) and (cfg['delay'] or cfg['reconnect']) or cfg['schedule'] or cfg['trigger']
                    or channel.next_stop or channel.deadline)

    app.jinja_env.globals.update(camera_setup=setup_for, controls=CONTROLS,
                                 tapo_automation=automation, tapo_stale=lambda at: at < time.time() - CHECK_MAX_AGE)

    @app.template_global()
    def camera_observations(camera, policy):
        from .camera_evidence import observed
        setup = setup_for(camera)
        cutoff = time.time() - CHECK_MAX_AGE
        setup['rows'] = dated_checks(camera, setup, cutoff)
        return setup, observed(state, camera, setup, policy, cutoff)

    # Explicit POST only, per-process cooldown + single concurrent probe.
    from .turn_checks import TurnChecks, MEDIA
    from .turn_probe import probe as turn_probe
    diagnostics = state['turn_checks'] = TurnChecks(state)
    turn_lock = threading.Lock()
    last_turn_probe = -float('inf')

    def check_page(error=None, status=200, camera_id=None, retry_after=None, auth_mode=None, turn_busy=False, app_retry_after=None):
        cameras = [(cam, setup_for(cam)) for cam in db.cameras_for_user(app.current_user()['id'])
                   if not db.camera_deletion(cam['id'])]
        cutoff = time.time() - CHECK_MAX_AGE
        for camera, setup in cameras:
            rows = setup['rows'] = dated_checks(camera, setup, cutoff)
            setup['errors'] = sum(row['state'] == 'failed' for row in rows)
            setup['connected'] = all(row['state'] == 'ok' for row in rows if row['key'] in ('rtsp', 'onvif'))
            if setup['errors']:
                setup['state'] = 'failed'
            elif setup['connected']:
                setup['state'] = 'ok'
            elif any(row['state'] == 'stale' for row in rows):
                setup['state'] = 'stale'
            elif any(row['state'] == 'ok' for row in rows):
                setup['state'] = 'warning'
            else:
                setup['state'] = 'untested'
        turn_rows, available, revision = diagnostics.page()
        external = next(row for row in turn_rows if row['key'] == 'external')
        if available:
            for row in turn_rows:
                if row.get('at', time.time()) < cutoff and row['state'] not in ('stale', 'optional'):
                    row.update(state='stale', detail='turn_check_retest', media=[])
        turn_errors = sum(row['state'] == 'failed' for row in turn_rows) if available else 0
        remote_status = ('turn_check_disabled' if not available else
                         'setup_failed' if turn_errors else
                         {'ok':'turn_manual_verified','stale':'setup_stale','untested':'setup_untested',
                          'failed':'turn_manual_failed','optional':'turn_check_disabled'}[external['state']])
        tab = request.args.get('tab', 'health') if request.method == 'GET' else 'health'
        if tab not in {'health', 'recording', 'performance', 'tools', 'recorder', 'logs'}:
            tab = 'health'
        if ((tab=='recording' and not state['integrity'].enabled) or
                (tab=='recorder' and not state['incidents'].enabled)):
            tab = 'tools'
            flash('Deaktiviert','warning')
        if tab == 'health':
            selected = request.args.get('ping', type=int)
            hours = max(0, min(23, request.args.get('hours', 0, type=int)))
            for camera, setup in cameras:
                if camera['enabled']:
                    setup['ping'] = state['ping_history'].view(camera['id'], hours if selected == camera['id'] else 0)
        integrity = None
        if tab == 'recording':
            days = request.args.get('days', default=1, type=int)
            days = days if days in (1, 7, 30) else 1
            camera_filter = request.args.get('camera', default=0, type=int)
            if camera_filter and camera_filter not in {cam['id'] for cam, _ in cameras}:
                abort(404)
            offset = max(0, min(100000, request.args.get('offset', default=0, type=int)))
            anomalies = request.args.get('show') != 'all'
            focus = request.args.get('incident', 0, type=int)
            skip = request.args.get('receipt', 0, type=int)
            integrity = state['integrity'].report(camera_filter, days, offset, anomalies,
                                                  max(0,min(2**63-1,focus)), max(0,min(1000000,skip)), overview=True)
            alerts = integrity.get('alerts')
            if alerts and alerts.open:
                integrity['ack_all'] = digest([days,camera_filter,sorted(alerts.open)])
            state['ping_history'].context(integrity['cards'])
            integrity.update(days=days, camera=camera_filter, offset=integrity.get("offset", offset), anomalies=anomalies)
        from .application_log import MODES
        from .runtime_settings import CAPACITIES
        evidence = state['incidents']
        return render_template('setup_checks.html', incidents=evidence, now=time.time(),
                               ping_enabled=state['ping_history'].enabled,
                               integrity_default=INTEGRITY_DEFAULT, explicit_env=state['settings'].explicit_env,
                               defaults=state['settings'].defaults, load_error=state['settings'].load_error,
                               modes=MODES, capacities=CAPACITIES, **state['tools_form'](), credential_sources=db.all_cameras() if tab in ('recorder','logs') else [],
                               reports=evidence.reports() if tab=='recorder' else [], entries=cameras, tab=tab, integrity=integrity,
                               health=state['health'].current,
                               capacity=state['benchmark'].status(request.args.get('quality')),
                               check_error=error, error_camera=camera_id, retry_after=retry_after, app_retry_after=app_retry_after,
                               turn_rows=turn_rows, turn_available=available, turn_revision=revision,
                               turn_external=external, turn_errors=turn_errors, remote_status=remote_status,
                               turn_media=MEDIA, turn_busy=turn_busy,
                               auth_mode=auth_mode, auth_labels=AUTH_LABELS, password_mask=PASSWORD_MASK), status

    @app.get('/diagnostics')
    @app.get('/settings/checks')
    @app.admin_required
    def setup_checks():
        return check_page()

    @app.post('/diagnostics/advanced')
    @app.admin_required
    def advanced_diagnostics():
        from .i18n import save_preferences
        if 'enabled' in request.form:
            if request.form.getlist('enabled') not in (['0'], ['1']):
                abort(400)
            save_preferences(app.current_user()['id'], advanced_diagnostics=int(request.form['enabled']))
        return redirect(url_for('profile', _anchor='advanced-diagnostics'), code=303)

    @app.post('/diagnostics/recording/acknowledge')
    @app.admin_required
    def acknowledge_recording():
        days = request.form.get('days',type=int)
        camera = request.form.get('camera',type=int)
        ref = request.form.get('incident',type=int)
        token = request.form.get('snapshot','')
        if (days not in (1,7,30) or camera is None or ref is None or not 0<=ref<2**63
                or camera and camera not in {c['id'] for c in db.all_cameras()} or not token):
            abort(400)
        monitor = state['integrity']
        report = monitor.report(camera,days,0,True,focus=ref,overview=True)
        alerts = report['alerts']
        if ref:
            card = next((g for g in report['cards'] if g['ref']==ref),{})
            keys = card.get('ack_keys',[])
            expected = card.get('ack_token')
        else:
            keys = sorted(alerts.open)
            expected = digest([days,camera,keys])
        if not keys or token != expected:
            flash('ack_changed','warning')
        else:
            try:
                now = monitor.clock()
                with db._lock, db._conn:
                    db._conn.executemany(
                        'INSERT OR IGNORE INTO integrity_acknowledgements VALUES (?,?)',
                        ((key,now) for key in keys))
                flash('ack_saved','success')
            except sqlite3.Error:
                flash('settings_write_error','danger')
        return redirect(url_for('setup_checks', tab='recording', days=days, camera=camera),code=303)

    @app.post('/settings/checks/recording')
    @app.admin_required
    def recording_monitoring():
        choice = request.form.get('enabled', '0')
        if choice not in ('0', '1'):
            abort(400)
        try:
            state['integrity'].set_enabled(choice == '1')
        except (OSError, sqlite3.Error):
            flash(app.jinja_env.globals['t']('integrity_setting_error'), 'error')
        else:
            flash('settings_saved','success')
        if request.form.get('tools'):
            return redirect(url_for('setup_checks', tab='tools', _anchor='integrity-monitoring-note'), code=303)
        return redirect(url_for('setup_checks', tab='recording'), code=303)

    @app.get('/diagnostics/health')
    @app.admin_required
    def diagnostics_health():
        health = state['health'].current
        history = state['ping_history']
        pings = {c['id']:history.view(c['id']) for c in db.cameras_for_user(app.current_user()['id'])
                 if c['enabled']}
        fragment = render_template('health_snapshot.html', health=health, pings=pings)
        return fragment, 200, {'Cache-Control': 'no-store'}

    @app.post('/settings/checks/turn')
    @app.admin_required
    def setup_turn_test():
        nonlocal last_turn_probe
        if not diagnostics.available():
            abort(409)
        if not turn_lock.acquire(blocking=False):
            return check_page(status=429, turn_busy=True)
        try:
            now = time.monotonic()
            if now - last_turn_probe < 15:
                return check_page(status=429, turn_busy=True)
            revision = diagnostics.begin_probe()
            if revision is None:
                abort(409)
            last_turn_probe = now
            results = turn_probe(state['turn'])
            if not diagnostics.finish_probe(revision, results):
                return check_page(status=409)
            flash('turn_check_completed', 'success')
            return redirect(url_for('setup_checks', _anchor='remote-access'), code=303)
        finally:
            turn_lock.release()

    @app.post('/settings/checks/turn/external')
    @app.admin_required
    def setup_turn_external():
        outcome = request.form.get('outcome')
        if outcome not in ('ok', 'failed', 'reset'):
            abort(400)
        media = []
        if outcome == 'ok':
            media = [name for name in MEDIA if request.form.get(name) == 'yes']
            if request.form.get('external') != 'yes' or not any(name in media for name in ('hd', 'sd')):
                abort(400)
        if not diagnostics.attest(request.form.get('revision'), outcome, app.current_user(), media):
            abort(409)
        return redirect(url_for('setup_checks', _anchor='remote-access'), code=303)

    def accept_result(camera, secret, mode, data, ok, candidate, adopt, revision):
        # Never hold the access lock while talking to a camera.
        cid = camera['id']
        with state['camera_access_lock']:
            if (app.current_user(refresh=True) or {}).get('role') != 'admin':
                abort(403)
            current = db.camera_by_id(cid)
            if not current or current['manually_disabled'] or db.camera_deletion(cid):
                return False
            if mode == 'tapo' and tapo_revision(current, db.talk_secret(cid)) != revision:
                return False
            if candidate and not (adopt and ok):
                # An unsaved candidate proves nothing about the stored source.
                if ok:
                    flash(t('candidate_verified', name=camera['name']), 'info')
                return True
            snapshot = {key: data[key] for key in ('info', 'night_modes', 'error', 'tracking_unsupported',
                                                   'patrol', 'groups', 'camera_clock', 'firmware_state',
                                                   'unsupported', *CONTROLS, *DETECTORS)
                        if key in data}
            saved = db.save_camera_check(camera, secret, mode, ok, snapshot,
                                         vault.encrypt(candidate) if adopt else None)
            if saved and ok and getattr(g, 'managed_check', None):
                # The manager requests a fresh editor after this RPC. Never
                # label this reply with another admin's newer account/check.
                g.device_check = db.camera_checks(camera, secret)[mode]['at']
            if saved and adopt:
                flash('credential_defaults_saved', 'success')
                if state.get('gateway'):
                    state['gateway'].forget(cid)
            return saved

    @app.route('/cameras/<int:camera_id>/info', methods=['GET', 'POST'])
    @app.admin_required
    def camera_info(camera_id):
        with db._lock:
            camera = db.camera_for_user(app.current_user()['id'], camera_id)
            if not camera or db.camera_deletion(camera_id):
                abort(404)
            secret = db.talk_secret(camera_id)
            setup = setup_snapshot(camera, secret)
        mode = setup['mode'] or 'camera'
        data = {}
        status = 200
        if request.method == 'POST':
            if camera['manually_disabled']:
                abort(409)
            from_checks = request.form.get('setup') == '1'
            mode = request.form.get('auth', mode)
            action = request.form.get('action')
            review = request.headers.get('X-Review')
            check = setup['checks'].get(setup['mode'])
            if review == 'tracking':
                if from_checks or any(key not in ('action', 'csrf_token', 'confirm') for key in request.form):
                    abort(400)
                observed = tracking_status(setup, time.time() - CHECK_MAX_AGE)
                if action == 'status':
                    return observed
                if not check:
                    return dict(error=t('setup_untested')), 409
                if action == 'disable':
                    if observed['status'] != 'on' or request.form.get('confirm') != 'yes':
                        return dict(error=t('camera_edit_stale')), 409
                    action = 'tracking'
                elif action == 'refresh':
                    action = 'read'
                else:
                    abort(400)
            if review == 'device' and action == 'recovery':
                with db._lock:
                    last = tapo_restart.previous(db, camera_id)
                    if not last:
                        abort(409)
                    result = tapo_restart.recovery(state, camera)
                    if result == 'tapo_recovered' and last['status'] != 'recovered':
                        tapo_restart.remember(db, camera_id, dict(last, status='recovered'))
                return dict(message=t(result))
            if (len(request.form.getlist('auth')) > 1 or mode not in ('camera', 'tapo')
                    or action not in ('read', 'apply', 'sweep', 'restart', *DETECTORS, *CONTROLS)):
                abort(400)
            candidate = request.form.get('password', '')
            if from_checks and mode == 'tapo' and candidate == PASSWORD_MASK:
                candidate = ''
            if candidate and (not from_checks or mode != 'tapo' or action != 'read' or len(candidate) > 512):
                abort(400)
            adopt = request.form.get('adopt') == 'yes'
            if (len(request.form.getlist('password')) > 1 or '\x00' in candidate
                    or 'adopt' in request.form and (not adopt or not candidate)):
                abort(400)
            if (adopt or 'tapo_revision' in request.form and mode == 'tapo') and (
                    request.form.get('tapo_revision') != setup['revision']):
                abort(409)
            if from_checks and action != 'read':
                abort(400)
            if action == 'apply' and mode != setup['mode']:
                return dict(error=t('camera_edit_stale')), 409
            if mode == 'tapo' and not (secret or candidate):
                abort(400)
            change = {}
            if action in ('apply', 'sweep', 'restart'):
                if (not check or request.form.get('checked') != str(check['at'])
                        or check['at'] < time.time() - CHECK_MAX_AGE):
                    return dict(error=t('camera_edit_stale')), 409
                if action == 'restart':
                    if (review != 'device' or not setup['restart_ticket']
                            or request.form.getlist('confirm') != ['yes']
                            or request.form.getlist('ticket') != [setup['restart_ticket']]
                            or set(request.form) != ({'action','confirm','ticket','checked'}
                                | (set() if getattr(g, 'managed_check', None) else {'csrf_token'}))):
                        return dict(error=t('camera_edit_stale')), 409
                    change = dict(restart=True, expected_info=check['data']['info'])
                elif action == 'apply':
                    change = {'changes': edits(request.form, check['data'])}
                else:
                    direction = request.form.get('direction')
                    if direction not in (*DIRECTIONS, 'stop') or request.form.get('confirm') != 'yes':
                        abort(400)
                    if not camera['enabled'] or not check['data'].get('patrol', {}).get('sweep'):
                        abort(409)
                    change = {'sweep': direction}
            elif action in CONTROLS:
                if action in ('record_audio', 'push', 'push_rich'):
                    abort(400)
                value = 'off' if review == 'tracking' else request.form.get('value')
                if value not in CONTROLS[action].options or request.form.get('confirm') != 'yes':
                    abort(400)
                change = {'kind': action, 'value': value}
            elif action in DETECTORS:
                enabled = request.form.get('enabled')
                raw = request.form.get('sensitivity', '')
                if enabled not in ('on', 'off') or request.form.get('confirm') != 'yes':
                    abort(400)
                # Experimental ten-level mapping; blank preserves the live value.
                if raw not in ('', *DETECTORS[action].options):
                    abort(400)
                change = {'kind': action, 'enabled': enabled == 'on', 'sensitivity': (raw if action == 'baby' else int(raw)) if raw else None}
            if action != 'read' and mode != setup['mode']:
                abort(409)
            if 'kind' in change and check and check['data'].get(action) is not None:
                change['before'] = check['data'][action]
            moves = action in ('tracking', 'sweep') or any(c['kind']=='tracking' for c in change.get('changes', ()))
            tracking_lock = state['ptz'].channel(camera_id).lock if moves else None
            if tracking_lock and not tracking_lock.acquire(blocking=False):
                return dict(error=t('camera_info_busy')), 409
            if not CONTROL_LOCK.acquire(blocking=False):
                if tracking_lock:
                    tracking_lock.release()
                data, status = {'error': 'camera_info_busy'}, 409
            else:
                try:
                    if moves:
                        current = app.current_user(refresh=True)
                        rights = db.rights(current['role'], camera_id) if current else ()
                        required = {'ptz', 'ptz_patrol'} if action == 'sweep' else {'ptz_settings'}
                        if not current or current['role'] != 'admin' or not required.issubset(rights):
                            abort(403)
                    if action == 'sweep' and direction != 'stop' and automation(camera):
                        return dict(error=t('tapo_automation_conflict')), 409
                    attempted = False
                    dispatch = {}

                    def authorize():
                        # Called on the owning request thread after device reads, before EACH RPC.
                        with state['camera_access_lock']:
                            actor = app.current_user(refresh=True)
                            if not actor or actor['role'] != 'admin':
                                return False
                            current = db.camera_for_user(actor['id'], camera_id)
                            if (not current or current['manually_disabled'] or db.camera_deletion(camera_id)
                                    or current['enabled'] != camera['enabled']
                                    or current['name'] != camera['name']):
                                return False
                            latest = setup_for(current)
                            if latest['mode'] != mode or latest['checks'].get(mode) != check:
                                return False
                            if moves and not required.issubset(db.rights(actor['role'], camera_id)):
                                return False
                            delegated = state.get('tapo_authorize_write')
                            if delegated and not delegated(current, action):
                                return False
                            if action == 'restart':
                                if dispatch or latest['restart_ticket'] != setup['restart_ticket']:
                                    return False
                                dispatch.update(sent=time.time(), checked=check['at'], status='uncertain')
                                tapo_restart.remember(db, camera_id, dispatch)
                            return True

                    try:
                        data, status, attempted = query_camera(camera, mode, secret, candidate, change,
                                                               manual=action == 'read', authorize=authorize)
                    except UnsafeHost:
                        data, status = {'error':'camera_info_local_only'}, 400
                    except Exception:
                        data, status = {'error':'camera_info_failed'}, 502
                    if dispatch:
                        if data.get('message') == 'tapo_accepted':
                            dispatch['status'] = 'accepted'
                        elif data.get('error') == 'camera_info_unavailable':
                            dispatch['status'] = 'rejected'
                        tapo_restart.remember(db, camera_id, dispatch)
                        return dict(message=t('tapo_' + dispatch['status']))
                    if action == 'restart':
                        return dict(error=t(data.get('error') or data.get('message') or 'camera_edit_stale')), status if status != 200 else 409
                    if attempted and status != 403 and action != 'sweep' and not accept_result(camera, secret, mode, data, status == 200, candidate,
                                                       adopt, setup['revision']):
                        data, status = {'error':'setup_changed'}, 409
                finally:
                    CONTROL_LOCK.release()
                    if tracking_lock:
                        tracking_lock.release()
            if from_checks:
                if data.get('error'):
                    return check_page(data['error'], status, camera_id, data.get('retry_after'), auth_mode=mode,
                                      app_retry_after=data.get('app_retry_after'))
                return redirect(url_for('setup_checks', _anchor=f'camera-{camera_id}'), code=303)
            if review == 'tracking':
                if status != 200:
                    return dict(error=t(data['error'])), status
                setup = setup_for(camera)
                observed = tracking_status(setup, time.time() - CHECK_MAX_AGE)
                if action == 'tracking' and (data.get('message') != 'camera_info_saved' or observed['status'] != 'off'):
                    return dict(error=t('camera_info_unverified')), 409
                observed['html'] = render_template('camera_info.html', camera=camera, data=data, setup=setup)
                return observed
            if action == 'sweep':
                if status != 200 or data.get('message') not in ('tapo_sweep_sent', 'tapo_stop_sent'):
                    return dict(error=t(data.get('error') or data.get('message') or 'camera_info_failed')), 409
                return dict(message=t(data['message']))
            if review == 'device':
                if status != 200:
                    error = dict(error=device_error(data, mode))
                    if getattr(g, 'managed_check', None):
                        error.update(device_error=data, auth=mode)
                    return error, status
                if getattr(g, 'managed_check', None):
                    return dict(device_result=data, checked=g.device_check, auth=mode,
                                verified=action=='apply' and data.get('message')=='camera_info_saved')
                return dict(html=render_template('camera_info.html', camera=camera, data=data,
                                                  setup=setup_for(camera)),
                            verified=action=='apply' and data.get('message')=='camera_info_saved')
            if review == 'camera':
                if status != 200:
                    return dict(error=t(data.get('error', 'camera_info_failed'))), status
                if data.get('message'):
                    flash(data['message'], 'success' if data['message'] == 'camera_info_saved' else 'warning')
                return dict(saved=True, target=url_for('camera_view', camera_id=camera_id, _anchor='camera-controls'))
        response = make_response(render_template('camera_view.html', camera=camera, data=data or None,
                                                auth_mode=mode, configured=bool(secret), controls=CONTROLS), status)
        response.headers['Cache-Control'] = 'private, no-store'
        return response
