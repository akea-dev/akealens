"""Read existing recorder evidence and accept local Home Assistant commands.

The API checks grants. Every method takes local camera IDs only. Commands
are handled synchronously and are never retried after a restart or outage.
"""
import threading
import time

from event_receipt import Receipt
from timeline_metadata import archive_exists
from .cameras import recording_snapshot
from .health import ACTIONABLE, camera_health, recent
from .supervisor import _signature
from .archive_time import archive_zone


def _camera(state, cid):
    db = state['db']
    camera = db.camera_by_id(cid)
    if camera and not db.camera_deletion(cid):
        return camera


RULES = {'inherit': None, 'person': 'IsPeople', 'all_motion': 'IsMotion', 'continuous': 'Continuous'}


def set_mode(state, camera_id, mode):
    if mode != 'motion' and mode not in RULES:
        raise ValueError
    settings, db = state['settings'], state['db']
    with settings.lock, db._lock:
        camera = _camera(state, camera_id)
        if settings.snapshot()['motion_events'] == 'Continuous' or not camera or camera.get('manually_disabled'):
            return False
        if mode == 'motion':
            # Older clients only know motion and continuous. A read/write
            # echo must never broaden the current event policy.
            if db.recording_options(camera_id).get('motion_events') != 'Continuous':
                return True
            row = db._one('SELECT value FROM application_meta WHERE key=?', (f'event_rule:{camera_id}',))
            value = row['value'] if row else 'inherit'
            if value not in ('inherit', 'IsPeople', 'IsMotion'):
                raise ValueError
            rule = None if value == 'inherit' else value
        else:
            rule = RULES[mode]
        db.save_recording_options(camera_id, {'motion_events': rule})
    return True


def trigger(state, camera_id, label):
    from akealens_motion import EXTERNAL_TRIGGER

    if not isinstance(label, str) or not label.strip() or len(label) > 64 or not label.isprintable():
        raise ValueError
    supervisor = state.get('supervisor')
    if not supervisor:
        return False
    with supervisor.lock:
        camera = _camera(state, camera_id)
        entry = supervisor.running.get(camera_id)
        if (not camera or not camera['enabled'] or not entry or entry['signature'] != _signature(camera)
                or supervisor._stop.is_set() or camera_id in supervisor.stopping):
            return False
        worker = entry['worker']
        ctx = worker.ctx
        # Use the same ordering as ONVIF ingress, including the receipt clock
        # and settings snapshot. No second stream, encoder or persistent queue.
        with ctx.motion_ingress:
            at = Receipt.now()
            if (not worker.alive or worker.stop_event.is_set() or worker.recorder[0] != 'recording'
                    or not recent(at.wall, worker.video_at, 15, inclusive=True)
                    or worker.events.qsize() >= 256):
                return False
            values = ctx.rotation_settings() if ctx.rotation_settings else None
            worker.events.put_nowait((at, EXTERNAL_TRIGGER, label, values))
    return True


def _loss(state, cid):
    integrity = state.get('integrity')
    if not (integrity and integrity.enabled):
        return False
    # Use exactly the same 24h overview, thresholds and acknowledgements as
    # Settings > Recording. Amortize this query across frequent state polls.
    with state.setdefault('ha_loss_lock', threading.Lock()):
        cache = state.setdefault('ha_loss', {})
        now = time.monotonic()
        if cid not in cache or now - cache[cid][0] >= 30:
            report = integrity.report(cid, 1, 0, True, overview=True)
            cache[cid] = now, bool(report['confirmed'])
        return cache[cid][1]


def _latest(db, cid, activity):
    item = activity.latest
    if item:
        path, details = item
        if not db._one("SELECT 1 FROM recording_deletions WHERE camera_id=? AND path=?", (cid, str(path))):
            if archive_exists(path):
                return details.copy()


def monitor(state, camera_ids):
    supervisor = state.get('supervisor')
    nas = state.get('nas')
    checks = state['health'].current['checks']
    storage = bool(checks.get('storage', {}).get('state') in ACTIONABLE
                   or supervisor and supervisor.local_state['disk_low']
                   or nas and nas.active and (nas.pressure or nas.last_error))
    now = time.time()
    cameras = []
    loss = False
    zone = archive_zone()
    db = state['db']
    for cid in dict.fromkeys(camera_ids):
        camera = _camera(state, cid)
        if camera is None:
            continue
        entry = supervisor.running.get(cid) if supervisor else None
        worker = entry['worker'] if entry and entry['signature'] == _signature(camera) else None
        health = camera_health(camera, worker, None, now, False)
        online = health.get('frame', {}).get('state') == 'healthy'
        healthy = (online and health['segment']['state'] == 'healthy'
                   and health['archive']['state'] not in ACTIONABLE and 'camera' not in health)
        motion = person = recording = False
        motion_at = person_at = 0
        latest = None
        if worker and worker.alive and camera['enabled']:
            activity = worker.ctx.recording_activity
            motion, person, motion_at, person_at = activity.signals
            recording = online and activity.is_recording(now)
            latest = _latest(db, cid, activity)
        policy = recording_snapshot(state['settings'], lambda: db.recording_options(cid))()
        mode = 'continuous' if policy['motion_events'] == 'Continuous' else 'motion'
        loss |= _loss(state, cid)
        cameras.append(dict(id=cid, name=camera['name'], enabled=bool(camera['enabled']),
                            online=online, recording=recording,
                            recorder_ok=healthy, motion=motion, person=person, motion_at=motion_at,
                            person_at=person_at, mode=mode, timezone=zone, latest=latest,
                            rule=next(k for k, v in RULES.items()
                                      if v == db.recording_options(cid).get('motion_events')),
                            effective_rule=policy['motion_events']))
    return dict(cameras=cameras, storage_issue=storage, recording_loss=loss)
