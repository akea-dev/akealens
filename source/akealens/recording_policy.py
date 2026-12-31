"""Resolve camera recording preferences from a single site settings snapshot."""
from types import MappingProxyType

from .runtime_settings import FACTORY


RECORDING_KEYS = ('motion_events', 'motion_pre_seconds', 'motion_post_seconds')


def native_audio(default, override):
    """Only an absent or cleared override inherits the site preference."""
    return bool(default if override is None else override)


def audio_changed(defaults, saved, changes):
    """An omitted field keeps its stored value. An explicit None removes it."""
    default = defaults['native_audio']
    before = saved.get('native_audio')
    after = changes.get('native_audio', before)
    return native_audio(default, before) != native_audio(default, after)


def effective_recording(defaults, overrides):
    """Site-wide continuous recording suspends only motion overrides."""
    if not overrides:
        return defaults
    active = {}
    if defaults.get('motion_events') != 'Continuous':
        for key in RECORDING_KEYS:
            if overrides.get(key) is not None and overrides[key] != defaults.get(key):
                active[key] = overrides[key]
    default = defaults.get('native_audio', FACTORY['native_audio'])
    audio = native_audio(default, overrides.get('native_audio'))
    if audio != default:
        active['native_audio'] = audio
    if not active:
        return defaults
    return MappingProxyType({**defaults, **active})
