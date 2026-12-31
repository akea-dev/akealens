"""Recording journal format. Only the controller commits or acknowledges a snapshot."""
from dataclasses import dataclass
import json
import re

from timeline_metadata import valid_detections, valid_people, valid_triggers

# Keep conversion to archive calendar days safe in every time zone.
LAST_TIMESTAMP = 253402214400  # 9999-12-31 UTC


@dataclass
class Event:
    start: float  # local epoch seconds of the recording trigger or rotation
    end: float    # target end, adjusted when motion or segment boundaries change
    continuation: bool = False  # each segment belongs to one side of a rotation
    interrupted: bool = False
    qualified: bool = True
    episode_id: str | None = None
    episode_start: float | None = None
    part: int = 0
    final: bool = False
    pre: int | None = None
    nominal: int | None = None
    stop_reason: str | None = None
    # None means an event-triggered clip. An empty list is quiet 24/7 video.
    detections: list | None = None
    triggers: list | None = None
    # Disambiguate a shared GOP in the numeric filename only. Never shift
    # a media boundary, the trigger time or segment selection.
    slot: int = 0
    # Event mode is fixed at qualification policy selection, never reconstructed
    # from today's settings. Only 24/7 clips use the detections sentinel above.
    recording_mode: str | None = None
    people: list | None = None
    predecessor: tuple[str, float] | None = None


def event_id(event):
    return round(event.start * 1_000_000) + event.slot


def _timestamp(value):
    # Check bounds without converting arbitrary JSON integers to floats.
    return type(value) in (int, float) and 0 <= value < LAST_TIMESTAMP


def saved_id(item):
    if not isinstance(item, dict) or not _timestamp(item.get('start')):
        raise ValueError('invalid clip start')
    stamp = round(item["start"] * 1_000_000)
    slot = item.get("slot", 0)
    if type(slot) is not int or not 0 <= slot < 1_000_000:
        raise ValueError('invalid clip slot')
    return stamp + slot


