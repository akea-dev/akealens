"""Display policy only. Keep original verdicts, intervals and receipt evidence intact."""
from collections import defaultdict
import hashlib
import json


MINIMUM_LOSS = 1.0
PROBLEMS = ('partial', 'missing', 'unknown')


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(',', ':')).encode()).hexdigest()


def significant(intervals):
    """Count a continuous absence once, never add up disjoint short gaps."""
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    return [pair for pair in merged if pair[1]-pair[0] >= MINIMUM_LOSS]


class Alerts:
    def __init__(self, db, since, camera, overdue):
        self.seen = {r['signature']:r['acknowledged'] for r in db._all(
            'SELECT signature,acknowledged FROM integrity_acknowledgements')}
        self.adjusted = {}
        self.signatures = {}
        self.open = set()
        self.count = self.acknowledged = 0
        self.loss = self.unknown = False
        self.planned = True
        episodes = defaultdict(set)
        candidates = defaultdict(list)
        last = 0
        while True:
            rows = db._all(f"""SELECT id,camera,epoch,episode,availability,reason,recovered,
                CASE WHEN {overdue} THEN 'unknown' ELSE status END AS status,
                CASE WHEN status IN ('partial','missing') OR reason='join_timing'
                    THEN evidence END AS evidence FROM detection_windows w
                WHERE id>? AND end>=? AND (?=0 OR camera=?) ORDER BY id LIMIT 256""",
                (last,since,camera,camera))
            for w in rows:
                last = w['id']
                key = (w['camera'],w['epoch'],w['episode'] if w['episode'] is not None else -last)
                states = episodes[key]
                state = w['status']
                if w['availability'] in ('removed','camera_removed'):
                    continue
                if state not in PROBLEMS:
                    states.add(state)
                    continue
                data = json.loads(w['evidence'] or '{}')
                gaps = data.get('gaps', [])
                if w['availability']=='present' and data.get('covered'):
                    if state=='unknown' and w['reason']=='join_timing' and not gaps and data.get('uncertain_joins'):
                        self.adjusted[last] = []
                        states.add('covered')
                        continue
                    if state=='partial' and gaps and data.get('absence_known',True) and all(
                            a is not None and b is not None and b>a for a,b in gaps):
                        candidates[key].append((last,gaps,w['recovered']))
                        continue
                states.add(state)
                self.signatures[last] = digest(['window',last,state,w['reason'],w['recovered'],gaps])
            if len(rows)<256:
                break
        for key, parts in candidates.items():
            spans = significant(pair for _,gaps,_ in parts for pair in gaps)
            for wid,gaps,recovered in parts:
                kept = [[a,b] for a,b in gaps if any(x<=a and b<=y for x,y in spans)]
                self.adjusted[wid] = kept
                episodes[key].add('partial' if kept else 'covered')
                if kept:
                    self.signatures[wid] = digest(['window',wid,'partial',recovered,kept])
        self.episodes = defaultdict(int)
        for (_,epoch,_),states in episodes.items():
            if epoch is None or not states:
                continue
            if {'missing','covered'} <= states:
                states.add('partial')
            verdict = next(s for s in (*PROBLEMS,'pending','covered','ignored') if s in states)
            self.episodes[verdict] += 1

    def project(self, row):
        gaps = self.adjusted.get(row['window'])
        if gaps is None or row['status'] not in ('partial','unknown'):
            return
        if not gaps:
            row['status'] = 'covered'
        if row['point_status'] in ('unknown','missing') and not any(a<=row['received']<=b for a,b in gaps):
            row['point_status'] = 'ignored'

    def window(self, w):
        gaps = self.adjusted.get(w['id'])
        if gaps is not None:
            w['status'] = 'partial' if gaps else 'covered'
            w['evidence'] = json.dumps(dict(json.loads(w['evidence']), gaps=gaps))

    def classify(self, group):
        keys = group['alerts']
        if not keys:
            return False
        pending = keys - self.seen.keys()
        if not pending:
            group['acknowledged'] = max(self.seen[k] for k in keys)
            self.acknowledged += 1
            return False
        group['ack_keys'] = sorted(pending)
        group['ack_token'] = digest(group['ack_keys'])
        self.open.update(pending)
        self.count += 1
        if group['loss_candidate']:
            self.loss = True
            self.planned &= group.get('planned',False)
        else:
            self.unknown = True
        return True
