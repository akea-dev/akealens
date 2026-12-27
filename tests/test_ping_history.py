from contextlib import closing
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "source"))
from akealens.config import Settings
from akealens.ping_history import PingHistory, echo


class HistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.monitor = PingHistory(Settings(data_dir=Path(directory.name), ping_history=True))

    def test_full_partial_missing_unavailable_and_retention(self):
        m = self.monitor
        for cid, samples in enumerate([[5,7],[None, False, 10, 20],[False, False],[None]],1):
            for i, value in enumerate(samples):
                m.record(cid,120+i*5,value)
        m.save(240)
        self.assertEqual(m.status[4][0],'ping_unavailable')
        self.assertEqual(m.read(4,120,240),[])
        for cid, expected in enumerate([(2,2,6),(3,2,15),(2,0,None)],1):
            row, = m.read(cid,120,240)
            self.assertEqual(tuple(row)[2:],expected)
        m.save(86400+240)
        self.assertFalse(m.read(1,120,240))
        with patch('socket.socket',side_effect=PermissionError):
            self.assertIsNone(echo('127.0.0.1'))

    def test_only_overlapping_usable_history_adds_context(self):
        m = self.monitor
        for cid in (1,2):
            for sample in (False,False):
                m.record(cid,120,sample)
        m.record(1,120,5)
        m.record(1,240,False)
        m.save(360)
        cards = [dict(camera=cid, spans=[[start,start+5,None]], verdict='partial')
                 for cid,start in ((1,125),(2,125),(1,240),(1,115))]
        with patch('akealens.ping_history.time.time',return_value=360):
            m.context(cards)
        self.assertEqual([c.get('ping_at') for c in cards],[120,None,None,None])
        self.assertTrue(all(c['verdict']=='partial' for c in cards))

    def test_busy_discards_batch_without_blocking_main_database(self):
        m = self.monitor
        m.record(1,120,2)
        m.save(240)
        with closing(sqlite3.connect(m.path)) as db:
            db.execute('BEGIN EXCLUSIVE')
            for at in range(240,2400,120):
                m.record(1,at,False)
                m.save(at+120)
                self.assertFalse(m.samples)
            self.assertFalse(m.storage_ok)
        self.assertEqual(len(m.read(1,0,2400)),1)

    def test_loss_does_not_control_the_worker(self):
        stop = threading.Event()
        worker = SimpleNamespace(ctx=SimpleNamespace(host='192.0.2.1'), stop_event=threading.Event(),
                                 alive=True, recorder=('recording', 1))
        supervisor = SimpleNamespace(running={1:dict(worker=worker)},_stop=stop)
        with patch('akealens.ping_history.echo', return_value=False) as probe:
            def finish_cycle(delay):
                if delay > 1:
                    stop.set()
                return stop.is_set()

            with patch.object(stop,'wait',side_effect=finish_cycle):
                self.monitor.run(supervisor)
            probe.assert_called_once_with(worker.ctx.host)
        self.assertFalse(worker.stop_event.is_set())
        self.assertEqual(worker.recorder, ('recording',1))
