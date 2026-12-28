"""Passive health snapshots and bounded transition history."""
import logging
import os
import sqlite3
from pathlib import Path
import threading
import time

from .capacity_metrics import LinuxSensors

log = logging.getLogger(__name__)
INTERVAL = 30
DAY = 86400
ACTIONABLE = {'failed', 'degraded'}


def check(state, at=None):
    return {'state': state, 'at': at}


def recent(now, at, limit, *, inclusive=False):
    """Allow a small race with a live writer sampled after collection began."""
    if not at:
        return False
    age = now - at
    return -1 <= age and (age <= limit if inclusive else age < limit)


def camera_health(camera, worker, buffer, now, initializing):
    if not camera['enabled']:
        return {'camera': check('disabled')}
    missing = 'initializing' if initializing else 'failed'
    if not worker or not worker.alive:
        return {'camera': check(missing)}
    from akealens_motion import SUBSCRIPTION_SECONDS
    segment = worker.ctx.segment
    fresh = max(15, segment * 2 + 6)
    frame = getattr(worker, 'video_at', None)
    completed = buffer.get('last_completed') if buffer else worker.recorder[1]
    subscription, subscribed = getattr(worker, 'subscription', ('waiting', None))
    archive_at = getattr(worker, 'archive_at', None)
    archive = getattr(worker, 'archive_state', 'waiting')
    delivery = getattr(worker, 'notification_at', None)
    plan = getattr(worker, 'drain', None)
    transition = None
    if plan and plan.budget and plan.budget.remaining():
        transition = 'shutdown' if plan.reason == 'shutdown' else 'reconfigure'
    elif not initializing and time.monotonic() - getattr(worker, 'started', 0) < fresh:
        missing = 'initializing'
    result = {
        'frame': check('healthy' if recent(now, frame, 15, inclusive=True) else missing, frame),
        'segment': check('healthy' if recent(now, completed, fresh, inclusive=True) else missing, completed),
        'subscription': check('failed' if subscription == 'offline' else
                              'healthy' if recent(now, subscribed, SUBSCRIPTION_SECONDS + 30) else missing, subscribed),
        'notification': check('healthy' if delivery and delivery <= now + 1 else 'unverified', delivery),
        'archive': check('failed' if archive == 'error' else ('healthy' if recent(now, archive_at, 150)
                               else missing), archive_at),
    }
    if transition:
        result['camera'] = check(transition)
        # Only the deliberate stop clears video_at. Preserve actual stream,
        # subscription, archive and disk errors during a natural drain.
        if plan.cutoff and worker.recorder[0] == 'recording':
            if recent(plan.cutoff, completed, fresh, inclusive=True):
                result['segment'] = check(transition, completed)
            if getattr(plan, 'frame_fresh', False):
                result['frame'] = check(transition)
    if plan and plan.budget and not transition:
        result['camera'] = check('failed')
    if getattr(worker, 'recorder', (None,))[0] == 'disk_low':
        result['segment'] = check('failed', completed)
    return result


