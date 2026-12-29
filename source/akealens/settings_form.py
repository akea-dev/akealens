"""Scope, stale-edit guard and value provenance shared by settings editors."""
import hashlib
import hmac
import json

from .runtime_settings import FIELDS, RESTART_KEYS, FACTORY, validate
from .impact import STORAGE


def fields_for(group):
    if group == 'storage':
        return [field for field in FIELDS if field.key in STORAGE]
    return [field for field in FIELDS if field.group == group]


def revision(secret, group, values, overrides, integrity=None):
    # Include the source even if an explicit override matches the default.
    # Avoid disclosing addresses through a readable signed token.
    keys = [f.key for f in FIELDS if group != 'tools' or f.group == group]
    data = [group, integrity, [(k, values[k], k in overrides) for k in keys]]
    return hmac.new(secret.encode() if isinstance(secret, str) else secret,
                    json.dumps(data).encode(), hashlib.sha256).hexdigest()


def proposal(form, fields, current, previous, reset):
    """Build the candidate without mutating either input or writing to disk."""
    overrides = dict(previous)
    payload = {}
    for field in fields:
        key = field.key
        if reset:
            overrides.pop(key, None)
        elif key in form:
            items = form.getlist(key)
            if len(items) != 1 and field.kind != 'events':
                raise ValueError(key)
            value = validate(field, ','.join(items))
            payload[key] = int(value) if field.kind == 'bool' else value
            if value != current[key]:
                overrides[key] = value
    return overrides, payload


def sources(settings, values, overrides):
    result = {}
    for field in FIELDS:
        key = field.key
        if key in overrides:
            origin = 'settings_override'
        elif key in settings.explicit_env:
            origin = 'ENV'
        elif key == 'max_clip_seconds' and values[key] != FACTORY[key]:
            origin = 'settings_auto'
        elif settings.defaults[key] != FACTORY[key]:
            origin = 'camera_system_default'
        else:
            origin = 'settings_factory'
        result[key] = origin
    return result


def editor(settings, secret, group):
    with settings.lock:
        values = settings.snapshot()
        overrides = dict(settings.overrides)
    return dict(group=group, values=values, revision=revision(secret, group, values, overrides),
                fields=fields_for(group), origins=sources(settings, values, overrides),
                defaults=settings.defaults, explicit_env=settings.explicit_env, load_error=settings.load_error,
                restart_pending=any(values[k] != settings.startup[k] for k in RESTART_KEYS),
                startup=settings.startup)
