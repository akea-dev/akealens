"""Narrow, signed camera administration requests on the recording site.

Only model data crosses the link. The controller renders its own templates.
"""
import hashlib
import hmac
import json
import logging
import ipaddress
import secrets
import sqlite3
import threading
import time

from flask import abort, g, session, url_for
from itsdangerous import BadSignature, TimestampSigner
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import HTTPException

from . import camera_actions, camera_connection, camera_recording, camera_review
from .camera_recording import RECORDING_KEYS
from .credential_ui import mode_for
from .i18n import LANGUAGES
from .security import assert_public_host, UnsafeHost

log = logging.getLogger(__name__)
# No peer-provided endpoint, verb, URL, server headers or local credentials.
OPERATIONS = {
    'create': 'camera_create', 'connection': 'camera_update', 'recording': 'camera_recording',
    'check': 'camera_check_ptz', 'orientation': 'camera_orientation', 'test': 'camera_test',
    'disable': 'camera_deactivate', 'delete': 'camera_delete', 'device': 'camera_info',
}
CAMERA_FIELDS = ('id', 'name', 'host', 'stream', 'port', 'onvif_port', 'ptz_inverted',
                 'manually_disabled', 'enabled', 'resume_after_check', 'status', 'recording')
DEFAULTS = (*RECORDING_KEYS, 'native_audio')
# Status replies keep the original protocol. Local write evidence stays on this site.
PUBLIC_RECEIPT_FIELDS = ('at', 'actor', 'site', 'camera', 'operation', 'state', 'http',
                         'probe_ok', 'probe_skipped', 'created', 'verified')


def form_error_key(error):
    # Only fixed keys may leave this site. Never include form or host data.
    allowed = ('credential_profile_invalid', 'credential_defaults_missing',
               'Give the camera a name of up to 60 characters.', 'Choose stream1 or stream2.',
               'Enter the camera account username and password (created in the Tapo app).')
    return str(error) if str(error) in allowed else 'settings_invalid'


def stamp(app, fed, peer, cam, binding):
    db = fed.db
    values = [peer['auth'], binding, camera_actions.connection_version(app.secret_key, db, cam)]
    if cam:
        values.extend([cam['id'], cam['ptz_inverted'], camera_recording.version(
            app.secret_key, cam, fed.state['settings'].snapshot())])
    else:
        values.append([row['id'] for row in db.permission_cameras()])
    return hmac.digest(app.secret_key.encode(), json.dumps(values).encode(), 'sha256').hex()


def describe(app, fed, peer, cam):
    db = fed.db
    h = app.jinja_env.globals
    profiles = {k: [{field: row[field] for field in ('id','name','is_default')}
                    for row in db.profiles(k).values()] for k in ('local','tapo')}
    item = dict(profiles=profiles, credential_copy=True, connection=h['connection_version'](cam),
                modes={k: mode_for(db, cam, k) for k in profiles})
    if not cam:
        return item
    cid = cam['id']
    _, defaults, pending, current = h['recording_form'](cam)
    mode = defaults['motion_events']
    if mode != 'Continuous':
        mode = cam['recording'].get('motion_events', mode)
    setup, observed = h['camera_observations'](cam, mode)
    # Projection only. Never serialize a camera row, profile row or settings snapshot.
    # The editor needs a single current API observation. The other account's
    # snapshot, credential revision and duplicate API record stay on this site.
    active = setup['checks'].get(setup['mode'])
    stream = setup['checks'].get('stream')
    setup = {k: setup[k] for k in ('mode','configured','rows','auth_block','restart_ticket','recovery')}
    setup['checks'] = {setup['mode']: active} if active else {}
    if stream:
        setup['checks']['stream'] = dict(data=dict(video=stream['data'].get('video')), at=stream['at'])
    observed.pop('api', None)
    rights = observed['rights']
    rights['actions'] = [(key, None, count) for key, _, count in rights['actions']]
    observed['runtime'] = {key: {field: item.get(field) for field in ('state','at')}
                           for key,item in observed['runtime'].items()
                           if key in ('segment','notification','archive','frame','subscription')}
    audio = h['camera_audio_state'](cid)
    item.update(camera={k: cam[k] for k in CAMERA_FIELDS},
                recording=h['recording_version'](cam, defaults),
                defaults={k: defaults[k] for k in DEFAULTS},
                pending=pending, current=current, setup=setup, observations=observed,
                automated=h['tapo_automation'](cam), audio={k:audio[k] for k in ('format','reason') if k in audio},
                forecast=h['storage_forecast'](cam) if not cam['manually_disabled'] else {})
    return item


