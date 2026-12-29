"""Camera deletion, retention and conditional timeline responses on temporary archives."""
import importlib.util
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.cameras import camera_data_dir, remove_camera_files
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database, SCHEMA_VERSION
from akealens.retention import run_local_retention
from akealens_storage.local import LocalStorage


class ArchiveLifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = Settings(data_dir=self.root, secret_key='test', encryption_key=Vault.generate_key())
        self.db = Database(self.root / 'tapo.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.uid = self.db.add_user('local', 'admin', 'Admin', 'admin', 'hash')
        self.cid = self.db.add_camera(0, 'Cam', 'localhost', 554, 2020, 'stream1', 'u', 'p')
        self.cam = self.db.camera_by_id(self.cid)
        self.work = camera_data_dir(self.settings, self.cam)
        self.work.mkdir(parents=True)
        self.archive = Path(self.settings.local_root) / '0' / f'camera-{self.cid}'
        self.day = self.archive / 'Tapo 2026-10-01'
        self.day.mkdir(parents=True)

    def delete(self, supervisor=None):
        remove_camera_files(self.settings, self.db, self.db.camera_by_id(self.cid), supervisor, self.uid)

    def test_restart_preserves_camera_and_is_idempotent(self):
        self.db.set_camera_status(self.cid, enabled=1, ptz_inverted=1)
        before = self.db.camera_by_id(self.cid)
        for _ in range(2):
            self.db.migrate()
            self.assertEqual(self.db._one('SELECT version FROM schema_version')['version'], SCHEMA_VERSION)
            self.assertEqual(self.db.camera_by_id(self.cid), before)
            self.assertIsNone(self.db.camera_deletion(self.cid))

    @unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask required')
    def test_pending_deletion_blocks_new_archive_requests(self):
        from akealens.app import create_app
        from session_fixture import authenticate_fixture
        app = create_app(self.settings, self.db)
        app.testing = True
        client = app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(self.db, session, self.uid)
        self.db.begin_camera_deletion(self.cid, self.archive)
        self.assertEqual(client.get(f'/api/timeline/{self.cid}?day=2026-10-01').status_code, 404)
        self.assertEqual(client.get(f'/media/{self.cid}/2026-10-01/test.mp4').status_code, 404)
        self.assertEqual(client.get(f'/pending/{self.cid}/20261001/100000.mp4').status_code, 404)

    @unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask required')
    def test_timeline_and_deletion_share_lifecycle_lock(self):
        import threading
        from akealens.app import create_app
        from session_fixture import authenticate_fixture
        app = create_app(self.settings, self.db)
        app.testing = True
        lock = app.extensions['akealens']['archive_lifecycle_lock']
        entered = threading.Event()
        finished = threading.Event()
        results = []
        def request_delete():
            with app.test_client() as client:
                with client.session_transaction() as session:
                    authenticate_fixture(self.db, session, self.uid)
                entered.set()
                results.append(client.post(f'/cameras/{self.cid}/delete',
                                           data={'csrf_token': 'test', 'confirm': 'yes'}).status_code)
            finished.set()
        with lock:
            thread = threading.Thread(target=request_delete, daemon=True)
            thread.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(finished.wait(.1))
            self.assertTrue(self.work.exists())
        thread.join(5)
        self.assertTrue(finished.is_set())
        self.assertEqual(results, [302])
        self.assertFalse(self.work.exists())

    def test_stop_failure_and_disconnected_disk_retry(self):
        self.db.set_camera_status(self.cid, enabled=1, last_upload=123)
        supervisor = Mock()
        supervisor.stop_for_deletion.side_effect = OSError('busy')
        with self.assertRaises(OSError):
            self.delete(supervisor)
        self.db.set_camera_status(self.cid, enabled=1, status='online')
        self.assertEqual(self.db.all_enabled_cameras(), [])
        self.assertEqual(self.db.camera_by_id(self.cid)['status'], 'deletion_pending')
        self.archive.rename(self.root / 'unmounted')
        with self.assertRaises(OSError):
            self.delete()
        self.assertTrue(self.work.exists())
        (self.root / 'unmounted').rename(self.archive)
        self.delete()
        self.assertFalse(self.work.exists())
        self.assertFalse(self.archive.exists())
        self.assertIsNone(self.db.camera_by_id(self.cid))

    def test_only_committed_deletion_releases_named_and_anonymous_segments(self):
        from akealens.supervisor import Supervisor
        from camera_context import CameraContext
        from recording_buffer import MemoryBudget, SegmentSpool
        from types import SimpleNamespace
        ctx = CameraContext('camera', 'localhost', data_dir=self.work)
        ctx.ensure_dirs()
        ram = self.root / 'ram'
        ram.mkdir()
        budget = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True), ram,
                              mounted=lambda _: True, constraints=lambda: [('linux', 2**30, 2**29)])
        spool = SegmentSpool(ctx, budget)
        spool.receive('20261212_110000Z.mp4', [bytes(4096)])
        with patch.object(spool, '_file', side_effect=OSError('no inodes')):
            spool.receive('20261212_110010Z.mp4', [bytes(225280)])
        anon = next(iter(spool.anonymous.values()))[0]
        spool.close()
        supervisor = Mock(buffer_budget=budget)
        supervisor.forget_deleted_buffer.side_effect = lambda p: Supervisor.forget_deleted_buffer(supervisor, p)
        with patch.object(self.db, 'delete_camera', return_value=False), self.assertRaises(OSError):
            self.delete(supervisor)
        self.assertEqual(budget.used, 229376)
        self.assertFalse(anon.stream.closed)
        self.assertTrue(spool.ram_dir.is_dir())
        self.delete(supervisor)
        self.assertEqual(budget.used, 0)
        self.assertTrue(anon.stream.closed)
        self.assertFalse(spool.ram_dir.exists())
        self.assertFalse(budget.owners or budget.anonymous)

    def test_interrupted_staged_deletion(self):
        other = self.archive.with_name('camera-999')
        other.mkdir()
        with patch('akealens.cameras.shutil.rmtree', side_effect=PermissionError('read only')):
            with self.assertRaises(PermissionError):
                self.delete()
        self.assertEqual(self.db.camera_deletion(self.cid)['phase'], 'staged')
        volume = Path(self.settings.local_root)
        volume.rename(self.root / 'detached')
        volume.mkdir()
        with self.assertRaises(OSError):
            self.delete()
        volume.rmdir()
        (self.root / 'detached').rename(volume)
        self.delete()
        self.assertTrue(other.is_dir())
        self.assertFalse(self.work.exists())
        self.assertEqual(list(other.parent.iterdir()), [other])

    def test_quota_and_age_share_one_inventory(self):
        from dataclasses import replace
        limits = replace(self.settings, local_keep_days=7, local_quota_gb=12/1024**3, disk_min_free_gb=0)
        for day, sizes in [(self.day, [5]), (self.archive/'Tapo 2026-10-15', [6, 7])]:
            day.mkdir(exist_ok=True)
            for i, size in enumerate(sizes):
                (day / f'{i}.mp4').write_bytes(bytes(size))
        with patch.object(LocalStorage, 'inventory', autospec=True, side_effect=LocalStorage.inventory) as inventory:
            status = run_local_retention(limits, self.db, None, None, datetime(2026, 10, 16))
        inventory.assert_called_once()
        self.assertEqual(status['shared']['used'], 7)
        self.assertEqual(status['shared']['trimmed'], 1)
        self.assertFalse(self.day.exists())

    @unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask required')
    def test_admin_can_retry_failed_http_deletion_after_restart(self):
        from akealens.app import create_app
        from session_fixture import authenticate_fixture

        def admin_client(db):
            app = create_app(self.settings, db)
            app.testing = True
            client = app.test_client()
            with client.session_transaction() as session:
                authenticate_fixture(db, session, self.uid)
            return client

        url = f'/cameras/{self.cid}/delete'
        form = {'csrf_token': 'test', 'confirm': 'yes'}
        client = admin_client(self.db)
        with patch('akealens.cameras.shutil.rmtree', side_effect=PermissionError('read only')):
            self.assertEqual(client.post(url, data=form).status_code, 409)
        self.db = Database(self.root / 'tapo.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        response = admin_client(self.db).post(url, data=form)
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.db.camera_by_id(self.cid))
        self.assertFalse(self.work.exists())
        self.assertFalse(self.archive.exists())

    @unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask required')
    def test_warm_timeline_and_invalidation(self):
        from akealens import timeline
        from akealens.app import create_app
        from session_fixture import authenticate_fixture
        from contextlib import closing
        app = create_app(self.settings, self.db)
        app.testing = True
        client = app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(self.db, session, self.uid)
        count = 1000
        index = self.work / 'timeline-index.sqlite3'
        with closing(timeline.connect_index(index)) as db, db:
            for i in range(count):
                name = f'Tapo 2026-10-01 event 10-{i//60:02}-{i%60:02}.mp4'
                file = self.day / name
                file.touch()
                db.execute('INSERT INTO durations VALUES(?,?,?)', (timeline.file_key(file), 3, 0))
        url = f'/api/timeline/{self.cid}?day=2026-10-01'
        queries = []
        connect = timeline.connect_index
        def traced(path):
            db = connect(path)
            db.set_trace_callback(queries.append)
            return db
        with patch.object(timeline, 'connect_index', side_effect=traced), \
                patch.object(timeline, 'file_key', wraps=timeline.file_key) as stat:
            first = client.get(url).get_json()
            self.assertEqual(len(first['events']), count)
            self.assertEqual(stat.call_count, count)
            self.assertEqual(sum(q.startswith('SELECT key, value') for q in queries), 2)
            stat.reset_mock()
            queries.clear()
            warm = client.get(url + '&known=' + first['revision']).get_json()
            self.assertEqual(warm['revision'], first['revision'])
            self.assertIn('camera', warm)
            self.assertNotIn('events', warm)
            stat.assert_not_called()
            self.assertEqual(queries, [])
            file.unlink()
            new = client.get(url + '&known=' + first['revision']).get_json()
            self.assertEqual(len(new['events']), count - 1)
            self.assertNotEqual(first['revision'], new['revision'])

    @unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask required')
    def test_indexed_invalid_recording_reuses_snapshot_until_retry_or_validation(self):
        from contextlib import closing
        from akealens import timeline
        from akealens.app import create_app
        from recording_validation import Media, media_identity
        from session_fixture import authenticate_fixture

        app = create_app(self.settings, self.db)
        client = app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(self.db, session, self.uid)
        indexer = app.extensions['akealens']['timeline_indexer']
        self.addCleanup(indexer.thread.join, 2)
        self.addCleanup(indexer.close)
        index = self.work / 'timeline-index.sqlite3'
        clip = self.day / 'Tapo 2026-10-01 event 10-00-00.mp4'
        clip.touch()
        valid = self.day / 'Tapo 2026-10-01 event 11-00-00.mp4'
        valid.touch()
        key = timeline.file_key(clip)
        start = timeline.time.time()
        with closing(timeline.connect_index(index)) as db, db:
            db.execute('INSERT INTO durations VALUES(?,?,?)',
                       (key, None, start - timeline.INVALID_RETRY_SECONDS + 15))
            db.execute('INSERT INTO durations VALUES(?,?,?)', (timeline.file_key(valid), 4, start))
        url = f'/api/timeline/{self.cid}?day=2026-10-01'
        first = client.get(url).get_json()
        self.assertEqual(first['errors'], 1)
        self.assertEqual(first['indexing'], 0)
        self.assertEqual(len(first['events']), 1)
        self.assertEqual(first['unplaced'][0]['reason'], 'recording_invalid')
        known = url + '&known=' + first['revision']
        with patch.object(timeline, 'safe_day_files', wraps=timeline.safe_day_files) as scan:
            warm = client.get(known).get_json()
            self.assertEqual(warm['revision'], first['revision'])
            self.assertNotIn('events', warm)
            scan.assert_not_called()
        # A newly stored proof invalidates the snapshot even before the retry deadline.
        proof = (Media(3, ()), None, media_identity(clip.stat()))
        with patch.object(timeline, 'indexed_media', return_value=None):
            indexer.process(index, clip, key, proof)
        recovered = client.get(known).get_json()
        self.assertNotEqual(recovered['revision'], first['revision'])
        self.assertEqual(recovered['errors'], 0)
        self.assertEqual(len(recovered['events']), 2)

        # Recreate the negative index row and verify polling resumes exactly when it expires.
        with closing(timeline.connect_index(index)) as db, db:
            db.execute('UPDATE durations SET value=NULL,checked=? WHERE key=?',
                       (start - timeline.INVALID_RETRY_SECONDS + 15, key))
        app.extensions['akealens']['invalidate_timeline_recording'](clip)
        current = client.get(url).get_json()
        with patch.object(timeline.time, 'time', return_value=start + 15), patch.object(indexer, 'enqueue') as enqueue:
            expired = client.get(url + '&known=' + current['revision']).get_json()
            self.assertNotEqual(expired['revision'], current['revision'])
            self.assertEqual(expired['indexing'], 1)
            enqueue.assert_called_once_with(index, clip, key)

    @unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask required')
    def test_transient_index_failure_is_not_cached(self):
        from contextlib import closing
        from sqlite3 import OperationalError
        from akealens import timeline
        from akealens.app import create_app
        from session_fixture import authenticate_fixture

        app = create_app(self.settings, self.db)
        client = app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(self.db, session, self.uid)
        clip = self.day / 'Tapo 2026-10-01 event 10-00-00.mp4'
        clip.touch()
        with closing(timeline.connect_index(self.work / 'timeline-index.sqlite3')) as db, db:
            db.execute('INSERT INTO durations VALUES(?,?,?)', (timeline.file_key(clip), 3, 0))
        url = f'/api/timeline/{self.cid}?day=2026-10-01'
        with patch.object(timeline, 'connect_index', side_effect=OperationalError('busy')):
            failed = client.get(url).get_json()
        self.assertEqual(failed['errors'], 1)
        recovered = client.get(url + '&known=' + failed['revision']).get_json()
        self.assertNotEqual(recovered['revision'], failed['revision'])
        self.assertEqual(recovered['errors'], 0)
        self.assertEqual(len(recovered['events']), 1)
