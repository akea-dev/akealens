"""Independent audit and validated archive integration for received detections."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from http.client import HTTPConnection
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xml.sax.saxutils import quoteattr
import concurrent.futures
import json
import queue
import sqlite3
import time
import shutil
import threading
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))

from akealens.app import create_app
from akealens.cameras import camera_data_dir
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.integrity import RecordingIntegrity, mark_removal, measure
from akealens.integrity_rules import derive
from akealens.timeline import Indexer
import akealens_motion as motion
from akealens_motion import (Event, MotionWatchdog, audit_detection, controller, deliver_detection, detection_items,
                              save_clip, save_pending, segments)
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from recording_buffer import MemoryBudget, SegmentSpool
from recording_fixture import recording_segments
from event_receipt import Receipt
from motion_policy import MotionPolicy, Observation
from session_fixture import authenticate_fixture
from recording_validation import Media, media_identity
from timeline_index import connect_index, store_duration
from timeline_metadata import file_key, metadata_path, read_metadata, receipt_path, write_metadata


def notification(name, state, stamp=None, operation='Changed'):
    topic = 'VideoSource/MotionAlarm' if name == 'State' else 'RuleEngine/CellMotionDetector/Motion'
    timestamp = f' UtcTime={quoteattr(stamp)}' if stamp is not None else ''
    return (f'<NotificationMessage><Topic>{topic}</Topic><Message><Message{timestamp} '
            f'PropertyOperation="{operation}"><Data><SimpleItem Name="{name}" '
            f'Value="{str(state).lower()}"/></Data></Message></Message></NotificationMessage>')


def run_controller(ctx, events, current, report, *, archive=None):
    stop = threading.Event()
    # Receipt.now() always supplies both clocks, even for wall-only input events.
    if current.monotonic is None:
        current = Receipt(current.wall, 0)

    def read_event(timeout):
        try:
            return events.get_nowait()
        except queue.Empty:
            stop.set()
            raise

    with patch('akealens_motion.Receipt.now', return_value=current), patch(
            'akealens_motion.prune_buffer'), patch('akealens_motion.save_clip', side_effect=archive or save_clip):
        controller(ctx, SimpleNamespace(get=read_event), stop, report)


class IntegrityTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = Database(root / 'tapo.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.db._run("INSERT INTO application_meta VALUES ('integrity_enabled','1')")
        self.uid = self.db.add_user('local', 'admin', 'Admin', 'admin')
        self.cameras = [self.db.add_camera(self.uid, name, '192.168.1.10', 554, 2020, 'stream1', 'x','y')
                        for name in ('A', 'B')]
        self.now = 1797148800.0
        self.settings = SimpleNamespace(local_root=str(root / 'archive'), data_dir=root / 'data')
        Path(self.settings.local_root).mkdir()
        self.monitor = RecordingIntegrity({'db': self.db, 'settings': self.settings}, lambda: self.now)
        self.monitor.start()

    def ctx(self, cid, *, queued=False, **kwargs):
        data = camera_data_dir(self.settings, self.db.camera_by_id(cid))
        ctx = CameraContext(name='test', host='192.168.1.10', data_dir=data, pre=2, post=2, segment=2,
                            storage=LocalStorage(Path(self.settings.local_root) / data.parent.name / data.name,
                                                 'Tapo'), **kwargs)
        ctx.ensure_dirs()
        deliver = self.monitor.submit if queued else self.monitor.observe
        return replace(ctx, audit_detection=lambda at, items: deliver(cid, ctx, at, items))

    def emit(self, ctx, at, name, state, mode='Changed'):
        xml = notification(name, state, '2001-01-01T01:15:05Z', mode)
        audit_detection(ctx, at, list(detection_items(ctx, xml)))

    def listen(self):
        self.enterContext(patch.object(motion, '_WEBHOOK_SERVER', None))
        self.enterContext(patch.dict(os.environ, {'ONVIF_WEBHOOK_PORT': '0',
                                                 'ONVIF_WEBHOOK_BASE_URL': 'http://127.0.0.1'}))
        motion._start_webhook_server()
        server = motion._WEBHOOK_SERVER
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def webhook(self, ctx, events, report):
        token, _ = motion._register_webhook(ctx, events, report)
        self.addCleanup(motion._unregister_webhook, token)
        return f'/onvif/notify/{token}'

    def notify(self, port, route, at, xml):
        with patch.object(motion.Receipt, 'now', return_value=Receipt(at, at)):
            with closing(HTTPConnection('127.0.0.1', port, timeout=3)) as http:
                http.request('POST', route, body=xml.encode('utf-8'))
                response = http.getresponse()
                response.read()
                return response.status

    def video_segments(self, ctx, first, offsets, sample):
        for offset in offsets:
            name = datetime.fromtimestamp(first + offset, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            shutil.copyfile(sample, ctx.buffer_dir / name)

    def test_round_reuses_parsing_but_rechecks_file_sidecar_and_index(self):
        cid = self.cameras[0]
        camera, ctx = self.db.camera_by_id(cid), self.ctx(cid)
        index = ctx.data_dir/'timeline-index.sqlite3'
        at = int(self.now+20)
        day = datetime.fromtimestamp(at).date().isoformat()
        folder = ctx.storage._folder(day)
        folder.mkdir(parents=True)
        video = folder/f'Tapo {day} event 00-00-00_{at*1000000}.mov'
        video.write_bytes(b'x')
        meta = dict(version=1, start=at, motion=at, requested_end=at+10, segments=[[at, 10]], clock='receive')
        write_metadata(video, meta)
        inventory = {}

        def publish():
            self.assertTrue(store_duration(index, video, file_key(video), Media(10, ()),
                                           meta, media_identity(video.stat())))

        def verify():
            window = dict(start=at+1, end=at+3, status='pending', camera=cid, end_reason='closed', segment=2)
            return self.monitor.verify(window, camera, at+400, inventory)[:2]

        publish()
        def replace_during_read(path):
            video.write_bytes(b'replacement')
            return read_metadata(path)
        with patch('akealens.integrity.read_metadata', replace_during_read):
            self.assertEqual(verify(), ('unknown', 'index'))
        publish()
        inventory.clear()
        with patch('akealens.integrity.read_metadata', wraps=read_metadata) as read:
            self.assertEqual(verify()[0], 'covered')
            self.assertEqual(verify()[0], 'covered')
            self.assertEqual(read.call_count, 1)
            inventory.clear()  # A new reconciliation always reads again.
            self.assertEqual(verify()[0], 'covered')
            self.assertEqual(read.call_count, 2)
            # Atomic replacement, same length and restored mtime.
            old = metadata_path(video).stat()
            write_metadata(video, dict(meta, motion=at+1))
            os.utime(metadata_path(video), ns=(old.st_atime_ns, old.st_mtime_ns))
            self.assertEqual(verify(), ('unknown', 'index'))
            write_metadata(video, meta)
            self.assertEqual(verify()[0], 'covered')
            self.assertEqual(read.call_count, 4)
        with closing(connect_index(index, timeout=0)) as writer, writer:
            writer.execute('DELETE FROM export_media')
        self.assertEqual(verify(), ('unknown', 'index'))
        publish()
        video.write_bytes(b'replaced')
        self.assertEqual(verify(), ('unknown', 'index'))
        publish()
        self.assertEqual(verify()[0], 'covered')
        receipt_path(video).write_text(json.dumps({'identity': media_identity(video.stat())}))
        video.unlink()
        self.assertEqual(verify()[0], 'covered')
        with closing(connect_index(index)) as writer, writer:
            writer.execute('DELETE FROM coverage_media')
        self.assertEqual(verify(), ('unknown', 'index'))  # .mov.nas fallback
        mark_removal(self.db, cid, day, video.name, meta, at+410)
        self.assertEqual(verify(), ('unknown', 'removed'))

    def test_max_clip_awaiting_index_across_midnight(self):
        cid = self.cameras[0]
        camera, ctx = self.db.camera_by_id(cid), self.ctx(cid)
        index = ctx.data_dir/'timeline-index.sqlite3'
        for hour in (12, 23):
            start = datetime(2026, 1, 8, hour, 50)
            at = int(start.timestamp())
            folder = ctx.storage._folder(start.date().isoformat())
            folder.mkdir(parents=True, exist_ok=True)
            video = folder/f'Tapo {start:%Y-%m-%d} event {start:%H-%M-%S}.mov'
            video.write_bytes(b'test')
            meta = dict(version=1, start=at, motion=at, requested_end=at+1800,
                        segments=[[at+n, 10] for n in range(0, 1800, 10)], clock='receive')
            write_metadata(video, meta)
            for indexed in (False, True):
                if indexed:
                    self.assertTrue(store_duration(index, video, file_key(video), Media(1800, ()),
                                                   meta, media_identity(video.stat())))
                for offset in (899, 900, 901, 1500, 1900):
                    with self.subTest(hour=hour, offset=offset, indexed=indexed):
                        window = dict(start=at+offset, end=at+offset+2, status='pending',
                                      camera=cid, end_reason='closed', segment=2)
                        expected = (('missing', 'no_video') if offset == 1900 else
                                    ('covered', 'verified_result') if indexed else ('unknown', 'index'))
                        self.assertEqual(self.monitor.verify(window, camera, at+2400, {})[:2], expected)

    def test_mov_awaiting_publication_and_unindexed_changes(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        at = int(self.now+20)
        day = datetime.fromtimestamp(at)
        folder = ctx.events_dir/day.strftime('%Y%m%d')
        folder.mkdir(parents=True, exist_ok=True)
        staged = folder/'pending.mov'
        staged.touch()
        meta = dict(version=1, start=at, motion=at, requested_end=at+10, segments=[[at, 10]])
        write_metadata(staged, meta)
        self.assertTrue(RecordingIntegrity.awaiting_archive(ctx.data_dir, at, at+2, {}))
        archive = ctx.storage.root
        folder = ctx.storage._folder(day.date().isoformat())
        folder.mkdir(parents=True)
        video = folder/f'Tapo {day:%Y-%m-%d} event {day:%H-%M-%S}.mov'
        video.write_bytes(b'x')
        write_metadata(video, meta)
        inventory = {}
        index = ctx.data_dir/'timeline-index.sqlite3'

        def possible():
            return RecordingIntegrity.unindexed(archive, at, at+2, set(), inventory, index)

        with patch('akealens.integrity.read_metadata', wraps=read_metadata) as read:
            self.assertTrue(possible())
            self.assertTrue(possible())
            self.assertEqual(read.call_count, 1)
            self.assertTrue(store_duration(index, video, file_key(video), Media(None, ()),
                                           meta, media_identity(video.stat())))
            self.assertFalse(possible())
            with closing(connect_index(index)) as writer, writer:
                writer.execute('UPDATE durations SET checked=0')
            self.assertTrue(possible())
            write_metadata(video, dict(meta, segments=[[at+5, 5]]))
            self.assertFalse(possible())
            video.unlink()
            with self.assertRaises(OSError):
                possible()
            video.write_bytes(b'x')
            metadata_path(video).unlink()
            self.assertTrue(possible())

    def test_camera_overrides_across_rotation_and_queued_policy_changes(self):
        from akealens.cameras import recording_snapshot
        first = self.now + 20
        defaults = dict(motion_pre_seconds=2, motion_post_seconds=2, motion_events='IsMotion',
                        buffer_segment_seconds=2, max_clip_seconds=10, motion_state_timeout=300)
        for cid in self.cameras:
            people = cid == self.cameras[0]
            if people:
                self.db.save_recording_options(cid, dict(motion_events='IsPeople', motion_pre_seconds=0))
            snapshot = recording_snapshot(SimpleNamespace(snapshot=lambda: defaults),
                                          lambda: self.db.recording_options(cid))
            ctx = self.ctx(cid).with_motion_settings(snapshot())

            def audit(at, items, values):
                self.monitor.observe(cid, ctx.with_motion_settings(values), at, items)

            ctx = replace(ctx, policy_slot=[ctx], rotation_settings=snapshot, audit_detection=audit)
            events, states, clips = queue.Queue(), {}, []
            for offset, name, state in [(0, 'IsMotion', True), (1, 'IsMotion', False),
                                        (6, 'IsMotion', True), (7, 'IsPeople', True),
                                        (17, 'IsMotion', False), (18, 'IsPeople', False),
                                        (25, 'IsMotion', True), (26, 'IsMotion', False),
                                        (34, 'IsPeople', False)]:
                if people and offset == 7:
                    self.db.save_recording_options(cid, dict(motion_post_seconds=5, motion_events='IsMotion'))
                deliver_detection(ctx, Receipt(first + offset, 100 + offset),
                                  list(detection_items(ctx, notification(name, state))), events, states, lambda *_: None)

            def archive(_, clip):
                clips.append((clip.start - first, clip.end - first, clip.recording_mode))
                return True

            run_controller(ctx, events, Receipt(first + 40, 140), lambda *_: None, archive=archive)
            end = 31 if people else 28
            expected = [] if people else [(0, 3)]
            # A later settings snapshot must not relabel either side of the rotation.
            original = 'person' if people else 'motion'
            self.assertEqual(clips, [(a, b, original) for a, b in expected + [(6, 16), (16, 19)]]
                             + [(25, end, 'motion')])
            windows = self.db._all("SELECT start,end FROM detection_windows WHERE camera=? AND status!='ignored' ORDER BY id", (cid,))
            self.assertEqual([(row['start'] - first + ctx.pre, row['end'] - first) for row in windows],
                             expected + [(6, 19), (25, end)])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_webhook_people_in_motion_clips_leave_trigger_and_coverage_unchanged(self):
        import subprocess
        from recording_activity import RecordingActivity

        port, first = self.listen(), int(self.now + 20)
        _, samples = recording_segments(self.settings.data_dir / 'fixture', duration=16, audio=True)
        timings = []
        for cid in self.cameras:
            activity = RecordingActivity(cid)
            ctx = self.ctx(cid, queued=True, motion_events=frozenset({'ismotion'}),
                           recording_activity=activity, rotation_default=10)
            for n, path in enumerate(samples):
                self.video_segments(ctx, first, [n*2-2], path)
            events, report = queue.Queue(), Mock()
            route = self.webhook(ctx, events, report)
            signals = [(0, 'IsMotion', True), (12, 'IsMotion', False)]
            classified = cid == self.cameras[0]
            if classified:
                signals += [(-9, 'IsPeople', True), (-8, 'IsPeople', False),
                            (-1, 'IsPeople', True), (1, 'IsPeople', False),
                            (3, 'IsPeople', True, 'Initialized'), (4, 'IsPeople', False),
                            (9, 'IsPeople', True), (10, 'IsPeople', True),
                            (11, 'IsPeople', False), (13, 'IsPeople', True), (16, 'IsPeople', False)]
            for offset, *args in sorted(signals):
                self.assertEqual(self.notify(port, route, first+offset, notification(*args[:2],
                                 operation=args[2] if len(args) > 2 else 'Changed')), 200)

            # Leave time for both assemblies even when the person stop arrives after post-roll.
            events.put((Receipt(first+21, first+21), '__reset__', False))
            run_controller(ctx, events, Receipt(first+25, first+25), report)
            self.assertEqual([d.wall for (k, d), _ in report.call_args_list if k == 'motion'], [first])
            self.assertTrue(save_pending(ctx))
            files = sorted(ctx.storage.root.glob('*/*.mp4'))
            self.assertEqual(len(files), 2)
            metadata = [read_metadata(path) for path in files]
            self.assertEqual([m.get('recording_mode') for m in metadata], ['motion', 'motion'])
            for path, m in zip(files, metadata):
                self.assertNotIn('continuous', m)
                subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(path), '-map', '0:v',
                                '-map', '0:a', '-f', 'null', '-'], check=True, timeout=10)
            self.assertEqual([[a-first, b-first, k] for m in metadata for a,b,k in m.get('detections', ())],
                             [[-1, 1, 'person'], [9, 10, 'person'], [10, 11, 'person'], [13, 14, 'person']]
                             if classified else [])
            timings.append([(m['motion'], m['requested_end'], m['segments']) for m in metadata])
            self.monitor.drain()
            self.now = first+260
            self.monitor.reconcile()
            windows = self.db._all('SELECT start,end,status FROM detection_windows WHERE camera=?', (cid,))
            self.assertEqual([tuple(w.values()) for w in windows], [(first-2, first+14, 'covered')])
        self.assertEqual(timings[0], timings[1])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_interrupted_motion_and_pending_rotation_keep_history_after_mode_change(self):
        from recording_activity import RecordingActivity

        first, cid = int(self.now + 20), self.cameras[0]
        activity = RecordingActivity(cid)
        ctx = self.ctx(cid, motion_events=frozenset({'ismotion'}), recording_activity=activity,
                       rotation_default=10)
        _, samples = recording_segments(self.settings.data_dir / 'fixture', duration=16)
        for n, path in enumerate(samples):
            self.video_segments(ctx, first, [n*2-2], path)
        events, states = queue.Queue(), {}
        for offset, name, value in [(0, 'IsMotion', True), (9, 'IsPeople', True),
                                    (10, 'IsMotion', True), (11, 'IsPeople', False)]:
            deliver_detection(ctx, Receipt(first+offset), detection_items(ctx, notification(name, value)),
                              events, states, lambda *_: None)
        run_controller(ctx, events, Receipt(first+12), Mock())
        visible = activity.snapshot(first-10, first+50, first+12, 2, first+10, 'recording')
        self.assertEqual([(r['status'], r['recording_mode']) for r in visible],
                         [('recording', 'motion'), ('processing', 'motion')])
        self.assertFalse(list(ctx.events_dir.glob('*/*.mp4')))

        # The replacement controller starts with no states and a different policy.
        ctx = replace(ctx, motion_events=frozenset({'ispeople'}), recording_activity=RecordingActivity(cid))
        with patch('akealens_motion.time.time', return_value=first+14):
            run_controller(ctx, queue.Queue(), Receipt(first+14), Mock())
            pending = ctx.recording_activity.snapshot(first-10, first+50, first+14, 2, first+10, 'recording')
            self.assertEqual([row['recording_mode'] for row in pending], ['motion', 'motion'])
        for n in range(2):
            run_controller(ctx, queue.Queue(), Receipt(first+25), Mock())
        # Simulate loss of in-memory activity between assembly and publication too.
        ctx = replace(ctx, recording_activity=RecordingActivity(cid))
        self.assertTrue(save_pending(ctx))
        self.assertEqual([row.recording_mode for row in ctx.recording_activity.events.values()],
                         ['motion', 'motion'])
        items = [read_metadata(path) for path in sorted(ctx.storage.root.glob('*/*.mp4'))]
        self.assertEqual([(m['recording_mode'], m['detections']) for m in items],
                         [('motion', [[first+9, first+10, 'person']]),
                          ('motion', [[first+10, first+11, 'person']])])
        self.assertTrue(items[-1]['interrupted'])
        self.assertTrue(save_pending(ctx))
        self.assertEqual(len(list(ctx.storage.root.glob('*/*.mp4'))), 2)

    def test_person_chatter_checkpoints_are_bounded_and_do_not_start_recordings(self):
        from recorder.journal import read_journal, restore

        first = int(self.now + 20)
        for cid in self.cameras:
            recording = cid == self.cameras[0]
            ctx = self.ctx(cid, motion_events=frozenset({'ismotion'}))
            events = queue.Queue()
            if recording:
                events.put((Receipt(first), 'ismotion', True))
            for tick in range(120):
                events.put((Receipt(first+tick/10), 'ispeople', tick % 2 == 0))
            with patch.object(motion, 'write_json', wraps=motion.write_json) as writes:
                run_controller(ctx, events, Receipt(first+12), Mock())
            saved = read_journal(ctx.data_dir / 'motion-journal.json')
            if recording:
                self.assertEqual(writes.call_count, 4)  # start, 5s, 10s, shutdown
                pending, _ = restore(saved, first+12)
                self.assertEqual(len(pending[0].people), 60)
            else:
                self.assertEqual(writes.call_count, 1)  # empty initial journal
                self.assertEqual(saved, dict(active=None, pending=[]))

    def test_abrupt_power_loss_does_not_project_a_person_past_the_checkpoint(self):
        from recorder.journal import restore

        first, checkpoints = int(self.now + 20), []
        ctx = self.ctx(self.cameras[0], motion_events=frozenset({'ismotion'}))
        events = queue.Queue()
        for offset, name, value in [(0, 'ismotion', True), (1, 'ispeople', True),
                                    (5, 'ispeople', True), (6, 'ispeople', False)]:
            events.put((Receipt(first+offset), name, value))
        persist = motion.write_json

        def capture(path, payload):
            persist(path, payload)
            checkpoints.append(json.loads(path.read_bytes()))

        with patch.object(motion, 'write_json', capture):
            run_controller(ctx, events, Receipt(first+7), Mock())
        # Power lost just before the graceful shutdown write: the stored
        # marker cannot run until the future freshness timeout on restart.
        self.assertEqual(len(checkpoints), 3)
        for saved, offset in zip(checkpoints[1:], (5, 6)):
            pending, _ = restore(saved, first+200)
            self.assertEqual(pending[0].people, [[first+1, first+offset, 'person']])

    def test_live_policy_waits_for_new_episode(self):
        cid = self.cameras[0]
        old = replace(self.ctx(cid), post=60, policy_slot=[None])
        new = replace(old, pre=5, post=10)
        for offset, state in [(0,True),(2,False),(32,True),(33,False),(100,True),(101,False)]:
            self.monitor.observe(cid, new if offset else old, self.now+offset,
                                 [('ismotion',state,'','changed')])
        windows = self.db._all('SELECT start,end FROM detection_windows WHERE camera=? ORDER BY id', (cid,))
        self.assertEqual([(w['start']-self.now,w['end']-self.now) for w in windows], [(-2,93),(95,111)])

    def test_deliberate_deactivation_ends_coverage_obligation_at_cutoff(self):
        first = int(self.now + 20)
        _, samples = recording_segments(self.settings.data_dir / 'fixture', duration=2)
        cid = self.cameras[0]
        ctx = self.ctx(cid, queued=True)
        self.emit(ctx, first, 'IsMotion', True)
        self.emit(ctx, first+1, 'IsMotion', False)
        self.db.deactivate(cid)
        self.monitor.checkpoint(self.monitor.interrupt_camera(cid, 'reconfigure', first+2))
        self.video_segments(ctx, first, (-2, 0), samples[0])
        self.assertTrue(save_clip(ctx, Event(first, first+2)))
        self.assertTrue(save_pending(ctx))
        self.now = first + 300
        self.monitor.reconcile()
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['covered'], 1)
        self.assertEqual(result['rows'][0]['end'], first+2)
        self.assertFalse(self.monitor.report(cid, 1, 0, True, overview=True)['confirmed'])

    def test_planned_stop_preserves_expected_postroll_and_rechecks_after_restart(self):
        first = int(self.now+20)
        _, samples = recording_segments(self.settings.data_dir/'fixture', duration=2)
        cid, other = self.cameras
        ctx = self.ctx(cid, queued=True)
        for camera, reason in [(cid,'shutdown'), (other,'reconfigure')]:
            self.emit(self.ctx(camera, queued=True), first, 'IsMotion', True)
            self.emit(self.ctx(camera, queued=True), first+2, 'IsMotion', True)
            period = self.monitor.interrupt_camera(camera,reason,first+2)
            self.monitor.checkpoint(period)
        self.video_segments(ctx,first,(-2,0),samples[0])
        self.assertTrue(save_clip(ctx,Event(first,first+2)))
        self.assertTrue(save_pending(ctx))
        self.now = first+3
        self.monitor.close()
        self.now += 15
        self.monitor = RecordingIntegrity({'db':self.db,'settings':self.settings},lambda:self.now)
        self.monitor.start()
        for camera in self.cameras:
            self.monitor.resume_camera(camera,self.now)
            self.monitor.resume_camera(camera,self.now+2,media=True)
        self.now += 260
        self.monitor.reconcile()
        for camera,status,cause in [(cid,'partial','shutdown'),(other,'missing','reconfigure')]:
            result=self.monitor.report(camera,1,0,False)
            self.assertEqual(result['episodes'][status],1,result)
            self.assertEqual(result['rows'][0]['cause'],cause)
            self.assertEqual(result['rows'][0]['end'],first+4)
        self.video_segments(ctx,first,(2,),samples[0])
        self.assertTrue(save_clip(ctx,Event(first+2,first+4,continuation=True)))
        self.assertTrue(save_pending(ctx))
        self.monitor.request_check(cid)
        self.monitor.reconcile()
        result=self.monitor.report(cid,1,0,False)
        self.assertEqual(result['episodes']['covered'],1)
        self.assertNotIn('cause',result['rows'][0])
        self.assertTrue(result['rows'][0]['recovered'])

    def test_awaiting_publication_is_pending_until_verified_or_stalled(self):
        first = int(self.now+20)
        _, samples = recording_segments(self.settings.data_dir/'fixture', duration=2)
        cid = self.cameras[0]
        ctx = self.ctx(cid, queued=True)
        self.emit(ctx, first, 'IsMotion', True)
        self.monitor.interrupt_camera(cid,'shutdown',first+2)
        self.video_segments(ctx,first,(-2,0,2),samples[0])
        self.assertTrue(save_clip(ctx,Event(first,first+4)))
        self.now = first+400
        self.monitor.reconcile()
        report = lambda: self.monitor.report(cid,1,0,False)['episodes']
        self.assertEqual(report()['pending'],1)
        self.now += 125
        self.assertEqual(report()['unknown'],1)
        self.assertTrue(save_pending(ctx))
        self.monitor.request_check(cid)
        self.monitor.reconcile()
        self.assertEqual(report()['covered'],1)

    def test_continuous_clip_still_open_at_first_check_survives_restart(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid, motion_events={'continuous'})
        first = int(self.now + 20)
        self.emit(ctx, first, 'IsMotion', True)
        self.emit(ctx, first+2, 'IsMotion', False)
        journal = ctx.data_dir / 'motion-journal.json'
        clip = dict(start=first-10, end=first+290, pre=0, detections=[])
        journal.write_text(json.dumps(dict(active=clip, pending=[])))
        self.now = first + 215
        self.monitor.reconcile()
        episodes = lambda: self.monitor.report(cid,1,0,False)['episodes']
        self.assertEqual(episodes()['pending'], 1)
        self.assertFalse(self.monitor.report(cid,1,0,True,overview=True)['confirmed'])
        self.monitor.checkpoint(self.monitor.interrupt_camera(cid, 'shutdown', self.now))
        self.monitor.close()
        self.now += 12
        self.monitor = RecordingIntegrity({'db': self.db, 'settings': self.settings}, lambda: self.now)
        self.monitor.start()
        self.monitor.resume_camera(cid, self.now)
        self.monitor.resume_camera(cid, self.now+2, media=True)
        journal.write_text(json.dumps(dict(active=None, pending=[clip])))
        self.now += 100
        self.monitor.reconcile()
        self.assertEqual(episodes()['pending'], 1)
        _, samples = recording_segments(self.settings.data_dir/'fixture', duration=2)
        self.video_segments(ctx,first,(0,2),samples[0])
        self.assertTrue(save_clip(ctx,Event(first,first+4)))
        journal.write_text(json.dumps(dict(active=None, pending=[])))
        self.assertTrue(save_pending(ctx))
        self.monitor.request_check(cid)
        self.monitor.reconcile()
        self.assertEqual(episodes()['covered'], 1)

    def test_journal_wait_is_bounded_and_specific_to_an_unpublished_interval(self):
        first = int(self.now + 20)
        for cid, offset in zip(self.cameras, (0, 100)):
            ctx = self.ctx(cid)
            self.emit(ctx, first, 'IsMotion', True)
            self.emit(ctx, first+2, 'IsMotion', False)
            (ctx.data_dir / 'motion-journal.json').write_text(json.dumps(dict(
                active=None, pending=[dict(start=first+offset, end=first+300)])))
        self.now = first + 400
        self.monitor.reconcile()
        episodes = lambda i: self.monitor.report(self.cameras[i],1,0,False)['episodes']
        self.assertEqual(episodes(0)['pending'], 1)
        self.assertEqual(episodes(1)['missing'], 1)
        self.now += 3700
        self.monitor.reconcile()
        self.assertEqual(episodes(0)['unknown'], 1)
        self.now += 3601
        self.monitor.reconcile()
        self.assertEqual(episodes(0)['unknown'], 1)

    def test_disabled_drain_makes_no_observations(self):
        self.monitor.set_enabled(False)
        self.assertIsNone(self.monitor.interrupt_camera(self.cameras[0],'shutdown',self.now))
        self.assertFalse(self.db._all('SELECT * FROM integrity_periods WHERE camera IS NOT NULL'))

    def test_camera_timestamp_cannot_change_the_parsed_event(self):
        ctx = self.ctx(self.cameras[0])
        stamps = (None, 'invalid > PropertyOperation="Deleted"', '', '2026-12-13T01:02:03',
                  '1900-01-01T00:00:00Z', '2099-12-31T23:59:59Z',
                  '2026-12-12T14:56:58Z', '2026-12-12T14:56:57Z', '2008-02-29T11:22:33-05:45')
        for namespaced in (False, True):
            for name, operation in (('IsMotion', 'Changed'), ('State', 'Initialized'), ('IsPeople', 'Deleted')):
                def parse(stamp):
                    xml = notification(name, True, stamp, operation)
                    if namespaced:
                        # Unbound prefixes exercise the compatibility parser.
                        xml = xml.replace('<Message', '<tt:Message').replace('</Message', '</tt:Message')
                    return list(detection_items(ctx, xml))
                expected = parse(None)
                self.assertEqual(len(expected), 1)
                self.assertEqual(expected[0][-1], operation.lower())
                for stamp in stamps:
                    with self.subTest(namespaced=namespaced, name=name, stamp=stamp):
                        self.assertEqual(parse(stamp), expected)

    def test_legacy_audit_timestamp_is_retained_but_never_reported(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        first = self.now + 10
        with self.db._lock, self.db._conn:
            self.db._conn.execute("""INSERT INTO detection_events
                (camera,received,camera_at,topic,event_type,state,kind,policy,reason)
                VALUES (?,?,?,?,?,0,'initial','{"version":2}','policy')""",
                (cid, first, first + 86400, '', 'ismotion'))
            self.db._conn.execute('INSERT INTO detection_motion_state(camera,state) VALUES (?,?)',
                                  (cid, json.dumps({'at': first, 'properties': {'ismotion': [False, first, first+86400]}})))
        self.emit(ctx, first + 1, 'IsMotion', True)
        self.emit(ctx, first + 2, 'IsMotion', False)
        raw = self.db._all('SELECT camera_at FROM detection_events ORDER BY id')
        self.assertEqual([row['camera_at'] for row in raw], [first + 86400, None, None])
        self.monitor.reconcile()
        report = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(len(report['rows']), 3)
        self.assertEqual(report['legacy'], 1)
        self.assertTrue(all('camera_at' not in row for row in report['rows']))
        windows = self.db._all('SELECT start,end FROM detection_windows WHERE camera=?', (cid,))
        self.assertEqual([tuple(row.values()) for row in windows], [(first - 1, first + 4)])

    def test_receipt_lifecycle_is_invariant_to_the_camera_clock(self):
        first = self.now + 20
        stamps = ((None,), ('broken',), ('2026-12-13T10:00:00',), ('2099-01-01T00:00:00Z',),
                  ('1900-01-01T00:00:00Z',), ('2026-12-12T14:56:57Z', '2026-12-12T14:56:58Z'),
                  ('2008-02-29T11:22:33-05:45', '2017-04-04T01:02:34Z', '1982-12-17T01:00:00Z'))
        trace = ((0, 'State', False, 'Initialized'), (1, 'IsPeople', True, 'Changed'),
                 (1, 'State', True, 'Changed'), (1, 'IsMotion', True, 'Changed'),
                 (2, 'IsMotion', True, 'Changed'), (3, 'IsPeople', False, 'Changed'),
                 (4, 'IsMotion', False, 'Changed'), (4, 'State', False, 'Changed'), (9, 'IsMotion', True, 'Changed'),
                 (11, 'IsMotion', False, 'Changed'), (15, 'IsMotion', True, 'Changed'),
                 (16, 'IsPeople', True, 'Changed'), (17, '__reset__', False, 'reset'),
                 (20, 'IsMotion', False, 'Initialized'), (24, 'IsMotion', True, 'Changed'),
                 (25, 'IsPeople', True, 'Changed'), (27, 'IsMotion', True, 'Initialized'),
                 (39, 'IsMotion', False, 'Changed'))
        for case, sequence in enumerate(stamps):
            with self.subTest(stamps=sequence):
                cid = self.db.add_camera(self.uid, f'Trace {case}', '192.168.1.10', 554, 2020, 'stream1', 'x', 'y')
                watchdog = MotionWatchdog(8)
                ctx = self.ctx(cid, motion_events=frozenset({'ispeople'}), motion_state_timeout=8,
                               motion_watchdog=watchdog)
                watchdog.request()
                events = queue.Queue()
                states = {}
                def ignore(*_):
                    pass
                for index, (second, name, value, operation) in enumerate(trace):
                    moment = Receipt(first + second, 100 + second)
                    stamp = sequence[index % len(sequence)]
                    if name == '__reset__':
                        audit_detection(ctx, moment, [(name, value, '', operation)])
                        events.put((moment, name, value))
                    else:
                        found = list(detection_items(ctx, notification(name, value, stamp, operation)))
                        deliver_detection(ctx, moment, found, events, states, ignore)
                self.assertEqual(watchdog.response(), 'authoritative initialized state observed')
                recordings = []
                def archive(_, clip):
                    recordings.append((clip.start, clip.end))
                    return True
                run_controller(ctx, events, Receipt(first + 50, 150), ignore, archive=archive)
                spans = [(first + 1, first + 6), (first + 15, first + 19), (first + 24, first + 37)]
                self.assertEqual(recordings, spans)
                windows = self.db._all('SELECT start,end,status FROM detection_windows WHERE camera=? ORDER BY id',
                                       (cid,))
                self.assertEqual([(row['start'] + ctx.pre, row['end']) for row in windows
                                  if row['status'] != 'ignored'], spans)
                self.assertEqual([row['start'] for row in windows if row['status'] == 'ignored'], [first + 7])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_c210_repeated_camera_times_produce_two_playable_covered_recordings(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        first = int(self.now + 20)
        active, inactive = '2026-12-12T14:56:57Z', '2026-12-12T14:56:58Z'
        events = queue.Queue()
        notices = []
        def report(kind, value):
            notices.append((kind, value))
        states = {}
        for second, state in ((0, True), (1, True), (2, False), (3, True), (4, False),
                              (10, True), (12, False)):
            xml = ''.join(notification(name, state, active if state else inactive)
                          for name in ('IsMotion', 'State'))
            found = list(detection_items(ctx, '<Notify>' + xml + '</Notify>'))
            self.assertEqual(len(found), 2)
            deliver_detection(ctx, Receipt(first + second, 100 + second), found, events, states, report)

        _, samples = recording_segments(ctx.data_dir / 'fixture', duration=2)
        for second in range(-2, 14, 2):
            name = datetime.fromtimestamp(first + second, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            shutil.copyfile(samples[0], ctx.buffer_dir / name)

        # An already queued confirmation must keep its original receipt even
        # when the controller is delayed beyond the end of both episodes.
        run_controller(ctx, events, Receipt(first + 25, 125), report)
        self.assertEqual([value.wall for kind, value in notices if kind == 'motion'], [first, first + 10])
        self.assertTrue(save_pending(ctx))
        clips = sorted(ctx.storage.root.glob('*/*.mp4'))
        metadata = [read_metadata(clip) for clip in clips]
        self.assertTrue(all(item['segments'] for item in metadata))
        self.assertEqual([(item['motion'], item['requested_end'], item.get('gaps', [])) for item in metadata],
                         [(first, first + 6, []), (first + 10, first + 14, [])])

        self.now = first + 260
        self.monitor.reconcile()
        windows = self.db._all('SELECT start,end,status FROM detection_windows ORDER BY id')
        self.assertEqual([tuple(row.values()) for row in windows],
                         [(first - 2, first + 6, 'covered'), (first + 8, first + 14, 'covered')])
        settings = Settings(data_dir=self.settings.data_dir, storage_local_root=self.settings.local_root,
                            secret_key='test', encryption_key=Vault.generate_key(), disk_min_free_gb=0)
        app = create_app(settings, self.db)
        indexer = app.extensions['akealens']['timeline_indexer']
        self.addCleanup(lambda: (indexer.close(), indexer.thread.join(5)))
        client = app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(self.db, session, self.uid)
        day = datetime.fromtimestamp(first).date().isoformat()
        response = client.get(f'/api/timeline/{cid}?day={day}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['motion'] for item in response.json['events']], [first, first + 10])
        for item in response.json['events']:
            with client.get(item['url'], headers={'Range': 'bytes=0-15'}) as media:
                self.assertEqual(media.status_code, 206)
                self.assertEqual(media.data[4:8], b'ftyp')

    def test_ingress_records_concurrent_camera_notifications_and_authoritative_state(self):
        a, b = (self.ctx(cid, queued=True) for cid in self.cameras)
        first = self.now + 10
        with concurrent.futures.ThreadPoolExecutor(2) as executor:
            jobs = [executor.submit(self.emit, ctx, first, 'IsMotion', True) for ctx in (a, b)]
            for job in jobs:
                job.result()
        self.emit(a, first+1, 'IsPeople', True, 'Initialized')
        self.emit(a, first+2, 'IsMotion', True)
        self.emit(a, first+3, 'IsMotion', False)
        self.emit(a, first+4, 'IsPeople', False)
        self.emit(b, first+3, 'IsMotion', False)
        self.emit(b, first+5, 'IsVehicle', True)
        self.monitor.drain()
        rows = self.db._all('SELECT * FROM detection_events ORDER BY camera, received, id')
        self.assertEqual(len(rows), 8)
        self.assertEqual([row['kind'] for row in rows[:5]],
                         ['transition', 'initial', 'confirmation', 'transition', 'transition'])
        self.assertEqual(rows[-1]['reason'], 'policy')
        self.assertTrue(all(row['camera_at'] is None for row in rows))
        windows = self.db._all('SELECT * FROM detection_windows ORDER BY camera')
        self.assertEqual([(w['start'],w['end']) for w in windows], [(first-2, first+5),(first-2, first+5)])
        self.monitor.reconcile()
        self.assertEqual(self.monitor.report(0,1,0,False)['totals']['pending'], 5)
        self.now = first+250
        self.monitor.reconcile()
        self.assertEqual(self.monitor.report(0,1,0,True)['totals']['missing'], 5)

    def test_unqualified_episode_is_ignored_but_qualified_episode_requires_evidence(self):
        a = self.ctx(self.cameras[0], motion_events=frozenset({'ispeople'}))
        first = self.now + 10
        self.emit(a, first, 'IsMotion', True)
        self.emit(a, first + 3, 'IsMotion', False)
        self.emit(a, first + 15, 'IsMotion', True)
        self.emit(a, first + 16, 'IsPeople', True)
        self.emit(a, first + 19, 'IsMotion', False)
        self.now = first + 250
        self.monitor.reconcile()
        windows = self.db._all('SELECT end,status,reason FROM detection_windows ORDER BY id')
        self.assertEqual([tuple(w.values()) for w in windows],
                         [(first + 5, 'ignored', 'no_person'), (first + 21, 'missing', 'no_video')])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_real_segment_clock_uncertainty_survives_archive_and_stats(self):
        from recording_buffer import MemoryBudget, SegmentSpool
        from segment_clock import SegmentClock
        from test_join_evidence import mux
        first = int(self.now+12)
        for drop, cid in enumerate(self.cameras):
            ctx = self.ctx(cid)
            settings = SimpleNamespace(ram_buffer_enabled=True)
            ram = Path(self.enterContext(TemporaryDirectory(dir='/dev/shm' if os.path.isdir('/dev/shm') else None)))
            budget = MemoryBudget(settings,ram,lambda _: True, constraints=lambda: [('linux', 2**31, 2**30)])
            spool = SegmentSpool(ctx,budget)
            self.addCleanup(spool.close)
            ctx = replace(ctx, segment_spool=spool)
            clock = SegmentClock(spool,first,False)
            clock.header(f'Duration: N/A, start: {first}.000000, bitrate: N/A')
            for file,left,right in mux(ctx.data_dir,drop=drop,jitter=not drop):
                name = datetime.fromtimestamp(first+float(left),timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
                clock.entry(f'{name},{left},{right}')
                spool.receive(name,[(ctx.data_dir/file).read_bytes()])
            self.assertTrue(spool.ram_files)
            spool.persist([path for _,path in segments(ctx)])
            self.assertFalse(spool.ram_files)
            for offset,state in [(2,True),(6.03,True),(8,False)]:
                self.emit(ctx,first+offset,'IsMotion',state)
            self.assertTrue(save_clip(ctx,Event(first+2,first+23)))
            self.assertTrue(save_pending(ctx))
            clip = next(ctx.storage.root.glob('*/*.mp4'))
            self.assertEqual(bool(read_metadata(clip).get('uncertain_joins')), not drop)
        self.now = first + 260
        self.monitor.reconcile()
        report = self.monitor.report(self.cameras[0],1,0,False)
        self.assertEqual(report['episodes']['partial'],0)
        self.assertEqual(report['episodes']['unknown'],1)
        self.assertEqual(report['points']['missing'],0)
        self.assertEqual(report['points']['unknown'],1)
        self.assertEqual(report['rows'][0]['evidence']['gaps'],[])
        loss = self.monitor.report(self.cameras[1],1,0,False)
        self.assertEqual(loss['episodes']['partial'],1)
        self.assertEqual(len(loss['rows'][0]['evidence']['gaps']),1)

    def test_finished_archive_with_gap_and_late_recovery_only_covers_its_camera(self):
        a, b = map(self.ctx, self.cameras)
        first = int(self.now + 12)
        for ctx in (a, b):
            self.emit(ctx, first, 'IsMotion', True)
            self.emit(ctx, first+2, 'IsMotion', False)
        _, samples = recording_segments(a.data_dir / 'fixture', duration=2)
        sample = samples[0]
        def put_segment(at):
            stamp = datetime.fromtimestamp(at, timezone.utc)
            shutil.copyfile(sample, a.buffer_dir / stamp.strftime('%Y%m%d_%H%M%SZ.mp4'))
        put_segment(first-2)
        put_segment(first+2)
        self.assertTrue(save_clip(a, Event(first, first+4)))
        self.assertTrue(save_pending(a))
        clip = next(a.storage.root.glob('*/*.mp4'))
        self.assertEqual(len(read_metadata(clip)['segments']), 2)
        self.assertEqual(read_metadata(clip)['gaps'], [[first, first+2]])
        with closing(connect_index(a.data_dir / 'timeline-index.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT start,end FROM coverage_media').fetchone(), (first-2, first+4))
        self.now = first + 260
        self.monitor.reconcile()
        verdict = self.monitor.report(0,1,0,False)
        self.assertEqual(verdict['totals']['partial'], 2)
        self.assertEqual(verdict['totals']['missing'], 2)
        put_segment(first)
        self.assertTrue(save_clip(a, Event(first+.05, first+2, continuation=True)))
        # Publish just the missing closed segment as an independently validated overlapping clip.
        second = next(a.events_dir.glob('*/*.mp4'))
        self.assertIsNotNone(read_metadata(second).get('segments'))
        # For this continuation the split timestamp is inside the missing segment.
        # Its metadata must never invent coverage from the requested end.
        jobs = []
        a = replace(a, index_recording=lambda *args, **kwargs: jobs.append((args, kwargs['proof'])))
        with patch('akealens_motion.store_duration', return_value=False):
            self.assertTrue(save_pending(a))
        self.assertEqual(len(jobs), 1)
        self.monitor.request_check(self.cameras[0])
        self.now += 1
        self.monitor.reconcile()
        self.assertEqual(self.monitor.report(self.cameras[0],1,0,False)['totals']['unknown'], 2)
        indexer = Indexer(threading.RLock(), on_validation=lambda _: self.monitor.request_check(self.cameras[0]))
        self.addCleanup(indexer.close)
        args, proof = jobs[0]
        indexer.process(*args, proof)
        self.now += 1
        self.monitor.reconcile()
        recovered = self.monitor.report(self.cameras[0],1,0,False)
        self.assertEqual(recovered['totals']['covered'], 2)
        self.assertTrue(all(row['recovered'] for row in recovered['rows']))
        mark_removal(self.db, self.cameras[0], clip.parent.name.removeprefix('Tapo '),
                     clip.name, read_metadata(clip), self.now)
        self.monitor.reconcile()
        report = self.monitor.report(self.cameras[0],1,0,False)
        self.assertEqual(report['removed'], 2)
        self.assertEqual(report['totals']['covered'], 2)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_concurrent_cameras_cover_events_from_ram_and_disk(self):
        a, b = (self.ctx(cid, queued=True) for cid in self.cameras)
        _, samples = recording_segments(a.data_dir / 'fixture', duration=6)
        self.assertEqual(len(samples), 3)
        ram = Path(self.enterContext(TemporaryDirectory(dir='/dev/shm' if Path('/dev/shm').is_dir() else None)))
        budget = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True), ram,
                              mounted=lambda _: True, constraints=lambda: [('linux', 2**31, 2**30)])
        first = int(self.now + 12)
        spools = [SegmentSpool(ctx, budget) for ctx in (a, b)]
        a, b = [replace(ctx, segment_spool=spool) for ctx, spool in zip((a, b), spools)]
        for sample, at in zip(samples, (first-2, first, first+2)):
            name = datetime.fromtimestamp(at, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            for spool in spools:
                budget.settings.ram_buffer_enabled = spool is spools[0]
                spool.receive(name, [sample.read_bytes()])
        self.assertTrue(a.segment_spool.ram_files)
        self.assertFalse(b.segment_spool.ram_files)
        self.assertEqual(b.segment_spool.reason, 'disabled')

        def archive(ctx):
            self.emit(ctx, first, 'IsMotion', True)
            self.emit(ctx, first+2, 'IsMotion', False)
            ctx.segment_spool.persist([path for _, path in segments(ctx)])
            return save_clip(ctx, Event(first, first+4)) and save_pending(ctx)

        with concurrent.futures.ThreadPoolExecutor(2) as executor:
            self.assertEqual(list(executor.map(archive, (a, b))), [True, True])
        # Concurrent camera callbacks enqueue observations. Only the health
        # monitor drains the audit queue and writes the detection database.
        self.monitor.drain()
        self.now = first+260
        self.monitor.reconcile()
        self.assertEqual(self.monitor.report(0,1,0,False)['totals']['covered'], 4)
        for ctx in (a,b):
            clip = next(ctx.storage.root.glob('*/*.mp4'))
            self.assertEqual(len(read_metadata(clip)['segments']), 3)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_playable_archive_without_source_timing_stays_unknown(self):
        ctx = self.ctx(self.cameras[0])
        _, samples = recording_segments(ctx.data_dir / 'fixture', duration=4)
        first = int(self.now + 12)
        self.emit(ctx, first, 'IsMotion', True)
        self.emit(ctx, first+1, 'IsMotion', False)
        for path, at in zip(samples, (first-2, first)):
            name = datetime.fromtimestamp(at, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            shutil.copyfile(path, ctx.buffer_dir / name)
        # Recreate a historical sidecar independently of current assembly checks.
        event = Event(first, first+3)
        self.assertTrue(save_clip(ctx, event))
        pending = motion.clip_target(ctx, event)
        legacy = read_metadata(pending)
        legacy.pop('segments')
        motion.write_metadata(pending, legacy)
        self.assertTrue(save_pending(ctx))
        clip = next(ctx.storage.root.glob('*/*.mp4'))
        self.assertNotIn('segments', read_metadata(clip))
        self.now = first+260
        self.monitor.reconcile()
        report = self.monitor.report(self.cameras[0],1,0,False)
        self.assertEqual(report['totals']['unknown'], 2)
        self.assertEqual({row['result'] for row in report['rows']}, {'segments_unavailable'})

    def test_unions_overlapping_intervals_without_hiding_internal_gaps(self):
        covered, gaps = measure(10, 26, [(9,13), (12,15), (18,25), (24,27)])
        self.assertEqual(covered, [[10,15],[18,26]])
        self.assertEqual(gaps, [[15,18]])

    def test_capture_fifo_on_busy_begin_and_commit(self):
        m = self.monitor
        m.tick()
        for offset, lock in enumerate(('BEGIN IMMEDIATE', 'BEGIN')):
            with closing(sqlite3.connect(self.db.path)) as other:
                other.execute(lock)
                other.execute('SELECT count(*) FROM detection_events').fetchone()
                for n in range(40):
                    camera = self.cameras[n % 2]
                    ctx = replace(self.ctx(camera), post=2+n)
                    at = Receipt(self.now + offset*100+n, 500.+offset*100+n)
                    m.submit(camera, ctx, at, [('ismotion', n % 4 < 2, 'Motion', 'Changed')])
                    if n == 3:
                        m.drain()
                        self.assertEqual(m.retries, 1)
                        self.assertGreater(m.next_batch(), time.monotonic())
                self.assertEqual(m.failures, 0)
                self.assertEqual(other.execute('SELECT count(*) FROM detection_events').fetchone()[0], offset*40)
                other.rollback()
            time.sleep(max(0, m.next_batch()-time.monotonic()))
            m.drain()
            while not m.ingress.empty():
                m.drain()
            rows = self.db._all('SELECT * FROM detection_events ORDER BY id')
            self.assertEqual(len(rows), (offset+1)*40)
            for n, row in enumerate(rows[-40:]):
                self.assertEqual(row['camera'], self.cameras[n % 2])
                self.assertEqual(row['receipt_mono'], 500.+offset*100+n)
                self.assertEqual(row['received'], self.now+offset*100+n)
                self.assertEqual(json.loads(row['policy'])['post'], 2+n)
                self.assertEqual(row['derived'], 1)
                self.assertEqual(row['epoch'], m.epoch)
            m.tick()
            self.assertEqual(m.health()[0], 'healthy')
            self.assertFalse(self.db._all('SELECT * FROM detection_audit_gaps'))

    def test_exhausted_retry_preserves_gap_and_bounded_queue(self):
        m = self.monitor
        ctx = self.ctx(1, queued=True)
        with closing(sqlite3.connect(self.db.path)) as other:
            other.execute('BEGIN IMMEDIATE')
            self.emit(ctx, self.now, 'IsMotion', True)
            m.drain()
            for n in range(128):
                self.emit(ctx, self.now+n, 'IsMotion', False)
            self.assertEqual(len(m.pending)+m.ingress.qsize(), 128)
            self.assertEqual(m.failures, 1)
            self.assertEqual(m.health()[0], 'degraded')
            with patch('akealens.integrity.BACKOFF', (0,)):
                m.retry_at = 0
                m.drain()
            self.assertEqual(m.failures, 2)
            with self.assertRaises(sqlite3.OperationalError):
                m.flush_gaps()
            other.rollback()
        m.flush_gaps()
        self.assertFalse(m.gaps)
        self.assertEqual(self.db._all('SELECT * FROM detection_audit_gaps'),
                         [dict(camera=1, start=self.now, end=self.now+127)])

    def test_locked_statement_retries_after_table_reader(self):
        # Shared cache is test-only. The table lock permits BEGIN IMMEDIATE
        # but rejects INSERT with extended SQLITE_LOCKED_SHAREDCACHE.
        connect = sqlite3.connect
        uri = Path(self.db.path).as_uri()+'?cache=shared'
        with closing(connect(uri, uri=True)) as reader, patch(
                'akealens.integrity.sqlite3.connect',
                side_effect=lambda path, **kw: connect(uri, uri=True, **kw)):
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM detection_events').fetchall()
            with self.assertLogs('akealens.integrity') as captured:
                self.emit(self.ctx(1), self.now+1, 'IsMotion', True)
            self.assertIn('SQLITE_LOCKED', captured.output[0])
            self.assertEqual(self.monitor.retries, 1)
            reader.rollback()
            self.monitor.retry_at = 0
            self.monitor.drain()
        self.assertEqual(self.db._all('SELECT derived FROM detection_events'), [{'derived':1}])
        self.assertFalse(self.monitor.gaps)

    def test_capture_statement_rollback_and_permanent_error(self):
        m = self.monitor
        ctx = self.ctx(1, queued=True)
        self.db._run("""CREATE TRIGGER reject_second BEFORE INSERT ON detection_events
                        WHEN NEW.state=0 BEGIN SELECT RAISE(ABORT,'constraint'); END""")
        self.emit(ctx, self.now, 'IsMotion', True)
        self.emit(ctx, self.now+1, 'IsMotion', False)
        m.drain()
        self.assertFalse(m.pending)
        self.assertEqual(m.failures, 2)
        self.assertFalse(self.db._all('SELECT * FROM detection_events'))

    def test_retry_before_epoch_switch_and_close(self):
        m = self.monitor
        for disable in (True, False):
            epoch = m.epoch
            with closing(sqlite3.connect(self.db.path)) as other:
                other.execute('BEGIN IMMEDIATE')
                self.emit(self.ctx(1), self.now, 'IsMotion', True)
                self.assertTrue(m.pending)
                other.rollback()
            if disable:
                m.set_enabled(False)
                m.set_enabled(True)
                self.assertNotEqual(epoch, m.epoch)
            else:
                m.close(deadline=time.monotonic()+1)
            self.assertFalse(m.pending)
            self.assertEqual(self.db._one('SELECT count(*) n FROM detection_events WHERE epoch=?', (epoch,))['n'], 1)

    def test_reader_blocks_cutoff_commit_without_losing_cause(self):
        self.emit(self.ctx(1), self.now+5, 'IsMotion', True)
        with closing(sqlite3.connect(self.db.path)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM detection_events').fetchall()
            with concurrent.futures.ThreadPoolExecutor(1) as executor:
                job = executor.submit(self.monitor.interrupt_camera, 1, 'reconfigure',
                                      self.now+6, time.monotonic()+2)
                time.sleep(.09)
                reader.rollback()
                period = job.result(timeout=2)
        self.assertEqual(self.db._all('SELECT id FROM integrity_periods WHERE camera=1'), [{'id':period}])
        self.assertEqual(self.db._one('SELECT interruption FROM detection_windows')['interruption'], period)

    def test_deadline_leaves_unclean_epoch(self):
        with closing(sqlite3.connect(self.db.path)) as other:
            other.execute('BEGIN IMMEDIATE')
            self.emit(self.ctx(1), self.now, 'IsMotion', True)
            with self.assertRaises(TimeoutError):
                self.monitor.close(deadline=time.monotonic())
            self.assertIsNone(other.execute('SELECT ended FROM integrity_periods').fetchone()[0])

    def test_controller_retries_missing_video_before_discarding(self):
        from akealens_motion import controller
        from threading import Event as Stop
        import queue
        ctx = self.ctx(self.cameras[0])
        stop = Stop()
        initial = self.now
        class Events:
            def get(self, timeout):
                self_test.now += 1
                delta = self_test.now - initial
                if delta in (1, 2):
                    return self_test.now, 'ismotion', delta == 1
                if delta > 50:
                    stop.set()
                raise queue.Empty
        self_test = self
        with patch('akealens_motion.time.time', lambda: self.now), patch(
            'akealens_motion.Receipt.now', lambda: Receipt(self.now, self.now - initial)
        ), patch(
            'akealens_motion.save_clip', side_effect=[False, True]
        ) as save:
            controller(ctx, Events(), stop)
        self.assertEqual(save.call_count, 2)

    def test_ingress_handoff_does_not_wait_for_stalled_storage(self):
        import threading
        ctx = self.ctx(self.cameras[0])
        blocked = threading.Event()
        released = threading.Event()
        attempted = threading.Event()
        self.monitor.wake = attempted.set
        write = self.monitor._capture
        def slow_write(*args):
            blocked.set()
            released.wait(2)
            return write(*args)
        with patch.object(self.monitor, '_capture', side_effect=slow_write):
            with concurrent.futures.ThreadPoolExecutor(2) as executor:
                def drain():
                    attempted.wait(1)
                    self.monitor.drain()
                pending = executor.submit(drain)
                def deliver():
                    self.monitor.submit(self.cameras[0], ctx, self.now,
                                        [('ismotion', True, '', '')])
                delivery = executor.submit(deliver)
                try:
                    self.assertTrue(blocked.wait(1))
                    delivery.result(timeout=.3)
                    self.assertEqual(self.db._all('SELECT id FROM detection_events'), [])
                finally:
                    released.set()
                pending.result(timeout=1)
        self.assertEqual(self.monitor.report(0,1,0,False)['totals']['pending'], 1)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_independent_webhook_audit_detects_recording_faults(self):
        port = self.listen()
        first = int(self.now + 20)
        _, samples = recording_segments(self.settings.data_dir / 'fixture', duration=2)
        original_observe = MotionPolicy.observe
        original_init = MotionPolicy.__init__

        class DropOne(queue.Queue):
            def put(self, event):
                if event[:3] != (Receipt(first+20, first+20), 'ismotion', True):
                    super().put(event)

        def reject_active(policy, at, name, value, *details):
            if value:
                return Observation(name, 'transition', 'policy')
            return original_observe(policy, at, name, value, *details)

        def force_people_only(policy, timeout, post, only_people=False):
            original_init(policy, timeout, post, only_people=True)

        for fault in ('reject', 'dropped', 'people', 'source', 'crash', 'false_success'):
            with self.subTest(fault=fault):
                cid = self.db.add_camera(self.uid, fault, '192.168.1.10', 554, 2020, 'stream1', 'x', 'y')
                ctx = self.ctx(cid, queued=True)
                events = DropOne() if fault == 'dropped' else queue.Queue()
                report_status = Mock()
                route = self.webhook(ctx, events, report_status)
                names = ('State',) if fault == 'source' else ('IsMotion', 'State') if fault == 'reject' else ('IsMotion',)
                for offset, value in ((0, True), (2, False), (20, True), (22, False)):
                    stamp = '2026-12-12T14:56:57Z' if value else '2026-12-12T14:56:58Z'
                    xml = '<Notify>' + ''.join(notification(name, value, stamp) for name in names) + '</Notify>'
                    self.assertEqual(self.notify(port, route, first+offset, xml), 200)
                current = Receipt(first+40, first+40)
                if fault == 'reject':
                    with patch.object(MotionPolicy, 'observe', reject_active):
                        run_controller(ctx, events, current, report_status)
                elif fault == 'people':
                    with patch.object(MotionPolicy, '__init__', force_people_only):
                        run_controller(ctx, events, current, report_status)
                elif fault == 'source':
                    with patch('motion_policy.property_name', return_value=None):
                        run_controller(ctx, events, current, report_status)
                elif fault == 'crash':
                    with patch.object(MotionPolicy, 'observe', side_effect=RuntimeError('worker crashed')):
                        with self.assertRaisesRegex(RuntimeError, 'worker crashed'):
                            run_controller(ctx, events, current, report_status)
                elif fault == 'false_success':
                    success = Mock(return_value=True)
                    run_controller(ctx, events, current, report_status, archive=success)
                    self.assertEqual(success.call_count, 2)
                    report_status('uploaded', 'reported success without a recording')
                else:
                    self.video_segments(ctx, first, (-2, 0, 2), samples[0])
                    run_controller(ctx, events, current, report_status)
                self.assertTrue(save_pending(ctx))
                self.monitor.drain()  # Recorder fault patches have no bearing on raw ledger admission.
                self.now = first+260
                self.monitor.reconcile()
                result = self.monitor.report(cid, 1, 0, False)
                windows = self.db._all('SELECT start,end,status FROM detection_windows WHERE camera=? ORDER BY id', (cid,))
                self.assertEqual([tuple(w.values()) for w in windows], [
                    (first-2, first+4, 'covered' if fault == 'dropped' else 'missing'),
                    (first+18, first+24, 'missing')])
                self.assertEqual(result['episodes']['missing'], 1 if fault == 'dropped' else 2)
                self.assertEqual(result['points']['missing'], 4 if fault == 'reject' else 1 if fault == 'dropped' else 2)
                self.assertEqual(len(result['rows']), 4 * len(names))

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_verifier_failure_preserves_ledger_and_recorder_continues(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid, queued=True)
        first = int(self.now+20)
        events = queue.Queue()
        report = Mock()
        port = self.listen()
        route = self.webhook(ctx, events, report)
        def fail_after_writes(*args):
            derive(*args)
            raise RuntimeError('verifier stopped mid-transaction')

        with patch('akealens.integrity.derive', side_effect=fail_after_writes):
            self.assertEqual(self.notify(port, route, first, notification('IsMotion', True)), 200)
            self.assertEqual(self.notify(port, route, first+2, notification('IsMotion', False)), 200)
            self.monitor.drain()
            self.assertEqual(self.db._all('SELECT received,derived FROM detection_events ORDER BY id'),
                             [{'received': first, 'derived': 0}, {'received': first+2, 'derived': 0}])
            self.assertEqual(self.db._all('SELECT id FROM detection_windows'), [])
            self.assertEqual(self.monitor.health()[0], 'degraded')
            self.assertEqual(self.monitor.report(cid, 1, 0, False)['totals']['unknown'], 2)
            _, samples = recording_segments(ctx.data_dir / 'fixture', duration=2)
            self.video_segments(ctx, first, (-2, 0, 2), samples[0])
            run_controller(ctx, events, Receipt(first+25, first+25), report)
            self.assertTrue(save_pending(ctx))
        self.now = first+260
        self.monitor.reconcile()
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['covered'], 1)
        self.assertEqual(result['points']['covered'], 1)
        self.assertEqual(result['health'], 'healthy')

    def test_input_rejection_and_overflow_are_gaps(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid, queued=True)
        port = self.listen()
        route = self.webhook(ctx, queue.Queue(), Mock())
        self.assertEqual(self.notify(port, route, self.now+1, '<Notify>broken'), 400)
        for offset in range(self.monitor.ingress.maxsize + 1):
            self.monitor.submit(cid, ctx, self.now+2+offset, [('ismotion', True, '', '')])
        self.assertEqual(self.monitor.ingress.qsize(), self.monitor.ingress.maxsize)
        self.assertEqual(self.monitor.health()[0], 'degraded')
        while not self.monitor.ingress.empty():
            self.monitor.drain()
        self.now += 600
        self.monitor.reconcile()
        result = self.monitor.report(cid, 1, 0, False)
        self.assertGreaterEqual(result['gaps'], 1)
        self.assertTrue(any(row['result'] == 'audit_gap' for row in result['rows']))
        parsed = self.db._one("SELECT reason FROM detection_events WHERE event_type='__parse_error__'")
        self.assertEqual(parsed['reason'], 'input')

    def test_overdue_checks_and_failed_reconciliation_are_unverified(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        first = self.now+20
        self.emit(ctx, first, 'IsMotion', True)
        self.emit(ctx, first+2, 'IsMotion', False)
        self.now = first+310
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['unknown'], 1)
        self.assertEqual(result['points']['unknown'], 1)
        self.assertEqual({row['result'] for row in result['rows']}, {'verification'})
        with patch.object(self.monitor, 'verify', side_effect=RuntimeError('verifier crashed')):
            self.monitor.tick()
        self.assertEqual(self.monitor.health()[0], 'degraded')
        self.assertEqual(self.db._one('SELECT reason,status FROM detection_windows'),
                         {'reason': 'verification', 'status': 'unknown'})
        self.now += 61
        self.monitor.tick()
        self.assertEqual(self.monitor.report(cid, 1, 0, False)['episodes']['missing'], 1)

    def test_disable_waits_for_running_check_and_preserves_accepted_input(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid, queued=True)
        first = self.now+20
        self.emit(ctx, first, 'IsMotion', True)
        self.emit(ctx, first+2, 'IsMotion', False)
        self.monitor.drain()
        self.now = first+260
        verifying, proceed = threading.Event(), threading.Event()
        verify = self.monitor.verify

        def slow_verification(*args):
            verifying.set()
            if not proceed.wait(3):
                raise RuntimeError('test could not release verification')
            return verify(*args)

        with patch.object(self.monitor, 'verify', side_effect=slow_verification):
            with concurrent.futures.ThreadPoolExecutor(3) as executor:
                check = executor.submit(self.monitor.reconcile)
                self.assertTrue(verifying.wait(1))
                pause = executor.submit(self.monitor.set_enabled, False)
                try:
                    executor.submit(self.emit, ctx, self.now, 'IsMotion', True).result(timeout=.5)
                    self.assertFalse(pause.done())
                finally:
                    proceed.set()
                check.result(timeout=2)
                pause.result(timeout=2)
        self.assertFalse(self.monitor.enabled)
        self.assertTrue(self.monitor.ingress.empty())
        self.assertEqual(self.db._all('SELECT state,derived FROM detection_events ORDER BY id'),
                         [{'state': 1, 'derived': 1}, {'state': 0, 'derived': 1}, {'state': 1, 'derived': 0}])
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['missing'], 1)
        self.assertEqual(result['rows'][0]['reason'], 'interrupted')

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_pre_roll_and_post_roll_are_checked_separately_from_motion_receipt(self):
        first = int(self.now+20)
        _, samples = recording_segments(self.settings.data_dir / 'fixture', duration=2)
        for cid, offsets, missing in zip(self.cameras, ((0, 2), (-2, 0)), ((-2, 0), (2, 4))):
            ctx = self.ctx(cid)
            self.emit(ctx, first, 'IsMotion', True)
            self.emit(ctx, first+2, 'IsMotion', False)
            self.video_segments(ctx, first, offsets, samples[0])
            self.assertTrue(save_clip(ctx, Event(first, first+4)))
            self.assertTrue(save_pending(ctx))
            self.now = first+260
            self.monitor.reconcile()
            verdict = self.monitor.report(cid, 1, 0, False)
            self.assertEqual(verdict['episodes']['partial'], 1)
            self.assertEqual(verdict['points']['covered'], 1)
            self.assertEqual(verdict['rows'][0]['evidence']['gaps'], [[first+missing[0], first+missing[1]]])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_damaged_media_and_inaccessible_archive_are_distinct(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        first = int(self.now+20)
        self.emit(ctx, first, 'IsMotion', True)
        self.emit(ctx, first+2, 'IsMotion', False)
        _, samples = recording_segments(ctx.data_dir / 'fixture', duration=2)
        self.video_segments(ctx, first, (-2, 0, 2), samples[0])
        self.assertTrue(save_clip(ctx, Event(first, first+4)))
        self.assertTrue(save_pending(ctx))
        self.now = first+260
        self.monitor.reconcile()
        self.assertEqual(self.monitor.report(cid, 1, 0, False)['episodes']['covered'], 1)
        clip = next(ctx.storage.root.glob('*/*.mp4'))
        clip.write_bytes(b'damaged media')
        indexer = Indexer(threading.RLock())
        self.addCleanup(indexer.close)
        indexer.process(ctx.data_dir / 'timeline-index.sqlite3', clip, file_key(clip), None)
        self.now += 21601
        self.monitor.reconcile()
        self.assertEqual(self.monitor.report(cid, 1, 0, False)['episodes']['missing'], 1)
        moved = Path(self.settings.local_root).with_name('offline')
        Path(self.settings.local_root).rename(moved)
        self.now += 3601
        self.monitor.reconcile()
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['unknown'], 1)
        self.assertEqual(result['rows'][0]['result'], 'storage')

    def test_source_disagreement_keeps_independent_positive_points(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        first = self.now+20
        for offset, name, value in ((0, 'IsMotion', True), (0, 'State', True),
                                    (2, 'IsMotion', False), (4, 'State', True), (6, 'State', False)):
            self.emit(ctx, first+offset, name, value)
        self.emit(ctx, first+20, 'State', True)
        self.emit(ctx, first+23, 'State', False)
        self.now = first+260
        self.monitor.reconcile()
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['unknown'], 1)
        self.assertEqual(result['episodes']['missing'], 1)
        self.assertEqual(result['points']['missing'], 4)
        self.assertEqual({row['result'] for row in result['rows']}, {'source_conflict', 'no_video'})

    def test_continuous_motion_groups_bounded_windows_into_one_episode(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        first = self.now+20
        for seconds in range(0, 1100, 120):
            self.emit(ctx, first+seconds, 'IsMotion', True)
        self.emit(ctx, first+1150, 'IsMotion', False)
        self.now = first+1400
        self.monitor.reconcile()
        windows = self.db._all('SELECT start,end,episode FROM detection_windows ORDER BY id')
        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[0]['end'] - windows[0]['start'], 900)
        self.assertEqual(windows[0]['episode'], windows[1]['episode'])
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['missing'], 1)
        self.assertEqual(result['points']['missing'], 10)
        self.assertEqual(sum(map(len, result['incidents'])), len(result['rows']))
        self.assertEqual(len([g for g in result['incidents'] if g[0]['status']=='missing']), 1)

    def test_wall_clock_step_and_settings_change_leave_incomplete_evidence(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid)
        first = self.now+20
        self.emit(ctx, Receipt(first, 10), 'IsMotion', True)
        self.emit(ctx, Receipt(first-2, 11), 'IsMotion', True)
        changed = replace(ctx, post=5)
        self.monitor.observe(cid, changed, Receipt(first, 13), [('ismotion', True, '', '')])
        self.monitor.observe(cid, changed, Receipt(first+1, 14), [('ismotion', False, '', '')])
        self.now = first+260
        self.monitor.reconcile()
        windows = self.db._all('SELECT end,status,reason FROM detection_windows ORDER BY id')
        self.assertEqual([tuple(row.values()) for row in windows], [
            (first, 'unknown', 'clock'), (first, 'unknown', 'interrupted'), (first+6, 'missing', 'no_video')])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg needed')
    def test_live_toggle_preserves_recording_and_starts_a_fresh_epoch(self):
        cid = self.cameras[0]
        ctx = self.ctx(cid, queued=True)
        first = int(self.now+20)
        events = queue.Queue()
        port = self.listen()
        report = Mock()
        route = self.webhook(ctx, events, report)
        self.notify(port, route, first, notification('IsMotion', True))
        self.monitor.drain()
        self.now = first+1
        with concurrent.futures.ThreadPoolExecutor(3) as executor:
            list(executor.map(self.monitor.set_enabled, [False]*3))
        self.assertEqual(self.monitor.health()[0], 'disabled')
        after_disable = self.db._all('SELECT * FROM detection_events')
        with patch.object(self.monitor, 'transaction', wraps=self.monitor.transaction) as writer, patch.object(
                self.monitor, 'wake') as wake, patch.object(self.monitor, 'verify') as verify:
            for offset, active in ((2, False), (12, True), (14, False)):
                self.assertEqual(self.notify(port, route, first+offset, notification('IsMotion', active)), 200)
            self.monitor.drain()
            self.monitor.tick()
            self.monitor.request_check(cid)
            self.assertTrue(self.monitor.ingress.empty())
            self.assertFalse(self.monitor.dirty_cameras)
            writer.assert_not_called()
            wake.assert_not_called()
            verify.assert_not_called()
        self.assertEqual(self.db._all('SELECT * FROM detection_events'), after_disable)
        self.assertEqual(self.db._all('SELECT * FROM detection_motion_state'), [])
        restarted = RecordingIntegrity({'db': self.db, 'settings': self.settings}, lambda: self.now)
        with patch.object(restarted, 'transaction') as writer:
            restarted.start()
            restarted.tick()
            writer.assert_not_called()
        self.assertFalse(restarted.enabled)
        self.now = first+18
        self.monitor.set_enabled(True)
        for offset, active in ((24, True), (26, False)):
            self.assertEqual(self.notify(port, route, first+offset, notification('IsMotion', active)), 200)
        self.monitor.drain()
        _, samples = recording_segments(ctx.data_dir / 'fixture', duration=2)
        self.video_segments(ctx, first, (-2, 0, 2, 10, 12, 14, 22, 24, 26), samples[0])
        run_controller(ctx, events, Receipt(first+40, first+40), report)
        self.assertTrue(save_pending(ctx))
        self.assertEqual([read_metadata(path)['motion'] for path in sorted(ctx.storage.root.glob('*/*.mp4'))],
                         [first, first+12, first+24])
        self.now = first+300
        self.monitor.reconcile()
        result = self.monitor.report(cid, 1, 0, False)
        self.assertEqual(result['episodes']['unknown'], 1)
        self.assertEqual(result['episodes']['covered'], 1)
        self.assertEqual(result['periods'], [{'started': first+1, 'ended': first+18, 'kind': 'off'}])

    def test_restart_preserves_unversioned_verdicts(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        old = Database(root / 'legacy.db')
        self.addCleanup(old.close)
        old.migrate()
        with old._lock, old._conn:
            old._conn.execute("""INSERT INTO detection_windows (camera,start,end,active,last_at,segment,status,reason)
                                 VALUES (1,?,?, '{}',?,2,'covered','verified_result')""",
                              (self.now-10, self.now-8, self.now-8))
            old._conn.execute("""INSERT INTO detection_events
                (camera,received,camera_at,topic,event_type,state,kind,policy,window)
                VALUES (1,?,123,'','ismotion',1,'transition','{"version":2}',1)""", (self.now-9,))
        state = {'db': old, 'settings': self.settings}
        old.migrate()
        monitor = RecordingIntegrity(state, lambda: self.now)
        monitor.start()
        monitor.tick()
        self.assertEqual(old._one('SELECT state,camera_at,policy,epoch FROM detection_events'),
                         dict(state=1, camera_at=123, policy='{"version":2}', epoch=None))
        self.assertEqual(old._one('SELECT status,reason FROM detection_windows'),
                         dict(status='covered', reason='verified_result'))
        self.assertEqual(monitor.report(0, 1, 0, False)['legacy'], 1)
