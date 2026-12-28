"""Authoritative motion and episode qualification for the recorder."""
from dataclasses import dataclass
from typing import NamedTuple

from event_receipt import local_receipt

MOTION = 'ismotion'
ALTERNATE = 'motionalarm'
PERSON = 'ispeople'
MOTION_SOURCES = (MOTION, ALTERNATE)
ASSOCIATION_SECONDS = 1.0


class MotionReceipt(NamedTuple):
    source: str
    wall: float


def property_name(name, topic):
    # Namespace prefixes can occur on any of the topic components.
    parts = tuple(part.rsplit(':', 1)[-1].lower() for part in topic.split('/'))
    if name == 'state' and parts[-2:] == ('videosource', 'motionalarm'):
        return ALTERNATE
    if name == MOTION and (not topic or parts[-2:] == ('cellmotiondetector', 'motion')):
        return MOTION
    if name == PERSON:
        return PERSON
    return None


def people_only(types):
    return {value.lower() for value in types} == {PERSON}


@dataclass
class Episode:
    start: float
    qualified: bool
    end: float | None = None
    stopped: float | None = None
    reason: str | None = None

    def stop(self, at, post, reason=None):
        self.stopped = at
        self.end = at + post
        self.reason = reason

    def elapsed(self, at):
        # Motion arriving exactly at the deadline still belongs to this episode.
        return self.end is not None and at > self.end


@dataclass
class Observation:
    name: str | None
    kind: str
    reason: str | None = None


class MotionPolicy:
    def __init__(self, timeout, post, only_people=False):
        self.timeout = timeout
        self.post = post
        self.only_people = only_people
        self.source = None
        self.states = {}
        self.receipt = None
        self.episode = None
        self.person_at = None
        self.unknown = True

    @property
    def active_receipt(self):
        if self.source is not None and not self.unknown:
            state, receipt = self.states[self.source]
            if state:
                return receipt
        return None

    @property
    def last_active(self):
        active = self.active_receipt
        return active.wall if active is not None else None

    @property
    def status(self):
        if self.unknown:
            return 'unknown'
        return 'active' if self.last_active is not None else 'inactive'

    def _stop(self, at, reason):
        if self.episode is not None and self.episode.end is None:
            self.episode.stop(at, self.post, reason)

    def trigger(self, moment):
        """An external pulse qualifies footage without changing ONVIF states.

        A running camera episode has no deadline until motion stops. During
        post-roll each pulse can only move the deadline forward.
        """
        self.receipt = local_receipt(moment)
        at = self.receipt.wall
        if self.episode is None:
            self.episode = Episode(at, True, at + self.post, at)
        else:
            self.episode.qualified = True
            if self.episode.end is not None:
                self.episode.end = max(self.episode.end, at + self.post)

    def _clear_detection(self):
        self.states.clear()
        self.source = self.person_at = None
        self.unknown = True

    def advance(self, moment):
        """Close due episodes on local time, including detected host clock steps."""
        now = local_receipt(moment)
        if self.receipt is not None:
            wall_gap = now.wall - self.receipt.wall
            elapsed = now.elapsed_since(self.receipt)
            # A host clock step breaks the mapping between segments and events.
            # Both inputs are local. Allow ordinary clock slew during long gaps.
            if wall_gap < 0 or abs(wall_gap - elapsed) > 2 + .001 * abs(elapsed):
                done, self.episode = self.episode, None
                if done is not None:
                    cutoff = max(done.start, self.receipt.wall)
                    done.end = min(done.end, cutoff) if done.end is not None else cutoff
                    done.reason = 'clock'
                self._clear_detection()
                self.receipt = None
                return done
        last = self.active_receipt
        if last is not None and now.elapsed_since(last) >= self.timeout:
            self.unknown = True
            self._stop(last.wall + self.timeout, 'expired')
        if self.episode is not None and self.episode.elapsed(now.wall):
            done, self.episode = self.episode, None
            self.person_at = None
            return done
        return None

    def observe(self, moment, name, value, topic='', operation=''):
        """Consume a notification in receipt order. Call advance first."""
        self.receipt = local_receipt(moment)
        at = self.receipt.wall
        if name == '__reset__':
            self._stop(at, 'reset')
            self._clear_detection()
            return Observation(None, 'reset', 'reset')

        prop = property_name(name, topic)
        kind = 'initial' if operation == 'initialized' else 'transition'
        if value is None:
            return Observation(prop, kind, 'unsupported')
        if prop is None or operation == 'deleted':
            return Observation(prop, kind, 'policy')
        previous = self.states.get(prop)
        if previous is not None and previous[0] == value and kind != 'initial':
            kind = 'confirmation'
        self.states[prop] = (value, self.receipt)

        if prop == PERSON:
            if not self.only_people:
                return Observation(prop, kind, 'classification')
            if not value:
                self.person_at = None
            if value and kind == 'transition':
                if self.episode is None:
                    self.person_at = at
                elif self.episode.stopped is None or at - self.episode.stopped <= ASSOCIATION_SECONDS:
                    self.episode.qualified = True
                    return Observation(prop, kind)
            return Observation(prop, kind, 'classification')

        # Start with the available source. Prefer IsMotion when both sources
        # agree in the same burst; never abandon the selected source on silence.
        if self.source is None:
            self.source = prop
        elif self.source == ALTERNATE and prop == MOTION:
            other_value, other_receipt = self.states[ALTERNATE]
            other_at = other_receipt.wall
            agrees = other_value == value and 0 <= at - other_at <= ASSOCIATION_SECONDS
            if self.last_active is None or agrees:
                self.source = MOTION
        if prop != self.source:
            return Observation(prop, kind, 'alternate_source')

        self.unknown = False
        had_episode = self.episode is not None
        if value:
            if not had_episode:
                self.episode = Episode(at, not self.only_people or (
                    self.person_at is not None and 0 <= at - self.person_at <= ASSOCIATION_SECONDS))
                self.person_at = None
            else:
                self.episode.end = self.episode.stopped = self.episode.reason = None
        else:
            self._stop(at, None)
        return Observation(prop, kind, None if value or had_episode else 'inactive')
