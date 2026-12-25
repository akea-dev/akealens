"""Read-only episode reporting. Never derive a verifier verdict from stream telemetry."""
import json
from .integrity_alerts import PROBLEMS, digest


def summarize(windows, missing_point=False):
    spans, links, states, incomplete = [], set(), set(), False
    removed = bounds_unknown = False
    incomplete_ranges = []
    for w in windows:
        if w['availability'] in ('removed', 'camera_removed'):
            removed = True
            continue
        state = w['status']
        states.add(state)
        data = json.loads(w['evidence'] or '{}')
        if w['availability'] == 'present':
            links.update(map(tuple, data.get('recordings', [])))
        if state not in ('partial', 'missing'):
            incomplete |= state in ('unknown', 'pending')
            continue
        found = False
        if data.get('absence_known', True) and w['availability'] == 'present':
            for a, b in data.get('gaps', ()):
                if a is None or b is None:
                    bounds_unknown = incomplete = True
                    incomplete_ranges.append((a,b))
                    continue
                a, b = max(a, w['start']), min(b, w['end'])
                if b <= a:
                    continue
                found = True
                kind = w['kind']
                if not (kind in ('shutdown', 'reconfigure') and w['started'] <= a
                        and w['resumed'] is not None and b <= w['resumed']):
                    kind = None
                spans.append((a, b, kind))
        bounds_unknown |= not found
        incomplete |= not found
    merged = []
    for a, b, kind in sorted(spans, key=lambda x: x[:2]):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(b, merged[-1][1])
            if kind != merged[-1][2]:
                merged[-1][2] = None
        else:
            merged.append([a, b, kind])
    loss = bool(states & {'partial','missing'}) or missing_point
    verdict = ('partial' if 'partial' in states or {'missing','covered'} <= states else
               'missing' if 'missing' in states else 'unknown' if 'unknown' in states else
               'pending' if 'pending' in states else 'covered' if 'covered' in states else
               'removed' if removed else 'ignored')
    return dict(spans=merged, bounds_unknown=bounds_unknown, incomplete_ranges=incomplete_ranges,
                unresolved=states & {'pending','unknown'}, seconds=sum(b-a for a,b,_ in merged), subtotal=incomplete,
                loss=loss, planned=bool(merged) and not incomplete and all(k for _,_,k in merged),
                verdict=verdict, links=sorted(links), removed=removed)


def merge_overlaps(groups, windows, focus):
    """Join episodes only where verified gaps actually overlap, before pagination."""
    parents = list(range(len(groups)))

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    spans = []
    for i, g in enumerate(groups):
        for w in g['windows']:
            if w in windows:
                spans.extend((g['camera'], a, b, i) for a,b,_ in summarize([windows[w]])['spans'])
    last = None
    for camera, a, b, i in sorted(spans):
        if last and camera == last[0] and a < last[1]:
            parents[root(i)] = root(last[2])
            b = max(last[1], b)
        last = camera, b, i

    merged = {}
    for i, g in enumerate(groups):
        parent = root(i)
        if parent not in merged:
            merged[parent] = g
            g['aliases'] = []
            continue
        target = merged[parent]
        target['aliases'].append(g['ref'])
        target['windows'].update(g['windows'])
        target['alerts'].update(g['alerts'])
        target['n'] += g['n']
        target['ids'].extend(g['ids'])
        target['first'] = min(target['first'], g['first'])
        for key in ('instant','unexplained_point','recovered','loss_candidate'):
            target[key] |= g[key]
    for g in merged.values():
        if focus in g['aliases']:
            g['aliases'].remove(focus)
            g['aliases'].append(g['ref'])
            g['ref'] = focus
    return list(merged.values())


