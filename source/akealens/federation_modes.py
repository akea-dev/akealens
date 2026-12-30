"""Pairing scopes, capability-aware selection and authority on the camera site."""
from flask import abort
from .roles import LOCAL_ACTIONS
from .permission_groups import PTZ_LEVELS as LEVELS
from .auth_local import LoginLimiter, verify_password

MODES = ('live', 'recordings', 'managed')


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
        submitted = form.getlist('level-' + key)
        if len(submitted) > 1:
            abort(400)
        level = submitted[0] if submitted else 'off'
        if level == 'keep' and old:
            # Only preserve the exact existing grant for this camera. A new
            # pairing must still pass the current PTZ capability check.
            ptz = LEVELS['management'].intersection(old)
        elif level in LEVELS and (row['ptz'] or LEVELS[level].issubset(old)):
            ptz = LEVELS[level]
        else:
            abort(400)
        talk = form.get('talk-' + key) == '1'
        if talk and not row['talk'] and 'talk' not in old:
            abort(400)
        grants[key] = sorted(['live', *ptz] + (['talk'] if talk else [])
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
