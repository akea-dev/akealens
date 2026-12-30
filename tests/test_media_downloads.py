"""Regression for large downloads, seeks, resume, and slow clients.
Run with Flask and Waitress installed: python -m unittest discover -s tests -p test_media_downloads.py -v
No physical camera, recording, or external service is used.
"""
import hashlib
import http.client
import importlib.util
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.http_config import WAITRESS_OUTPUT


class BufferSettings(unittest.TestCase):
    def test_range_chunks_below_spill_threshold(self):
        self.assertLessEqual(WAITRESS_OUTPUT['outbuf_high_watermark'], 512 * 1024)
        self.assertGreater(WAITRESS_OUTPUT['outbuf_overflow'],
                           WAITRESS_OUTPUT['outbuf_high_watermark'] + 1024 * 1024)
        self.assertIn('/tmp:size=32m', (Path(__file__).resolve().parents[1] / 'compose.yaml').read_text())


@unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask not installed')
class MediaTests(unittest.TestCase):
    def setUp(self):
        from akealens.app import create_app
        from akealens.config import Settings
        from akealens.crypto import Vault
        from akealens.db import Database
        from akealens.cameras import camera_data_dir
        from akealens.auth_local import hash_password

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        settings = Settings(data_dir=root, secret_key='test-only', encryption_key=Vault.generate_key())
        db = Database(root / 'tapo.db')
        self.addCleanup(db.close)
        db.migrate()
        a = db.add_user('local', 'admin', 'Admin', 'admin', hash_password('admin-test-pw'))
        u = db.add_user('local', 'viewer', 'Viewer', 'user', hash_password('viewer-test-pw'))
        cid = db.add_camera(a, 'Test Camera', '192.168.1.10', 554, 2020, 'stream1', 'u', 'p')
        cam = db.camera_by_id(cid)
        self.db, self.uid, self.cid = db, u, cid
        self.settings = settings
        self.app = create_app(settings, db); self.app.testing = True
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            from session_fixture import authenticate_fixture
            authenticate_fixture(db,sess,u)
            sid = sess['sid']
        self.day = '2026-12-05'
        self.filename = 'Tapo 2026-12-05 event 09-30-00.mp4'
        archive = root / 'videos' / str(cam['user_id']) / f'camera-{cid}' / f'Tapo {self.day}'
        archive.mkdir(parents=True)
        self.path = archive / self.filename
        self.path.write_bytes(bytes(range(256)) * 32)
        self.media = f'/media/{cid}/{self.day}/{quote(self.filename)}'
        pending = camera_data_dir(settings, cam) / 'events' / '20261205'
        pending.mkdir(parents=True)
        self.pending_path = pending / '093000.mp4'
        self.pending_path.write_bytes(self.path.read_bytes())
        validation = patch('akealens.pending.validated_duration', return_value=1)
        validation.start()
        self.addCleanup(validation.stop)
        self.pending = f'/pending/{cid}/20261205/093000.mp4'
        manager = self.app.extensions['akealens']['exports']
        # A ready export is a fixture, not a live FFmpeg process.
        jid = 'b' * 32
        folder = manager.root / jid; folder.mkdir(parents=True)
        self.export_path = folder / 'day.mp4'
        self.export_path.write_bytes(self.path.read_bytes())
        manager.jobs[jid] = dict(uid=(u, db.user_by_id(u)['auth_version'], sid), cid=cid,
                                 day=self.day, status='ready', updated=time.time(), count=1)
        self.export = f'/api/export/download/{jid}'
        # Avoid cleanup on low free space in the test environment.
        prune_patch = patch.object(manager, 'prune', lambda: None)
        prune_patch.start()
        self.addCleanup(prune_patch.stop)

    def test_offers_overlap_and_late_answers_are_discarded(self):
        from akealens.gateway import Gateway
        from session_fixture import authenticate_fixture
        from test_gateway import sdp
        from akealens.app import create_app

        other = self.db.add_camera(0, 'Other', '192.168.1.11', 554, 2020, 'stream1', 'u', 'p')
        for cid in (other, self.cid):
            self.db.set_camera_status(cid, enabled=1)
        with patch('akealens.cameras.safe_context'):
            app = create_app(self.settings, self.db)
        state = app.extensions['akealens']
        gateway = state['gateway'] = Gateway()
        gateway.enabled = True
        a, b = app.test_client(), app.test_client()
        for client in (a, b):
            with client.session_transaction() as sess:
                authenticate_fixture(self.db, sess, self.uid)

        def offer(client, cid):
            return client.post(f'/cameras/{cid}/webrtc', data=dict(sdp=sdp(), csrf_token='test')).status_code

        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(gateway, 'source'), patch.object(gateway, '_terminate'):
            for cause in ('restart', 'edit', 'permission', 'logout', 'password'):
                with self.subTest(cause=cause):
                    with a.session_transaction() as sess:
                        authenticate_fixture(self.db, sess, self.uid)
                        sid = sess['sid']
                    entered, resume = threading.Event(), threading.Event()
                    def slow(*args, **kwargs):
                        if not entered.is_set():
                            entered.set()
                            self.assertTrue(resume.wait(4))
                        return b'v=0'

                    with patch('akealens.gateway.api', side_effect=slow):
                        pending = pool.submit(offer, a, self.cid)
                        try:
                            self.assertTrue(entered.wait(2))
                            self.assertEqual(offer(b, self.cid), 429)
                            self.assertEqual(offer(b, other), 200)
                            if cause == 'restart':
                                with gateway.lock:
                                    gateway.viewers.clear()
                                    gateway.registered.clear()
                            elif cause == 'edit':
                                self.db.set_camera_status(self.cid, host='192.0.2.2')
                            elif cause == 'permission':
                                self.db.save_role('user', 'user', {f'local.{self.cid}': []})
                            elif cause == 'logout':
                                app.revoke_session(self.uid, sid)
                            else:
                                response = b.post('/profile/password', data=dict(csrf_token='test',
                                    current='viewer-test-pw', password='new-password', confirm='new-password'))
                                self.assertEqual(response.status_code, 302)
                                self.assertFalse(gateway.viewers)
                        finally:
                            resume.set()
                        self.assertNotEqual(pending.result(timeout=3), 200)
                        self.assertFalse(any(k[1] == self.cid for k in gateway.viewers))
                        self.db.save_role('user', 'user', {})

    def test_recorder_changes_are_retryable_but_expiry_and_revocation_deny(self):
        from unittest.mock import Mock
        from akealens.app import create_app
        from akealens.gateway import Gateway
        from akealens.live_source import RecorderFeed
        from camera_context import CameraContext
        from session_fixture import authenticate_fixture
        from test_gateway import sdp

        self.db.set_camera_status(self.cid, enabled=1)
        ctx = CameraContext(name=f'camera-{self.cid}', host='192.0.2.10', stream='stream1')
        with patch('akealens.cameras.safe_context', return_value=ctx):
            self.app = create_app(self.settings, self.db)
        self.client = self.app.test_client()
        gateway = self.app.extensions['akealens']['gateway'] = Gateway()
        gateway.enabled = True
        gateway.proc = Mock(poll=lambda: None)
        gateway._terminate = Mock()
        other = self.app.test_client()
        with other.session_transaction() as sess:
            authenticate_fixture(self.db, sess, self.uid)
            other_key = self.uid, self.cid, sess['sid']
        form = dict(sdp=sdp(), csrf_token='test', quality='sd')
        url = f'/cameras/{self.cid}/webrtc'
        change = None

        def rotate():
            feed = RecorderFeed(0)
            feed.publish(ctx)
            self.addCleanup(feed.retire, ctx)

        def source(*args):
            name = f'camera_{self.cid}_sd'
            gateway.registered.setdefault(name, ['test'])
            if change == 'registration':
                rotate()
            return name

        def answer(*args, **kwargs):
            if change == 'answer':
                rotate()
            if change == 'profile':
                self.db.set_camera_status(self.cid, stream='stream2')
            if change == 'replacement':
                gateway.registered[f'camera_{self.cid}_sd'] = ['replacement']
            if change == 'expiry':
                self.db._run('UPDATE login_sessions SET expires=0 WHERE id=?', (key[2],))
            if change == 'permission':
                self.db.save_role('user', 'user', {f'local.{self.cid}': []})
            return b'v=0'

        with patch.object(gateway, 'source', side_effect=source), \
                patch('akealens.gateway.api', side_effect=answer):
            rotate()
            self.assertEqual(other.post(url, data=form).status_code, 200)
            with self.client.session_transaction() as sess:
                authenticate_fixture(self.db, sess, self.uid)
                key = self.uid, self.cid, sess['sid']
            self.assertEqual(self.client.post(url, data=form).status_code, 200)
            for change in ('registration', 'answer', 'replacement', 'profile'):
                with self.subTest(change=change):
                    result = self.client.post(url, data=form)
                    self.assertEqual(result.status_code, 409)
                    self.assertNotIn('sdp', result.json)
                    self.assertEqual(set(gateway.viewers), {key, other_key})
                    gateway._terminate.assert_not_called()
                    self.assertEqual(self.client.get('/profile').status_code, 200)
                    change = None
                    self.assertEqual(self.client.post(url, data=form).status_code, 200)
            for change in ('expiry', 'permission'):
                with self.subTest(change=change):
                    with self.client.session_transaction() as sess:
                        authenticate_fixture(self.db, sess, self.uid)
                        key = self.uid, self.cid, sess['sid']
                    gateway._terminate.reset_mock()
                    result = self.client.post(url, data=form)
                    self.assertEqual(result.status_code, 401)
                    self.assertNotIn('sdp', result.json)
                    gateway._terminate.assert_called_once()
                    self.assertFalse(gateway.viewers)
                    self.assertIn(self.client.post(url, data=form).status_code, (400,401,404))

    def test_webrtc_session_revocation(self):
        from akealens.gateway import Gateway
        from session_fixture import authenticate_fixture
        from test_gateway import sdp
        from akealens.app import create_app

        with patch('akealens.cameras.safe_context'):
            self.app = create_app(self.settings, self.db)
        self.app.testing = True

        for action in ('single', 'others', 'logout', 'password'):
            with self.subTest(action=action):
                gateway = self.app.extensions['akealens']['gateway'] = Gateway()
                gateway.enabled = True
                self.db.set_camera_status(self.cid, enabled=1)
                viewer, control = self.app.test_client(), self.app.test_client()
                for client in (control, viewer):
                    with client.session_transaction() as sess:
                        authenticate_fixture(self.db, sess, self.uid)
                        sid = sess['sid']
                url = f'/cameras/{self.cid}/webrtc'
                form = dict(sdp=sdp(), csrf_token='test')
                with patch.object(gateway, 'source'), \
                        patch('akealens.gateway.api', return_value=b'v=0'), patch.object(gateway, '_terminate') as stop:
                    self.assertEqual(viewer.post(url, data=form).status_code, 200)
                    self.assertIn((self.uid, self.cid, sid), gateway.viewers)
                    # The controller has never requested live media.
                    viewer.post('/profile/sessions/revoke', data=dict(sid='others', csrf_token='test'))
                    stop.assert_not_called()
                    with control.session_transaction() as sess:
                        authenticate_fixture(self.db, sess, self.uid)
                    if action == 'logout':
                        response = viewer.post('/logout', data=dict(csrf_token='test'))
                    elif action == 'password':
                        response = control.post('/profile/password', data=dict(csrf_token='test',
                            current='viewer-test-pw', password='new-password', confirm='new-password'))
                    else:
                        response = control.post('/profile/sessions/revoke',
                            data=dict(sid=sid if action == 'single' else 'others', csrf_token='test'))
                    self.assertEqual(response.status_code, 302)
                    stop.assert_called_once()
                    self.assertFalse(gateway.viewers)
                    self.assertIn(viewer.post(url, data=form).status_code, (400, 401))
                    self.assertEqual(control.get('/profile').status_code, 200)

    def test_revocation_stops_open_archive_and_export_responses(self):
        self.db.add_camera(0, 'Other', '192.168.88.75', 554, 2020, 'stream1', 'u', 'p')
        for url, path in ((self.media, self.path), (self.export, self.export_path)):
            with self.subTest(url=url):
                path.write_bytes(b'x' * 100_000)
                with self.client.get(url, buffered=False) as response:
                    self.assertEqual(response.status_code, 200)
                    iterator = iter(response.response)
                    self.assertLess(len(next(iterator)), 100_000)
                    self.db.save_role('user', 'user', {f'local.{self.cid}': []})
                    self.assertEqual(list(iterator), [])
                self.assertEqual(self.client.get(url).status_code, 404)
                self.db.save_role('user', 'user', {})

    def test_media_authorization_query_count_is_independent_of_range_length(self):
        self.path.write_bytes(b'x' * 1_048_576)
        with patch.object(self.db, 'camera_session_expiry', wraps=self.db.camera_session_expiry) as access:
            for end in (8191, 1_048_575):
                with self.subTest(end=end):
                    with self.client.get(self.media, headers={'Range': f'bytes=0-{end}'}, buffered=False) as response:
                        self.assertEqual(response.status_code, 206)
                        self.assertEqual(sum(map(len, response.response)), end + 1)
                    access.assert_called_once()  # shared across both ranges, never per block
                    self.assertFalse(self.db._media_access)
            for method, headers, status in (
                ('HEAD', {}, 200),
                ('GET', {'Range': 'bytes=2097152-'}, 416),
            ):
                with self.client.open(self.media, method=method, headers=headers) as response:
                    self.assertEqual(response.status_code, status)
                self.assertFalse(self.db._media_access)

    def test_session_revocation_targets_only_the_selected_session(self):
        from session_fixture import authenticate_fixture

        self.path.write_bytes(b'x' * 100_000)
        with self.client.session_transaction() as sess:
            kept_sid = sess['sid']
        other = self.app.test_client()
        with other.session_transaction() as sess:
            authenticate_fixture(self.db, sess, self.uid)
            other_sid = sess['sid']
        self.assertNotEqual(kept_sid, other_sid)
        cases = (lambda: self.db.revoke_login_sessions(self.uid, except_id=kept_sid),
                 lambda: self.db.revoke_login_session(self.uid, other_sid))
        for revoke in cases:
            with self.client.get(self.media, buffered=False) as kept, other.get(self.media, buffered=False) as stopped:
                self.assertEqual(kept.status_code, 200)
                self.assertEqual(stopped.status_code, 200)
                stopped_chunks = iter(stopped.response)
                self.assertLess(len(next(stopped_chunks)), 100_000)
                revoke()
                self.assertEqual(list(stopped_chunks), [])
                self.assertEqual(sum(map(len, kept.response)), 100_000)
            self.assertFalse(self.db._media_access)
            self.assertEqual(other.get(self.media, headers={'Range': 'bytes=8192-'}).status_code, 302)
            with other.session_transaction() as sess:
                authenticate_fixture(self.db, sess, self.uid)
                other_sid = sess['sid']

    def test_deactivation_camera_deletion_and_session_expiry_stop_streaming(self):
        self.path.write_bytes(b'x' * 100_000)
        with self.client.get(self.media, buffered=False) as response:
            iterator = iter(response.response)
            next(iterator)
            access = next(iter(self.db._media_access))
            with patch('akealens.db.time.time', return_value=access.expires):
                self.assertEqual(list(iterator), [])
        self.assertFalse(self.db._media_access)

        with self.client.get(self.media, buffered=False) as response:
            iterator = iter(response.response)
            next(iterator)
            self.db.begin_camera_deletion(self.cid, self.path.parent.parent)
            self.assertEqual(list(iterator), [])
            self.assertEqual(self.client.get(self.media, headers={'Range': 'bytes=8192-'}).status_code, 404)
        self.assertFalse(self.db._media_access)

        self.db._run('DELETE FROM camera_deletions WHERE camera_id=?', (self.cid,))
        with self.client.get(self.media, buffered=False) as response:
            iterator = iter(response.response)
            next(iterator)
            self.db.manage_user(self.uid, active=False)
            self.assertEqual(list(iterator), [])
        self.assertFalse(self.db._media_access)

    def test_registration_is_serialized_with_camera_access_removal(self):
        self.db.add_camera(0, 'Other', '192.168.88.75', 554, 2020, 'stream1', 'u', 'p')
        with self.client.session_transaction() as session:
            sid = session['sid']
        entered, unblock, attempting = threading.Event(), threading.Event(), threading.Event()
        original = self.db.camera_session_expiry

        def authorize(*args):
            expiry = original(*args)
            entered.set()
            if not unblock.wait(3):
                raise RuntimeError('test authorization blocked')
            return expiry

        def revoke():
            attempting.set()
            return self.db.save_role('user', 'user', {f'local.{self.cid}': []})

        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(self.db, 'camera_session_expiry', authorize):
            opening = pool.submit(self.db.open_media_access, self.uid, self.cid, sid)
            try:
                self.assertTrue(entered.wait(2))
                removing = pool.submit(revoke)
                self.assertTrue(attempting.wait(2))
            finally:
                unblock.set()
            access = opening.result(timeout=3)
            self.assertEqual(removing.result(timeout=3)[:2], ('user', [self.uid]))
            self.assertIsNotNone(access)
            self.assertFalse(access.allowed())
            self.db.close_media_access(access)
        self.assertIsNone(self.db.open_media_access(self.uid, self.cid, sid))

    def test_export_retention_and_expiry(self):
        from akealens.daily_export import Exports
        from types import SimpleNamespace
        manager = self.app.extensions['akealens']['exports']
        jid = 'b' * 32
        job = manager.jobs[jid]
        job['updated'] = 1000
        with patch('akealens.daily_export.time.time', return_value=1000+31*60), patch('akealens.daily_export.shutil.disk_usage', return_value=SimpleNamespace(free=100*1024**3)):
            Exports.prune(manager)
            self.assertTrue(self.export_path.is_file())
        with patch('akealens.daily_export.shutil.disk_usage', return_value=SimpleNamespace(free=100*1024**3)), patch('akealens.daily_export.time.time', return_value=1000+180*60):
            Exports.prune(manager)
            self.assertFalse(self.export_path.exists())
            self.assertNotIn(jid, manager.jobs)
            self.assertTrue(self.path.is_file())

    def test_export_status_progress_and_auth(self):
        manager=self.app.extensions['akealens']['exports']; jid='b'*32
        job=manager.jobs[jid]; url=f'/api/export/status/{jid}'
        job.update(status='running',progress={'phase':'checking','completed':1,'total':2})
        self.assertEqual(self.client.get(url).get_json()['progress'],job['progress'])
        self.assertEqual(self.app.test_client().get(url).status_code,302)
        job['status']='ready'
        self.assertIsNone(self.client.get(url).get_json()['progress'])
        self.assertEqual(self.client.get(url).get_json()['download'],self.export)

    def test_copied_export_urls_require_same_session_and_current_grants(self):
        from session_fixture import authenticate_fixture
        other = self.app.test_client()
        with other.session_transaction() as session:
            authenticate_fixture(self.db, session, self.uid)
        url = self.export.replace('/download/', '/status/')
        for endpoint in (url, self.export):
            self.assertEqual(other.get(endpoint).status_code, 404)
        state = self.app.extensions['akealens']
        state['settings'].save({'daily_export_enabled': False})
        for endpoint in (url, self.export):
            self.assertEqual(self.client.get(endpoint).status_code, 404)
        for filename in (self.media, self.pending):
            with self.client.get(filename + '?download=1') as response:
                self.assertEqual(response.status_code, 200)
        state['settings'].save({'daily_export_enabled': True})
        job = state['exports'].jobs['b' * 32]
        job['status'] = 'running'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.db.save_role('user', 'user', {f'local.{self.cid}': ['archive']})
        self.assertEqual(self.client.get(url).status_code, 404)
        job['status'] = 'ready'
        for endpoint in (url, self.export, self.media + '?download=1', self.pending + '?download=1'):
            self.assertEqual(self.client.get(endpoint).status_code, 404)
        for filename in (self.media, self.pending):
            with self.client.get(filename) as response:
                self.assertEqual(response.status_code, 200)
        self.db.save_role('user', 'user', {f'local.{self.cid}': ['live']})
        for endpoint in (url, self.export, self.media, self.pending):
            self.assertEqual(self.client.get(endpoint).status_code, 404)

    def test_full_range_head_resume_and_auth(self):
        expected = self.path.read_bytes()
        for url in (self.media, self.pending, self.export):
            with self.subTest(url=url):
                with self.client.get(url) as r:
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.data, expected)
                    self.assertEqual(r.headers['Content-Length'], str(len(expected)))
                    self.assertIn('no-store', r.headers['Cache-Control'])
                    self.assertEqual(r.headers['Accept-Ranges'], 'bytes')
                    etag = r.headers['ETag']
                    if url == self.export:
                        self.assertTrue(r.headers['Content-Disposition'].startswith('attachment;'))
                    else:
                        self.assertTrue(r.headers['Content-Disposition'].startswith('inline;'))
                for value, first, last in [('bytes=0-0', 0, 0), ('bytes=123-456', 123, 456),
                                           ('bytes=7000-', 7000, len(expected)-1),
                                           ('bytes=-128', len(expected)-128, len(expected)-1)]:
                    with self.client.get(url, headers={'Range': value, 'If-Range': etag}) as r:
                        self.assertEqual(r.status_code, 206)
                        self.assertEqual(r.headers['Content-Range'], f'bytes {first}-{last}/{len(expected)}')
                        self.assertEqual(r.data, expected[first:last+1])
                with self.client.get(url, headers={'Range': 'bytes=99999-'}) as r:
                    self.assertEqual(r.status_code, 416)
                    self.assertEqual(r.headers['Content-Range'], f'bytes */{len(expected)}')
                with self.client.get(url, headers={'Range': 'bytes=100-', 'If-Range': '"old-etag"'}) as r:
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.data, expected)
                with self.client.head(url) as r:
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.headers['Content-Length'], str(len(expected)))
                    self.assertEqual(r.data, b'')
                with self.app.test_client().get(url) as r:
                    self.assertEqual(r.status_code, 302)
        link = self.path.with_name('link.mp4')
        link.symlink_to(self.path)
        self.assertEqual(self.client.get(self.media.rsplit('/', 1)[0] + '/link.mp4').status_code, 404)
        self.assertEqual(self.client.get(self.media + '?s=other').status_code, 404)

    @unittest.skipUnless(importlib.util.find_spec('waitress'), 'Waitress not installed')
    def test_parallel_slow_downloads_without_tempfiles(self):
        from waitress import create_server
        # Large enough to exceed the original 32 MiB tmpfs even for partial requests.
        block = bytes(range(256)) * 4096
        size = 48 * len(block)
        digest = hashlib.sha256()
        with self.path.open('wb') as f:
            for _ in range(48):
                f.write(block); digest.update(block)
        expected = digest.hexdigest()
        cookie = self.client.get_cookie(self.app.config['SESSION_COOKIE_NAME'])
        self.assertIsNotNone(cookie)
        headers = {'Cookie': f'{cookie.key}={cookie.value}'}
        server = create_server(self.app, host='127.0.0.1', port=0, **WAITRESS_OUTPUT)
        worker = threading.Thread(target=server.run, daemon=True)
        worker.start()
        def get(url, offset=None, cancel=False):
            h = dict(headers)
            if offset is not None:
                h['Range'] = f'bytes={offset}-'
            conn = http.client.HTTPConnection('127.0.0.1', server.effective_port, timeout=30)
            try:
                conn.request('GET', url, headers=h)
                r = conn.getresponse()
                self.assertEqual(r.status, 206 if offset is not None else 200)
                if cancel:
                    r.read(1024)
                    return
                time.sleep(.3)  # allow the server's send buffer to fill
                sha = hashlib.sha256(); count = 0
                while True:
                    data = r.read(128 * 1024)
                    if not data:
                        break
                    sha.update(data); count += len(data); time.sleep(.004)
                self.assertEqual(count, size - (offset or 0))
                return sha.hexdigest()
            finally:
                conn.close()
        try:
            # Fail at the actual spill point, even if the host has a huge /tmp.
            with patch('tempfile.TemporaryFile', side_effect=OSError(28, 'test: temporary output forbidden')) as spill:
                with ThreadPoolExecutor(max_workers=3) as pool:
                    full = pool.submit(get, self.media)
                    partial = pool.submit(get, self.media, len(block))
                    canceled = pool.submit(get, self.media, None, True)
                    canceled.result(timeout=40)
                    self.assertEqual(full.result(timeout=40), expected)
                    self.assertEqual(partial.result(timeout=40), hashlib.sha256(block * 47).hexdigest())
                self.assertEqual(get(self.media), expected)
                deadline = time.monotonic() + 2
                while self.db._media_access and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertFalse(self.db._media_access)
                spill.assert_not_called()
        finally:
            server.close()
            worker.join(timeout=3)
            server.task_dispatcher.shutdown()


if __name__ == '__main__':
    unittest.main()
