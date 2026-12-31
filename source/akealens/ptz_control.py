"""One command at a time per camera. Automatic work never queues behind a user."""
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import base64
import json
import logging
import re
import threading
import time
import uuid

from .ptz import DIRECTIONS, Released, UnknownDirection, VelocityIdentity, oriented_direction, velocity_axis
from .ptz_position import Positioning, Unconfirmed, point, close, home_return_defaults
from .roles import PTZ_ACTIONS

log = logging.getLogger('akealens.ptz')
ACTIONS = {'move': 'ptz', 'stop': 'ptz', 'probe': 'ptz', 'save': 'ptz_manage',
           'remove': 'ptz_manage', 'recall': 'ptz_recall', 'fixed': 'ptz_home',
           'home': 'ptz', 'configure': 'ptz_settings', 'patrol': 'ptz_patrol',
           'state': 'live', 'set_home': 'ptz_home', 'rename': 'ptz_manage',
           'begin': 'ptz', 'keep': 'ptz'}
MODES = ('camera', 'last', 'fixed', 'preset')
MANAGEMENT = ('live', 'ptz', *PTZ_ACTIONS)
EVENT_FIELDS = ('trigger', 'event', 'target')


class Denied(Exception):
    pass


class Busy(Exception):
    pass


def initial():
    return dict(mode='camera', presets={}, linked='', delay=0, reconnect=False,
                patrol=[], interval=60, schedule='', trigger=0, event='person', target='', revision=0)


def home(cfg):
    if cfg['mode'] == 'preset':
        return cfg['presets'].get(cfg['linked'], {}).get('position')
    if cfg['mode'] in ('fixed', 'last'):
        return cfg.get(cfg['mode'])


def references(cfg, key):
    uses = []
    if cfg['mode'] == 'preset' and key == cfg['linked']:
        uses.append('home')
    if key in cfg['patrol']:
        uses.append('patrol')
    if key == cfg['target'] and cfg['trigger']:
        uses.append('trigger')
    return uses


def preset_name(cfg, key, data):
    name = data.get('name', '').strip()
    if (not 1 <= len(name) <= 40 or not name.isprintable()
            or (key and key not in cfg['presets']) or (not key and len(cfg['presets']) >= 12)
            or any(k != key and v['name'].casefold() == name.casefold()
                   for k, v in cfg['presets'].items())):
        raise ValueError
    return name


@dataclass
class Hold:
    # One camera worker owns the movement. Browser heartbeats only extend
    # the lease, never initiate or reissue a movement command.
    stop: threading.Event
    until: float = field(default_factory=lambda: time.monotonic() + .85)
    released: bool = False

    def remaining(self):
        return 0 if self.stop.is_set() else max(0, self.until - time.monotonic())


@dataclass
class Channel:
    identity: VelocityIdentity = field(default_factory=VelocityIdentity)
    lock: object = field(default_factory=threading.Lock)
    guard: object = field(default_factory=threading.Lock)
    cancellations: deque = field(default_factory=lambda: deque(maxlen=32))
    active: tuple = ()
    hold: Hold | None = None
    automatic: threading.Event | None = None
    last_move: float = -100
    manual_until: float = 0
    deadline: float = 0
    retries: int = 0
    next_stop: float = 0
    patrol_allowed: object = None
    cursor: int = 0
    observed: float = 0
    online: bool | None = None
    last_schedule: str = ''
    status: str = ''
    feedback: list | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=256))

    def renew(self, token):
        with self.guard:
            if not self.active or token != self.active[0] or not self.hold or not self.hold.remaining():
                raise Busy
            self.hold.until = time.monotonic() + .85

    def cancel(self, token, *, deliberate=False):
        with self.guard:
            self.cancellations.append(token)
            if self.active and self.active[0] == token:
                if self.hold and self.hold.remaining():
                    self.hold.released = deliberate
                self.active[1].set()


