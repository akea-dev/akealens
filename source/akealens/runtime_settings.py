"""Validated, local, non-secret application settings. ENV supplies defaults.
A saved override is atomic, and a single immutable snapshot is published to readers.
Infrastructure and authentication secrets are intentionally not writable here.
"""
import json
import logging
import os
import re
import ipaddress
import tempfile
import threading
from types import MappingProxyType
from dataclasses import dataclass

log = logging.getLogger('akealens.settings')

@dataclass(frozen=True)
class Field:
    key: str
    env: str
    kind: str
    default: object
    low: int = 0
    high: int = 0
    group: str = 'normal'
    category: str = ''  # localized settings-card heading key

CAPACITIES = (1000,2500,5000,10000,25000,50000)
FIELDS = (
    Field('rec_enabled','RECORDER_DIAGNOSTICS','bool',False,group='tools',category='settings_category_recording_engine'),
    Field('log_keep','LOG_KEEP','bool',True,group='tools',category='settings_category_recording_engine'),
    Field('log_capacity','LOG_CAPACITY','int',5000,1000,50000,'tools','settings_category_recording_engine'),
    Field('log_mode','LOG_MODE','int',0,0,2,'tools','settings_category_recording_engine'),
    Field('motion_events','MOTION_EVENTS','events', 'IsMotion',category='settings_category_recording'),
    Field('motion_pre_seconds','MOTION_PRE_SECONDS','int',10,0,120,category='settings_category_recording'),
    Field('motion_post_seconds','MOTION_POST_SECONDS','int',25,0,600,category='settings_category_recording'),
    Field('local_keep_days','LOCAL_KEEP_DAYS','int',30,0,3650,'storage',category='settings_category_retention'),
    Field('local_quota_gb','LOCAL_QUOTA_GB','float',0,0,1000000,'storage',category='settings_category_retention'),
    Field('daily_export_enabled','DAILY_EXPORT_ENABLED','bool',True,category='settings_category_export'),
    Field('max_export_hours','MAX_EXPORT_HOURS','int',24,1,24,category='settings_category_export'),
    Field('daily_export_retention_minutes','DAILY_EXPORT_RETENTION_MINUTES','int',180,30,1440,category='settings_category_export'),
    Field('motion_state_timeout','MOTION_STATE_TIMEOUT','int',300,30,3600,'advanced',category='settings_category_recording_engine'),
    Field('motion_sync_enabled','MOTION_SYNC_ENABLED','bool',True,group='advanced',category='settings_category_recording_engine'),
    Field('native_audio','NATIVE_AUDIO','bool',False,group='advanced',category='settings_category_recording_engine'),
    Field('buffer_segment_seconds','BUFFER_SEGMENT_SECONDS','int',6,2,30,'advanced',category='settings_category_recording_engine'),
    Field('max_clip_seconds','MAX_CLIP_SECONDS','int',120,10,1800,'advanced',category='settings_category_recording_engine'),
    Field('ping_history','PING_HISTORY','bool',True,group='tools',category='settings_category_recording_engine'),
    Field('ram_buffer_enabled','RAM_BUFFER_ENABLED','bool',True,group='advanced',category='settings_category_recording_engine'),
    Field('hls_max_cameras','HLS_MAX_CAMERAS','int',8,1,8,'advanced',category='settings_category_live'),
    Field('hls_profile','HLS_PROFILE','profile','HD',group='advanced',category='settings_category_live'),
    Field('live_video_copy','LIVE_VIDEO_COPY','bool',True,group='advanced',category='settings_category_live'),
    Field('go2rtc_enabled','GO2RTC_ENABLED','bool',True,group='advanced',category='settings_category_live'),
    Field('go2rtc_lan_ip','GO2RTC_LAN_IP','ip','',group='advanced',category='settings_category_live'),
    Field('turn_enabled','TURN_ENABLED','bool',False,group='remote',category='settings_category_remote'),
    Field('turn_tls_enabled','TURN_TLS_ENABLED','bool',False,group='remote',category='settings_category_remote'),
    Field('turn_ttl_seconds','TURN_TTL_SECONDS','int',3600,600,3600,'remote',category='settings_category_remote'),
    Field('disk_min_free_gb','DISK_MIN_FREE_GB','float',2,0,1000000,'storage',category='settings_category_storage_protection'),
)
BY_KEY = {f.key:f for f in FIELDS}
FACTORY = MappingProxyType({f.key:f.default for f in FIELDS})
# Integrity is persisted with its audit epochs in SQLite.
INTEGRITY_DEFAULT = False


def env_default(key, environ=None):
    field = BY_KEY[key]
    raw = (os.environ if environ is None else environ).get(field.env)
    return field.default if raw in (None, '') else validate(field, raw)


def legacy_pre_seconds(settings):
    """Use the startup estimate for untimed clips, independent of later recording edits."""
    pre = getattr(settings, 'legacy_pre_seconds', None)
    if pre is None:
        pre = env_default('motion_pre_seconds')
    return max(0, int(pre))


RESTART_KEYS = ('go2rtc_enabled','go2rtc_lan_ip')
RECORD_KEYS = ('buffer_segment_seconds',)


