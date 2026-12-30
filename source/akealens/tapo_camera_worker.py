"""Isolated, bounded Tapo control process. No raw camera replies or secrets leave it."""
import contextlib
import json
import logging
import sys

from .camera_controls import BABY_LEVELS, CONTROLS, DETECTORS
from .tapo_patrol import DIRECTIONS, patrol, sweep
from .tapo_options import GROUPS, changed_group, collect, read_group
from .tapo_local.errors import CameraError, Lockout, SettingRejected, UnsupportedSetting


def basic_info(raw):
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get('device_info'), dict):
        raw = raw['device_info'].get('basic_info', {})
    if not isinstance(raw, dict):
        return {}
    aliases = {'model': ('device_model', 'model'), 'hardware': ('hw_version', 'hw_ver'),
               'firmware': ('sw_version', 'fw_ver', 'firmware_version'),
               'mac': ('mac', 'mac_address')}
    return {key: str(raw[k])[:120] for key, keys in aliases.items()
            for k in next(([k] for k in keys if isinstance(raw.get(k), (str, int))), [])}


def detector(raw, kind):
    if not isinstance(raw, dict) or raw.get('enabled') not in ('on', 'off'):
        return None
    value = raw.get('digital_sensitivity' if kind == 'motion' else 'sensitivity')
    if kind == 'baby':
        return {'enabled': raw['enabled'] == 'on', 'sensitivity': value if value in BABY_LEVELS else None}
    if (not isinstance(value, (int, str)) or isinstance(value, bool) or
            not str(value).isascii() or not str(value).isdigit() or len(str(value)) > 3):
        value = None
    else:
        value = int(value)
        if not 0 <= value <= 100:
            value = None
    return {'enabled': raw['enabled'] == 'on', 'sensitivity': value}


def read_setting(camera, kind, evidence=None):
    spec = (DETECTORS if kind in DETECTORS else CONTROLS)[kind]
    try:
        raw = camera.read(spec)
        if not isinstance(raw, dict):
            return None
        if kind in DETECTORS:
            return detector(raw, kind)
        value = str(raw[spec.field])
        if value in spec.options:
            return value
    except UnsupportedSetting:
        if evidence is not None:
            evidence.setdefault('unsupported', []).append(kind)
        if kind == 'tracking' and evidence is not None:
            evidence['tracking_unsupported'] = True
    except (SettingRejected, KeyError, TypeError):
        # Firmware may reject an individual feature while the session remains valid.
        return None


def apply(camera, kind, payload, night_modes, authorize):
    if kind in GROUPS:
        return changed_group(camera, payload, authorize)
    current = read_setting(camera, kind)
    if current is None:
        return 'camera_info_unavailable'
    if 'before' in payload and payload['before'] != current:
        return 'camera_edit_stale'
    spec = (DETECTORS if kind in DETECTORS else CONTROLS)[kind]
    block = camera.read(spec)
    if kind in DETECTORS:
        spec = DETECTORS[kind]
        requested = payload.get('sensitivity')
        expected = dict(current, enabled=payload['enabled'])
        fields = {'enabled': 'on' if expected['enabled'] else 'off'}
        if requested is not None:
            if current['sensitivity'] is None:
                return 'camera_info_unavailable'
            expected['sensitivity'] = requested
            if requested != current['sensitivity']:
                fields[spec.field] = str(requested)
        # C200 V5 accepts an enabled-only BCD write but resets the level to
        # low. Preserve the fresh device value even when the selector is
        # hidden or unchanged. Never invent a level for an unreadable field.
        if kind == 'baby' and expected['sensitivity'] in BABY_LEVELS:
            fields[spec.field] = expected['sensitivity']
    else:
        spec = CONTROLS[kind]
        expected = payload['value']
        if kind == 'night_vision' and expected not in night_modes:
            return 'camera_info_unavailable'
        fields = {spec.field: expected}
        if kind == 'alarm':
            fields = {**block, **fields}
    if expected != current:
        preserve = {key: value for key, value in block.items() if key not in fields}
        if kind == 'alarm':
            preserve = {key: value for key, value in block.items() if key != 'enabled'}
        try:
            authorize()
            camera.write(spec, fields)
        except UnsupportedSetting:
            return 'camera_info_unavailable'
        except SettingRejected:
            return 'camera_info_unverified'
        if read_setting(camera, kind) != expected:
            return 'camera_info_unverified'
        if spec.section in ('audio_config', 'msg_push', 'msg_alarm'):
            actual = camera.read(spec)
            if any(actual.get(k) != v for k, v in preserve.items()):
                return 'camera_info_unverified'
    return 'camera_info_saved'


def validate(payload):
    kind = payload.get('kind')
    if kind is not None:
        if kind in GROUPS:
            if not isinstance(payload.get('fields'), dict) or not isinstance(payload.get('before'), dict):
                raise ValueError('invalid setting group')
        elif kind in DETECTORS:
            value = payload.get('sensitivity')
            if value is not None:
                if kind == 'baby':
                    valid = value in BABY_LEVELS
                else:
                    valid = type(value) is int and str(value) in DETECTORS[kind].options
                if not valid:
                    raise ValueError('unsupported sensitivity level')
            if type(payload.get('enabled')) is not bool:
                raise ValueError('invalid enabled state')
        elif kind not in CONTROLS or payload.get('value') not in CONTROLS[kind].options:
            raise ValueError('unsupported setting')


