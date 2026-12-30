"""Validation and display of stored, fingerprint-checked Tapo observations."""

from datetime import datetime, timezone

from flask import abort

from .camera_controls import CONTROLS, DETECTORS
from .tapo_options import GROUPS, SENSITIVE


def tracking_status(setup, cutoff):
    check = setup['checks'].get(setup['mode'])
    status = 'unknown'
    at = None
    if check:
        at = check['at']
        data = check['data']
        if at < cutoff or superseded(setup['checks'], check):
            status = 'stale'
        elif data.get('tracking') in ('on', 'off'):
            status = data['tracking']
        elif data.get('tracking_unsupported'):
            status = 'unsupported'
    else:
        at = max((setup['stale'][mode] for mode in ('camera', 'tapo') if mode in setup['stale']), default=None)
        if at:
            status = 'stale'
    return dict(status=status, checked=datetime.fromtimestamp(at, timezone.utc).isoformat() if at else None)


def superseded(checks, observation):
    """Another device check can invalidate rotation and tracking, even on failure."""
    return any(checks[mode]['at'] > observation['at'] for mode in ('camera', 'tapo') if mode in checks)


def edits(form, values):
    """Build a bounded list of deltas against the exact snapshot shown."""
    changes = []
    groups = values.get('groups', {})
    supported = {'set-' + k for k in (*CONTROLS, *DETECTORS)}
    supported.update('level-' + k for k in DETECTORS)
    for kind in GROUPS:
        group = groups.get(kind, {})
        fields = {}
        for key, choices in group.get('choices', {}).items():
            name = 'set-' + kind + '-' + key
            supported.add(name)
            if name in form:
                if len(form.getlist(name)) != 1 or form[name] not in choices:
                    abort(400)
                if form[name] != group['values'][key]:
                    fields[key] = form[name]
        if fields:
            changes.append(dict(kind=kind, fields=fields, before=group['values']))
    if any(k.startswith(('set-', 'level-')) and (k not in supported or len(form.getlist(k)) != 1)
           for k in form):
        abort(400)
    for key, spec in {**CONTROLS, **DETECTORS}.items():
        field = 'set-' + key
        if field not in form:
            continue
        value = form[field]
        before = values.get(key)
        if before is None or len(form.getlist(field)) != 1:
            abort(400)
        if key in DETECTORS:
            level = form.get('level-' + key, '')
            if value not in ('on', 'off') or level and level not in spec.options:
                abort(400)
            enabled = value == 'on'
            if before['enabled'] and not enabled and form.get('confirm') != 'yes':
                abort(400)
            # A hidden selector must never replace a firmware-specific value.
            sensitivity = None
            if enabled and level and level != str(before['sensitivity']):
                if before['sensitivity'] is None:
                    abort(400)
                sensitivity = level if key == 'baby' else int(level)
            if enabled != before['enabled'] or sensitivity is not None:
                changes.append(dict(kind=key, enabled=enabled, sensitivity=sensitivity, before=before))
        else:
            if value not in spec.options:
                abort(400)
            if value != before:
                if key in ('mic_volume', 'mic_noise') and form.get('set-mic_mute', values.get('mic_mute')) == 'on':
                    abort(400)
                if key == 'night_vision' and (value not in values.get('night_modes', ())
                                               or form.get('set-day_night', values.get('day_night')) == 'off'):
                    abort(400)
                changes.append(dict(kind=key, value=value, before=before))
    if not changes:
        abort(400)
    if any(change['kind'] in SENSITIVE for change in changes) and form.getlist('confirm') != ['yes']:
        abort(400)
    # Disable the master before changing alarm routing, enable it last.
    changes.sort(key=lambda entry: (1 if entry['kind'] == 'alarm' and entry['value'] == 'on'
                                    else -1 if entry['kind'] in ('alarm', 'mic_mute') else 0))
    return changes
