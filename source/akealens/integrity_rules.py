"""Derive video obligations from the integrity ledger, without recorder state."""
from dataclasses import dataclass, field
import json

from event_receipt import Receipt


ASSOCIATION = 1.0
WINDOW_SECONDS = 900
HELD = 9e15  # Open observations are settled before media verification.


def encode(value):
    return json.dumps(value, separators=(',', ':'))


def snapshot(ctx, enabled=True):
    types = sorted(name.lower() for name in ctx.motion_events)
    policy = dict(version=3, enabled=bool(enabled), pre=ctx.pre, post=ctx.post, segment=ctx.segment,
                  freshness=ctx.motion_state_timeout, people_only=types == ['ispeople'], types=types)
    if types == ['continuous']:
        policy.update(pre=0, post=0)
    if getattr(ctx, 'policy_slot', None):
        policy['episode_settings'] = True
    return policy


def relevant(item):
    name, _, topic, _ = item
    return name.startswith('__') or any(word in name + topic.lower() for word in
                                      ('motion', 'person', 'people', 'vehicle', 'pet', 'animal', 'detect', 'alarm'))


def signal_type(name, topic):
    parts = tuple(part.rsplit(':', 1)[-1].lower() for part in topic.split('/'))
    if name == 'ismotion' and (not topic or parts[-2:] == ('cellmotiondetector', 'motion')):
        return 'primary'
    if name == 'state' and parts[-2:] == ('videosource', 'motionalarm'):
        return 'alarm'
    if name == 'ispeople':
        return 'person'
    return None


@dataclass
class Span:
    left: float
    qualified: bool
    stopped: tuple | None = None
    end_reason: str | None = None
    conflict: float | None = None
    ambiguous: bool = False
    window: int | None = None
    episode: int | None = None


