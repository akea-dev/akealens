"""External pulses share the ordinary recording policy, spool and media metadata."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
import queue
import shutil
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.config import Settings
from akealens.db import Database
from akealens.ha_monitor import monitor, set_mode, trigger
from akealens.runtime_settings import RuntimeSettings
from akealens.supervisor import _signature
from akealens_motion import EXTERNAL_TRIGGER, event_segments, save_pending
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from event_receipt import Receipt
from recording_activity import RecordingActivity
from recording_fixture import recording_segments
from test_recording_integrity import run_controller
from timeline_metadata import read_metadata


class MonitorTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        db = self.db = Database(self.root / 'tapo.db')
        self.addCleanup(db.close)
        db.migrate()
        cid = self.cid = db.add_camera(0, 'Front', 'example.test', 554, 2020, 'stream1', 'u', 'p')
        db.set_camera_status(cid, enabled=1)
        self.activity = RecordingActivity('Front')
        self.ctx = CameraContext('Front', 'example.test', data_dir=self.root, pre=2, post=5,
                                 segment=2, motion_ingress=threading.Lock(), recording_activity=self.activity,
                                 storage=LocalStorage(self.root / 'archive', 'Tapo'))
        self.ctx.ensure_dirs()
        now = time.time()
        self.worker = SimpleNamespace(alive=True, ctx=self.ctx, events=queue.Queue(), video_at=now,
                                      archive_at=now, recorder=('recording', now), stop_event=threading.Event())
        entry = dict(worker=self.worker, signature=_signature(db.camera_by_id(cid)))
        self.supervisor = SimpleNamespace(running={cid: entry}, lock=threading.Lock(), stopping={},
                                          local_state=dict(disk_low=False), _stop=threading.Event())
        self.state = dict(db=db, supervisor=self.supervisor, health=SimpleNamespace(current={'checks': {}}),
                          settings=RuntimeSettings(Settings(data_dir=self.root), {}))
        self.at = int(now) - 15

    def pulse(self, offset, label='Door'):
        now = self.at + offset
        with mock.patch('akealens.ha_monitor.Receipt.now', return_value=Receipt(now, now)):
            self.worker.video_at = now
            self.assertTrue(trigger(self.state, self.cid, label))

    def notify(self, offset, name, value, op='changed'):
        at = self.at + offset
        self.worker.events.put((Receipt(at, at), name, value, '', op))

    def run_events(self, *, actual=False, **opts):
        clips, reports = [], []
        ctx = replace(self.ctx, motion_ingress=None, **opts)
        now = self.at + 40
        run_controller(ctx, self.worker.events, Receipt(now, now), lambda *a: reports.append(a),
                       archive=None if actual else lambda c, e: clips.append(e))
        return clips, reports

    def test_mode_and_command_guards(self):
        for label in ('', '\t', '1'*65, False):
            self.assertRaises(ValueError, trigger, self.state, self.cid, label)
        with self.assertRaises(ValueError):
            set_mode(self.state, self.cid, 'invalid')
        self.db.save_recording_options(self.cid, dict(motion_pre_seconds=33))
        self.assertTrue(set_mode(self.state, self.cid, 'continuous'))
        self.assertEqual(monitor(self.state, [self.cid])['cameras'][0]['mode'], 'continuous')
        self.assertTrue(set_mode(self.state, self.cid, 'motion'))
        self.assertEqual(self.db.recording_options(self.cid)['motion_pre_seconds'], 33)
        self.state['settings'].save({'motion_events': 'Continuous'})
        self.assertFalse(set_mode(self.state, self.cid, 'motion'))
        self.worker.video_at -= 30
        self.assertFalse(trigger(self.state, self.cid, 'Door'))
        self.worker.video_at = time.time()
        self.supervisor.stopping[self.cid] = object()
        self.assertFalse(trigger(self.state, self.cid, 'Door'))
        self.supervisor.stopping.clear()
        self.db.set_camera_status(self.cid, enabled=0)
        self.assertFalse(trigger(self.state, self.cid, 'Door'))
        self.assertTrue(self.worker.events.empty())

    def test_motion_overlaps_and_extends_external(self):
        self.pulse(0)
        self.notify(3, 'ismotion', True)
        self.pulse(4, 'Bell')
        self.notify(9, 'ismotion', False)
        self.pulse(13)
        self.pulse(16)
        clips, reports = self.run_events()
        self.assertEqual([detail.wall for name, detail in reports if name == 'motion'], [self.at + 3])
        self.assertEqual([(e.start-self.at, e.end-self.at, e.pre) for e in clips], [(0, 21, 2)])
        self.assertEqual([label for _, label in clips[0].triggers], ['Door', 'Bell', 'Door', 'Door'])
        self.assertEqual(self.activity.signals, (False, False, self.at+3, 0))

    def test_zero_roll_includes_boundary_segment(self):
        self.pulse(0)
        clips, _ = self.run_events(pre=0, post=0)
        segments = [(self.at, self.root / 'sample.mp4')]
        self.assertEqual(event_segments(self.ctx, clips[0], available=segments), segments)

    def test_person_only_and_continuous(self):
        self.notify(0, 'ismotion', True)
        self.pulse(1)
        self.notify(3, 'ismotion', False)
        clips, _ = self.run_events(motion_events=frozenset({'ispeople'}))
        self.assertEqual([(e.start-self.at, e.end-self.at) for e in clips], [(0, 8)])
        self.pulse(5)
        self.pulse(7)
        clips, reports = self.run_events(motion_events=frozenset({'continuous'}), rotation_default=10)
        self.assertEqual(clips[0].detections, [])
        self.assertEqual(clips[0].triggers, [[self.at+5, 'Door'], [self.at+7, 'Door']])
        self.assertFalse(any(name == 'motion' for name, _ in reports))

    def test_signal_pulses_independent_of_saving_and_acknowledged_loss(self):
        self.notify(0, 'ismotion', True, 'initialized')
        self.notify(1, 'ismotion', False)
        self.notify(3, 'ispeople', True)
        self.notify(4, 'ispeople', False)
        clips, _ = self.run_events(motion_events=frozenset({'ispeople'}))
        self.assertFalse(clips)
        integrity = self.state['integrity'] = mock.Mock(enabled=True)
        integrity.report.return_value = {'confirmed': True}
        result = monitor(self.state, [self.cid, self.cid, 999])
        integrity.report.assert_called_once_with(self.cid, 1, 0, True, overview=True)
        self.assertTrue(result['recording_loss'])
        self.assertEqual(len(result['cameras']), 1)
        camera = result['cameras'][0]
        self.assertTrue(camera['recorder_ok'])
        self.assertEqual(camera['motion_at'], 0)
        self.assertEqual(camera['person_at'], self.at + 3)
        self.assertFalse(camera['person'])
        self.supervisor.local_state['disk_low'] = True
        self.assertTrue(monitor(self.state, [self.cid])['storage_issue'])
        self.assertEqual(integrity.report.call_count, 1)

    def test_real_clip_and_archive_identity(self):
        _, files = recording_segments(self.root, duration=6)
        for offset in range(-4, 10, 2):
            name = datetime.fromtimestamp(self.at + offset, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            shutil.copyfile(files[0], self.ctx.buffer_dir / name)
        self.pulse(0, 'Doorbell')
        self.assertIs(self.worker.events.queue[0][1], EXTERNAL_TRIGGER)
        _, reports = self.run_events(actual=True)
        self.assertFalse(any(name == 'motion' for name, _ in reports))
        self.assertTrue(save_pending(self.ctx))
        path, = (self.root / 'archive').glob('*/*.mp4')
        info = read_metadata(path)
        self.assertEqual(info['triggers'], [[self.at, 'Doorbell']])
        self.assertEqual(info['requested_end'], self.at + 5)
        self.assertLessEqual(info['start'], self.at - 2)
        result = monitor(self.state, [self.cid])['cameras'][0]
        self.assertEqual(result['latest']['name'], path.name)
        self.assertEqual(result['latest']['label'], 'Doorbell')
        path.unlink()
        self.assertIsNone(monitor(self.state, [self.cid])['cameras'][0]['latest'])