def run(payload, factory, authorize=lambda: None):
    validate(payload)
    changes = payload.get('changes', [payload] if 'kind' in payload else [])
    if len(changes) > len(DETECTORS) + len(CONTROLS) + len(GROUPS) or 'sweep' in payload and (
            changes or payload['sweep'] not in (*DIRECTIONS, 'stop')):
        raise ValueError('invalid operation')
    for change in changes:
        validate(change)
    if payload.get('restart') and (changes or 'sweep' in payload or payload['restart'] is not True):
        raise ValueError('invalid action')
    camera = factory(payload['host'], payload['user'], payload['password'], payload.get('cloud_password', ''))
    try:
        result = {'info': basic_info(camera.basicInfo)}
        if payload.get('restart'):
            if not result['info'] or result['info'] != payload.get('expected_info'):
                result['message'] = 'camera_edit_stale'
                return result
            authorize()
            if camera.klap:
                camera.call('device_reboot', {'delay': 1})
            else:
                camera.call('rebootDevice', {'system': {'reboot': 'null'}})
            result['message'] = 'tapo_accepted'
            return result
        result['patrol'] = patrol(camera, result['info'])
        if 'sweep' in payload:
            tracking = read_setting(camera, 'tracking')
            authorize()
            result['message'] = sweep(camera, payload['sweep'], result['patrol'], tracking)
            return result
        modes = camera.night_modes() if read_setting(camera, 'night_vision') is not None else []
        result['night_modes'] = [mode for mode in CONTROLS['night_vision'].options if mode in modes]
        # Check all selected fields before the first write. Never retry partial
        # changes automatically or overwrite a concurrent edit in the Tapo app.
        def stale(edit):
            if 'before' not in edit:
                return False
            if edit['kind'] in GROUPS:
                try:
                    group = read_group(camera, edit['kind'])[0]
                    return (group['values'] != edit['before'] or
                            any(v not in group['choices'].get(k, ()) for k, v in edit['fields'].items()))
                except (SettingRejected, KeyError, TypeError, ValueError, AttributeError):
                    return True
            return read_setting(camera, edit['kind']) != edit['before']

        if any(stale(edit) for edit in changes):
            result['message'] = 'camera_edit_stale'
        else:
            for change in changes:
                key = change['kind']
                result['message'] = apply(camera, key, change, result['night_modes'], authorize)
                if result['message'] != 'camera_info_saved':
                    result['failed'] = key
                    break
        for key in (*DETECTORS, *CONTROLS):
            result[key] = read_setting(camera, key, result)
        collect(camera, result)
        if result['night_vision'] not in result['night_modes']:
            result['night_vision'] = None
        if result.get('message') == 'camera_info_saved':
            # A later write can change a related field on some firmware.
            for change in changes:
                key = change['kind']
                if key in GROUPS:
                    verified = result['groups'][key].get('values') == {**change['before'], **change['fields']}
                elif key in DETECTORS:
                    reported = result[key] or {}
                    level = change.get('sensitivity')
                    if key == 'baby' and level is None:
                        level = change.get('before', {}).get('sensitivity')
                    verified = (reported.get('enabled') == change['enabled'] and
                                (level is None or reported.get('sensitivity') == level))
                else:
                    verified = result[key] == change['value']
                if not verified:
                    result.update(message='camera_info_unverified', failed=key)
                    break
        return result
    finally:
        camera.close()


def restrict_connections(host):
    # Keep normal Python network calls pinned to the validated IPv4/port.
    # This is defense in depth, not an OS-level sandbox.
    def audit(event, args):
        if event == 'socket.connect':
            address = args[1]
            if not isinstance(address, tuple) or address[:2] != (host, 443):
                raise PermissionError('camera control target not allowed')
        elif event == 'socket.getaddrinfo' and args[0] != host:
            raise PermissionError('camera control name resolution not allowed')
    sys.addaudithook(audit)


def failure_result(exc):
    """Only fixed, translated keys and validated lockout delays cross stdout."""
    if isinstance(exc, CameraError):
        result = {'error': exc.message_key}
        if isinstance(exc, Lockout) and exc.retry_after is not None:
            result['retry_after'] = exc.retry_after
        return result
    if isinstance(exc, ImportError):
        return {'error': 'camera_info_dependency'}
    import requests
    if isinstance(exc, (requests.Timeout, TimeoutError)):
        return {'error': 'camera_info_timeout'}
    if isinstance(exc, requests.ConnectionError):
        return {'error': 'camera_info_connectivity'}
    if isinstance(exc, (requests.RequestException, ValueError, KeyError, TypeError, IndexError)):
        return {'error': 'camera_info_protocol'}
    return {'error': 'camera_info_failed'}


def main():
    # The dependency may log protocol bodies and URLs containing session tokens.
    # This isolated process publishes only sanitized JSON (stderr is discarded).
    logging.disable(logging.CRITICAL)
    try:
        payload = json.loads(sys.stdin.readline())
        restrict_connections(payload['host'])
        def authorize():
            print('authorize', file=sys.__stdout__, flush=True)
            if sys.stdin.readline().strip() != 'allow':
                raise PermissionError()
        with contextlib.redirect_stdout(sys.stderr):
            from .tapo_local.client import Camera
            result = run(payload, Camera, authorize)
    except Exception as exc:
        result = failure_result(exc)
    # stdout is an internal JSON channel; no third-party exception text is returned.
    print(json.dumps(result))


if __name__ == '__main__':
    main()
