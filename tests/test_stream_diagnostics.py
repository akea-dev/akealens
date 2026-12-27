"""Controlled stage evidence, with the independent audit left untouched."""
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.stream_diagnostics import Stream, collect
from akealens.integrity import RecordingIntegrity
from akealens.db import Database
from test_mp4_coverage import fragment, headers


class DiagnosticTests(unittest.TestCase):
    def test_extended_without_integrity_and_without_duplicate_reads(self):
        import time
        from types import SimpleNamespace
        from akealens.recorder_incidents import Incidents, Trace
        self.monitor.set_enabled(False)
        stream = self.stream
        path = self.root / '20261216_010101Z.mp4'
        path.write_bytes(headers()+fragment(0))
        stream.clocks = {path.name: (10, 12, 'rtp', 'a'*16, 9)}
        m = stream.incidents = Incidents(dict(settings=SimpleNamespace(data_dir=self.root,rec_enabled=True),
            health=SimpleNamespace(current={}), ping_history=SimpleNamespace(enabled=False)))
        m.mode = time.time()+60, ()
        trace = m.traces[1] = Trace()
        now = trace.launched = time.monotonic()
        spool = SimpleNamespace(latest_segment=(path,12,now), diagnostics=stream, completed=4,
                                last_write=now, last_completed=12)
        worker = SimpleNamespace(ctx=SimpleNamespace(segment_spool=spool,segment=2),subscription=['online'])
        supervisor = SimpleNamespace(running={1:dict(worker=worker)})
        m.sample(supervisor, now)
        m.sample(supervisor, now+1)
        events = [m.events.get_nowait() for _ in range(m.events.qsize())]
        rows = [row for _,row in events if row[2]=='video']
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][3][-1]['sequence'],9)
        self.assertEqual(rows[0][3][-1]['clock'],'rtp')
        self.assertFalse(stream.queue)
        self.assertFalse(stream.events)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = Database(self.root / 'app.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.db._run("INSERT INTO application_meta VALUES ('integrity_enabled','1')")
        self.cid = self.db.add_camera(1, 'Lab', '192.168.1.1', 554, 2020, 'stream1', '', '')
        self.monitor = RecordingIntegrity({'db': self.db}, lambda: 100000)
        self.stream = Stream(self.monitor, self.cid, 2)
        self.monitor.streams[self.cid] = self.stream

    def test_request_context_only_near_anomaly(self):
        s = self.stream
        s.media_request = 99984
        s.note('late')
        self.assertEqual(len(s.events), 1)
        s.media_request = 99999
        s.note('restart')
        s.note('delay')
        self.assertEqual([r[0] for r in s.events if r[1] == 'media'], [99999])

    def test_persisted_selection_respects_rotation_and_recovery(self):
        from types import SimpleNamespace
        event = SimpleNamespace(start=10, end=15, pre=2, nominal=2, episode_id='a',
                                continuation=True, interrupted=False)
        s = self.stream
        s.observe('saved', '19700101_000009Z.mp4')
        s.observe('selection', event, [], 2)
        s.observe('saved', '19700101_000011Z.mp4')
        s.observe('selection', event, [Path('19700101_000011Z.mp4')], 2)
        event.interrupted = True
        s.observe('selection', event, [], 2)
        self.assertFalse(s.events)
        event.interrupted = False
        s.observe('selection', event, [], 2)
        self.assertEqual(s.events[-1][1], 'selection')

    def test_progress_reset_recovery_and_bounded_overload(self):
        s = self.stream
        s.observe('start')
        with patch('akealens.stream_diagnostics.time.monotonic', side_effect=[1, 2, 3, 15, 16]):
            for frame in [1, 2, 2, 240, 1]:
                s.observe('frame', frame)
        self.assertEqual([(r[1], r[2]) for r in s.events], [('delay', 13), ('reset', None)])
        s.observe('start')
        self.assertEqual(s.events[-1][1], 'restart')
        for n in range(100):
            s.observe('segment', self.root / f'{n}.mp4')
        self.assertEqual((len(s.queue), s.skipped), (32, 68))
        collect(self.monitor)
        self.assertEqual(s.skipped, 69)
        self.assertFalse(self.db._all('SELECT * FROM detection_events'))
        self.monitor.set_enabled(False)
        s.observe('receipt')
        self.assertFalse(s.events)
        self.assertFalse(s.queue)

    def test_timing_hole_and_assembly_discrepancy_are_separate(self):
        path = self.root / '20261216_010101Z.mp4'
        path.write_bytes(headers()+fragment(0, composition=True)+fragment(7100))
        s = self.stream
        s.observe('segment', path)
        s.inspect()
        self.assertEqual(s.samples, 5)
        self.assertEqual(s.events[0][1], 'hole')
        self.assertAlmostEqual(s.events[0][2], 2.6)
        s.observe('assembly', path, 5)
        s.inspect()
        self.assertEqual(len(s.events), 1)
        s.observe('assembly', path, 7)
        s.inspect()
        self.assertEqual(s.events[-1][1], 'assembly')
        self.assertEqual((s.selected, s.output), (7, 5))
        s.observe('assembly', path, None)
        s.inspect()
        self.assertIsNone(s.output)
        self.assertEqual(s.skipped, 1)

    def test_diagnostics_yield_to_sqlite_and_filter_on_read(self):
        for _ in range(25):
            self.stream.observe('receipt')
            self.stream.observe('persistence')
        self.assertEqual(len(self.stream.events), 2)
        self.db._conn.execute('BEGIN IMMEDIATE')
        try:
            with self.assertRaises(sqlite3.OperationalError):
                collect(self.monitor)
        finally:
            self.db._conn.rollback()
        self.monitor.next_stream_flush = 0
        collect(self.monitor)
        self.assertEqual(len(self.monitor.report(self.cid, 1, 0, True)['stream_rows']), 2)
        self.assertEqual(self.monitor.report(self.cid+1, 1, 0, True)['stream_rows'], [])
        self.assertFalse(self.stream.events)
        self.assertFalse(self.db._all('SELECT * FROM detection_audit_gaps'))