class SystemHealth:
    def __init__(self, state, clock=time.time):
        self.state, self.clock = state, clock
        self.db = state['db']
        self.started = clock()
        self.started_mono = time.monotonic()
        self.stop = threading.Event()
        self.close_deadline = None
        self.wake = threading.Event()
        self.thread = None
        self.sensors = None
        self.current = {'checks': {}, 'cameras': {}, 'events': [], 'issues': None, 'at': None}

    def start(self):
        if integrity := self.state.get('integrity'):
            integrity.wake = self.wake.set
        self.thread = threading.Thread(target=self.run, name='system-health', daemon=True)
        self.thread.start()

    def close(self, timeout=2):
        self.close_deadline = time.monotonic() + timeout
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=timeout)

    def run(self):
        self.sensors = LinuxSensors()
        try:
            self.db._run("INSERT INTO system_health_events (at, component, state) VALUES (?, 'app', 'startup')",
                         (self.started,))
        except Exception:
            log.warning('Could not record diagnostics startup', exc_info=True)
        next_integrity = next_health = 0
        integrity = self.state.get('integrity')
        while not self.stop.is_set():
            self.wake.clear()
            watching = integrity and integrity.enabled
            if watching:
                if time.monotonic() >= integrity.next_batch():
                    integrity.drain()
                if time.monotonic() >= next_integrity or integrity.ready and integrity.last_check is None:
                    integrity.tick()
                    next_integrity = time.monotonic() + 60
            else:
                next_integrity = 0
            if time.monotonic() >= next_health:
                try:
                    self.collect()
                except Exception:
                    log.warning('System health collection deferred', exc_info=True)
                    self.current = dict(self.current, issues=None)
                    try:
                        self.db._one('SELECT 1')
                    except sqlite3.Error:
                        self.current = dict(self.current, checks={**self.current['checks'],
                                                                  'database': check('failed', self.clock())})
                next_health = time.monotonic() + INTERVAL
            if watching and getattr(integrity, "streams", None) and not self.stop.is_set():
                from .stream_diagnostics import collect
                try:
                    with integrity.work:
                        if integrity.enabled:
                            collect(integrity)
                except Exception:
                    # Optional telemetry must never delay or disable motion auditing.
                    for stream in list(integrity.streams.values()):
                        stream.skipped += 1
            deadline = min(next_integrity, next_health, integrity.next_batch()) if watching else next_health
            self.wake.wait(max(0, deadline - time.monotonic()))
        if integrity:
            try:
                integrity.close(deadline=self.close_deadline)
            except (OSError, sqlite3.Error):
                log.warning('Could not close recording integrity observation period', exc_info=True)

    def collect(self):
        from akealens_motion import webhook_running
        now = self.clock()
        initializing = time.monotonic() - self.started_mono < 90
        missing = 'initializing' if initializing else 'failed'
        supervisor = self.state.get('supervisor')
        gateway = self.state.get('gateway')
        indexer = self.state.get('timeline_indexer')
        buffer = supervisor.buffer_status() if supervisor else None
        rows = self.db.all_cameras()
        cameras = {row['id']: camera_health(row, supervisor.running.get(row['id'], {}).get('worker')
                   if supervisor else None, (buffer or {}).get('cameras', {}).get(row['id']), now, initializing)
                   for row in rows}
        enabled = sum(bool(row['enabled']) for row in rows)
        root = Path(self.state['settings'].local_root)
        reserve = self.state['settings'].disk_min_free_gb
        free = None
        try:
            storage = os.statvfs(root)
            free = storage.f_bavail * storage.f_frsize
            storage_state = ('failed' if not os.access(root, os.X_OK | os.W_OK) or storage.f_flag & os.ST_RDONLY else
                             'degraded' if free < max(1, reserve) * 1024**3 else 'healthy')
        except OSError:
            storage_state = missing
        def alive(thread):
            return bool(thread and thread.is_alive())
        queue_size = indexer.jobs.unfinished_tasks if indexer else 0
        index_at = getattr(indexer, 'heartbeat', None)
        checks = {
            'app': check('healthy', self.started),
            'database': check('healthy', now),
            'gateway': check('healthy' if gateway and gateway.proc and gateway.proc.poll() is None else missing),
            'listener': check('not_applicable' if not enabled else 'healthy' if webhook_running() else missing),
            'supervisor': check('healthy' if supervisor and alive(supervisor._thread) and
                                recent(now, getattr(supervisor, 'heartbeat', None), 90) else missing,
                                getattr(supervisor, 'heartbeat', None)),
            'indexer': check('healthy' if indexer and alive(indexer.thread) and
                             (not queue_size or recent(now, index_at, 180)) else missing, index_at),
            'storage': check(storage_state, now),
            'buffer': check('unverified' if buffer is None else
                            {'disabled': 'disabled', 'mount_unavailable': 'degraded'}.get(buffer['reason'], 'healthy'), now),
        }
        if integrity := self.state.get('integrity'):
            checks['integrity'] = check(*integrity.health())
        previous = {**self.current['checks']}
        changes = []
        for component, item in checks.items():
            self.transition(changes, previous.get(component), now, component, 0, item)
        for camera_id, statuses in cameras.items():
            previous_camera = self.current['cameras'].get(camera_id, {})
            for component, item in statuses.items():
                self.transition(changes, previous_camera.get(component), now, component, camera_id, item)
        if changes:
            self.db.save_health_events(changes)
        if not self.current['at'] or int(self.current['at'] / 3600) != int(now / 3600):
            self.db._run('DELETE FROM system_health_events WHERE at < ?', (now - 30*DAY,))
            self.db._run('DELETE FROM stream_observations WHERE at < ?', (now - 30*DAY,))
        issues = sum(c['state'] in ACTIONABLE for c in checks.values())
        issues += sum(any(c['state'] in ACTIONABLE for c in items.values()) for items in cameras.values())
        online = sum(items.get('frame', {}).get('state') == 'healthy' for items in cameras.values())
        self.current = dict(checks=checks, cameras=cameras, issues=issues,
                            audio={row['id']: supervisor.recording_audio(row['id']) for row in rows
                                   if row['enabled'] and hasattr(supervisor, 'recording_audio')},
                            qualified=any(item['state'] in {'initializing', 'unverified'} for item in checks.values())
                            or online != enabled,
                            events=self.db._all('SELECT * FROM system_health_events ORDER BY at DESC, id DESC LIMIT 50'),
                            names={row['id']: row['name'] for row in rows}, online=online, enabled=enabled,
                            buffer=buffer, free=free, reserve=reserve, queue=queue_size, at=now,
                            uptime=int(now-self.started), sensors=self.sensors.sample() if self.sensors else {})

    @staticmethod
    def transition(changes, previous, now, component, camera, item):
        before, after = previous and previous['state'], item['state']
        item['since'] = (previous.get('since', now) if before in ACTIONABLE and after in ACTIONABLE else now)
        if before != after and (after in ACTIONABLE or before in ACTIONABLE and after == 'healthy'):
            duration = max(0, now - previous['since']) if (before in ACTIONABLE and after == 'healthy' and
                                                          'since' in previous) else None
            changes.append((now, component, camera, after, duration))
