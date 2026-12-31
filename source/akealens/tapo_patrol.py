"""Read-only Tapo patrol status and bounded, model-verified single sweeps."""

from .tapo_local.errors import SettingRejected, UnsupportedSetting

# A patrol component advertises neither which axes can move nor how long.
# Restrict one-shot commands to verified combinations. Never discover by moving.
SWEEP_BUILDS = {
    ('C200', '5.0', '1.5.7 Build 260918 Rel.63858n'),
    ('C210', '3.0', '1.4.1 Build 261028 Rel.60365n'),
}
DIRECTIONS = {'horizontal': 'x', 'vertical': 'y'}


def patrol(camera, info):
    """Only publish allowlisted states. Never retain positions, schedules or names."""
    result = {}
    unsupported = 0
    try:
        data = camera.call('getAppComponentList', {'app_component': {'name': 'app_component_list'}})
        items = data['app_component']['app_component_list']
        if any(isinstance(i, dict) and i.get('name') == 'patrol' and i.get('version') == 1 for i in items):
            build = tuple(info.get(k) for k in ('model', 'hardware', 'firmware'))
            if build in SWEEP_BUILDS:
                result['sweep'] = True
    except (SettingRejected, KeyError, TypeError):
        pass
    for method, operation, field, values in (
        ('getPatrolAction', 'get_patrol_action', 'action', ('idle', 'patrol', 'cruise')),
        ('getPatrolSchedule', 'get_patrol_schedule', 'enabled', ('on', 'off')),
    ):
        try:
            response = camera.call(method, {'patrol': {operation: {}}})
            value = response['patrol']['patrol'][field]
            if value in values:
                result[field] = value
        except UnsupportedSetting:
            unsupported += 1
        except (SettingRejected, KeyError, TypeError):
            pass
    if not result and unsupported == 2:
        result['unsupported'] = True
    return result


def sweep(camera, direction, capabilities, tracking):
    """An accepted command does not confirm arrival at a physical position."""
    try:
        if not capabilities.get('sweep'):
            return 'camera_info_unavailable'
        if direction == 'stop':
            camera.call('cruiseStop', {'motor': {'cruise_stop': {}}})
            return 'tapo_stop_sent'
        if tracking != 'off' or capabilities.get('action') != 'idle' or capabilities.get('enabled') != 'off':
            return 'tapo_conflict'
        camera.call('cruiseMove', {'motor': {'cruise': {'coord': DIRECTIONS[direction]}}})
        return 'tapo_sweep_sent'
    except SettingRejected:
        return 'camera_info_unavailable'
