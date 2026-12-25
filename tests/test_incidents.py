import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.db import Database
from akealens.integrity import RecordingIntegrity
from akealens.incidents import summarize


class IncidentReport(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.db.migrate()
        self.addCleanup(self.db._conn.close)
        self.monitor = RecordingIntegrity({'db':self.db}, lambda: 115)
        self.period = self.db._run("""INSERT INTO integrity_periods(started,observed,ended,camera,kind,media_resumed)
            VALUES(101,101,105,1,'shutdown',108)""").lastrowid

    def add(self, episode, state, camera=1, count=1, planned=False):
        w = self.db._run("""INSERT INTO detection_windows(camera,start,end,active,last_at,segment,status,
            availability,epoch,episode,interruption,evidence)
            VALUES(?,100,110,'[]',109,2,?,'present',1,?,?,?)""",
            (camera,state,episode,self.period if planned else None,json.dumps(dict(gaps=[[102,105]])))).lastrowid
        self.db._conn.executemany("""INSERT INTO detection_events(camera,received,topic,event_type,state,
            kind,policy,window,epoch,derived) VALUES(?,103,'','IsMotion',1,'motion','{}',?,1,1)""",[(camera,w)]*count)
        self.db._conn.commit()

    def test_complete_period_not_first_thirty_receipts(self):
        for i in range(498):
            self.add(i,'covered' if i<491 else 'partial' if i<496 else 'pending',
                     count=65 if i==495 else 1,planned=True)
        result = self.monitor.report(0,1,0,True)
        self.assertEqual([result['episodes'][k] for k in ('covered','missing','partial','unknown','pending')],
                         [491,0,5,0,2])
        self.assertTrue(result['planned'])
        self.assertEqual(len(result['cards']),7)
        card = next(c for c in result['cards'] if c['n']==65)
        self.assertEqual(len(card['receipts']),64)
        self.assertEqual(card['seconds'],3)
        extra = self.monitor.report(0,1,0,True,card['ref'],64)
        self.assertEqual(len(next(c for c in extra['cards'] if c['n']==65)['receipts']),1)
        self.add(495,'partial',camera=2)
        for n in range(32):
            self.add(510+n,'partial',planned=True)
        mixed = self.monitor.report(0,1,0,True)
        self.assertTrue(mixed['more'])
        self.assertFalse(mixed['planned'])
        self.assertEqual(mixed['episodes']['partial'],38)
        self.assertTrue(self.monitor.report(1,1,0,True)['planned'])

    def test_overview_threshold_and_original_evidence(self):
        def check():
            return self.monitor.report(0,1,0,True,overview=True)
        for idx,gaps in enumerate(([[101,101.7],[105,105.999]],[[101,101.003]],[])):
            self.add(idx,'partial' if gaps else 'unknown')
            self.db._run("""UPDATE detection_windows SET evidence=?,reason=? WHERE episode=?""",
                (json.dumps(dict(gaps=gaps,covered=[[100,101]],uncertain_joins=[[103,103.01]])),
                 'video_gap' if gaps else 'join_timing',idx))
        self.add(4,'pending')
        self.assertEqual(check()['cards'],[])
        self.assertEqual(check()['episodes']['covered'],3)
        self.assertEqual(check()['episodes']['pending'],1)
        self.assertEqual(self.monitor.report(0,1,0,False)['episodes']['partial'],2)
        self.add(5,'partial')
        self.db._run("UPDATE detection_windows SET evidence=? WHERE episode=5",
                     (json.dumps(dict(gaps=[[102,103],[104,104.7]],covered=[[100,102]])),))
        report = check()
        self.assertEqual(len(report['cards']),1)
        self.assertEqual(report['cards'][0]['seconds'],1)
        self.add(6,'missing')
        self.assertEqual(check()['episodes']['missing'],1)

    def test_split_window_does_not_hide_contiguous_loss(self):
        for a,b in ((102,102.5),(102.5,103)):
            self.add(41,'partial')
            self.db._run("UPDATE detection_windows SET evidence=? WHERE id=(SELECT max(id) FROM detection_windows)",
                         (json.dumps(dict(gaps=[[a,b]],covered=[[100,101]])),))
        report = self.monitor.report(1,1,0,True,overview=True)
        self.assertEqual(report['cards'][0]['seconds'],1)

    def test_gap_union_unknown_and_partial_context(self):
        def row(a,b):
            return dict(start=100,end=110,status='partial',evidence=json.dumps(dict(gaps=[[a,b]])),
                        availability='present',kind='shutdown',started=101,resumed=108)
        info = summarize([row(102,105),row(104,107),row(104,107)])
        self.assertEqual(info['seconds'],5)
        self.assertTrue(info['planned'])
        self.assertFalse(summarize([row(102,109)])['planned'])
        self.assertEqual(summarize([row(102,105),row(106,109)])['seconds'],6)
        self.assertTrue(summarize([row(102,105),row(106,106)])['subtotal'])
        self.assertFalse(summarize([dict(row(102,105),availability='removed')])['loss'])
        uncertain = summarize([row(105,None)])
        self.assertEqual(uncertain['incomplete_ranges'],[(105,None)])
        self.assertFalse(uncertain['spans'])
        self.assertTrue(summarize([],True)['loss'])