def read_journal(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('ambiguous journal keys')
        return result

    if path.is_symlink() or path.stat().st_size > 4 * 1024 ** 2:
        # Apply the supervisor's inspection bound. Size alone is not evidence
        # of corruption. Leave this journal and its sources entirely in place.
        raise OSError('Unsafe or oversized recording journal. Inspect the stopped camera data')
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def restore(saved, now, *, damage=None, excluded=None):
    """Strict by default. A salvaging caller must preserve damaged inputs.

    Collect suspect numeric names, or None for an unidentifiable owner.
    A missing qualification index is valid in the original journal format.
    A damaged index cannot establish which rows qualified.
    """
    retries = {}
    if (not isinstance(saved, dict) or not ('pending' in saved or 'active' in saved)
            or not isinstance(saved.get("pending", []), list)):
        raise ValueError("invalid journal structure")

    def timestamps(key):
        values = saved.get(key, [])
        if not isinstance(values, list) or not all(map(_timestamp, values)):
            raise ValueError("invalid journal timestamps")
        return set(values)

    continuations = timestamps('continuations')
    interrupted = timestamps('interrupted')
    unqualified = timestamps('unqualified')
    retry_map = saved.get('retries', {})
    if not isinstance(retry_map, dict):
        if damage is None:
            raise ValueError("invalid retries")
        retry_map = {}
        damage.add('retries')

    evidence = saved.get('recording_evidence')

    def recover(item):
        clip = Event(**item)
        # Only the separately matched evidence is authoritative.
        clip.recording_mode = clip.people = clip.predecessor = None
        if (type(clip.qualified) is not bool or type(clip.slot) is not int or not 0 <= clip.slot < 1_000_000
                or type(clip.part) is not int or not 0 <= clip.part < 2**63
                or (clip.slot and (not clip.episode_id or type(clip.interrupted) is not bool))):
            raise ValueError('invalid clip slot or part')
        if (not _timestamp(clip.end)
                or clip.end < clip.start or type(clip.continuation) is not bool
                or clip.stop_reason not in (None, 'shutdown', 'reconfigure')
                or (clip.pre is not None and (type(clip.pre) is not int or not 0 <= clip.pre < 86400))
                or (clip.nominal is not None and (type(clip.nominal) is not int or not 0 < clip.nominal < 86400))):
            raise ValueError("invalid journal timestamps")
        if clip.detections is not None and not valid_detections(clip.detections):
            clip.detections = []
        if not valid_triggers(clip.triggers):
            clip.triggers = None
        if clip.episode_id is not None and (
                not isinstance(clip.episode_id, str) or not re.fullmatch('[a-f0-9]{32}', clip.episode_id)
                or not _timestamp(clip.episode_start) or clip.episode_start > clip.start
                or type(clip.final) is not bool
                or clip.pre is None or clip.nominal is None):
            raise ValueError('invalid episode journal')
        if clip.episode_id and clip.detections is None and isinstance(evidence, dict):
            entry = evidence.get(str(event_id(clip)))
            if (isinstance(entry, dict) and entry.get('episode') == clip.episode_id
                    and type(entry.get('part')) is int and entry['part'] == clip.part
                    and entry.get('mode') in ('motion', 'person')):
                clip.recording_mode = entry['mode']
                # Match only the adjacent segment by basename. The 120 s
                # bound is the maximum CSV duration accepted by SegmentClock.
                head = entry.get('predecessor')
                if (clip.pre and isinstance(head, list) and len(head) == 2
                        and isinstance(head[0], str) and re.fullmatch(r'[0-9]{8}_[0-9]{6}Z\.(?:mov|mp4)', head[0])
                        and _timestamp(head[1]) and clip.start - clip.pre - 120 < head[1] <= clip.end):
                    clip.predecessor = tuple(head)
                if clip.recording_mode == 'motion' and valid_people(entry.get('people')):
                    clip.people = entry['people']
        if not clip.slot and clip.start in continuations:
            clip.continuation = True
        if not clip.slot:
            clip.interrupted = clip.start in interrupted
        return clip

    pending = []
    seen, ambiguous = set(), set()
    active = saved.get('active')
    entries = list(saved.get('pending', []))
    if active is not None:
        entries.append(active)
    # A slotted split may share its timestamp with an unrelated staged
    # detection. A slot alone cannot override a qualification exclusion.
    staged = {item['start'] for item in entries if isinstance(item, dict) and not item.get('slot')
              and type(item.get('start')) in (float, int) and item['start'] in unqualified}
    for item in entries:
        id_ = None
        try:
            id_ = saved_id(item)
            owners = {id_}
            if isinstance(item.get('episode_id'), str) and type(item.get('part')) is int:
                owners.add((item['episode_id'], item['part']))
            ambiguous.update(owners & seen)
            seen.update(owners)
            clip = recover(item)
            if not clip.qualified or (clip.start in unqualified and not (clip.slot and clip.start in staged)):
                if excluded is not None:
                    excluded.append(clip)
                continue
            if item is active:
                if clip.detections is None or now >= clip.start:
                    clip.end = max(clip.start, min(clip.end, now))
                clip.interrupted = clip.final = True
            pending.append(clip)
        except (KeyError, TypeError, ValueError, OverflowError):
            if damage is None:
                raise
            damage.add(id_)
    if ambiguous:
        if damage is None:
            raise ValueError('ambiguous recording ownership')
        for clip in pending:
            if event_id(clip) in ambiguous or (clip.episode_id, clip.part) in ambiguous:
                damage.add(event_id(clip))
        pending = [clip for clip in pending if event_id(clip) not in damage]
    for clip in pending:
        retry = retry_map.get(str(event_id(clip)))
        if (isinstance(retry, list) and len(retry) == 2 and type(retry[0]) is int
                and 0 <= retry[0] < 2**63 and _timestamp(retry[1])):
            retries[event_id(clip)] = (retry[0], min(now + 30, retry[1]))
    return pending, retries


def snapshot(event, pending, staged, retries, *, observed_at=None):
    def timestamps(clip):
        if not clip.episode_id:
            return {"start": clip.start, "end": clip.end}
        item = {key: getattr(clip, key) for key in
                ('start', 'end', 'episode_id', 'episode_start', 'part', 'final', 'pre', 'nominal')}
        if clip.detections is not None:
            item['detections'] = clip.detections
        if clip.triggers:
            item['triggers'] = clip.triggers
        if clip.stop_reason:
            item['stop_reason'] = clip.stop_reason
        if clip.slot:
            # Timestamp lists can't distinguish two clips at this boundary.
            item.update(slot=clip.slot, continuation=clip.continuation, interrupted=clip.interrupted)
        return item

    clips = pending + staged + ([event] if event else [])
    payload = {"active": timestamps(event) if event else None,
               "pending": [timestamps(item) for item in pending + staged]}
    if staged or (event and not event.qualified):
        payload["unqualified"] = [clip.start for clip in clips if not clip.qualified]
    for key, attr in (("continuations", "continuation"), ("interrupted", "interrupted")):
        stamps = [item.start for item in clips if not item.slot and getattr(item, attr)]
        if stamps:
            payload[key] = stamps
    if retries:
        payload["retries"] = {str(event_id(item)): retries[event_id(item)]
                              for item in pending if event_id(item) in retries}
    # Older controllers construct Event(**item) directly. Keep additive
    # evidence outside those records so rollback can still assemble the media.
    evidence = {}
    for clip in clips:
        if clip.episode_id and clip.recording_mode in ('motion', 'person') and clip.detections is None:
            entry = dict(episode=clip.episode_id, part=clip.part, mode=clip.recording_mode)
            if clip.predecessor and not clip.continuation:
                entry['predecessor'] = list(clip.predecessor)
            if clip.people and clip.recording_mode == 'motion':
                rows = clip.people
                if clip is event and observed_at is not None and rows[-1][1] > observed_at:
                    # An open classifier expires in the future. On power loss
                    # we cannot assume no stop arrived after this checkpoint.
                    start, _, kind = rows[-1]
                    rows = rows[:-1]
                    if start < observed_at:
                        rows.append([start, observed_at, kind])
                if rows:
                    entry['people'] = rows
            evidence[str(event_id(clip))] = entry
    if evidence:
        payload['recording_evidence'] = evidence
        # Only inspect large backlogs twice. Optional annotations must not
        # push a recoverable journal over the reader's 4 MiB safety limit.
        if len(clips) > 16:
            if len(json.dumps(payload, separators=(',', ':'))) > 4 * 1024**2:
                for entry in evidence.values():
                    entry.pop('people', None)
                if len(json.dumps(payload, separators=(',', ':'))) > 4 * 1024**2:
                    payload.pop('recording_evidence')
    return payload
