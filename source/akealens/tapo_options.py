"""Device-reported alarm and maintenance options. Raw tables stay inside the worker."""

from copy import deepcopy
from datetime import datetime
import re

from .camera_controls import CONTROLS, TOGGLE
from .tapo_local.errors import SettingRejected, UnsupportedSetting


SOURCES = {'motion_detection': 'motion', 'people_detection': 'people',
           'tamper_detection': 'tamper', 'sound_detection': 'sound',
           'pet_detection': 'pet', 'vehicle_detection': 'vehicle'}
PLANS = {
    'reboot': ('getReboot', 'setReboot', 'timing_reboot', 'reboot'),
    'upgrade': ('getFirmwareAutoUpgradeConfig', 'setFirmwareAutoUpgradeConfig', 'auto_upgrade', 'common'),
}
GROUPS = ('alert', 'sources', *PLANS)
SENSITIVE = {'record_audio', 'mic_mute', 'mic_volume', 'mic_noise', 'speaker_volume',
             'push', 'push_rich', 'alarm', *GROUPS}


def clock_time(value):
    return isinstance(value, str) and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?', value, re.ASCII)


def schedule(kind, block):
    """No inferred weekday, unit or writable range from a library default."""
    enabled, start = block.get('enabled'), block.get('time')
    if enabled not in TOGGLE or not clock_time(start):
        raise ValueError
    values = dict(enabled=enabled, time=start)
    choices = dict(enabled=TOGGLE)
    for key in (('day', 'random_range') if kind == 'reboot' else ('random_range',)):
        raw = block.get(key)
        if not re.fullmatch('[0-9]{1,6}', str(raw)):
            # An incomplete or opaque window is useful for display only.
            return dict(values=values, choices={})
        values[key] = str(raw)
    # Expose additional choices only if the camera enumerates them explicitly.
    for key in values.keys() - {'enabled'}:
        offered = block.get(key + '_options')
        if not isinstance(offered, list) or not 2 <= len(offered) <= 1440:
            continue
        if key == 'time':
            if not all(clock_time(v) and len(v) == len(start) for v in offered):
                continue
        elif not all(re.fullmatch('[0-9]{1,6}', str(v)) for v in offered):
            continue
        offered = list(map(str, offered))
        if values[key] in offered:
            choices[key] = offered
    return dict(values=values, choices=choices)


def read_group(camera, kind):
    """Return a public snapshot and private data needed for non-lossy updates."""
    if kind == 'alert':
        block = camera.read(CONTROLS['alarm'])
        capabilities = getattr(camera, 'cache', {}).get(CONTROLS['alarm'].getter, {}).get('msg_alarm', {})
        modes = capabilities.get('capability', {}).get('alarm_func', [])
        selected = block.get('alarm_mode')
        if not isinstance(selected, list) or not selected or not isinstance(modes, list):
            raise ValueError
        if any(m not in ('light', 'sound') or m not in modes for m in selected):
            raise ValueError
        allowed = [m for m in ('sound', 'light') if m in modes]
        if len(allowed) == 2:
            allowed.append('both')
        value = 'both' if len(set(selected)) == 2 else selected[0]
        return dict(values={'mode': value}, choices={'mode': allowed}), block
    if kind == 'sources':
        rows = camera.call('getAlertEventType', {'msg_alarm': {'table': 'msg_alarm_type'}})['msg_alarm']['msg_alarm_type']
        if not isinstance(rows, list) or len(rows) > 64 or any(not isinstance(r, dict) for r in rows):
            raise ValueError
        values = {}
        for name, key in SOURCES.items():
            matches = [row.get('enabled') for row in rows if row.get('name') == name]
            if len(matches) == 1 and matches[0] in TOGGLE:
                values[key] = matches[0]
        return dict(values=values, choices={k: TOGGLE for k in values}), rows
    getter, _, section, name = PLANS[kind]
    block = camera.call(getter, {section: {'name': [name]}})[section][name]
    return schedule(kind, block), block


def collect(camera, result):
    groups = result['groups'] = {}
    for key in GROUPS:
        try:
            groups[key] = read_group(camera, key)[0]
        except UnsupportedSetting:
            groups[key] = {'state': 'unsupported'}
        except (SettingRejected, KeyError, TypeError, ValueError, AttributeError):
            groups[key] = {'state': 'unknown'}
    try:
        clock = camera.call('getClockStatus', {'system': {'name': 'clock_status'}})
        stamp = clock['system']['clock_status']['local_time']
        result['camera_clock'] = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S').isoformat(sep=' ')
    except (SettingRejected, KeyError, TypeError, ValueError):
        pass
    try:
        status = camera.call('getFirmwareUpdateStatus', {'cloud_config': {'name': 'upgrade_status'}})
        current = status['cloud_config']['upgrade_status']['state']
        if current in ('normal', 'downloading', 'upgrading', 'failed'):
            result['firmware_state'] = current
    except (SettingRejected, KeyError, TypeError):
        pass


def changed_group(camera, change, authorize):
    kind = change['kind']
    changes = change['fields']
    try:
        snapshot, raw = read_group(camera, kind)
        if snapshot['values'] != change['before']:
            return 'camera_edit_stale'
        if not changes or any(v not in snapshot['choices'].get(k, ()) for k, v in changes.items()):
            return 'camera_info_unavailable'
        expected = deepcopy(raw)
        if kind == 'sources':
            for item in expected:
                key = SOURCES.get(item.get('name'))
                if key in changes:
                    item['enabled'] = changes[key]
            authorize()
            camera.call('setAlertEventType', {'msg_alarm': {'msg_alarm_type': expected}})
        elif kind == 'alert':
            mode = changes['mode']
            expected['alarm_mode'] = ['sound', 'light'] if mode == 'both' else [mode]
            for option in ('light', 'sound'):
                field = option + '_alarm_enabled'
                if field in expected:
                    expected[field] = 'on' if option in expected['alarm_mode'] else 'off'
            authorize()
            camera.write(CONTROLS['alarm'], expected)
        else:
            _, setter, section, name = PLANS[kind]
            for key, val in changes.items():
                expected[key] = int(val) if type(raw[key]) is int else val
            fields = {key: expected[key] for key in snapshot['values']}
            authorize()
            camera.call(setter, {section: {name: fields}})
        fresh, actual = read_group(camera, kind)
        if fresh['values'] != {**snapshot['values'], **changes}:
            return 'camera_info_unverified'
        if kind in ('sources', 'alert') and expected != actual:
            return 'camera_info_unverified'
        return 'camera_info_saved'
    except (SettingRejected, KeyError, TypeError, ValueError, AttributeError):
        return 'camera_info_unverified'