@dataclass
class Observation:
    last: tuple | None = None
    config: dict | None = None
    signals: dict = field(default_factory=dict)
    person: bool = False
    recent_person: tuple | None = None
    span: Span | None = None

    @classmethod
    def load(cls, raw):
        saved = json.loads(raw)
        if saved.get('config', {}).get('version') != 3:
            return cls()
        if saved['span']:
            saved['span'] = Span(**saved['span'])
        return cls(**saved)

    def dump(self):
        return json.dumps(vars(self), separators=(',', ':'), default=vars)

    def latest_signal(self):
        return max((Receipt(*receipt) for on, receipt in self.signals.values() if on),
                   key=lambda receipt: receipt.monotonic if receipt.monotonic is not None else receipt.wall,
                   default=None)

    def expiry(self, receipt):
        fresh = self.config['freshness']
        return Receipt(receipt.wall + fresh, None if receipt.monotonic is None else receipt.monotonic + fresh)

    def due(self):
        if self.span is None:
            return None
        if self.span.stopped is not None:
            return self.span.stopped[0] + self.config['post']
        return self.expiry(self.latest_signal()).wall

    def expected_end(self):
        return self.due() + (0 if self.span.stopped is not None else self.config['post'])

    def save_window(self, conn, camera, epoch, end, at, final=False, interrupted=None):
        span = self.span
        # A delayed worker and long-running motion must not create unbounded media queries.
        while True:
            split = span.left + WINDOW_SECONDS
            rollover = split < end and at >= split
            right = split if rollover else max(span.left, end)
            reason = interrupted or ('source_conflict' if span.ambiguous else span.end_reason)
            eligible = span.qualified and (final or rollover)
            status = 'unknown' if interrupted else 'ignored' if final and not span.qualified else 'pending'
            if span.window is None:
                span.window = conn.execute('''INSERT INTO detection_windows
                    (camera,start,end,active,last_at,segment,epoch) VALUES (?,?,?,'{}',?,?,?)''',
                    (camera, span.left, right, at, self.config['segment'], epoch)).lastrowid
                span.episode = span.episode or span.window
            conn.execute('''UPDATE detection_windows SET end=?,last_at=?,status=?,reason=?,end_reason=?,
                            next_check=?,episode=? WHERE id=?''',
                         (right, at, status, (interrupted or ('no_person' if final else 'qualifying'))
                          if not span.qualified else interrupted, reason,
                          0 if eligible and not interrupted else HELD, span.episode, span.window))
            if not rollover:
                break
            span.left, span.window = split, None
        if final and not span.qualified:
            conn.execute('''UPDATE detection_windows SET status=?,reason=?,next_check=?
                            WHERE epoch=? AND episode=? AND reason='qualifying' ''',
                         (status, interrupted or 'no_person', HELD, epoch, span.episode))

    def interrupt(self, conn, camera, epoch, reason, at):
        if self.span:
            self.save_window(conn, camera, epoch, min(at, self.expected_end()),
                             at, final=True, interrupted=reason)
        self.span = self.recent_person = self.last = None
        self.signals.clear()
        self.person = False

    def advance(self, conn, camera, epoch, now):
        if self.last is not None:
            last = Receipt(*self.last)
            elapsed = now.elapsed_since(last)
            if now.wall < last.wall or abs(now.wall - last.wall - elapsed) > 2 + .001 * abs(elapsed):
                self.interrupt(conn, camera, epoch, 'clock', last.wall)
        if self.span is None:
            return
        span = self.span
        if span.conflict is not None and now.wall - span.conflict > ASSOCIATION:
            span.ambiguous = True
        latest = self.latest_signal()
        if latest is not None and now.elapsed_since(latest) >= self.config['freshness']:
            span.stopped, span.end_reason = self.expiry(latest), 'expired'
        for source, (on, receipt) in list(self.signals.items()):
            if on and now.elapsed_since(Receipt(*receipt)) >= self.config['freshness']:
                del self.signals[source]
        if span.stopped is not None:
            stop = Receipt(*span.stopped)
            if now.elapsed_since(stop) > self.config['post']:
                self.save_window(conn, camera, epoch, stop.wall + self.config['post'], now.wall, final=True)
                self.span = self.recent_person = None

    def consume(self, conn, row):
        camera, epoch = row['camera'], row['epoch']
        receipt = Receipt(row['received'], row['receipt_mono'])
        config = json.loads(row['policy'])
        if self.config is not None and config != self.config:
            self.advance(conn, camera, epoch, receipt)
            # Renewals and rotations retain the episode's original obligations.
            if (self.span and config.get('episode_settings') and self.config.get('episode_settings')
                    and config['enabled'] == self.config['enabled']
                    and config['segment'] == self.config['segment']):
                config = self.config
            else:
                self.interrupt(conn, camera, epoch, 'interrupted', receipt.wall)
        self.config = config
        self.advance(conn, camera, epoch, receipt)
        self.last = receipt
        name, value, operation = row['event_type'], row['state'], row['operation']
        signal = signal_type(name, row['topic'])
        kind = 'initial' if operation == 'initialized' else 'transition'
        if name == '__parse_error__':
            return 'transition', 'input', None, False
        if name == '__reset__':
            if self.span and self.span.stopped is None:
                self.span.stopped, self.span.end_reason = receipt, 'reset'
            self.signals.clear()
            self.person = False
            self.recent_person = None
            reason, point = None if self.span else 'reset', False
        elif not config['enabled']:
            return kind, 'disabled', None, False
        elif signal is None or operation == 'deleted':
            return kind, 'policy', None, False
        elif value is None or operation not in ('', 'changed', 'initialized'):
            return kind, 'input', None, False
        elif signal == 'person':
            detected = bool(value) and not self.person and kind != 'initial'
            if bool(value) == self.person and kind != 'initial':
                kind = 'confirmation'
            self.person = bool(value)
            if not value:
                self.recent_person = None
            if not config['people_only'] or not detected:
                return kind, 'classification', None, False
            if self.span is None:
                self.recent_person = receipt
                return kind, 'classification', None, False
            if self.span.stopped is not None and receipt.elapsed_since(Receipt(*self.span.stopped)) > ASSOCIATION:
                return kind, 'classification', None, False
            self.span.qualified = True
            conn.execute('''UPDATE detection_windows SET reason=NULL,next_check=0
                            WHERE epoch=? AND episode=? AND id<>? AND reason='qualifying' ''',
                         (epoch, self.span.episode, self.span.window))
            reason, point = None, False
        else:
            previous = self.signals.get(signal)
            if previous is not None and previous[0] == value and kind != 'initial':
                kind = 'confirmation'
            self.signals[signal] = (value, receipt)
            if value:
                if self.span is None:
                    qualified = not config['people_only'] or (
                        self.recent_person is not None and
                        0 <= receipt.elapsed_since(Receipt(*self.recent_person)) <= ASSOCIATION)
                    self.span = Span(receipt.wall - config['pre'], qualified)
                    self.recent_person = None
                self.span.stopped = self.span.end_reason = None
            elif self.span and self.latest_signal() is None and self.span.stopped is None:
                self.span.stopped = receipt
            if self.span is None:
                return kind, 'inactive', None, False
            other = self.signals.get('alarm' if signal == 'primary' else 'primary')
            if other and other[0] != value:
                # Only contemporaneous opposing observations establish disagreement.
                # An old inactive snapshot does not negate a fresh signal.
                if self.span.conflict is None and (not value or receipt.elapsed_since(Receipt(*other[1])) <= ASSOCIATION):
                    self.span.conflict = receipt.wall
            else:
                self.span.conflict = None
            reason, point = None, bool(value)
        if self.span:
            self.save_window(conn, camera, epoch, self.expected_end(), receipt.wall)
            return kind, reason, self.span.window, point
        return kind, reason, None, point


def load_observation(conn, camera):
    row = conn.execute('SELECT state FROM detection_motion_state WHERE camera=?', (camera,)).fetchone()
    return Observation.load(row['state']) if row else Observation()


def save_observation(conn, camera, observation):
    conn.execute('''INSERT INTO detection_motion_state (camera,state,due)
                    SELECT ?,?,? WHERE EXISTS (SELECT 1 FROM cameras WHERE id=?)
                    ON CONFLICT(camera) DO UPDATE SET state=excluded.state,due=excluded.due''',
                 (camera, observation.dump(), observation.due(), camera))


def derive(conn, epoch, limit):
    rows = conn.execute('''SELECT * FROM detection_events WHERE epoch=? AND derived=0
                           ORDER BY id LIMIT ?''', (epoch, limit)).fetchall()
    processed = {}
    for row in rows:
        camera = row['camera']
        if camera not in processed:
            processed[camera] = load_observation(conn, camera)
        kind, reason, window, point = processed[camera].consume(conn, row)
        conn.execute('UPDATE detection_events SET derived=1,kind=?,reason=?,window=?,point=? WHERE id=?',
                     (kind, reason, window, point, row['id']))
    for camera, observation in processed.items():
        save_observation(conn, camera, observation)
    return len(rows)


def settle(conn, epoch, now, due, limit):
    for row in conn.execute('''SELECT camera,state FROM detection_motion_state
                               WHERE due<? ORDER BY due LIMIT ?''', (due, limit)).fetchall():
        observation = Observation.load(row['state'])
        observation.advance(conn, row['camera'], epoch, now)
        save_observation(conn, row['camera'], observation)
