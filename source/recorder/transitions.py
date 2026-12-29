"""Recording episode and classification transitions. No queue, media or storage I/O."""
import secrets

from motion_policy import Episode, MotionPolicy, PERSON
from .journal import Event


PERSON_CHECKPOINT_SECONDS = 5


def detection_slice(rows, left, right):
    return [[max(start, left), min(end, right), kind] for start, end, kind in rows
            if max(start, left) < min(end, right)]


class DetectionTrack:
    """Bound markers by ONVIF freshness, independent of pre/post-roll and video rotation."""

    def __init__(self):
        self.open = {}

    def update(self, rows, policy, now, *, classifications=False, observed=None):
        changed = False
        person, receipt = policy.states.get(PERSON, (False, None))
        signals = {'motion': policy.active_receipt, 'person': receipt if person else None}
        if classifications:
            del signals['motion']
        for kind, signal in signals.items():
            active = signal and now.elapsed_since(signal) < policy.timeout
            current = self.open.get(kind)
            if current and (not active or current[1] < now.wall):
                current[1] = min(current[1], now.wall)
                self.open.pop(kind)
                if current[1] <= current[0]:
                    rows.remove(current)
                current = None
                changed = True
            if active:
                expiry = signal.wall + policy.timeout
                if current:
                    current[1] = expiry
                elif len(rows) < 1024:
                    # A subscription's initial state may predate this event.
                    # Only a real rising edge starts an All Motion marker.
                    if classifications and not (observed and observed.name == PERSON
                                                and observed.kind == 'transition'
                                                and observed.reason == 'classification'):
                        continue
                    self.open[kind] = [now.wall, expiry, kind]
                    rows.append(self.open[kind])
                    changed = True
        return changed

    def split(self, clip, boundary):
        rows = clip.detections
        clip.detections = detection_slice(rows, clip.start, boundary)
        # Keep references to active rows only in the successor. The completed
        # half is immutable by the time the assembly thread receives it.
        return [row for row in rows if row[1] > boundary]


class RecordingTransitions:
    """Own ONVIF eligibility and the additional, non-triggering evidence.

    The caller advances time before installing a new idle policy. Only a
    qualified MotionPolicy episode (or continuous mode) authorizes footage.
    Classification state is local to the live subscription. Recovery uses the
    clipped intervals in the journal, never a reconstructed live signal.
    """

    def __init__(self, timeout, post, only_people):
        self.policy = MotionPolicy(timeout, post, only_people)
        self.checkpoint = None
        self.reset_markers()

    def reset_markers(self):
        self.markers = DetectionTrack()
        self.people = []
        self.changed = False

    def advance(self, receipt):
        done = self.policy.advance(receipt)
        if self.policy.receipt is None and self.people:
            # A clock change invalidates the association with pre-roll.
            self.reset_markers()
        return done

    def configure(self, timeout, post, only_people):
        """Install a new rule at an idle boundary, never during post-roll."""
        if self.policy.episode is not None:
            raise RuntimeError("cannot replace an open recording policy")
        self.policy.timeout = timeout
        self.policy.post = post
        self.policy.only_people = only_people

    def episode(self, receipt, active, *, pre, continuous, observed=None):
        """Select the recording obligation and track optional person markers."""
        if continuous or self.policy.only_people:
            if self.people:
                self.reset_markers()
        else:
            classified = self.markers.update(self.people, self.policy, receipt,
                                             classifications=True, observed=observed)
            if active is not None:
                self.changed |= classified
            elif self.people and self.people[0][1] <= receipt.wall - pre:
                self.people[:] = [r for r in self.people if r[1] > receipt.wall - pre]
        if continuous:
            return Episode(active.start if active else receipt.wall, True)
        return self.policy.episode

    def open(self, episode, *, continuous, pre, segment, duration):
        mode = None if continuous else 'person' if self.policy.only_people else 'motion'
        return Event(episode.start, episode.start + duration, qualified=episode.qualified,
                     episode_id=secrets.token_hex(16), episode_start=episode.start,
                     pre=0 if continuous else pre, nominal=segment,
                     detections=[] if continuous else None, recording_mode=mode,
                     people=self.people if mode == 'motion' else None)

    def rotate(self, clip, boundary, duration, segment):
        """Seal one part before making it eligible for assembly.

        Only the successor can still share mutable marker rows. Continuous
        files have independent episode IDs. Triggered parts retain their ID,
        with no repeated pre-roll or trigger at the join.
        """
        clip.end = boundary
        triggers = None
        if clip.triggers:
            triggers = [row for row in clip.triggers if row[0] >= boundary]
            clip.triggers = [row for row in clip.triggers if row[0] < boundary]
        continuous = clip.detections is not None
        remaining = None
        if continuous:
            clip.final = True
            remaining = self.markers.split(clip, boundary)
        elif clip.people is not None:
            self.seal_people(clip)
            self.people = [row for row in self.people if row[1] > boundary]
        return Event(boundary, boundary + duration, continuation=True, qualified=clip.qualified,
                     episode_id=secrets.token_hex(16) if continuous else clip.episode_id,
                     episode_start=boundary if continuous else clip.episode_start,
                     part=0 if continuous else clip.part + 1, pre=0, nominal=segment,
                     detections=remaining, triggers=triggers, recording_mode=clip.recording_mode,
                     people=self.people if clip.recording_mode == 'motion' else None)

    @staticmethod
    def seal_people(clip):
        if clip.people is not None:
            clip.people = detection_slice(clip.people, clip.start - clip.pre, clip.end)

    def checkpoint_due(self, receipt):
        return self.changed and (self.checkpoint is None or
                                 receipt.elapsed_since(self.checkpoint) >= PERSON_CHECKPOINT_SECONDS)

    def committed(self, active, receipt):
        # An open interval is durable only through the last processed receipt.
        self.changed = bool(active and active.people and receipt is not None
                            and active.people[-1][1] > receipt.wall)
        self.checkpoint = receipt
