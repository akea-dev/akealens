"""Camera-specific restart consent and passive, mode-aware recovery evidence."""

import hmac
import json
import re
import time


FRESH = 120
RECOVERY_LIMIT = 600


def ticket(secret, actor, camera, check):
    data = [actor, camera['id'], camera['name'], check['at']]
    return hmac.digest(secret.encode(), json.dumps(data).encode(), 'sha256').hex()


def available(camera, check, previous, now):
    return bool(camera['enabled'] and not camera['manually_disabled'] and check and check['ok']
                and check['data'].get('groups', {}).get('reboot', {}).get('values')
                and 0 <= now - check['at'] < FRESH
                and (not previous or (previous['checked'] < check['at']
                                       and now - previous['sent'] >= FRESH)))


def previous(db, cid):
    item = db._one('SELECT value FROM application_meta WHERE key=?', (f'tapo_restart:{cid}',))
    return json.loads(item['value']) if item else None


def remember(db, cid, record):
    db._run('INSERT OR REPLACE INTO application_meta VALUES (?,?)',
            (f'tapo_restart:{cid}', json.dumps(record)))


def fresh_clip(db, cid, offline, now):
    # A delayed upload can belong to the pre-restart backlog. Current recorder
    # titles carry journal.event_id (start in microseconds plus a sub-second slot).
    # Treat titles without that evidence conservatively.
    rows = db._all("SELECT detail,ts FROM events WHERE camera_id=? AND kind='uploaded' "
                   "AND ts>? AND ts<=? ORDER BY ts DESC LIMIT 12", (cid, offline, now))
    for row in rows:
        stamp = re.search(r' event \d\d-\d\d-\d\d_([0-9]{1,18})$', row['detail'])
        if stamp and offline + 1 < int(stamp[1]) / 1_000_000 <= row['ts'] + 1:
            return True
    return False


def recovery(state, camera, now=None):
    """Do not wake the camera. A login or a still-valid old lease is no proof."""
    now = time.time() if now is None else now
    db, cid = state['db'], camera['id']
    last = previous(db, cid)
    if not last:
        return None
    sent = last['sent']
    if last['status'] in ('rejected', 'recovered'):
        return 'tapo_' + last['status']
    offline = db._one("SELECT max(ts) AS at FROM events WHERE camera_id=? AND kind='offline' AND ts>=?",
                      (cid, sent))['at']
    expired = now - sent > RECOVERY_LIMIT
    if not offline:
        return 'tapo_unresolved' if expired else 'tapo_' + last['status']
    seen = camera.get('last_seen') or 0
    if camera['status'] != 'online' or seen <= offline:
        return 'tapo_unresolved' if expired else 'tapo_disconnected'
    health = state['health'].current
    checks = health.get('cameras', {}).get(cid, {})
    required = ['frame', 'segment', 'subscription', 'archive']
    worker = getattr(state.get('supervisor'), 'running', {}).get(cid, {}).get('worker')
    policy = getattr(getattr(worker, 'ctx', None), 'policy_slot', None)
    active = policy[0].motion_events if policy and policy[0] else ()
    if 'continuous' not in active:
        required.append('notification')
    if (offline < (health.get('at') or 0) <= now and now - health['at'] < 90
            and active and (camera.get('last_upload') or 0) > offline
            and all(checks.get(k, {}).get('state') == 'healthy' and
                    offline < (checks[k].get('at') or 0) <= now for k in required)
            and fresh_clip(db, cid, offline, now)):
        return 'tapo_recovered'
    return 'tapo_unresolved' if expired else 'tapo_reconnected'
