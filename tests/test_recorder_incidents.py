from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import threading
import json
import sys
import tempfile
import time
import unittest
from io import StringIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.config import Settings
from akealens.runtime_settings import RuntimeSettings
from akealens.ping_history import PingHistory
from akealens.recorder_incidents import Incidents, Trace
from akealens_recorder import classify_error, ffmpeg_cmd, pump_stderr, record_loop
from camera_recovery import Recovery


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())))
        settings = RuntimeSettings(self.settings, {'RECORDER_DIAGNOSTICS':'1'})
        self.manager = Incidents({'settings': settings})
        self.trace = Trace()

    def add(self, t, name, *data):
        self.trace.add((t, time.time(), name, data))

    def test_idle_samples_and_absent_counters_are_distinct(self):
        self.add(0,'launch','initial')
        self.assertNotIn('fps_1s',self.trace.rates(1))
        for n in range(31):
            self.add(n+1,'progress',25*(n+1))
        for window in (1,5,30):
            self.assertEqual(self.trace.rates(31)[f'fps_{window}s'],25)
        self.add(32,'counter_idle',775)
        rates=self.trace.rates(32)
        self.assertEqual(rates['fps_1s'],0)
        self.assertEqual(rates['advance_age_s'],1)
        self.assertEqual(rates['run_range_1s'],(0,25))
        self.assertIsNone(self.trace.rates(34)['fps_1s'])
        self.add(35,'launch','reconnect')
        self.assertEqual(self.trace.rates(36),{})
        self.add(36,'progress',10)
        self.assertIsNone(self.trace.rates(36)['fps_1s'])

    def test_live_ping_default_optout_and_saved_precedence(self):
        self.assertTrue(RuntimeSettings(self.settings, {}).ping_history)
        env = {'PING_HISTORY': '0'}
        settings = RuntimeSettings(self.settings, env)
        history = PingHistory(settings)
        self.assertFalse(history.enabled)
        sig = settings.recording_signature()
        settings.save({'ping_history': True})
        self.assertTrue(history.enabled)
        self.assertTrue(RuntimeSettings(self.settings, env).ping_history)
        history.record(1, 120, 2)
        history.save(240)
        settings.save({'ping_history': False})
        self.assertFalse(history.enabled)
        self.assertEqual(len(history.read(1, 120, 240)), 1)
        self.assertEqual(settings.recording_signature(), sig)

    def test_ping_worker_is_singleton_across_live_toggles(self):
        settings = RuntimeSettings(self.settings, {})
        history = PingHistory(settings)
        worker = SimpleNamespace(recorder=('recording', 1), alive=True, stop_event=threading.Event())
        supervisor = SimpleNamespace(_stop=threading.Event(), running={1: {'worker': worker}})
        with patch('akealens.ping_history.threading.Thread') as thread:
            for enabled in (True, False, True):
                settings.save({'ping_history': enabled})
                history.start(supervisor)
                self.assertEqual(history.enabled, enabled)
            thread.return_value.start.assert_called_once()
        self.assertFalse(worker.stop_event.is_set())
        self.assertEqual(worker.recorder, ('recording', 1))

    def test_partial_snapshot_and_recovery(self):
        m, t = self.manager, self.trace
        self.add(1, 'sample')
        self.add(12, 'launch', 'initial')
        self.add(130, 'exit', 'process_exit', 1)
        self.assertFalse(m.path.exists())
        m.flush(1, t, 130)
        restored = Incidents(m.state).reports(True)
        self.assertEqual(len(restored), 1)
        self.assertFalse(restored[0]['complete'])
        self.assertEqual(restored[0]['events'][0][0], 12)
        self.add(133, 'launch', 'retry')
        self.add(135, 'exit', 'process_exit', 1)
        self.add(270, 'launch', 'retry')
        self.add(271, 'progress', 1)
        self.add(278, 'segment', 1)
        m.flush(1, t, 339)
        row, = m.reports(True)
        self.assertTrue(row['complete'])
        self.assertEqual(row['counts']['launch'], 3)
        self.assertEqual(row['counts']['exit'], 2)
        self.assertEqual(row['events'][-1][3], 'first_segment')
        m.clear()
        self.assertFalse(m.reports())

    def test_disable_during_follow_up(self):
        m, trace = self.manager, self.trace
        now = time.monotonic()
        m.traces[1] = trace
        m.mode = time.time()+3600, (1,)
        self.add(now, 'snapshot')
        m.flush(1, trace, now)
        m.emit(2, 'progress', 42)
        m.configure(False)
        self.assertFalse(m.ready.is_set())
        self.assertFalse(m.progress())
        self.assertTrue(m.events.empty())
        m.configure(True)
        self.assertFalse(m.extended(1))
        self.assertFalse(m.traces)
        m.flush(1, trace, now+61)
        report, = m.reports(True)
        self.assertFalse(report['complete'])

    def test_clear_during_follow_up(self):
        m, trace = self.manager, self.trace
        m.traces[1] = trace
        now = time.monotonic()
        self.add(now, 'snapshot')
        m.flush(1, trace, now)
        self.add(now+3, 'snapshot')
        self.assertEqual(trace.until,now+63)
        self.assertEqual(len(m.reports()),1)
        m.clear()
        m.flush(1, trace, now+64)
        self.assertEqual(m.reports(),[])
        self.assertFalse(m.progress())
        self.add(now+65,'snapshot')
        m.flush(1, trace, now+126)
        row, = m.reports(True)
        self.assertTrue(row['complete'])
        self.assertEqual(len(row['events']),1)

    def test_bounded_queue_and_disk_reserve(self):
        m = self.manager
        for i in range(5000):
            m.emit(1, 'progress', i)
        self.assertGreater(m.errors, 0)
        self.add(1, 'timing', 3.5)
        with patch('shutil.disk_usage', return_value=SimpleNamespace(free=0)):
            m.flush(1, self.trace, 1)
        self.assertFalse(m.path.exists())
        self.assertTrue(self.trace.history)

    def test_no_raw_identifiers_and_expiry(self):
        m = self.manager
        m.mode = time.time()+1, (1,)
        self.assertTrue(m.extended(1))
        self.assertFalse(m.extended(2))
        with patch('time.time', return_value=time.time()+5):
            self.assertFalse(m.extended(1))
        errors = {}
        proc = SimpleNamespace(stderr=['rtsp://user:password@host/stream timed out', 'non-monotonous DTS'])
        pump_stderr(None, proc, errors)
        self.assertEqual(errors, {'timeout': 1, 'timestamps': 1})
        self.add(1, 'exit', 'process_exit', 1, errors)
        m.flush(1, self.trace, 1)
        self.assertNotIn('password', json.dumps(m.reports(True)))

    def test_timestamp_fallback_at_natural_retry(self):
        stop = threading.Event()
        recorder = SimpleNamespace(name='camera-2', rtsp_url=lambda: 'unused',
                                   segment_spool=None, segment_url=None, disk_min_free_gb=1, reserve_bytes=lambda _: 1024**3,
                                   recovery=None)
        first = Mock(stderr=StringIO('non-monotonous DTS'), returncode=1)
        first.poll.return_value = 1
        second = Mock(stderr=StringIO(), returncode=0)
        second.poll.return_value = 0
        waits = []

        def wait(delay):
            waits.append(delay)
            if len(waits) == 2:
                stop.set()

        with patch.dict('os.environ', RECORDER_SOURCE_CLOCK='camera-2'), \
                patch.object(stop, 'wait', side_effect=wait), \
                patch('shutil.disk_usage', return_value=SimpleNamespace(free=2**40)), \
                patch('subprocess.Popen', side_effect=[first, second]) as launch:
            record_loop(recorder, self.settings.data_dir, 5, stop)
        commands = [call.args[0] for call in launch.call_args_list]
        self.assertEqual([cmd[cmd.index('-use_wallclock_as_timestamps')+1] for cmd in commands], ['0','1'])
        self.assertEqual(waits, [10, 20])
        first.terminate.assert_not_called()

    def test_open_port_reports_only_connectivity(self):
        h = Recovery()
        at = [0]
        def wait(delay):
            at[0] += delay
            return False
        stop = Mock(wait=wait, is_set=lambda: False)
        seen = []
        with patch('camera_recovery.time.monotonic', side_effect=lambda: at[0]), \
                patch('camera_recovery.random.uniform', return_value=3), \
                patch('camera_recovery.probe', return_value=True):
            h.wait('rtsp', ('unused', 0), stop, 300, lambda *args: seen.append(args))
        self.assertEqual(at[0], 6)
        self.assertEqual(seen, [('port_probe', True)]*2)

    def test_overlap_and_timed_retention(self):
        m = self.manager
        self.add(10, 'launch', 'initial')
        self.add(20, 'timing', 4)
        self.add(30, 'snapshot')
        m.flush(1, self.trace, 95)
        self.assertEqual(len(m.reports()), 1)
        with patch('time.time', return_value=time.time()+8*86400):
            self.assertFalse(m.reports())

    def test_startup_pts_warning_is_distinct(self):
        self.assertEqual(classify_error('Timestamps are unset in a packet for stream 0'), 'unset_pts')
        self.assertEqual(classify_error('non-monotonous DTS in output stream'), 'timestamps')

    def test_per_camera_clock(self):
        with patch.dict('os.environ', RECORDER_SOURCE_CLOCK='camera-2'):
            for camera, expected in [('camera-1','1'), ('camera-2','0')]:
                ctx = SimpleNamespace(name=camera, rtsp_url=lambda: 'unused')
                command = ffmpeg_cmd(ctx, self.settings.data_dir, 5)
                self.assertEqual(command[command.index('-use_wallclock_as_timestamps')+1], expected)
