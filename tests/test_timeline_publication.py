"""Automatic per-camera indexing without any browser and recovery after failures."""
import dataclasses
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.app import create_app
from akealens.cameras import camera_data_dir
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.recordings import is_deleted, deletion_rows
from akealens.retention import run_local_retention
from akealens.storage import build, resolve
from akealens.timeline import validated_media, visible_detections
from akealens_motion import save_pending
from camera_context import CameraContext
from recording_activity import RecordingActivity
from timeline_index import connect_index
from timeline_metadata import file_key, read_metadata, write_metadata
from session_fixture import authenticate_fixture


class ContinuousDetections(unittest.TestCase):
    def test_motion_bursts_in_the_detection_list(self):
        # Seconds since 01:26:00, newest first, across continuous files.
        parts = [dict(start=t, end=t+30, continuous=True) for t in range(0, 240, 30)]
        rows = [[t, t+duration, 'motion'] for t, duration in
                [(211, 2), (204, 3), (198, 1), (31, 2), (27, 3), (22, 2), (20, 1)]]
        self.assertEqual(visible_detections(parts, rows), [[20, 33, 'motion'], [198, 213, 'motion']])

    def test_each_kind_restarts_its_own_window_at_the_last_real_stop(self):
        parts = [dict(start=t, end=t+30, continuous=True) for t in range(0, 150, 30)]
        for kind in ('motion', 'person'):
            with self.subTest(kind=kind):
                rows = [[a, b, kind] for a, b in [(35, 45), (0, 5), (40, 42), (75, 81),
                                                   (35, 45), (111.001, 115), (112, 120)]]
                markers = visible_detections(parts, rows)
                self.assertEqual(markers, [[0, 81, kind], [111.001, 120, kind]])
                self.assertEqual(visible_detections(parts, markers), markers)

    def test_subsecond_person_and_motion_remain_independent(self):
        # Seconds since 02:26:00. The first detection displays as zero seconds.
        from timeline_metadata import valid_detections
        self.assertFalse(valid_detections([[42, 42, 'person']]))
        rows = [[42, 42.1, 'person'], [44, 45, 'person'], [49, 71, 'person'],
                [39, 40, 'motion'], [72, 74, 'motion']]
        self.assertTrue(valid_detections(rows))
        parts = [dict(start=0, end=100, continuous=True)]
        self.assertEqual(visible_detections(parts, rows),
                         [[39, 40, 'motion'], [42, 71, 'person'], [72, 74, 'motion']])

    def test_detections_cannot_fill_a_gap_or_reveal_deleted_video(self):
        parts = [dict(start=a, end=a+5, continuous=True, deleted=a==5) for a in (0,5,12)]
        self.assertEqual(visible_detections(parts, [[-1, 20, 'motion'], [6, 9, 'person']]),
                         [[0, 5, 'motion'], [12, 17, 'motion']])
        parts = [dict(start=0, end=5, continuous=True), dict(start=4, end=12),
                 dict(start=5.001, end=11, continuous=True)]
        rows = [[2, 4, 'motion'], [6, 8, 'motion'], [1, 10, 'person']]
        self.assertEqual(visible_detections(parts, rows),
                         [[1, 5, 'person'], [2, 4, 'motion'], [5.001, 10, 'person'], [6, 8, 'motion']])

    def test_repeated_and_skipped_clock_hours_use_elapsed_time(self):
        from zoneinfo import ZoneInfo
        zone = ZoneInfo('Europe/Zurich')
        for day, hour in [('2024-03-31', 1), ('2024-10-27', 2)]:
            start = datetime.fromisoformat(day + f'T0{hour}:59:55').replace(tzinfo=zone).timestamp()
            parts = [dict(start=start, end=start+120, continuous=True)]
            rows = [[start, start+2, 'person'], [start+32, start+33, 'person']]
            self.assertEqual(visible_detections(parts, rows), [[start, start+33, 'person']])

    def test_nested_detections_with_a_gap_do_not_revisit_the_previous_range(self):
        parts = [dict(start=0, end=10, continuous=True), dict(start=12, end=100, continuous=True)]
        rows = [[1, 25, 'person'], [3, 5, 'person'], [6, 19, 'person'], [9, 35, 'person'],
                [50, 52, 'person'], [83, 84, 'person']]
        self.assertEqual(visible_detections(parts, rows),
                         [[1, 10, 'person'], [12, 52, 'person'], [83, 84, 'person']])

    def test_only_markers_supported_by_the_recorded_mode_cross_file_edges(self):
        parts = [dict(start=0, end=10, continuous=True),
                 dict(start=10, end=20, recording_mode='motion'),
                 dict(start=20, end=30, recording_mode='person'),
                 dict(start=30, end=40),  # Legacy event clip, mode unknown.
                 dict(start=40, end=50, recording_mode='motion'),
                 dict(start=50, end=60, continuous=True)]
        rows = [[0, 60, 'motion'], [0, 60, 'person']]
        self.assertEqual(visible_detections(parts, rows),
                         [[0, 10, 'motion'], [0, 20, 'person'], [40, 60, 'person'], [50, 60, 'motion']])
        parts[1]['deleted'] = True
        self.assertEqual(visible_detections(parts, [[10, 20, 'person']]), [])


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class TimelinePublication(unittest.TestCase):
    day = '2024-10-01'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = Settings(data_dir=self.root, secret_key='test',
                                 encryption_key=Vault.generate_key(), disk_min_free_gb=0)
        self.db = Database(self.root / 'tapo.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.admin = self.db.add_user('local', 'admin', 'Admin', 'admin', 'hash')
        self.viewer = self.db.add_user('local', 'viewer', 'Viewer', 'user', 'hash')
        self.cameras = [self.db.add_camera(0, f'Cam {i}', 'localhost', 554, 2020, 'stream1', 'u', 'p')
                        for i in range(2)]
        self.sample = self.root / 'sample.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=32x32:rate=5',
                        '-t', '3', '-c:v', 'mpeg4', str(self.sample)], check=True)
        self.new_app()

    def new_app(self):
        if hasattr(self, 'indexer'):
            self.indexer.close()
            self.indexer.thread.join(5)
        self.app = create_app(self.settings, self.db)
        self.state = self.app.extensions['akealens']
        self.indexer = self.state['timeline_indexer']
        def stop(indexer=self.indexer):
            indexer.close()
            indexer.thread.join(5)
        self.addCleanup(stop)
        self.contexts = []
        for cid in self.cameras:
            root = camera_data_dir(self.settings, self.db.camera_by_id(cid))
            ctx = CameraContext(f'camera-{cid}', 'localhost', data_dir=root,
                                archive_lock=self.state['archive_lifecycle_lock'],
                                index_recording=self.indexer.enqueue)
            ctx = dataclasses.replace(ctx, storage=build(resolve(self.settings, self.db, None, 0),
                                                         self.settings, ctx))
            ctx.ensure_dirs()
            self.contexts.append(ctx)

    def test_same_stem_native_and_historical_files_keep_independent_metadata(self):
        from akealens.timeline import safe_day_files
        from timeline_metadata import metadata_path, receipt_path
        import json
        storage = self.contexts[0].storage
        folder = storage._folder(self.day)
        title = 'Tapo 2024-10-01 event 01-02-03'
        for i, suffix in enumerate(('.mp4', '.mov')):
            src = self.root / ('input' + suffix)
            src.write_bytes(bytes(i+1))
            item = storage.put(src, self.day, title, description=str(i),
                               metadata=dict(version=1, start=i, motion=i, requested_end=i+2))
            self.assertEqual(item.name, title + suffix)
        old, native = (folder / (title+suffix) for suffix in ('.mp4', '.mov'))
        self.assertEqual({v.name for v in storage.list_day(self.day)}, {old.name, native.name})
        self.assertEqual(set(safe_day_files(storage, self.day)), {old, native})
        self.assertEqual(read_metadata(old)['motion'], 0)
        self.assertEqual(read_metadata(native)['motion'], 1)
        extra = []
        videos, keys, size = storage.inventory(include_keys=True, unresolved=extra.append)
        self.assertEqual((len(videos), len(keys), extra), (2, 2, []))
        self.assertEqual(storage.remove(self.day, native.name), size-storage.usage())
        self.assertTrue(metadata_path(old).is_file())
        self.assertFalse(metadata_path(native).exists())
        receipt_path(native).write_text(json.dumps({'identity': [1, 2, 3, 4]}))
        self.assertEqual(set(safe_day_files(storage, self.day)), {old, native})

    def test_conflict_isolated_across_sweeps_and_restart(self):
        ctx = self.contexts[0]
        (clip, dest), *later = [self.pending(ctx, n) for n in (1, 2, 3)]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b'unrelated')
        retries = {}
        self.assertFalse(save_pending(ctx, retries=retries))
        self.assertEqual(dest.read_bytes(), b'unrelated')
        self.assertTrue(clip.exists())
        for src, target in later:
            self.assertFalse(src.exists())
            self.assertEqual(target.read_bytes(), self.sample.read_bytes())
        with patch('akealens_motion.validated_media') as validate:
            self.assertFalse(save_pending(ctx, retries=retries))
            validate.assert_not_called()
        self.assertFalse(save_pending(ctx))
        dest.rename(dest.with_suffix('.original'))
        self.assertTrue(save_pending(ctx))
        self.assertTrue(save_pending(ctx))
        self.assertFalse(clip.exists())
        self.assertEqual(len(list(dest.parent.glob('*.mp4'))), 3)
        self.assertEqual(dest.with_suffix('.original').read_bytes(), b'unrelated')

    def pending(self, ctx, minute, *, bad=False, metadata=True):
        folder = ctx.events_dir / self.day.replace('-', '')
        folder.mkdir(exist_ok=True)
        clip = folder / f'10{minute:02}00.mp4'
        clip.write_bytes(b'broken video' if bad else self.sample.read_bytes())
        stamp = datetime.fromisoformat(f'{self.day}T10:{minute:02}:00').timestamp()
        if metadata:
            write_metadata(clip, {'version': 1, 'start': stamp, 'motion': stamp, 'requested_end': stamp+3})
        dest = ctx.storage._folder(self.day) / f'Tapo {self.day} event 10-{minute:02}-00.mp4'
        return clip, dest

    def index(self, ctx):
        return ctx.data_dir / 'timeline-index.sqlite3'

    def rows(self, ctx):
        if not self.index(ctx).exists():
            return {}
        with closing(connect_index(self.index(ctx))) as cache:
            return {key: (value, checked) for key, value, checked in cache.execute('SELECT * FROM durations')}

    def wait_for(self, condition, timeout=12):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(.05)
        self.fail('background index did not reconcile in time')

    def client(self, uid):
        client = self.app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(self.db, session, uid)
        return client

    def timeline(self, uid, cid):
        return self.client(uid).get(f'/api/timeline/{cid}?day={self.day}').json

    def test_neighbour_ranges_revalidate_midnight_and_missing_sidecars(self):
        ctx = self.contexts[0]
        source, target = self.pending(ctx, 1)
        self.assertTrue(save_pending(ctx))
        tomorrow = '2024-10-02'
        url = '/api/timeline/1?day=' + tomorrow
        client = self.client(self.viewer)
        def rebuild():
            self.state['invalidate_archive'](1)
            return client.get(url).json['events']
        self.assertFalse(rebuild())
        with patch('akealens.timeline.read_metadata', side_effect=AssertionError('unnecessary read')):
            self.assertFalse(rebuild())
        midnight = datetime.fromisoformat(tomorrow).timestamp()
        write_metadata(target, dict(version=1, start=midnight-1, motion=midnight, requested_end=midnight+2))
        self.assertEqual(rebuild()[0]['start'], midnight)
        self.assertEqual(rebuild()[0]['offset'], 1)
        from timeline_metadata import metadata_path
        metadata_path(target).unlink()
        self.assertFalse(rebuild())

    def test_forecast_read_only_mixed_and_stale_sample(self):
        from akealens.impact import continuous_forecast, GB
        self.db._run('UPDATE cameras SET enabled=1')
        settings = self.state['settings']
        settings.save(dict(local_quota_gb=50, local_keep_days=7))
        camera = self.db.camera_by_id(1)
        ctx = self.contexts[0]
        _, target = self.pending(ctx, 1)
        self.assertEqual(continuous_forecast(self.state)['assumed'], 2)
        self.assertFalse(self.index(ctx).exists())
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(b'0'*1000)
        with closing(connect_index(self.index(ctx))) as idx, idx:
            idx.execute('INSERT INTO durations VALUES (?,?,?)', (file_key(target), 60, time.time()))
        with patch('akealens.impact._free_bytes', side_effect=[10*GB, GB]):
            result = continuous_forecast(self.state, camera)
        self.assertEqual((result['archive'], result['work'], result['assumed']), (9, 0, 0))
        self.assertAlmostEqual(result['daily'], 1000/60*86400/GB)
        self.assertEqual((result['quota'], result['age']), (50, 7))
        self.db.save_recording_options(2, dict(motion_events='Continuous'))
        target.write_bytes(b'replaced')
        self.state['nas'].config = dict(mode='primary')
        result = continuous_forecast(self.state, camera)
        self.assertTrue(result['network'])
        self.assertEqual(result['assumed'], 2)
        self.assertEqual(self.db.camera_by_id(1)['recording'], {})

    def test_continuous_video_without_motion_and_cross_file_detections(self):
        import queue
        from akealens_motion import controller
        from recording_fixture import recording_segments
        from mp4_coverage import segment_intervals
        start = datetime.fromisoformat(self.day + 'T10:00:00').timestamp()
        ctx = dataclasses.replace(self.contexts[0], segment=2, rotation_default=10, pre=120, post=600,
                                  motion_events=frozenset({'continuous'}))
        _, parts = recording_segments(self.root / 'input', duration=30)
        self.assertEqual(len(parts), 15)
        for i, part in enumerate(parts):
            part.rename(ctx.buffer_dir / datetime.fromtimestamp(start + 2*i, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4'))
        stop = threading.Event()
        clock = [start - 1]
        reports = []

        class Notifications:
            def get(self, timeout):
                clock[0] += 1
                tick = clock[0] - start
                if tick == 38:
                    stop.set()
                item = {8: ('ismotion', True), 9: ('ispeople', True),
                        11: ('ispeople', False), 12: ('ismotion', False),
                        14: ('ispeople', True), 15: ('__reset__', False),
                        16: ('ismotion', True), 18: ('ismotion', False)}.get(tick)
                if item:
                    return clock[0], *item
                raise queue.Empty

        with patch('akealens_motion.time.time', lambda: clock[0]):
            controller(ctx, Notifications(), stop, lambda kind, detail: reports.append((kind, detail)))
        self.assertEqual([d.wall for k, d in reports if k == 'motion'], [start+8, start+16])
        saved = sorted(ctx.events_dir.glob('*/*.mp4'))
        self.assertEqual(len(saved), 3)
        self.assertEqual([round(sum(n for _, n in segment_intervals(p))) for p in saved], [10]*3)
        self.assertTrue(all(read_metadata(p)['final'] for p in saved))
        self.assertEqual([row for row in read_metadata(saved[1])['detections'] if row[2] == 'motion'],
                         [[start+10, start+12, 'motion'], [start+16, start+18, 'motion']])
        self.assertEqual(read_metadata(saved[-1])['detections'], [])
        self.assertTrue(save_pending(ctx))
        result = self.timeline(self.viewer, self.cameras[0])
        self.assertEqual(len(result['events']), 3)
        self.assertTrue(all(e['continuous'] for e in result['events']))
        self.assertEqual(result['detections'], [[start+8, start+18, 'motion'],
                                               [start+9, start+15, 'person']])
        self.assertFalse(self.timeline(self.viewer, self.cameras[1]).get('detections'))

    def test_clock_correction_into_a_quiet_interval_does_not_extend_a_detection(self):
        ctx = self.contexts[0]
        path, _ = self.pending(ctx, 0)
        start = datetime.fromisoformat(self.day + 'T10:00:00').timestamp()
        write_metadata(path, dict(version=1, start=start, motion=start, requested_end=start+3,
                                  continuous=True, detections=[[start, start+.1, 'person'],
                                                               [start+2, start+2.5, 'person']]))
        self.assertTrue(save_pending(ctx))
        viewer = self.client(self.viewer)
        url = '/api/timeline/1?day=' + self.day
        full = viewer.get(url).json
        self.assertEqual(full['detections'], [[start, start+2.5, 'person']])
        with patch('akealens.timeline.time', wraps=time) as clock:
            clock.time.return_value = start+1
            changed = viewer.get(url + '&known=' + full['revision']).json
            self.assertEqual(changed['detections'], [[start, start+.1, 'person']])
            clock.time.return_value = start+2.2
            self.assertEqual(viewer.get(url).json['detections'], [[start, start+2.2, 'person']])
        self.assertEqual(viewer.get(url).json['detections'], full['detections'])

    def test_publish_and_first_read_reuse_validation_for_multiple_cameras(self):
        with patch('akealens.timeline.validated_media', wraps=validated_media) as probe:
            for ctx in self.contexts:
                files = [self.pending(ctx, n) for n in range(3)]
                self.assertTrue(save_pending(ctx))
                self.assertEqual(set(self.rows(ctx)), {file_key(dst) for _, dst in files})
                self.assertTrue(all(abs(value-3)<.2 for value, _ in self.rows(ctx).values()))
                self.assertTrue(all(not src.exists() and dst.exists() for src, dst in files))
            # Until this point there were no authenticated timeline requests.
            self.state['start_timeline_recovery']()
            for ctx, cid in zip(self.contexts, self.cameras):
                result = self.timeline(self.viewer, cid)
                self.assertEqual(len(result['events']), 3)
                self.assertEqual(result['indexing'], 0)
            probe.assert_not_called()

    def test_live_activity_survives_known_revision_and_reconciles_on_index_completion(self):
        cid, other = self.cameras
        self.db.set_camera_status(cid, enabled=1)
        ctx = self.contexts[0]
        activity = RecordingActivity(ctx.data_dir.name)
        ctx = dataclasses.replace(ctx, recording_activity=activity,
                                  recording_published=self.state['invalidate_timeline_recording'])
        fake_worker = SimpleNamespace(ctx=ctx, recorder=('recording', time.time()))
        self.state['supervisor'] = SimpleNamespace(running={cid: {'worker': fake_worker}},
            recorder_status=lambda _: None, motion_state=lambda _: 'unknown')
        client = self.client(self.admin)
        url = f'/api/timeline/{cid}?day={self.day}'
        initial = client.get(url).json
        stamp = datetime.fromisoformat(f'{self.day}T10:00:00').timestamp()
        event_id = str(round(stamp * 1_000_000))
        activity.track(event_id, stamp-2, stamp+3, 'recording', time.time())
        updated = client.get(url + '&known=' + initial['revision']).json
        self.assertNotIn('events', updated)
        self.assertEqual(updated['provisional'], [{'id': event_id, 'start': stamp-2, 'end': stamp+3,
                                                   'status': 'recording'}])
        self.assertEqual(self.timeline(self.viewer, other)['provisional'], [])
        self.db.save_role('user', 'user', {f'local.{cid}': []})
        restricted = self.client(self.viewer).get(url)
        self.assertEqual(restricted.status_code, 404)

        clip, dest = self.pending(ctx, 0, metadata=False)
        renamed = clip.with_stem(clip.stem + '_' + event_id)
        clip.rename(renamed)
        dest = dest.with_stem(dest.stem + '_' + event_id)
        write_metadata(renamed, {'version':1, 'start':stamp, 'motion':stamp, 'requested_end':stamp+3})
        activity.acknowledge(event_id, renamed, time.time())
        with patch('akealens_motion.store_duration', side_effect=sqlite3.OperationalError('busy')), \
                patch.object(self.indexer, 'enqueue') as enqueue:
            ctx = dataclasses.replace(ctx, index_recording=enqueue)
            self.assertTrue(save_pending(ctx))
            args, kwargs = enqueue.call_args
            pending = client.get(url + '&known=' + initial['revision']).json
        self.assertEqual(pending['events'], [])
        self.assertEqual(pending['unplaced'], [])
        self.assertEqual([(row['id'], row['status']) for row in pending['provisional']], [(event_id,'processing')])

        mtime = dest.parent.stat().st_mtime_ns
        self.indexer.process(*args, kwargs['proof'])
        self.assertEqual(dest.parent.stat().st_mtime_ns, mtime)
        ready = client.get(url + '&known=' + pending['revision']).json
        self.assertEqual(ready['provisional'], [])
        self.assertEqual([e['recording_id'] for e in ready['events']], [event_id])
        with client.get(ready['events'][0]['url']) as media:
            self.assertEqual(media.status_code, 200)

    def test_transient_index_write_failure_reuses_proof(self):
        ctx = self.contexts[0]
        src, dest = self.pending(ctx, 0)
        with patch('akealens_motion.store_duration', side_effect=sqlite3.OperationalError('locked')), \
                patch('akealens.timeline.validated_media', wraps=validated_media) as probe:
            self.assertTrue(save_pending(ctx))
            self.assertFalse(src.exists())
            self.wait_for(lambda: file_key(dest) in self.rows(ctx))
            self.assertAlmostEqual(self.rows(ctx)[file_key(dest)][0], 3, delta=.2)
            probe.assert_not_called()

    def test_publication_and_concurrent_timeline_read_are_serialized(self):
        from timeline_index import store_duration
        ctx = self.contexts[0]
        _, dest = self.pending(ctx, 0)
        started, resume = threading.Event(), threading.Event()
        def slow_index(*args):
            started.set()
            if not resume.wait(5):
                raise AssertionError('publication test timed out')
            return store_duration(*args)
        with patch('akealens_motion.store_duration', side_effect=slow_index), \
                ThreadPoolExecutor(max_workers=2) as pool:
            writer = pool.submit(save_pending, ctx)
            try:
                self.assertTrue(started.wait(5))
                reader = pool.submit(self.timeline, self.viewer, self.cameras[0])
                self.assertTrue(dest.exists())
                self.assertFalse(reader.done())
            finally:
                resume.set()
            self.assertTrue(writer.result(timeout=5))
            result = reader.result(timeout=5)
            self.assertEqual(len(result['events']), 1)
            self.assertEqual(result['indexing'], 0)

    def test_locked_cache_publication_and_restart_recovery(self):
        ctx = self.contexts[0]
        _, existing = self.pending(ctx, 0)
        self.assertTrue(save_pending(ctx))
        existing_entry = self.rows(ctx)[file_key(existing)]
        clip, dest = self.pending(ctx, 1)
        # Simulate a recorder crash after publication, before any retry callback.
        with closing(sqlite3.connect(self.index(ctx))) as locked:
            locked.execute('BEGIN EXCLUSIVE')
            self.assertTrue(save_pending(dataclasses.replace(ctx, index_recording=None)))
            self.assertTrue(dest.exists())
            self.assertFalse(clip.exists())
            self.assertEqual(self.client(self.viewer).get(f'/api/timeline/{self.cameras[0]}?day={self.day}').status_code, 200)
            locked.rollback()
        self.assertNotIn(file_key(dest), self.rows(ctx))
        self.new_app()
        ctx = self.contexts[0]
        with patch('akealens.timeline.validated_media', wraps=validated_media) as probe:
            self.state['start_timeline_recovery']()
            self.wait_for(lambda: file_key(dest) in self.rows(ctx))
            self.assertEqual(self.rows(ctx)[file_key(existing)], existing_entry)
            self.assertAlmostEqual(self.rows(ctx)[file_key(dest)][0], 3, delta=.2)
            probe.assert_called_once_with(dest, read_metadata(dest))

    def test_uncertain_identity_and_invalid_archive_are_checked_in_background(self):
        ctx = self.contexts[0]
        _, dest = self.pending(ctx, 0)
        bad_pending, bad_dest = self.pending(ctx, 1, bad=True)
        with patch('akealens_storage.local.os.link', side_effect=OSError('different filesystem')):
            self.assertFalse(save_pending(ctx))
        self.assertTrue(bad_pending.exists())
        self.assertFalse(bad_dest.exists())
        self.wait_for(lambda: file_key(dest) in self.rows(ctx))
        first_key = file_key(dest)
        # A manually replaced archive file must never inherit its prior duration.
        dest.write_bytes(b'not an MP4')
        self.assertNotEqual(file_key(dest), first_key)
        self.state['start_timeline_recovery']()
        self.wait_for(lambda: file_key(dest) in self.rows(ctx))
        self.assertIsNone(self.rows(ctx)[file_key(dest)][0])
        self.assertEqual(self.timeline(self.viewer, self.cameras[0])['events'], [])
        self.assertTrue(dest.exists())

    def test_hidden_and_removed_recordings_cannot_be_resurrected(self):
        ctx, other = self.contexts
        _, hidden = self.pending(ctx, 0)
        _, removed = self.pending(other, 0)
        save_pending(ctx)
        save_pending(other)
        admin = self.client(self.admin)
        event = self.timeline(self.admin, self.cameras[0])['events'][0]
        response = admin.post(event['action_url'], json={'action': 'delete', 'identity': event['identity'],
                              'confirm': True}, headers={'X-CSRF-Token': 'test'})
        self.assertEqual(response.status_code, 200)
        # A missing index entry on a hidden recording remains hidden after recovery.
        for camera in (ctx, other):
            with closing(connect_index(self.index(camera))) as cache, cache:
                cache.execute('DELETE FROM durations')
        started, resume = threading.Event(), threading.Event()
        def validate(path, metadata):
            if path == removed:
                started.set()
                if not resume.wait(5):
                    raise AssertionError('retention race timed out')
            return validated_media(path, metadata)
        removed_key = file_key(removed)
        with patch('akealens.timeline.validated_media', side_effect=validate):
            self.state['start_timeline_recovery']()
            try:
                self.assertTrue(started.wait(8))
                # Simulate the same file-removal boundary used by retention
                # while keeping the first camera's hidden recording.
                with self.state['archive_lifecycle_lock']:
                    other.storage.remove(self.day, removed.name)
            finally:
                resume.set()
            self.wait_for(lambda: file_key(hidden) in self.rows(ctx))
            self.wait_for(lambda: not self.indexer.pending)
        self.assertFalse(removed.exists())
        self.assertNotIn(removed_key, self.rows(other))
        self.assertTrue(is_deleted(deletion_rows(self.db, self.cameras[0]), hidden))
        self.assertEqual(self.timeline(self.viewer, self.cameras[0])['events'], [])
        self.assertTrue(self.timeline(self.admin, self.cameras[0])['events'][0]['deleted'])

    def test_retention_removes_duration_entry_for_removed_file(self):
        ctx = self.contexts[0]
        _, dest = self.pending(ctx, 0)
        save_pending(ctx)
        key = file_key(dest)
        with self.state['archive_lifecycle_lock']:
            run_local_retention(dataclasses.replace(self.settings, local_keep_days=1),
                                self.db, None, None, datetime(2024, 10, 10))
        self.assertFalse(dest.exists())
        self.assertNotIn(key, self.rows(ctx))