def register_edge(app, fed):
    from . import camera_checks

    db = fed.db
    signer = TimestampSigner(app.secret_key, salt='managed-edit-v1')
    locks = [threading.Lock() for _ in range(17)]

    def authorize(cam, action):
        check = getattr(g, 'managed_check', None)
        return not check or bool(check() and cam['id'] == g.managed_id)

    fed.state['tapo_authorize_write'] = authorize

    def permitted(host):
        # No public destinations, loopback, link-local or mutable DNS for a
        # delegated camera address. Apply the local host policy as well.
        try:
            ip = ipaddress.IPv4Address(host)
            if not any(ip in ipaddress.ip_network(cidr) for cidr in
                       ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
                abort(400)
            assert_public_host(host, fed.state['settings'].allow_private_hosts, fed.state['resolver'])
        except (ValueError, UnsafeHost):
            abort(400)

    def create_result(values, guard):
        try:
            created = camera_actions.create(fed.state, app.secret_key, values, guard)
        except ValueError as err:
            return dict(http=400, form_error=form_error_key(err))
        return dict(http=200, saved=True, created=created)

    def invoke(peer, cid, op, payload, *, audit=None):
        rows = payload['values']
        if (not isinstance(rows, list) or any(type(pair) is not list or len(pair) != 2
                or any(type(s) is not str for s in pair) for pair in rows)):
            abort(400)
        values = MultiDict(rows)
        if set(values).intersection(('csrf_token', 'save_local_default', 'save_tapo_default', 'adopt', 'setup')):
            abort(400)
        if op in ('create', 'connection'):
            permitted(values.get('host', '').strip())
        elif op == 'device':
            permitted(db.camera_by_id(cid)['host'])
        if op == 'delete':
            if payload.get('purge') is not True or values.get('confirm') != 'yes':
                abort(403)
            affected = db.users_losing_last_camera(cid)
            if values.get('impact') != impact(cid, affected):
                abort(409)
            values.setlist('confirm_affected', [str(u['id']) for u in affected])
        if op == 'connection' and not values.get('camera_user'):
            values.pop('camera_user', None)
        review = payload.get('review', '')
        if review not in ('device','camera','tracking',''):
            abort(400)
        if op == 'device':
            allowed = ('status','refresh','disable') if review == 'tracking' else (
                'read','apply','sweep','restart','recovery')
            if len(values.getlist('action')) != 1 or values['action'] not in allowed:
                abort(400)
        if op == 'device' and review not in ('device', 'tracking'):
            review = 'device'

        def guard():
            if fed.managed(peer) and payload['until'] >= time.time():
                return fed._owner(peer)

        if op in ('test', 'check', 'orientation'):
            try:
                if op == 'check':
                    camera_checks.check_ptz(fed.state, cid, guard, validate_host=permitted)
                    return dict(http=200)
                if op == 'orientation':
                    camera_checks.set_orientation(fed.state, cid, guard, values=values.getlist('ptz_inverted'))
                    return dict(http=200, saved=True) if review == 'camera' else dict(http=200)
                check = camera_checks.test_connection(
                    fed.state, cid, guard, reactivate=values.getlist('reactivate') == ['yes'], validate_host=permitted)
            except camera_checks.InvalidOrientation:
                abort(400)
            except camera_actions.AccessDenied:
                abort(403)
            except camera_checks.CameraNotFound:
                abort(404)
            except camera_actions.StaleEdit:
                abort(409)
            if not check:
                abort(409)
            return dict(http=200, saved=True, probe_ok=check.probe.ok)

        if op in ('create', 'connection', 'recording'):
            if not guard():
                abort(403)

            def settings_written():
                audit['settings_written'] = True

            try:
                if op == 'create':
                    return create_result(values, guard)
                if op == 'connection':
                    try:
                        edit = camera_connection.save(fed.state, app.secret_key, cid, values, guard,
                                                      on_write=settings_written)
                    except ValueError as err:
                        return dict(http=400, form_error=form_error_key(err))
                else:
                    edit = camera_recording.save(fed.state, app.secret_key, cid, values, guard,
                                                 on_write=settings_written)
            except camera_actions.AccessDenied:
                if audit.get('settings_written'):
                    audit['activation_blocked'] = True
                abort(403)
            except camera_actions.StaleEdit:
                abort(409)
            except camera_recording.InvalidRecording:
                abort(400)
            except (camera_connection.CameraNotFound, camera_recording.CameraNotFound):
                abort(404)
            if isinstance(edit, camera_connection.Review):
                language = payload.get('language')
                if language not in LANGUAGES:
                    # Older controllers used the delegating administrator's locale.
                    language = db.preferences(peer['owner']).get('language') or 'de'
                return dict(http=200, review=edit.token, warning=camera_review.connection_warning(edit, language))
            if isinstance(edit, camera_recording.Review):
                return dict(http=200, review=edit.token, warning=camera_review.warning(edit, payload.get('language')))
            if edit.probe_ok is None:
                return dict(http=200, saved=True, probe_skipped=True)
            return dict(http=200, saved=True, probe_ok=edit.probe_ok)

        params = {'camera_id':cid} if cid else {}
        path = url_for(OPERATIONS[op], **params)
        with app.app_context(), app.test_request_context(path, method='POST', data=values, base_url='https://localhost',
                                      headers={'X-Review':review}):
            session['sid'] = payload['binding']
            g.managed_check = guard
            g.managed_id = cid
            if not guard():
                abort(403)
            response = app.make_response(app.view_functions[OPERATIONS[op]](**params))
            try:
                result = response.get_json(silent=True) or {}
                # No HTML, redirects or user-supplied values are trusted on the controller.
                clean = {k:result[k] for k in ('review','warning','saved','error','verified','status','at',
                         'device_result','device_error','form_error','auth','probe_ok','tracking','supported','enabled',
                         'message','checked','stale','recovery') if k in result}
                clean['http'] = 200 if response.status_code in (302,303) else response.status_code
                return clean
            finally:
                response.close()

    def impact(cid, affected):
        cam = db.camera_by_id(cid)
        selection = [cid, cam['name'], cam['last_upload'], sorted(u['id'] for u in affected)]
        return hmac.digest(app.secret_key.encode(), json.dumps(selection).encode(), 'sha256').hex()

    def manage(peer, cid, payload):
        op = payload.get('op')
        if (not fed.managed(peer) or type(cid) is not int or not 0 <= cid < 2**63
                or not isinstance(payload.get('binding'), str) or len(payload['binding']) != 64
                or payload.get('admin') is not True or type(payload.get('actor')) is not int
                or type(payload.get('until')) not in (float,int) or not time.time() <= payload['until'] <= time.time()+180):
            abort(403)
        if op not in ('view','status','check_copy', *OPERATIONS) or op in OPERATIONS and bool(cid) == (op == 'create'):
            abort(400)
        token = payload.get('ticket', '')
        if not isinstance(token, str):
            abort(400)
        if op != 'view':
            try:
                revision, unique = signer.unsign(token, max_age=1800).decode().split('.')
            except (BadSignature, ValueError, TypeError):
                abort(409)
            key = 'managed-op:' + hashlib.sha256(
                f"{peer['auth']}:{payload['actor']}:{payload['binding']}:{cid}:{unique}".encode()).hexdigest()
            if op == 'status':
                row = db._one("SELECT value FROM application_meta WHERE key=?", (key,))
                if not row:
                    return {'state': 'unknown'}
                receipt = json.loads(row['value'])
                return {k: receipt[k] for k in PUBLIC_RECEIPT_FIELDS if k in receipt}
        lock = locks[cid % len(locks)]
        if not lock.acquire(blocking=False):
            abort(409)
        try:
            cam = db.camera_by_id(cid) if cid else None
            if cid and (not cam or db.camera_deletion(cid)):
                abort(404)
            current = stamp(app, fed, peer, cam, payload['binding'])
            if op == 'view':
                with app.app_context(), app.test_request_context('/', base_url='https://localhost'):
                    session['sid'] = payload['binding']
                    item = describe(app, fed, peer, cam)
                item['tickets'] = {operation: signer.sign(f'{current}.{secrets.token_hex(16)}').decode()
                                   for operation in (*OPERATIONS, 'tracking')}
                if cid and payload.get('purge') is True:
                    affected = db.users_losing_last_camera(cid)
                    item.update(impact=impact(cid, affected), affected=len(affected))
                return item
            if not hmac.compare_digest(current,revision):
                abort(409)
            if op == 'check_copy':
                if db._one('SELECT 1 FROM application_meta WHERE key=?', (key,)):
                    abort(409)
                if not isinstance(payload.get('host'), str):
                    abort(400)
                permitted(payload.get('host', ''))
                return {'ready': True}
            if op == 'device' and isinstance(payload.get('values'), list):
                actions = [v[1] for v in payload['values'] if isinstance(v,list) and len(v)==2 and v[0]=='action']
                if actions in (['status'], ['recovery'], ['read'], ['refresh']):
                    return invoke(peer, cid, op, payload)
            now = int(time.time())
            audit = dict(at=now, actor=payload['actor'], site=peer['site'], camera=cid, operation=op, state='uncertain')
            def save():
                db._run("UPDATE application_meta SET value=? WHERE key=?", (json.dumps(audit),key))
            # Reserve before dispatch. A crash or lost response cannot cause a repeated write.
            with db._lock:
                try:
                    db._run("INSERT INTO application_meta(key,value) VALUES (?,?)", (key,json.dumps(audit)))
                except sqlite3.IntegrityError:
                    abort(409)
                db._run("DELETE FROM application_meta WHERE key GLOB 'managed-op:*' AND json_extract(value,'$.at')<?",
                        (now-86400,))
            # Keep the reservation uncertain. Publish write evidence only with the final receipt.
            if op in ('connection', 'recording'):
                audit['settings_written'] = False
            try:
                result = invoke(peer, cid, op, payload, audit=audit)
            except HTTPException as exc:
                result = dict(http=exc.code)
            if 'review' in result:
                # A review makes no change. Use the reviewed form's signed second stage.
                db._run("DELETE FROM application_meta WHERE key=?", (key,))
            else:
                audit.update(state='completed' if result['http'] < 400 else 'rejected', http=result['http'])
                if op == 'device' and 'verified' in result:
                    audit['verified'] = result['verified']
                    if not result['verified']:
                        audit['state'] = 'unverified'
                # Older receipt readers interpret a present null as failure.
                if result.get('probe_ok') is not None:
                    audit.update(probe_ok=result['probe_ok'])
                elif op in ('recording', 'connection') and result.get('probe_skipped') is True:
                    audit.update(probe_skipped=True)
                if result.get('created'):
                    audit.update(created=result['created'])
                save()
                log.info("Managed request site %s actor %s camera %s %s %s",
                         peer['site'],payload['actor'],cid,op,audit['state'])
            if op == 'device' and result['http'] < 400:
                result['next_edit'] = signer.sign(f'{current}.{secrets.token_hex(16)}').decode()
            return result
        finally:
            lock.release()

    fed.management = manage
