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

from .ptz import DIRECTIONS, oriented_direction
from .ptz_position import Positioning, Unconfirmed, point, close

log = logging.getLogger('akealens.ptz')
ACTIONS = {'move': 'ptz', 'stop': 'ptz', 'probe': 'ptz', 'save': 'ptz_manage',
           'remove': 'ptz_manage', 'recall': 'ptz_recall', 'fixed': 'ptz_home',
           'home': 'ptz', 'configure': 'ptz_settings', 'patrol': 'ptz_patrol',
           'state': 'live'}
MODES = ('camera', 'last', 'fixed', 'preset')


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


@dataclass
class Channel:
    lock: object = field(default_factory=threading.Lock)
    guard: object = field(default_factory=threading.Lock)
    cancellations: deque = field(default_factory=lambda: deque(maxlen=32))
    active: tuple = ()
    last_move: float = -100
    manual_until: float = 0
    deadline: float = 0
    next_stop: float = 0
    cursor: int = 0
    observed: float = 0
    online: bool | None = None
    last_schedule: str = ''
    status: str = ''
    feedback: list | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=256))

    def cancel(self, token):
        with self.guard:
            self.cancellations.append(token)
            if self.active and self.active[0] == token:
                self.active[1].set()


class Controls:
    def __init__(self, state, context, move):
        self.state, self.db, self.context, self.move = state, state['db'], context, move
        self.channels = {}
        self.scheduled = set()
        self.quit = threading.Event()

    def channel(self, cid):
        return self.channels.setdefault(cid, Channel())

    def load(self, cam):
        row = self.db._one('SELECT value FROM application_meta WHERE key=?', (f"ptz:{cam['id']}",))
        if row:
            cfg = json.loads(row['value'])
            if cfg.get('device') == self.db.check_fingerprint(cam, None, 'ptz'):
                return dict(initial(), **cfg)
        return initial()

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
        self.scheduled.add(cid)

    def signals(self, cid):
        worker = getattr(self.state.get('supervisor'), 'running', {}).get(cid, {}).get('worker')
        activity = getattr(getattr(worker, 'ctx', None), 'recording_activity', None)
        return activity.signals if activity else None

    def tracking(self, cid):
        signals = self.signals(cid)
        return bool(signals and (signals[1] or time.time()-signals[3] < 5))

    def view(self, cfg, ch, allowed):
        result = dict(ok=True, revision=cfg['revision'], mode=cfg['mode'], status=ch.status,
                      position=ch.feedback, ready=bool(home(cfg)), touring=bool(ch.next_stop), has_route=bool(cfg['patrol']),
                      remaining=max(0, int(ch.deadline-time.monotonic())) if ch.deadline else None)
        if any(allowed(k) for k in ('ptz_manage', 'ptz_recall', 'ptz_settings', 'ptz_home')):
            result['presets'] = {k: dict(name=v['name'], position=v['position'])
                                 for k, v in cfg['presets'].items()}
        if allowed('ptz_settings'):
            result.update({k: cfg[k] for k in initial() if k != 'presets'})
            if cfg['trigger'] and not allowed('source', cfg['trigger']):
                result.pop('trigger', None)
                result.pop('target', None)
        return result

    def execute(self, cam, data, allowed, *, manual=True):
        cid = cam['id']
        action = data.get('action', 'move')
        if not isinstance(action, str) or action not in ACTIONS:
            raise ValueError
        right = ACTIONS[action]
        if not allowed(right):
            raise Denied
        if not cam['enabled'] or self.db.camera_deletion(cid):
            raise Denied
        ch = self.channel(cid)
        token = data.get('token', '')
        if token and not re.fullmatch('[a-f0-9]{32}', token):
            raise ValueError
        if action == 'stop':
            if not token:
                raise ValueError
            ch.cancel(token)
            return {'ok': True}
        if action == 'state':
            if not any(allowed(key) for key in set(ACTIONS.values()) - {'live'}):
                raise Denied
            result = self.view(self.load(cam), ch, allowed)
            if data.get('previews') == '1' and allowed('ptz_recall'):
                for key, item in result.get('presets', {}).items():
                    row = self.db._one('SELECT value FROM application_meta WHERE key=?',
                                       (f'ptz_preview:{cid}:{key}',))
                    if row:
                        item['preview'] = row['value']
            return result
        if not ch.lock.acquire(False):
            raise Busy
        cancel = threading.Event()
        with ch.guard:
            ch.active = (token, cancel)
            if token and token in ch.cancellations:
                cancel.set()

        def valid():
            current = self.db.camera_by_id(cid)
            return (not self.quit.is_set() and current and current['enabled']
                    and not self.db.camera_deletion(cid) and allowed(right)
                    and self.db.check_fingerprint(current, None, 'ptz') ==
                    self.db.check_fingerprint(cam, None, 'ptz'))

        try:
            if not valid():
                raise Denied
            cfg = self.load(cam)
            if action in ('configure', 'fixed', 'save', 'remove', 'patrol'):
                if str(cfg['revision']) != data.get('revision'):
                    raise Busy
            if action == 'configure':
                if ch.next_stop and not allowed('ptz_patrol'):
                    raise Denied
                self.configure(cfg, data, cid, allowed)
                if not valid():
                    raise Denied
                self.store(cam, cfg)
                ch.next_stop = ch.deadline = ch.cursor = 0
                ch.observed = time.time()
                ch.status = ''
            elif action == 'patrol':
                if data.get('start') == '1':
                    ch.manual_until = 0
                    if not cfg['patrol']:
                        raise ValueError
                    ch.cursor = 0
                    ch.next_stop = time.monotonic()
                    ch.deadline = 0
                    self.scheduled.add(cid)
                else:
                    ch.next_stop = 0
                    self.arm(ch, cfg)
            elif action == 'probe':
                ch.feedback = Positioning(self.context(cam)).stable()
                ch.status = 'ptz_confirmed'
            elif action in ('fixed', 'save', 'remove'):
                self.edit(cam, cfg, ch, data, action, allowed, valid)
            else:
                if time.monotonic() - ch.last_move < .45:
                    raise Busy
                previous = ch.last_move
                try:
                    self.adjust(cam, cfg, ch, data, action, manual, cancel, valid, allowed)
                finally:
                    if ch.last_move != previous:
                        ch.next_stop = ch.deadline = 0
                        ch.manual_until = time.monotonic() + 15
                        if action != 'home':
                            self.arm(ch, cfg)
            return self.view(cfg, ch, allowed)
        except (Unconfirmed, OSError, RuntimeError):
            ch.feedback = None
            ch.status = 'ptz_unconfirmed'
            raise
        finally:
            with ch.guard:
                ch.active = ()
            ch.lock.release()

    @staticmethod
    def arm(ch, cfg):
        ch.deadline = time.monotonic() + cfg['delay'] if cfg['delay'] and home(cfg) else 0

    def edit(self, cam, cfg, ch, data, action, allowed, valid):
        key = data.get('preset', '')
        linked = key and cfg['linked'] == key
        if linked and not allowed('ptz_home'):
            raise Denied
        if action == 'remove':
            if (not key or key not in cfg['presets'] or linked
                    or key in cfg['patrol'] or key == cfg['target']):
                raise ValueError
            del cfg['presets'][key]
        else:
            if self.tracking(cam['id']):
                raise Unconfirmed
            position = Positioning(self.context(cam)).stable()
            if self.tracking(cam['id']):
                raise Unconfirmed
            if action == 'fixed':
                cfg['fixed'] = position
            else:
                name = data.get('name', '').strip()
                if (not 1 <= len(name) <= 40 or not name.isprintable()
                        or (key and key not in cfg['presets']) or (not key and len(cfg['presets']) >= 12)
                        or any(k != key and v['name'].casefold() == name.casefold()
                               for k, v in cfg['presets'].items())):
                    raise ValueError
                key = key or uuid.uuid4().hex
                cfg['presets'][key] = dict(name=name, position=position)
            ch.feedback = position
        if not valid() or linked and not allowed('ptz_home'):
            raise Denied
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
        if action == 'fixed' or linked:
            ch.deadline = 0
        ch.status = 'ptz_confirmed'

    def configure(self, cfg, data, cid, allowed):
        mode = data.get('mode', cfg['mode'])
        if mode not in MODES:
            raise ValueError
        linked = data.get('linked', cfg['linked']) if mode == 'preset' else cfg['linked']
        if (mode, linked) != (cfg['mode'], cfg['linked']) and not allowed('ptz_home'):
            raise Denied
        if mode == 'preset' and linked not in cfg['presets'] or mode == 'fixed' and not cfg.get('fixed'):
            raise Unconfirmed
        delay, interval = int(data.get('delay', cfg['delay'])), int(data.get('interval', cfg['interval']))
        if not (delay == 0 or 5 <= delay <= 86400) or not 10 <= interval <= 3600:
            raise ValueError
        cfg.update(mode=mode, linked=linked, delay=delay, interval=interval,
                   reconnect=data.get('reconnect', str(int(cfg['reconnect']))) == '1')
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
        if trigger and not allowed('source', trigger):
            raise Denied
        if ((patrol != cfg['patrol'] or schedule != cfg['schedule'] or schedule)
                and not allowed('ptz_patrol')):
            raise Denied
        if (trigger or patrol) and not allowed('ptz_recall'):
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
                raise InterruptedError
            direction = oriented_direction(data['direction'], cam.get('ptz_inverted'))
            before = None
            if update:
                if self.tracking(cid):
                    raise Unconfirmed
                before = Positioning(ctx).stable()
            ch.feedback = None
            ch.last_move = time.monotonic()
            self.move(ctx, direction, fine=data.get('fine') == '1', hold=data.get('hold') == '1',
                      cancelled=cancel, allowed=valid)
            ch.history.append(time.time())
            ch.status = 'ptz_sent'
            if update:
                time.sleep(.4)
                position = Positioning(ctx).stable()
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
        for row in self.db._all("SELECT key FROM application_meta WHERE key GLOB 'ptz:[0-9]*'"):
            value = row['key'][4:]
            if value.isdecimal() and len(value) < 19:
                self.scheduled.add(int(value))
        threading.Thread(target=self.run, name='ptz-scheduler', daemon=True).start()

    def run(self):
        while not self.quit.wait(1):
            for cid in self.scheduled.copy():
                ch = self.channel(cid)
                if not ch.lock.acquire(False):
                    continue
                try:
                    cam = self.db.camera_by_id(cid)
                    if not cam or not cam['enabled'] or self.db.camera_deletion(cid):
                        ch.next_stop = ch.deadline = 0
                        ch.online = None
                        continue
                    cfg = self.load(cam)
                    if not cfg['revision']:
                        self.scheduled.discard(cid)
                        continue
                    self.tick(cam, cfg, ch)
                except Exception as exc:
                    ch.status = 'ptz_unconfirmed'
                    ch.next_stop = ch.deadline = 0
                    log.warning('PTZ automation paused for camera %s (%s)', cid, type(exc).__name__)
                finally:
                    ch.lock.release()

    def tick(self, cam, cfg, ch):
        cid = cam['id']
        now = time.monotonic()
        online = cam.get('status') == 'online'
        if online and ch.online is False and cfg['reconnect'] and home(cfg):
            ch.deadline = now + max(5, cfg['delay'])
        ch.online = online
        if not online or (now < ch.manual_until and not (ch.deadline and now >= ch.deadline)):
            return
        if self.tracking(cid):
            ch.status = 'ptz_tracking'
            return
        today = datetime.now().strftime('%Y-%m-%d %H:%M')
        if now >= ch.manual_until and cfg['schedule'] and today.endswith(cfg['schedule']) and ch.last_schedule != today:
            ch.last_schedule = today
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
        if key:
            ch.next_stop = 0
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

        def current():
            latest = self.db.camera_by_id(cid)
            return (not self.quit.is_set() and latest and latest['enabled']
                    and not self.db.camera_deletion(cid) and not self.tracking(cid)
                    and self.load(latest) == cfg)

        device = Positioning(self.context(cam))
        # Defer if the camera is moving independently, even with no
        # person event. Do not reinterpret native tracking as a home edit.
        device.stable()
        ch.feedback = device.go(point(target), current)
        ch.history.append(time.time())
        ch.status = 'ptz_confirmed'
        if key and not ch.next_stop:
            self.arm(ch, cfg)