def validate(field, value):
    if field.key == 'log_capacity' and str(value) not in map(str, CAPACITIES):
        raise ValueError(field.key)
    if field.kind == 'bool':
        if isinstance(value, bool): return value
        if str(value).lower() in ('1','true','yes','on'): return True
        if str(value).lower() in ('0','false','no','off'): return False
        raise ValueError(field.key)
    if field.kind == 'profile':
        if value not in ('SD','HD'):
            raise ValueError(field.key)
        return value
    if field.kind == 'events':
        names = {v.strip().lower() for v in str(value).split(',') if v.strip()}
        if names == {'continuous'}:
            return 'Continuous'
        if not names or not names <= {'ismotion','ispeople'}: raise ValueError(field.key)
        return 'IsPeople' if names == {'ispeople'} else 'IsMotion'
    if field.kind == 'ip':
        if value == '':
            return ''
        try: ip = ipaddress.IPv4Address(str(value))
        except ValueError: raise ValueError(field.key) from None
        if not ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise ValueError(field.key)
        return str(ip)
    raw = str(value)
    if not re.fullmatch(r'\d+' if field.kind == 'int' else r'\d+(?:\.\d{1,3})?', raw):
        raise ValueError(field.key)
    result = int(raw) if field.kind == 'int' else float(raw)
    if not field.low <= result <= field.high: raise ValueError(field.key)
    return result


def rotation(segment, requested=FACTORY['max_clip_seconds']):
    return min(1800 // segment, max(5, (requested + segment - 1) // segment)) * segment


class RuntimeSettings:
    def _effective(self, defaults, overrides):
        values = {**defaults, **overrides}
        segment = values['buffer_segment_seconds']
        if not self.explicit_clip and 'max_clip_seconds' not in overrides:
            values['max_clip_seconds'] = rotation(segment)
        clip = values['max_clip_seconds']
        if rotation(segment, clip) != clip:
            raise ValueError('clip_dependency')
        return MappingProxyType(values)

    def __init__(self, base, environ=None):
        self.base = base
        self.path = base.data_dir / 'application-settings.json'
        self.lock = threading.RLock()
        environ = os.environ if environ is None else environ
        self.explicit_env = frozenset(f.key for f in FIELDS if environ.get(f.env) not in (None, ''))
        self.explicit_clip = 'max_clip_seconds' in self.explicit_env
        self.load_error = False
        defaults = {}
        for f in FIELDS:
            raw = environ.get(f.env)
            if raw is None or raw == '': raw = getattr(base, f.key, f.default)
            try: defaults[f.key] = validate(f, raw)
            except ValueError:
                if f.key in ('max_clip_seconds', 'buffer_segment_seconds', 'max_export_hours'):
                    log.error('Invalid %s, edits locked until repaired', f.env)
                    self.load_error = True
                    defaults[f.key] = f.default
                    continue
                # Preserve legacy ENV on startup if numeric and not negative; otherwise use a safe default.
                # Editable bounds apply to new overrides, not historical configuration.
                if f.kind in ('int','float') and f.key not in ('hls_max_cameras','log_capacity','log_mode','turn_ttl_seconds','daily_export_retention_minutes'):
                    try:
                        v = int(raw) if f.kind == 'int' else float(raw)
                        if v >= f.low and v < float('inf'): defaults[f.key] = v; continue
                    except (TypeError, ValueError): pass
                log.warning('invalid setting %s; using default', f.env)
                defaults[f.key] = f.default
        # Honor explicit MAX_CLIP_SECONDS without an explicit segment.
        if (self.explicit_clip and 'buffer_segment_seconds' not in self.explicit_env
                and rotation(defaults['buffer_segment_seconds'],defaults['max_clip_seconds']) != defaults['max_clip_seconds']
                and rotation(10,defaults['max_clip_seconds']) == defaults['max_clip_seconds']):
            defaults['buffer_segment_seconds'] = 10
        try:
            self.defaults = self._effective(defaults, {})
        except ValueError:
            log.error('Invalid MAX_CLIP_SECONDS for BUFFER_SEGMENT_SECONDS, edits locked until repaired')
            self.load_error = True
            self.explicit_clip = False
            self.defaults = self._effective(defaults, {})
        self.overrides = {}
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(saved,dict) or saved.get('version') != 1 or not isinstance(saved.get('values'),dict): raise ValueError()
                self.overrides = {k:validate(BY_KEY[k],v) for k,v in saved['values'].items() if k in BY_KEY}
                # Preserve effective intervals accepted by the first public release.
                clip = self.overrides.get('max_clip_seconds')
                if (clip and 'buffer_segment_seconds' not in self.overrides
                        and 'buffer_segment_seconds' not in self.explicit_env
                        and rotation(self.defaults['buffer_segment_seconds'], clip) != clip
                        and rotation(10, clip) == clip):
                    self.overrides['buffer_segment_seconds'] = 10
                self._effective(self.defaults, self.overrides)
            except (OSError, ValueError, TypeError):
                self.overrides = {}
                log.error('application settings unreadable; using ENV defaults, edits locked until file is repaired')
                self.load_error = True
        self._values = self._effective(self.defaults, self.overrides)
        self.startup = {k:self._values[k] for k in RESTART_KEYS}
        # Historical clips without metadata continue to use the original ENV estimate.
        self.legacy_pre_seconds = defaults['motion_pre_seconds']

    def __getattr__(self, key):
        values = self.__dict__.get('_values', {})
        if key in values: return values[key]
        return getattr(self.base,key)

    def snapshot(self): return self._values

    def recording_signature(self):
        values = self.snapshot()
        return tuple(values[k] for k in RECORD_KEYS)

    def save(self, changes):
        with self.lock:
            if self.load_error: raise OSError('settings locked')
            clean = {k:validate(BY_KEY[k],v) for k,v in changes.items()}
            updated = dict(self.overrides)
            updated.update(clean)
            self._commit(updated)

    def reset(self, keys):
        with self.lock:
            if self.load_error: raise OSError('settings locked')
            self._commit({k:v for k,v in self.overrides.items() if k not in keys})

    def _commit(self, overrides):
        effective = self._effective(self.defaults, overrides)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.application-settings-',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                json.dump({'version':1,'values':overrides},f,indent=2)
                f.flush(); os.fsync(f.fileno())
            os.replace(tmp,self.path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        self.overrides = overrides
        self._values = effective