class Controls:
    def __init__(self, state, context, move):
        self.state, self.db, self.context, self.move = state, state['db'], context, move
        self.channels = {}
        self.scheduled = set()
        self.online_events = {}
        self.quit = threading.Event()

    def channel(self, cid):
        return self.channels.get(cid) or self.channels.setdefault(cid, Channel())

    def became_online(self, camera):
        # Called from the existing ONVIF status path. No I/O or waiting for a
        # held movement here. Coalesce transitions for the same device.
        # A first connection or reactivation resumes saved routes and rules.
        # Only a recovery from offline should request a Home movement.
        self.online_events[camera['id']] = (self.db.check_fingerprint(camera, None, 'ptz')
                                             if camera['status'] == 'offline' else None)

    def schedule(self, cid, cfg, ch):
        # A reconnect preference alone never puts an idle camera on the timer.
        if ch.next_stop or ch.deadline or cfg['schedule'] or cfg['trigger']:
            self.scheduled.add(cid)
        else:
            self.scheduled.discard(cid)
        if not ch.next_stop:
            ch.patrol_allowed = None

    def load(self, cam):
        row = self.db._one('SELECT value FROM application_meta WHERE key=?', (f"ptz:{cam['id']}",))
        if row:
            cfg = json.loads(row['value'])
            if cfg.get('device') == self.db.check_fingerprint(cam, None, 'ptz'):
                return dict(initial(), **cfg)
        # Presets can be saved before Home. Remember that nobody chose the
        # return policy yet. Older stored settings, including zero, win.
        return dict(initial(), return_unset=True)

    def store(self, cam, cfg):
        cid = cam['id']
        cfg['device'] = self.db.check_fingerprint(cam, None, 'ptz')
        cfg['revision'] += 1
        with self.db._lock:
            current = self.db.camera_by_id(cid)
            if (not current or not current['enabled'] or self.db.camera_deletion(cid)
                    or self.db.check_fingerprint(current, None, 'ptz') != cfg['device']):
                raise Denied
            self.db._run('INSERT OR REPLACE INTO application_meta VALUES (?,?)',
                         (f'ptz:{cid}', json.dumps(cfg, separators=(',', ':'))))
        self.schedule(cid, cfg, self.channel(cid))

    def store_settings(self, cam, cfg, allowed, *, keep_rule):
        # Serialize dependency checks with the write. Concurrent configuration
        # on two cameras must never create a feedback loop between them.
        with self.db._lock:
            if keep_rule:
                # Saving an unrelated change cannot rebind an existing rule
                # to a replaced source or clear one the viewer cannot see.
                self.store(cam, cfg)
                return
            source = cfg['trigger']
            if source and not allowed('source', source):
                raise Denied
            seen = {cam['id']}
            cfg.pop('source_device', None)
            while source:
                if source in seen:
                    raise ValueError
                seen.add(source)
                other = self.db.camera_by_id(source)
                if not other or not other['enabled'] or self.db.camera_deletion(source):
                    raise Denied
                if source == cfg['trigger']:
                    cfg['source_device'] = self.db.check_fingerprint(other, None, 'ptz')
                source = self.load(other)['trigger']
            self.store(cam, cfg)

    def signals(self, cid):
        worker = getattr(self.state.get('supervisor'), 'running', {}).get(cid, {}).get('worker')
        activity = getattr(getattr(worker, 'ctx', None), 'recording_activity', None)
        return activity.signals if activity else None

    def device_check(self, camera):
        from .camera_info import active_auth_method
        from .tapo_panel import superseded
        checks = self.db.camera_checks(camera, self.db.talk_secret(camera['id']))
        observed = checks.get(active_auth_method(checks))
        if observed and not superseded(checks, observed):
            return observed

    def velocity_axis(self, camera):
        from .camera_info import CHECK_MAX_AGE
        observed = self.device_check(camera)
        if observed and time.time() - observed['at'] <= CHECK_MAX_AGE:
            return velocity_axis(observed['data'])

    def tracking(self, cid):
        signals = self.signals(cid)
        if not signals:
            return False
        now = time.time()
        person = signals[1] or now - signals[3] < 5
        motion = signals[0] or now - signals[2] < 5
        if not (motion or person):
            return False
        # Use fingerprint-valid observations only. Never open an additional
        # device session from a timer or while handling a movement command.
        from .camera_info import CHECK_MAX_AGE
        camera = self.db.camera_by_id(cid)
        if not camera:
            return True
        observed = self.device_check(camera)
        if observed and now - observed['at'] <= CHECK_MAX_AGE:
            tracking = observed['data'].get('tracking')
            if tracking in ('on', 'off'):
                return tracking == 'on'
        return bool(person)

    def view(self, cfg, ch, allowed):
        result = dict(ok=True, revision=cfg['revision'], mode=cfg['mode'], status=ch.status,
                      position=ch.feedback, ready=bool(home(cfg)), touring=bool(ch.next_stop), has_route=bool(cfg['patrol']),
                      remaining=max(0, int(ch.deadline-time.monotonic())) if ch.deadline else None)
        if any(allowed(k) for k in ('ptz_manage', 'ptz_recall', 'ptz_settings', 'ptz_home')):
            # Flask and Federation may sort JSON object keys. The order of
            # the saved views is independent of their random IDs and route.
            result['preset_order'] = list(cfg['presets'])
            result['presets'] = {k: dict(name=v['name'], position=v['position'])
                                 for k, v in cfg['presets'].items()}
        if allowed('ptz_manage'):
            for key, item in result['presets'].items():
                item['uses'] = references(cfg, key)
                if 'trigger' in item['uses'] and not allowed('source', cfg['trigger']):
                    item['protected'] = True
                if (key == cfg['linked'] and 'home' not in item['uses']
                        and not allowed('ptz_home')):
                    item['uses'].append('home')
        if allowed('ptz_settings'):
            result.update({k: cfg[k] for k in initial() if k != 'presets'})
            if cfg['trigger'] and not allowed('source', cfg['trigger']):
                result['hidden_rule'] = True
                for key in EVENT_FIELDS:
                    result.pop(key, None)
        return result

    def execute(self, cam, data, allowed, *, manual=True):
        cid = cam['id']
        action = data.get('action', 'move')
        if not isinstance(action, str) or action not in ACTIONS:
            raise ValueError
        right = ACTIONS[action]
        editor = data.get('editor') == '1'
        if not allowed(right) or editor and not all(map(allowed, MANAGEMENT)):
            raise Denied
        if not cam['enabled'] or self.db.camera_deletion(cid):
            raise Denied
        ch = self.channel(cid)
        token = data.get('token', '')
        if token and not re.fullmatch('[a-f0-9]{32}', token):
            raise ValueError
        if action in ('begin', 'keep', 'stop') and not token:
            raise ValueError
        if action == 'stop':
            ch.cancel(token, deliberate=data.get('cancel') != '1' and allowed('ptz_home'))
            return {'ok': True}
        if action == 'keep':
            ch.renew(token)
            return {'ok': True, 'running': True}
        if action == 'begin':
            if not manual or data.get('direction') not in DIRECTIONS:
                raise ValueError
            data = dict(data, action='move', hold='1')
        if action == 'state':
            if not any(allowed(key) for key in set(ACTIONS.values()) - {'live'}):
                raise Denied
            result = self.view(self.load(cam), ch, allowed)
            result['editor'] = editor or all(map(allowed, MANAGEMENT))
            if not result['status'] and allowed('ptz') and not self.velocity_axis(cam):
                result['status'] = 'ptz_mount_hint'
            if data.get('previews') == '1' and allowed('ptz_recall'):
                for key, item in result.get('presets', {}).items():
                    row = self.db._one('SELECT value FROM application_meta WHERE key=?',
                                       (f'ptz_preview:{cid}:{key}',))
                    if row:
                        item['preview'] = row['value']
            return result
        if not ch.lock.acquire(False):
            # While an automatic stop is being probed, prefer the operator.
            # Do not queue behind another operator or overlap camera commands.
            with ch.guard:
                if (not manual or action not in ('move', 'begin') or data.get('direction') not in DIRECTIONS
                        or ch.automatic is None or ch.automatic.is_set()
                        or token and token in ch.cancellations):
                    raise Busy
                ch.automatic.set()
            if not ch.lock.acquire(timeout=1):
                raise Busy
        cancel = threading.Event()
        with ch.guard:
            ch.active = (token, cancel)
            if token and token in ch.cancellations:
                cancel.set()
            if action == 'begin':
                ch.hold = Hold(cancel)
        if action == 'begin':
            if cancel.is_set() or time.monotonic() - ch.last_move < .45:
                self.finish(ch)
                raise Busy
            # The edge owns the lock until Stop and verified readback. No
            # HTTP thread or Federation socket is occupied by the hold.
            try:
                threading.Thread(target=self.drive, args=(cam, data, allowed, ch, cancel),
                                 name=f'ptz-hold-{cid}', daemon=True).start()
            except RuntimeError:
                self.finish(ch)
                raise
            return {'ok': True, 'running': True}
        return self.locked(cam, data, allowed, ch, cancel, manual)

    @staticmethod
    def finish(ch):
        with ch.guard:
            if ch.hold:
                ch.cancellations.append(ch.active[0])
                ch.hold = None
            ch.active = ()
        ch.lock.release()

    def drive(self, cam, data, allowed, ch, cancel):
        try:
            self.locked(cam, data, allowed, ch, cancel, True)
        except Exception as exc:
            log.warning('PTZ hold ended for camera %s (%s)', cam['id'], type(exc).__name__)

    def locked(self, cam, data, allowed, ch, cancel, manual):
        cid = cam['id']
        action = data.get('action', 'move')
        right = ACTIONS[action]

        def valid():
            current = self.db.camera_by_id(cid)
            return (not self.quit.is_set() and current and current['enabled']
                    and not self.db.camera_deletion(cid) and allowed(right)
                    and (action != 'move' or current.get('ptz_inverted') == cam.get('ptz_inverted'))
                    and (data.get('editor') != '1' or all(map(allowed, MANAGEMENT)))
                    and self.db.check_fingerprint(current, None, 'ptz') ==
                    self.db.check_fingerprint(cam, None, 'ptz'))

        try:
            if not valid():
                raise Denied
            cfg = self.load(cam)
            if (not manual and time.monotonic() < ch.manual_until
                    and action in ('move', 'recall', 'home', 'patrol')):
                raise Busy
            if action in ('configure', 'fixed', 'set_home', 'save', 'rename', 'remove', 'patrol'):
                if str(cfg['revision']) != data.get('revision'):
                    raise Busy
            if action == 'configure':
                if ch.next_stop and not allowed('ptz_patrol'):
                    raise Denied
                keep_rule = not any(key in data for key in EVENT_FIELDS)
                if not keep_rule and cfg['trigger'] and not allowed('source', cfg['trigger']):
                    # A permanently deleted source can be explicitly detached.
                    if self.db.camera_by_id(cfg['trigger']) or data.get('trigger') != '0':
                        raise Denied
                if (cfg['patrol'] and int(data.get('interval', cfg['interval'])) != cfg['interval']
                        and not allowed('ptz_patrol')):
                    raise Denied
                self.configure(cfg, data, cid, allowed, keep_rule=keep_rule)
                if not valid():
                    raise Denied
                self.store_settings(cam, cfg, allowed, keep_rule=keep_rule)
                ch.next_stop = ch.deadline = ch.cursor = 0
                ch.observed = time.time()
                ch.status = ''
            elif action == 'patrol':
                if data.get('start') == '1':
                    if not cfg['patrol']:
                        raise ValueError
                    ch.manual_until = 0
                    ch.cursor = 0
                    ch.next_stop = time.monotonic()
                    ch.patrol_allowed = allowed
                    ch.deadline = 0
                elif data.get('start') == '0' and ch.next_stop:
                    ch.next_stop = 0
                    self.arm(ch, cfg)
                elif data.get('start') != '0':
                    raise ValueError
                ch.last_schedule = datetime.now().strftime('%Y-%m-%d %H:%M')
            elif action == 'probe':
                position = Positioning(self.context(cam)).stable()
                if not valid():
                    raise Denied
                ch.feedback = position
                ch.status = 'ptz_confirmed'
            elif action in ('fixed', 'set_home', 'save', 'rename', 'remove'):
                self.edit(cam, cfg, ch, data, action, allowed, valid)
            else:
                settle = .45 - (time.monotonic() - ch.last_move)
                if settle > 0:
                    if action == 'move' or not manual:
                        raise Busy
                    # Return/recall may follow a completed short step directly.
                    # Preserve the camera's quiet interval and recheck access.
                    time.sleep(settle)
                    if not valid():
                        raise Denied
                previous = ch.last_move
                try:
                    self.adjust(cam, cfg, ch, data, action, manual, cancel, valid, allowed)
                except Released:
                    ch.last_move = previous
                    return dict(self.view(cfg, ch, allowed), released=True)
                finally:
                    if ch.last_move != previous:
                        ch.next_stop = ch.deadline = 0
                        if manual:
                            ch.manual_until = time.monotonic() + 15
                            ch.last_schedule = datetime.now().strftime('%Y-%m-%d %H:%M')
                        if action != 'home':
                            self.arm(ch, cfg)
                        else:
                            self.online_events.pop(cid, None)
                        self.schedule(cid, cfg, ch)
            if action in ('configure', 'fixed', 'set_home'):
                self.online_events.pop(cid, None)
            if action in ('configure', 'patrol', 'fixed', 'set_home', 'rename', 'remove', 'save'):
                self.schedule(cid, cfg, ch)
            return self.view(cfg, ch, allowed)
        except UnknownDirection:
            ch.feedback = None
            ch.status = 'ptz_identity_failed'
            raise
        except (Unconfirmed, OSError, RuntimeError):
            ch.feedback = None
            ch.status = 'ptz_unconfirmed'
            raise
        finally:
            self.finish(ch)

    @staticmethod
    def arm(ch, cfg):
        ch.retries = 0
        ch.deadline = time.monotonic() + cfg['delay'] if cfg['delay'] and home(cfg) else 0

    def edit(self, cam, cfg, ch, data, action, allowed, valid):
        key = data.get('preset', '')
        if action == 'rename':
            if not key:
                raise ValueError
            name = preset_name(cfg, key, data)
            if not valid():
                raise Denied
            # Labels have no bearing on a protected view, its key or its JPEG.
            cfg['presets'][key]['name'] = name
            self.store(cam, cfg)
            return
        if action == 'set_home' and data.get('mode') != cfg['mode']:
            raise Busy
        linked = key and cfg['linked'] == key
        rule_target = action == 'save' and key and key == cfg['target'] and cfg['trigger']
        if rule_target and not allowed('source', cfg['trigger']):
            raise Denied
        if linked and not allowed('ptz_home'):
            raise Denied
        if action == 'remove':
            if not key or key not in cfg['presets'] or references(cfg, key):
                raise ValueError
            if linked:
                cfg['linked'] = ''
            del cfg['presets'][key]
        else:
            if action == 'save':
                name = preset_name(cfg, key, data)
            if self.tracking(cam['id']) or ch.next_stop:
                raise Unconfirmed
            position = Positioning(self.context(cam)).stable()
            if self.tracking(cam['id']):
                raise Unconfirmed
            if action in ('fixed', 'set_home'):
                cfg['fixed'] = position
                if action == 'set_home':
                    cfg['mode'] = 'fixed'
            else:
                key = key or uuid.uuid4().hex
                cfg['presets'][key] = dict(name=name, position=position)
            ch.feedback = position
        if (not valid() or linked and not allowed('ptz_home')
                or rule_target and not allowed('source', cfg['trigger'])):
            raise Denied
        if action == 'set_home' and cfg.pop('return_unset', False) and allowed('ptz_settings'):
            # Only after verified readback and the final permission check.
            # A Home-only grant cannot change the return policy.
            cfg.update(home_return_defaults())
        if action in ('save', 'remove'):
            preview_key = f"ptz_preview:{cam['id']}:{key}"
            self.db._run('DELETE FROM application_meta WHERE key=?', (preview_key,))
        self.store(cam, cfg)
        if action == 'save' and self.state.get('gateway'):
            # Only use the shared recorder feed. Missing thumbnails never
            # invalidate a confirmed position. Exclude them from backups.
            from .home_assistant import snapshot
            try:
                jpg = snapshot(self.state, cam, width=192)
                if len(jpg) <= 65536 and valid():
                    self.db._run('INSERT OR REPLACE INTO application_meta VALUES (?,?)',
                                 (preview_key, base64.b64encode(jpg).decode('ascii')))
            except Exception:
                log.info('PTZ thumbnail unavailable for camera %s', cam['id'])
        if action in ('fixed', 'set_home') or linked:
            ch.deadline = 0
        ch.status = 'ptz_confirmed'

    def configure(self, cfg, data, cid, allowed, *, keep_rule):
        mode = data.get('mode', cfg['mode'])
        if mode not in MODES:
            raise ValueError
        linked = data.get('linked', cfg['linked']) if mode == 'preset' else cfg['linked']
        if (mode, linked) != (cfg['mode'], cfg['linked']) and not allowed('ptz_home'):
            raise Denied
        if (mode == 'preset' and linked not in cfg['presets']
                or mode == 'fixed' and cfg['mode'] != 'fixed' and not cfg.get('fixed')):
            raise Unconfirmed
        delay, interval = int(data.get('delay', cfg['delay'])), int(data.get('interval', cfg['interval']))
        if not (delay == 0 or 5 <= delay <= 86400) or not 10 <= interval <= 3600:
            raise ValueError
        cfg.update(mode=mode, linked=linked, delay=delay, interval=interval,
                   reconnect=data.get('reconnect', str(int(cfg['reconnect']))) == '1')
        if 'delay' in data or 'reconnect' in data:
            cfg.pop('return_unset', None)
        patrol = data.get('patrol', ','.join(cfg['patrol'])).split(',')
        if patrol == ['']:
            patrol = []
        schedule = data.get('schedule', cfg['schedule'])
        trigger = int(data.get('trigger', cfg['trigger']))
        target = data.get('target', cfg['target'])
        event = data.get('event', cfg['event'])
        if (len(patrol) > 12 or any(p not in cfg['presets'] for p in patrol)
                or schedule and (not patrol or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', schedule))
                or event not in ('motion', 'person')
                or trigger and (trigger == cid or target not in cfg['presets'])):
            raise ValueError
        if trigger and not keep_rule and not allowed('source', trigger):
            raise Denied
        if ((patrol != cfg['patrol'] or schedule != cfg['schedule'] or schedule)
                and not allowed('ptz_patrol')):
            raise Denied
        if (trigger and not keep_rule or patrol) and not allowed('ptz_recall'):
            raise Denied
        cfg.update(patrol=patrol, schedule=schedule, trigger=trigger, event=event,
                   target=target if trigger else '')

    def adjust(self, cam, cfg, ch, data, action, manual, cancel, valid, allowed):
        cid = cam['id']
        ctx = self.context(cam)
        update = (action == 'move' and manual and cfg['mode'] == 'last'
                  and data.get('temporary') != '1' and allowed('ptz_home'))
        if action == 'move':
            if data.get('direction') not in DIRECTIONS:
                raise ValueError
            if cancel.is_set():
                if data.get('hold') == '1':
                    raise Released
                raise InterruptedError
            direction = oriented_direction(data['direction'], cam.get('ptz_inverted'))
            before = None
            if update:
                if self.tracking(cid):
                    raise Unconfirmed
                device = Positioning(ctx)
                before = device.stable()
            axis = self.velocity_axis(cam)

            def resolve(ctx, call):
                fingerprint = self.db.check_fingerprint(cam, None, 'ptz')
                return ch.identity.axis(ctx, call, fingerprint, cam.get('ptz_inverted'))

            ch.feedback = None
            # A rejected or failed discovery must leave the patrol and
            # Home timers intact. A lost reply after dispatch counts as motion.
            started = time.monotonic()

            def dispatched():
                ch.last_move = started

            self.move(ctx, direction, fine=data.get('fine') == '1', hold=data.get('hold') == '1',
                      cancelled=cancel, allowed=valid, reverse_velocity=axis,
                      resolve_velocity=None if axis else resolve,
                      sustain=ch.hold.remaining if ch.hold else None, on_dispatch=dispatched)
            ch.history.append(time.time())
            ch.status = 'ptz_sent'
            # A lost lease, cancelled gesture or revoked home grant cannot
            # teach a new target. Only a normal release can commit a hold.
            if update and (ch.hold.released if ch.hold else not cancel.is_set()):
                time.sleep(.4)
                position = device.stable()
                if close(before, position) or self.tracking(cid):
                    raise Unconfirmed
                if not valid() or not allowed('ptz_home'):
                    raise Denied
                cfg['last'] = ch.feedback = position
                self.store(cam, cfg)
                ch.status = 'ptz_confirmed'
        else:
            target = (home(cfg) if action == 'home'
                      else cfg['presets'].get(data.get('preset'), {}).get('position'))
            if not target or self.tracking(cid):
                raise Unconfirmed
            ch.last_move = time.monotonic()
            ch.feedback = Positioning(ctx).go(target, lambda: valid() and not self.tracking(cid))
            ch.history.append(time.time())
            ch.status = 'ptz_confirmed'

    def start(self):
        for row in self.db._all("SELECT key,value FROM application_meta WHERE key GLOB 'ptz:[0-9]*'"):
            value = row['key'][4:]
            if value.isdecimal() and len(value) < 19:
                cid = int(value)
                try:
                    self.schedule(cid, dict(initial(), **json.loads(row['value'])), self.channel(cid))
                except (TypeError, ValueError, KeyError):
                    log.warning('Invalid PTZ settings for camera %s', cid)
        threading.Thread(target=self.run, name='ptz-scheduler', daemon=True).start()

    def run(self):
        while not self.quit.wait(1):
            for cid in self.scheduled.copy().union(self.online_events.copy()):
                ch = self.channel(cid)
                if not ch.lock.acquire(False):
                    continue
                cfg = None
                try:
                    reconnect = self.online_events.pop(cid, None)
                    cam = self.db.camera_by_id(cid)
                    if not cam or not cam['enabled'] or self.db.camera_deletion(cid):
                        ch.next_stop = ch.deadline = 0
                        ch.patrol_allowed = None
                        ch.online = None
                        self.scheduled.discard(cid)
                        continue
                    cfg = self.load(cam)
                    if not cfg['revision']:
                        ch.next_stop = ch.deadline = 0
                        continue
                    if reconnect and reconnect == cfg.get('device'):
                        ch.online = False
                    self.tick(cam, cfg, ch)
                except Exception as exc:
                    ch.status = 'ptz_unconfirmed'
                    ch.next_stop = ch.deadline = 0
                    log.warning('PTZ automation paused for camera %s (%s)', cid, type(exc).__name__)
                finally:
                    if cfg is not None:
                        self.schedule(cid, cfg, ch)
                    ch.lock.release()

    def tick(self, cam, cfg, ch):
        cid = cam['id']
        now = time.monotonic()
        online = cam.get('status') == 'online'
        if ch.patrol_allowed and not ch.patrol_allowed('ptz_patrol'):
            ch.next_stop = 0
            ch.patrol_allowed = None
        if (online and ch.online is False and cfg['reconnect'] and home(cfg)
                and not ch.next_stop):
            # ONVIF events can come back before PTZ. Respect a more recent
            # operator deadline, including a hold that ended during recovery.
            ch.deadline = max(now + 5, ch.manual_until, ch.deadline)
            ch.retries = 0
        ch.online = online if cam.get('status') in ('online', 'offline') else None
        today = datetime.now().strftime('%Y-%m-%d %H:%M')
        if now < ch.manual_until:
            # Do not replay a schedule or a fresh trigger once the user lets go.
            ch.last_schedule = today
            ch.observed = max(ch.observed, time.time() + ch.manual_until - now)
        if not online or (now < ch.manual_until and not (ch.deadline and now >= ch.deadline)):
            return
        if self.tracking(cid):
            ch.status = 'ptz_tracking'
            return
        if now >= ch.manual_until and cfg['schedule'] and today.endswith(cfg['schedule']) and ch.last_schedule != today:
            ch.last_schedule = today
            ch.patrol_allowed = None
            ch.deadline = 0
            ch.cursor = 0
            ch.next_stop = now
        key = None
        if now >= ch.manual_until and cfg['trigger']:
            signals = self.signals(cfg['trigger'])
            if signals:
                stamp = signals[3 if cfg['event'] == 'person' else 2]
                if ch.observed and stamp > ch.observed and 0 <= time.time()-stamp < 5:
                    key = cfg['target']
                ch.observed = max(ch.observed, stamp, time.time()-5)
        triggered = bool(key)
        if triggered:
            if not self.valid_source(cfg):
                return
            ch.next_stop = 0
            ch.patrol_allowed = None
        elif ch.next_stop and now >= ch.next_stop and cfg['patrol']:
            key = cfg['patrol'][ch.cursor % len(cfg['patrol'])]
            ch.cursor += 1
            ch.next_stop = now + cfg['interval']
        elif ch.deadline and now >= ch.deadline:
            ch.deadline = 0
        else:
            return
        target = cfg['presets'].get(key, {}).get('position') if key else home(cfg)
        if not target:
            raise Unconfirmed

        cancelled = threading.Event()
        deferred = False

        def current():
            nonlocal deferred
            latest = self.db.camera_by_id(cid)
            if cancelled.is_set() or self.tracking(cid):
                deferred = True
                return False
            return (not self.quit.is_set() and latest and latest['enabled']
                    and latest['status'] == 'online' and not self.db.camera_deletion(cid)
                    and (not ch.patrol_allowed or ch.patrol_allowed('ptz_patrol'))
                    and (not triggered or self.valid_source(cfg))
                    and self.load(latest) == cfg)

        with ch.guard:
            ch.automatic = cancelled
        try:
            try:
                device = Positioning(self.context(cam))
                device.stable()
            except Exception:
                # Only retry a *read*, never an ambiguously acknowledged move.
                if key or ch.retries >= 3:
                    raise
                ch.deadline = time.monotonic() + (3, 10, 30)[ch.retries]
                ch.retries += 1
                ch.status = 'ptz_unconfirmed'
                return
            if cancelled.is_set():
                # The requesting operator may already have timed out. Only
                # an actual manual move replaces a pending Home deadline.
                if not key:
                    ch.deadline = time.monotonic() + 1
                return
            try:
                ch.feedback = device.go(point(target), current)
            except InterruptedError:
                # Defer only when the guard blocked dispatch. A transport
                # interruption after sending AbsoluteMove is ambiguous.
                if key or not deferred:
                    raise
                if not cancelled.is_set():
                    ch.status = 'ptz_tracking'
                ch.deadline = time.monotonic() + 1
                return
        finally:
            with ch.guard:
                ch.automatic = None
        ch.history.append(time.time())
        ch.status = 'ptz_confirmed'
        if key and not ch.next_stop:
            self.arm(ch, cfg)
        self.schedule(cid, cfg, ch)

    def valid_source(self, cfg):
        source = self.db.camera_by_id(cfg['trigger'])
        return (source and source['enabled'] and not self.db.camera_deletion(cfg['trigger'])
                and self.db.check_fingerprint(source, None, 'ptz') == cfg.get('source_device'))
