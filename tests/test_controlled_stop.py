"""Accelerated deadlines, real worker threads and real fragmented media."""
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.supervisor import Supervisor, _signature
from akealens.storage import Resolved
from akealens.runtime_settings import RuntimeSettings
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from camera_worker import CameraWorker
from recording_buffer import MemoryBudget, SegmentSpool
from recording_fixture import recording_segments
from recording_stop import Drain, StopBudget
from timeline_metadata import read_metadata
from akealens_motion import pending_recordings


def wait_for(test, timeout=6):
    end = time.monotonic()+timeout
    while not test():
        if time.monotonic() > end:
            raise AssertionError("deadline expired")
        time.sleep(.02)


def producer(ctx, folder, segment, stop, *args):
    stop.wait()


class ControlledStop(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = RuntimeSettings(SimpleNamespace(data_dir=self.root,local_root=str(self.root)), {})
        self.memory = MemoryBudget(self.settings, self.root/'ram', lambda _:True,
                                   constraints=lambda: [('linux', 2**31, 2**30)])
        self.enterContext(patch('akealens_recorder.record_loop',producer))
        self.supervisor = Supervisor(Mock(), None, self.settings, worker_factory=Mock())

    def start_camera(self, cid, **options):
        data = self.root/str(cid)
        ctx = CameraContext(str(cid),'localhost',data_dir=data,segment=2,pre=2,post=0,
                            storage=LocalStorage(data/'recordings','Tapo'), **options)
        ctx.ensure_dirs()
        spool = SegmentSpool(ctx, self.memory)
        worker = CameraWorker(replace(ctx, segment_spool=spool), lambda *_:None)
        worker.start(queue.Queue())
        self.supervisor.running[cid] = dict(worker=worker)
        return worker

    def test_idle_does_not_wait_for_grace(self):
        worker = self.start_camera(1)
        began = time.monotonic()
        self.assertTrue(self.supervisor.stop_all())
        self.assertLess(time.monotonic()-began,3)
        self.assertFalse(worker.alive)
        self.assertTrue(worker.drain.durable)
        self.assertTrue(self.supervisor.stop_all())

    def test_quiet_continuous_camera_persists_video_and_drains_promptly(self):
        _, parts = recording_segments(self.root/'fixture', duration=2)
        worker = self.start_camera(1, motion_events=frozenset({'continuous'}))
        self.addCleanup(worker.stop)
        name = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
        worker.ctx.segment_spool.receive(name, [parts[0].read_bytes()])
        wait_for(lambda: name in worker.ctx.segment_spool.durable)
        budget = StopBudget(natural=5, total=9)
        self.assertTrue(self.supervisor.stop_all(budget))
        self.assertLess(time.monotonic()-budget.started, 4)
        self.assertTrue(worker.drain.durable)
        saved = json.loads((worker.ctx.data_dir/'motion-journal.json').read_text())
        clip, = saved['pending']
        self.assertEqual(clip['detections'], [])
        self.assertEqual(clip['pre'], 0)
        self.assertEqual(clip['end'], worker.drain.cutoff)
        self.assertTrue(clip['final'])
        self.assertTrue((worker.ctx.buffer_dir/name).is_file())

    def test_shared_deadline_and_recovery(self):
        _,parts=recording_segments(self.root/'fixture',duration=2,audio=True)
        workers = [self.start_camera(i) for i in (1,2)]
        first = int(time.time())-2
        file = datetime.fromtimestamp(first,timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
        for w in workers:
            w.ctx.segment_spool.receive(file,[parts[0].read_bytes()])
            w.events.put((first,'ismotion',True))
        budget = StopBudget(natural=.6,total=5)
        self.assertTrue(self.supervisor.stop_all(budget))
        self.assertLess(time.monotonic()-budget.started,3)
        self.assertLess(abs(workers[0].drain.cutoff-workers[1].drain.cutoff),.3)
        for w in workers:
            self.assertTrue(w.drain.durable)
            self.assertFalse(w.alive)
            journal = w.ctx.data_dir/'motion-journal.json'
            clip = json.loads(journal.read_text())['pending'][0]
            self.assertEqual(clip['end'],w.drain.cutoff)
            self.assertTrue(clip['final'])
            self.assertEqual(clip['stop_reason'],'shutdown')
            self.assertTrue((w.ctx.buffer_dir/file).is_file())
            published = threading.Event()

            def observe(kind, detail):
                if kind == 'uploaded':
                    published.set()

            restart = CameraWorker(replace(w.ctx, segment_spool=SegmentSpool(w.ctx, self.memory)), observe)
            restart.start(queue.Queue(),archive_interval=.2)
            try:
                # The MP4 is visible before indexing and pending-source cleanup.
                # Wait for the worker instead of starting a second publisher.
                self.assertTrue(published.wait(12), "archive did not finish recovery")
                self.assertEqual(list(pending_recordings(restart.ctx)), [])
                restored, = w.ctx.storage.root.glob('*/*.mp4')
                meta = read_metadata(restored)
                self.assertEqual(meta['episode_id'],clip['episode_id'])
                self.assertTrue(meta['interrupted'])
                self.assertEqual(meta['stop_reason'],'shutdown')
                self.assertTrue(meta['segments'])
            finally:
                restart.stop()

    def test_natural_completion_while_draining(self):
        worker = self.start_camera(1)
        now = time.time()
        worker.events.put((now,'ismotion',True))
        thread = threading.Thread(target=self.supervisor.stop_all,args=(StopBudget(natural=4,total=6),))
        thread.start()
        wait_for(lambda:worker.drain.budget is not None)
        worker.events.put((time.time(),'ismotion',True))
        worker.events.put((time.time(),'ismotion',False))
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(worker.drain.durable)
        data=json.loads((worker.ctx.data_dir/'motion-journal.json').read_text())
        self.assertNotIn('interrupted',data)

    def test_coalesced_change_and_shutdown_preemption(self):
        sup = self.supervisor
        camera = dict(id=1, user_id=0, host='localhost',port=554,onvif_port=2020,
                      stream='stream1',username_enc='u',password_enc='p')
        sup.db.all_enabled_cameras.return_value=[camera]
        worker = self.start_camera(1)
        sup.running[1].update(signature=_signature(camera),storage=Resolved(str(self.root)).signature(),
                              recording=sup._recording_signature())
        worker.events.put((time.time(),'ismotion',True))
        self.settings.save(dict(max_clip_seconds=60))
        sup.sync()
        self.assertFalse(sup.stopping)
        self.settings.save(dict(motion_post_seconds=20,buffer_segment_seconds=5))
        sup.sync()
        original = worker.drain.budget
        self.settings.save(dict(motion_post_seconds=40,buffer_segment_seconds=6))
        sup.sync()
        self.assertIs(worker.drain.budget,original)
        self.assertEqual(sup.configuration_state(),'recorder_pending')
        worker.drain.idle.set()
        self.assertTrue(sup.stop_all())
        sup.sync()
        self.assertFalse(sup.running)
        sup.worker_factory.assert_not_called()

    def test_replacement_uses_latest_snapshot_once(self):
        sup = self.supervisor
        camera = dict(id=1, user_id=0, host='localhost',port=554,onvif_port=2020,
                      stream='stream1',username_enc='u',password_enc='p',enabled=1)
        sup.db.all_enabled_cameras.return_value = [camera]
        sup.db.camera_by_id.return_value = camera
        worker = self.start_camera(1)
        sup.running[1].update(signature=_signature(camera),storage=Resolved(str(self.root)).signature(),
                              recording=sup._recording_signature())
        worker.events.put((time.time(),'ismotion',True))
        for post in (20,40,60):
            self.settings.save(dict(motion_post_seconds=post, disk_min_free_gb=2))
            sup.sync()
            self.assertIs(sup.running[1]['worker'], worker)
            self.assertFalse(sup.stopping)
        for seconds in (5,6,10,5):
            self.settings.save(dict(buffer_segment_seconds=seconds))
            sup.sync()
        self.assertFalse(sup.worker_factory.called)
        worker.events.put((time.time(),'ismotion',False))
        wait_for(lambda: 1 not in sup.running)
        self.assertFalse(worker.alive)
        with patch('akealens.supervisor.safe_context',return_value=replace(worker.ctx,post=60)):
            sup.sync()
            sup.sync()
        self.assertEqual(sup.running[1]['recording'],sup._recording_signature())
        self.assertIsNone(sup.configuration_state())
        sup.worker_factory.assert_called_once()
        sup.worker_factory.return_value.start.assert_called_once()

    def test_audio_change_only_drains_the_affected_recorder(self):
        self.check_audio_drain(system=False)

    def test_audio_default_only_drains_inheriting_recorders(self):
        self.check_audio_drain(system=True)

    def check_audio_drain(self, *, system):
        sup = self.supervisor
        self.addCleanup(sup.stop_all)
        cameras = [dict(id=i, user_id=0, host='localhost', port=554, onvif_port=2020,
                        stream='stream1', username_enc='u', password_enc='p', enabled=1,
                        recording={}) for i in (1, 2)]
        sup.db.all_enabled_cameras.return_value = cameras
        for camera in cameras:
            self.start_camera(camera['id'])
            sup.running[camera['id']].update(signature=_signature(camera),
                storage=Resolved(str(self.root)).signature(), recording=sup._recording_signature())
        first = sup.running[1]['worker']
        other = sup.running[2]['worker']
        if system:
            # Choosing explicit AAC while the default is AAC is a no-op
            # until the system preference changes.
            cameras[1]['recording'] = {'native_audio': 0}
            sup.sync()
            self.assertFalse(sup.stopping)
            self.settings.save({'native_audio': True, 'motion_events': 'Continuous'})
        else:
            cameras[0]['recording'] = {'native_audio': 1}
        sup.sync()
        wait_for(lambda: 1 not in sup.running)
        self.assertTrue(first.drain.durable)
        self.assertFalse(first.drain.immediate)
        self.assertTrue(other.alive)
        self.assertIsNone(other.drain.budget)

    def test_manual_stop_preserves_tail_and_other_camera(self):
        from akealens.supervisor import pending_at_stop
        _, parts = recording_segments(self.root / 'fixture', duration=2, audio=True)
        sup = self.supervisor
        self.addCleanup(sup.stop_all)
        sup.db.camera_by_id.return_value = dict(manually_disabled=1)
        other = self.start_camera(3)
        for cid, mode in [(1, 'ismotion'), (2, 'continuous')]:
            worker = self.start_camera(cid, motion_events=frozenset({mode}))
            first = int(time.time())
            file = datetime.fromtimestamp(first, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            worker.ctx.segment_spool.receive(file, [parts[0].read_bytes()])
            if mode == 'ismotion':
                worker.events.put((first, 'ismotion', True))
            wait_for(lambda: file in worker.ctx.segment_spool.durable)
            sup.deactivate(cid)
            wait_for(lambda: cid not in sup.running)
            self.assertTrue(worker.drain.durable)
            self.assertFalse(worker.drain.immediate)
            self.assertFalse(worker.alive)
            self.assertTrue(worker.stop_event.is_set())
            self.assertTrue(other.alive)
            self.assertIsNone(other.drain.budget)
            archived = list((worker.ctx.data_dir / 'recordings').rglob('*.mp4'))
            self.assertEqual(len(archived) + pending_at_stop(worker.ctx.data_dir), 1)
            self.assertEqual(len(archived), 1)

    def test_disable_preempts_active_drain(self):
        sup = self.supervisor
        worker = self.start_camera(1)
        worker.events.put((time.time(),'ismotion',True))
        with sup.lock:
            sup._begin_stop(1, StopBudget(), 'reconfigure')
        sup.db.all_enabled_cameras.return_value = []
        sup.sync()
        wait_for(lambda: not sup.running, 3)
        self.assertTrue(worker.drain.immediate)
        self.assertFalse(worker.alive)
        sup.worker_factory.assert_not_called()

    def test_time_limited_health_and_unrelated_failure(self):
        from akealens.health import camera_health
        worker = self.start_camera(1)
        try:
            plan = worker.drain
            plan.request(StopBudget(), 'reconfigure')
            worker.recorder = ('disk_low',None)
            worker.subscription = ('offline',None)
            status = camera_health({'enabled':1},worker,{},time.time(),False)
            self.assertEqual(status['camera']['state'],'reconfigure')
            for check in ('subscription','segment'):
                self.assertEqual(status[check]['state'],'failed')
            plan.budget = StopBudget(total=0)
            self.assertEqual(camera_health({'enabled':1},worker,{},time.time(),False)['camera']['state'],'failed')
        finally:
            worker.stop()

    def test_recovered_pre_roll_survives_shorter_settings(self):
        from akealens_motion import Event, prune_buffer
        ctx = CameraContext('test','localhost',data_dir=self.root,pre=0,segment=2)
        ctx.ensure_dirs()
        segment = ctx.buffer_dir/'20261214_100000Z.mp4'
        segment.write_bytes(b'protected')
        now = datetime(2026,12,14,10,1,tzinfo=timezone.utc).timestamp()
        prune_buffer(ctx,Event(now,now+10,pre=60,nominal=10),now+100)
        self.assertTrue(segment.exists())

    def test_shutdown_during_slow_storage_preparation(self):
        sup = self.supervisor
        camera = dict(id=1, user_id=0, host='localhost',port=554,onvif_port=2020,
                      stream='stream1',username_enc='u',password_enc='p',enabled=1)
        sup.db.all_enabled_cameras.return_value = [camera]
        sup.db.camera_by_id.return_value = camera
        ctx = CameraContext('test','localhost',data_dir=self.root)
        entered, release = threading.Event(), threading.Event()

        def slow_disk():
            entered.set()
            release.wait(5)

        with patch('akealens.supervisor.safe_context',return_value=ctx), patch.object(
                CameraContext,'ensure_dirs',side_effect=slow_disk):
            thread = threading.Thread(target=sup.sync)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(sup.configuration_state(),'recorder_pending')
                self.assertFalse(sup.stop_all(StopBudget(total=.05)))
                self.assertTrue(thread.is_alive())
            finally:
                release.set()
                thread.join(3)
        sup.worker_factory.return_value.start.assert_not_called()
        self.assertTrue(sup.stop_all())

    def test_credential_change_interrupts_only_affected_camera(self):
        sup = self.supervisor
        old = dict(id=1, user_id=0, host='localhost',port=554,onvif_port=2020,
                   stream='stream1',username_enc='u',password_enc='p',enabled=1)
        sup.db.camera_by_id.return_value = dict(old,password_enc='new')
        first = self.start_camera(1)
        second = self.start_camera(2)
        try:
            sup.running[1]['signature'] = _signature(old)
            first.events.put((time.time(),'ismotion',True))
            sup.credentials_changed([1])
            wait_for(lambda: 1 not in sup.running,3)
            self.assertTrue(first.drain.immediate)
            self.assertFalse(first.alive)
            self.assertTrue(second.alive)
            self.assertIsNone(second.drain.budget)
        finally:
            sup.stop_all()

    def test_late_writer_owns_spool(self):
        release = threading.Event()
        supervisor = self.supervisor
        worker = SimpleNamespace(drain=Drain(),alive=True)
        def finish(callback):
            release.wait(4)
            worker.alive = False
        worker.finish_stop = finish
        supervisor.running[1] = dict(worker=worker)
        try:
            self.assertFalse(supervisor.stop_all(StopBudget(natural=0,total=.1)))
            self.assertIn(1,supervisor.running)
            self.assertEqual(supervisor.configuration_state(),'recorder_deferred')
        finally:
            release.set()
        wait_for(lambda:not supervisor.running)
