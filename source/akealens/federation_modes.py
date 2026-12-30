"""Pairing scopes, capability-aware selection and authority on the camera site."""
from flask import abort
from .roles import LOCAL_ACTIONS, PTZ_ACTIONS
from .auth_local import LoginLimiter, verify_password

MODES = ('live', 'recordings', 'managed')
LEVELS = {'off': (), 'control': ('ptz', 'ptz_recall', 'ptz_patrol'),
          'management': ('ptz', *PTZ_ACTIONS)}


def manager(fed):
    return next((p for p in fed.config['in'].values() if p.get('mode') == 'managed'), None)


def scope(peer, cid):
    if peer.get('mode') == 'managed':
        return LOCAL_ACTIONS
    rights = peer['grants'].get(str(cid), ())
    if peer.get('mode') in ('live', 'recordings'):
        blocked = {'delete', 'purge'}
        if peer['mode'] == 'live':
            blocked.update(('archive', 'export'))
        return [r for r in rights if r not in blocked]
    return rights


def choices(db, rows):
    from .camera_info import CHECK_MAX_AGE
    import time
    options = []
    for row in rows:
        cam = db.camera_by_id(row['id'])
        if not cam:
            continue
        secret = db.talk_secret(cam['id'])
        check = db.camera_checks(cam, secret).get('ptz', {})
        ptz = (check.get('ok') and check.get('at', 0) >= time.time() - CHECK_MAX_AGE
               and check['data'].get('supported') is True)
        options.append(dict(row, talk=bool(secret), ptz=bool(ptz)))
    return options


def selection(form, mode, rows, previous=None):
    if mode not in MODES:
        abort(400)
    if mode == 'managed':
        if form.get('handover') != 'yes' or form.getlist('selected'):
            abort(400)
        return {}
    selected = set(form.getlist('selected'))
    if not selected or selected - {str(c['id']) for c in rows}:
        abort(400)
    grants = {}
    for row in rows:
        key = str(row['id'])
        if key not in selected:
            continue
        old = (previous or {}).get(key, ())
        level = form.get('level-' + key, 'off')
        talk = form.get('talk-' + key) == '1'
        if (level not in LEVELS or not row['ptz'] and not set(LEVELS[level]).issubset(old)
                or talk and not row['talk'] and 'talk' not in old):
            abort(400)
        grants[key] = sorted(['live', *LEVELS[level]] + (['talk'] if talk else [])
                             + (['archive', 'export'] if mode == 'recordings' else []))
    return grants


def reauthenticate(state, user, password):
    limiter = state.setdefault('federation_limiter', LoginLimiter())
    key = user['id']
    if limiter.blocked(key):
        abort(429)
    stored = state['db'].user_by_id(key)
    if (not stored or stored['role'] != 'admin' or not stored['active']
            or not verify_password(password, stored['password_hash'])):
        limiter.fail(key)
        abort(403)
    limiter.reset(key)
