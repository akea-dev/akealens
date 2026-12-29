"""Recording journal format. Only the controller commits or acknowledges a snapshot."""
from dataclasses import dataclass
import math
import re

from timeline_metadata import valid_detections, valid_triggers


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


def event_id(event):
    return round(event.start * 1_000_000) + event.slot


def saved_id(item):
    stamp = round(item["start"] * 1_000_000)
    slot = item.get("slot", 0)
    if type(slot) is not int or not 0 <= slot < 1_000_000:
        raise ValueError('invalid clip slot')
    return stamp + slot


def restore(saved, now):
    """Recover only qualified clips, keeping pending rotation and retry ownership."""
    retries = {}
    if not isinstance(saved, dict) or not isinstance(saved.get("pending", []), list):
        raise ValueError("invalid journal structure")

    continuations = saved.get("continuations", [])
    if (not isinstance(continuations, list) or
            not all(type(t) in (int, float) and math.isfinite(t) for t in continuations)):
        raise ValueError("invalid continuation timestamps")

    interrupted = saved.get("interrupted", [])
    if not isinstance(saved.get("retries", {}), dict) or not isinstance(interrupted, list):
        raise ValueError("invalid interruptions")

    def recover(item):
        clip = Event(**item)
        if (type(clip.slot) is not int or not 0 <= clip.slot < 1_000_000
                or (clip.slot and (not clip.episode_id or type(clip.interrupted) is not bool))):
            raise ValueError('invalid clip slot')
        if clip.detections is not None and not valid_detections(clip.detections):
            clip.detections = []
        if not valid_triggers(clip.triggers):
            clip.triggers = None
        if clip.episode_id is not None and (
                not isinstance(clip.episode_id, str) or not re.fullmatch('[a-f0-9]{32}', clip.episode_id)
                or type(clip.episode_start) not in (int, float) or not math.isfinite(clip.episode_start)
                or type(clip.part) is not int or clip.part < 0 or type(clip.final) is not bool
                or type(clip.pre) is not int or clip.pre < 0
                or type(clip.nominal) is not int or clip.nominal <= 0):
            raise ValueError('invalid episode journal')
        if not clip.slot and clip.start in continuations:
            clip.continuation = True
        if (not all(type(v) in (int, float) and math.isfinite(v) for v in (clip.start, clip.end))
                or clip.end < clip.start or type(clip.continuation) is not bool):
            raise ValueError("invalid journal timestamps")
        if not clip.slot:
            clip.interrupted = clip.start in interrupted
        return clip

    unqualified = saved.get("unqualified", [])
    if not isinstance(unqualified, list) or not all(type(t) in (int, float) for t in unqualified):
        raise ValueError("invalid journal qualification")
    pending = [recover(item) for item in saved.get("pending", [])
               if item["start"] not in unqualified or item.get("slot")]
    if saved.get("active") is not None and saved["active"]["start"] not in unqualified:
        recovered = recover(saved["active"])
        if recovered.detections is None or now >= recovered.start:
            recovered.end = max(recovered.start, min(recovered.end, now))
        recovered.interrupted = recovered.final = True
        pending.append(recovered)
    for clip in pending:
        retry = saved.get("retries", {}).get(str(event_id(clip)))
        if isinstance(retry, list) and len(retry) == 2 and type(retry[0]) is int and retry[0] >= 0:
            when = retry[1]
            if type(when) in (float, int) and math.isfinite(when):
                retries[event_id(clip)] = (retry[0], min(now + 30, when))
    return pending, retries


def snapshot(event, pending, staged, retries):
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
    return payload