def page(db, joined, where, params, status, point_status, anomalies, offset, focus, skip,
         overdue, overview, totals, cameras, points, alerts=None):
    """Read each point verdict once. Release the shared DB lock between batches."""
    groups = {}
    missing = planned = removed = legacy = 0
    cursor, args = '', ()
    while True:
        batch = db._all(f"""SELECT e.id,e.camera,e.received,e.epoch,e.window,w.episode,
            w.availability,w.recovered,{status} AS status,
            CASE WHEN e.point=1 THEN {point_status} END AS point_status,
            p.kind IN ('shutdown','reconfigure') AND e.received BETWEEN p.started AND p.media_resumed AS planned
            {joined} LEFT JOIN integrity_periods p ON p.id=w.interruption AND p.camera=e.camera
            {where} {cursor} ORDER BY e.received DESC,e.id DESC LIMIT 512""", (*params,*args))
        for row in batch:
            if alerts:
                alerts.project(row)
            cid, state, point = row['camera'], row['status'], row['point_status']
            totals[state] += 1
            cameras[cid][state] += 1
            if point:
                points[point] += 1
            legacy += row['epoch'] is None
            removed += row['availability'] in ('removed','camera_removed')
            instant = point == 'missing' and row['availability'] == 'present'
            if instant:
                missing += 1
                planned += bool(row['planned'])
            win = row['window']
            key = (cid, row['epoch'], ('episode', row['episode']) if row['epoch'] is not None
                   and row['episode'] is not None else ('window', win) if win else ('event', row['id']))
            if key not in groups:
                groups[key] = dict(camera=cid, first=row['received'], latest=row['received'],
                                   ref=row['id'], ids=[], n=0, loss_candidate=False, windows=set(), alerts=set(), issue=False, instant=False,
                                   unexplained_point=False, recovered=False, verdict=state)
            g = groups[key]
            g['n'] += 1
            if focus or not overview:
                g['ids'].append((row['received'],row['id']))
            g['ref'] = min(g['ref'], row['id'])
            g['first'] = row['received']
            g['issue'] |= state in PROBLEMS or (not overview and state == 'pending')
            if alerts and state in PROBLEMS and row['availability'] not in ('removed','camera_removed'):
                signature = alerts.signatures.get(win) or digest(['receipt',row['id'],state])
                g['alerts'].add(signature)
            g['loss_candidate'] |= state in ('partial','missing')
            g['instant'] |= instant
            g['unexplained_point'] |= instant and not row['planned']
            g['recovered'] |= row['recovered'] is not None
            if win:
                g['windows'].add(win)
        if len(batch) < 512:
            break
        cursor = 'AND (e.received,e.id)<(?,?)'
        args = batch[-1]['received'], batch[-1]['id']

    selected = [g for g in groups.values() if not anomalies or g['issue'] or g['instant']
                or not overview and g['recovered']]
    selected.sort(key=lambda g:(g['latest'],g['ref']), reverse=True)
    windows = {}

    def load(groups):
        ids = list({w for g in groups for w in g['windows'] if w not in windows})
        for i in range(0,len(ids),256):
            chunk = ids[i:i+256]
            for w in db._all(f"""SELECT w.id,w.start,w.end,w.availability,w.evidence,
                    CASE WHEN {overdue} THEN 'unknown' ELSE w.status END AS status,
                    p.kind,p.started,p.media_resumed AS resumed
                    FROM detection_windows w LEFT JOIN integrity_periods p ON p.id=w.interruption AND p.camera=w.camera
                    WHERE w.id IN ({','.join('?' for _ in chunk)})""",chunk):
                if alerts:
                    alerts.window(w)
                windows[w['id']] = w

    if overview:
        load(g for g in selected if g['loss_candidate'])
        selected = merge_overlaps(selected, windows, focus)
        filtered = []
        for g in selected:
            if g['loss_candidate']:
                g.update(summarize([windows[w] for w in g['windows'] if w in windows],g['instant']))
                if g['unexplained_point']:
                    g['planned'] = False
            active = alerts.classify(g)
            if active or not anomalies:
                filtered.append(g)
        selected = filtered
    if overview and focus:
        for index, g in enumerate(selected):
            if g['ref'] == focus:
                offset = index // 30 * 30
                break
    visible = selected[offset:offset+30]
    load(visible)
    rows = []
    for g in visible:
        if g['windows']:
            g.update(summarize([windows[w] for w in g['windows'] if w in windows],g['instant']))
        if g['unexplained_point']:
            g['planned'] = False
        start = skip if focus == g['ref'] else 0
        g.update(receipts=[], skip=start)
        if overview and focus != g['ref']:
            continue
        chunk = [ident for _,ident in sorted(g['ids'],reverse=True)[start:start+64]]
        if chunk:
            g['receipts'] = db._all(f"""SELECT e.id,e.camera,e.received,e.topic,e.event_type,e.state,
                e.kind,e.policy,e.window,e.reason,w.episode,e.epoch,e.derived,
                CASE WHEN e.point=1 THEN {point_status} END AS point_status,
                {status} AS status,w.start,w.end,w.availability,w.evidence,w.checked,w.recovered,
                CASE WHEN {overdue} THEN 'verification' ELSE w.reason END AS result,
                w.end_reason,w.last_verdict,w.interruption
                {joined}{where} AND e.id IN ({','.join('?' for _ in chunk)})
                ORDER BY e.received DESC,e.id DESC""", (*params,*chunk))
            if alerts:
                for receipt in g['receipts']:
                    alerts.project(receipt)
            rows.extend(g['receipts'])
    rows.sort(key=lambda r:(r['received'],r['id']), reverse=True)
    return offset, visible, rows, len(selected)>offset+30, legacy, removed, dict(n=missing, planned=planned)


def lifecycle(periods):
    groups = [[p] for p in periods if not p.get('camera')]
    for p in periods:
        if not p.get('camera'):
            continue
        parent = next((g for g in groups if g[0].get('camera') is None
                       and p['kind'] == g[0]['kind'] == 'shutdown'
                       and p['started'] <= (g[0]['ended'] or g[0]['started'])
                       and (p.get('media_resumed') or p['ended'] or p['started']) >= g[0]['started']), None)
        if parent:
            parent.append(p)
        else:
            groups.append([p])
    return sorted(groups, key=lambda g:g[0]['started'], reverse=True)
