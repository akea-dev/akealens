"""Camera editor evidence. Only the explicit profile check uses the network."""
from collections import Counter
import time
from .federation_labels import labels
from .i18n import t
from .permission_groups import summary


def access_counts(db, camera_id):
    """Count active accounts once per right, including built-ins and exclusions."""
    names = dict(labels(), delete=t('recording_delete'), purge=t('recording_purge'))
    grants = [summary(db.rights(user['role'], camera_id)) for user in
              db._all('SELECT role FROM users WHERE active=1')]
    counts = Counter(key for rights in grants for key in rights)
    # Count each account in its actual level. Only list partial legacy rights
    # when somebody still has them. Never label plain movement as Control.
    grouped = ['live', 'talk', 'rights_ptz_control', 'rights_ptz_management', 'archive', 'delete', 'purge']
    keys = grouped + sorted(counts.keys() - set(grouped))
    return dict(total=sum(map(bool, grants)),
                actions=[(key, names.get(key) or t(key), counts[key]) for key in keys])


def detection_conflicts(policy, check, cutoff):
    """Only successful, recent reads can contradict a rule. Missing evidence is neutral."""
    if policy not in ('IsMotion', 'IsPeople') or not check or not check['ok'] or check['at'] < cutoff:
        return []
    needed = ['motion', 'person'] if policy == 'IsPeople' else ['motion']
    return [key for key in needed if (check['data'].get(key) or {}).get('enabled') is False]


def observed(state, camera, setup, policy, cutoff):
    health = state['health'].current
    snapshot = health.get('at')
    runtime = health.get('cameras', {}).get(camera['id'], {}) if camera['enabled'] else {}
    checks = setup['checks']
    api = checks.get(setup['mode'])
    newest = max((checks[m]['at'] for m in ('camera', 'tapo') if m in checks), default=0)
    stale = bool(api and (api['at'] < cutoff or api['at'] < newest))
    profile = checks.get('ptz')
    ptz_status = 'setup_untested'
    supported = None
    if profile and profile['at'] >= cutoff:
        if profile['ok']:
            supported = profile['data'].get('supported')
        ptz_status = ('camera_ptz_supported' if supported is True else
                      'camera_ptz_absent' if supported is False else 'setup_failed')
    elif profile or 'ptz' in setup['stale']:
        ptz_status = 'setup_stale'
    observed_at = time.time()
    return dict(snapshot=snapshot, runtime=runtime,
                outdated=not snapshot or not -1 <= observed_at - snapshot <= 90,
                api=api, stale=stale,
                conflicts=detection_conflicts(policy, api, cutoff) if not stale else [],
                rights=access_counts(state['db'], camera['id']),
                ptz=supported, ptz_status=ptz_status,
                ptz_at=profile['at'] if profile else setup['stale'].get('ptz'))


def check_ptz_profile(ctx):
    """Read ONVIF capabilities and media profiles. No move, state write or video request."""
    from .onvif_transport import soap
    from .ptz import DEVICE, MEDIA, endpoint, xml_reply

    service = f'http://{ctx.onvif_netloc}/onvif/device_service'
    caps = xml_reply(soap(ctx, service,
                          f'<GetCapabilities xmlns="{DEVICE}"><Category>All</Category></GetCapabilities>', timeout=4))
    media = endpoint(ctx, caps, 'Media')
    profiles = xml_reply(soap(ctx, media, f'<GetProfiles xmlns="{MEDIA}"/>', timeout=4))
    items = profiles.findall('.//{*}GetProfilesResponse/{*}Profiles')
    if not items or any(not p.get('token') for p in items):
        return None
    configured = any(p.find('{*}PTZConfiguration') is not None for p in items)
    if caps.find('.//{*}Capabilities/{*}PTZ') is not None:
        endpoint(ctx, caps, 'PTZ')
        return True if configured else None
    if not configured and caps.find('.//{*}Capabilities/{*}Device') is not None:
        return False
    return None
