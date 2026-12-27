"""Distinguish provable short muxer tails from uncertain joins and real gaps."""
import math
import re

from coverage_map import TICK


def correct_tails(segments, clocks, profiles):
    """Recover one truncated sample only on a stable grid within a single run.

    FFmpeg may assign the nominal encoder duration to the last picture.
    Require every preceding interval to equal the maximum and the next
    measured start to land exactly one such period after the last PTS.
    Never infer across discontinuities, reordered video or an unknown end.
    """
    if len(segments) != len(profiles) or len(clocks) != len(profiles):
        return
    for i, profile in enumerate(profiles[:-1]):
        left, right = clocks[i:i+2]
        if not edge(left, profile, False) or not edge(right, profiles[i+1], True):
            continue
        if left[2:4] != right[2:4] or right[4] != left[4]+1:
            continue
        period = profile.longest
        short = period-profile.last_sample
        start, length = segments[i]
        gap = right[0] - (start+length)
        if (TICK < short < period <= 0.2 and abs(gap-short) < 0.00001
                and abs(left[1]-(start+length)) < 0.00001
                and abs(period*(profile.samples-1)+profile.last_sample-length) < 0.000001):
            segments[i][1] = length+short


def edge(clock, profile, first):
    # Decode order is unsafe for B-frame boundaries. No extrapolation for
    # holes, tiny samples or non-fragmented recordings without frame counts.
    if (not clock or len(clock) != 5 or not profile or len(profile.intervals) != 1
            or not profile.first_sample or not profile.last_sample or (profile.samples or 0) < 8):
        return None
    period = (profile.duration-profile.first_sample-profile.last_sample)/(profile.samples-2)
    if not 0 < period <= 1 or profile.longest > 3*period:
        return None
    return [clock[3], clock[4], clock[0 if first else 1], period,
            profile.first_sample if first else profile.last_sample]


def valid_edge(row):
    return (isinstance(row, list) and len(row) == 5 and isinstance(row[0], str)
            and re.fullmatch('[0-9a-f]{16}', row[0]) and type(row[1]) is int and row[1] > 0
            and all(type(x) in (float, int) and math.isfinite(x) for x in row[2:])
            and 0 < row[3] <= 1 and 0 < row[4] <= 3*row[3])


def ambiguous(left, right, end, start):
    if not left or not right or left[0] != right[0] or left[1]+1 != right[1]:
        return False
    gap = start-end
    cadence = min(left[3], right[3])
    if gap <= TICK or abs(left[3]-right[3]) > cadence*.1 or abs(right[2]-start) > TICK:
        return False
    # A short final or initial sample may compensate for a late boundary.
    # A whole missing frame on a stable grid has no such compensation.
    credit = max(0., left[3]-left[4], right[3]-right[4])
    # Some muxers report the next segment start as the previous CSV end.
    # That alone cannot explain a whole missing frame on an unchanged grid.
    # Keep jitter and compensating short samples eligible for uncertainty.
    if (abs(gap-cadence) <= TICK and abs(left[3]-right[3]) <= TICK
            and abs(left[4]-left[3]) <= TICK and abs(right[4]-right[3]) <= TICK):
        return False
    mux_gap = start-left[2]
    return (gap <= cadence+credit and
            (abs(mux_gap) <= TICK or
             abs(mux_gap-gap) <= TICK and gap-credit < cadence-TICK))


def annotate(meta, clocks, profiles, diagnostics=None):
    if not profiles or len(clocks) != len(profiles):
        return
    uncertain = []
    index = 0
    prev = None
    for clock, profile in zip(clocks, profiles):
        head = edge(clock, profile, True)
        if not index and head:
            meta['head_clock'] = head
        if index and prev and head:
            end = sum(meta['segments'][index-1])
            start = meta['segments'][index][0]
            uncertain_join = ambiguous(prev, head, end, start)
            if uncertain_join:
                uncertain.append(index)
            if start-end > TICK and diagnostics and diagnostics.extended():
                diagnostics.evidence('join', start, start-end, start-prev[2],
                                     prev[3:], head[3:], uncertain_join)
        prev = edge(clock, profile, False)
        index += len(profile.intervals)
    if prev:
        meta['tail_clock'] = prev
    if uncertain:
        meta['uncertain_joins'] = uncertain


class JoinEvidence:
    """Collect witnesses independently of index scan order, also across rotation."""
    def __init__(self):
        self.bounds = {}
        self.heads = {}
        self.tails = {}

    def add(self, meta):
        segments = meta.get('segments')
        if not segments or not meta.get('clock'):
            return
        for i in meta.get('uncertain_joins', ()):
            self.bounds[segments[i][0]] = sum(segments[i-1])
        if meta.get('interrupted') or not meta.get('episode_id'):
            return
        episode = meta['episode_id']
        key = (episode, meta['part'])
        if meta.get('head_clock'):
            self.heads[key] = (meta['head_clock'], segments[0][0])
        if meta.get('tail_clock') and not meta.get('final'):
            self.tails[episode,meta['part']+1] = (meta['tail_clock'], sum(segments[-1]))

    def intervals(self):
        for key in self.heads.keys() & self.tails.keys():
            prev, end = self.tails[key]
            head, start = self.heads[key]
            if ambiguous(prev, head, end, start):
                self.bounds[start] = end
        return sorted((end,start) for start,end in self.bounds.items() if start > end)


def partition(gaps, uncertain):
    """A larger loss containing a questionable join must still be reported."""
    definite, unresolved = [], []
    i = 0
    for a,b in gaps:
        while i < len(uncertain) and uncertain[i][1] < a:
            i += 1
        if i < len(uncertain) and uncertain[i][0] <= a+TICK and b <= uncertain[i][1]+TICK:
            unresolved.append([a,b])
        else:
            definite.append([a,b])
    return definite, unresolved
