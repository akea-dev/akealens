"""RC1 camera lifecycle and profile integration using disposable data only."""
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from werkzeug.datastructures import MultiDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.app import create_app
from akealens import camera_actions, camera_recording
from akealens.cameras import ProbeResult
from akealens.config import Settings
from akealens.credential_profiles import check_profiles
from akealens.crypto import Vault
from akealens.db import Database
from akealens.impact import continuous_forecast
from akealens.supervisor import Supervisor, _signature
from session_fixture import authenticate_fixture


class Profiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = Settings(data_dir=self.root, secret_key='test-key', encryption_key=Vault.generate_key(),
                                 allow_private_hosts=True)
        self.db = db = self.open_db()
        self.owner = db.add_user('local', 'admin', 'Admin', 'admin')
        self.viewer = db.add_user('local', 'viewer', 'Viewer', 'user')
        self.app = create_app(self.settings, db)
        self.app.testing = True
        state = self.state = self.app.extensions['akealens']
        self.addCleanup(state['timeline_indexer'].thread.join, 3)
        self.addCleanup(state['timeline_indexer'].close)
        self.addCleanup(state['live_manager'].close)
        self.admin, self.user = self.app.test_client(), self.app.test_client()
        for client, uid in ((self.admin, self.owner), (self.user, self.viewer)):
            with client.session_transaction() as sess:
                authenticate_fixture(db, sess, uid)
                if uid == self.viewer:
                    self.sid = sess['sid']
        self.vault = state['vault']
        state['resolver'] = Mock(side_effect=lambda host, port: [(2, 1, 6, '', (host, 0))])
        self.success = ProbeResult(True, True, True, 'ok')
        self.probe = state['probe'] = Mock(return_value=self.success)
        self.gateway = state['gateway'] = Mock()
        self.sup = state['supervisor'] = Supervisor(db, self.vault, state['settings'],
                                                    worker_factory=Mock(), resolver=state['resolver'])

    def open_db(self):
        db = Database(self.root / 'tapo.db')
        self.addCleanup(db.close)
        db.migrate()
        return db

    def post(self, path, **fields):
        return self.admin.post(path, data=dict(csrf_token='test', **fields))

    def profile(self, kind, **fields):
        response = self.post('/admin/credentials/' + kind, confirm='yes', **fields)
        self.assertEqual(response.status_code, 302)

    def create(self, kind, name, password):
        self.profile(kind, action='save', name=name, password=password,
                     username='account' if kind == 'local' else '')
        return next(p['id'] for p in self.db.profiles(kind).values() if p['name'] == name)

    def add(self, number, **fields):
        response = self.post('/cameras/new', name='Test ' + str(number), host=f'192.0.2.{number}', **fields)
        self.assertEqual(response.status_code, 302)
        return int(response.location.rpartition('/')[2])

    def status(self, cid):
        return self.db.camera_by_id(cid)

    def test_create_without_a_request_rechecks_the_actor_and_returns_the_inserted_id(self):
        form = MultiDict(dict(
            name='First', host='192.0.2.1', camera_user='fixture', camera_password='test-only',
            stream='stream2', ptz_inverted='1'))
        secret = self.app.secret_key
        form['connection_version'] = camera_actions.connection_version(secret, self.db)
        for actor in (None, self.db.user_by_id(self.viewer)):
            with self.assertRaises(camera_actions.AccessDenied):
                camera_actions.create(self.state, secret, form, lambda: actor)
        self.assertEqual(self.db.camera_count(), 0)
        def admin():
            return self.db.user_by_id(self.owner)
        cid = camera_actions.create(self.state, secret, form, admin)
        row = self.status(cid)
        self.assertEqual((row['name'], row['stream'], row['ptz_inverted']), ('First', 'stream2', 1))
        self.assertEqual(self.vault.decrypt(row['username_enc']), 'fixture')
        self.create('local', 'New choice', 'synthetic')
        with self.assertRaises(camera_actions.StaleEdit):
            camera_actions.create(self.state, secret, form, admin)
        self.assertEqual(self.db.camera_count(), 1)
        self.probe.assert_not_called()

    def test_continuous_estimate_keeps_other_cameras_and_nas_separate(self):
        from types import SimpleNamespace
        a = self.add(1, camera_user='local', camera_password='test-only', save_local_default=1)
        b = self.add(2)
        for cid in (a, b):
            self.db.set_camera_status(cid, enabled=1)
        self.state['settings'].save(dict(motion_events='Continuous'))
        state = dict(self.state, nas=SimpleNamespace(active=True))
        with patch('akealens.impact.sample_rate', side_effect=lambda _,c: 125000 if c['id'] == a else None):
            result = continuous_forecast(state, self.status(a))
            self.assertTrue(result['historical'])
            self.assertTrue(result['network'])
            self.assertAlmostEqual(result['camera_daily'], 125000 * 86400 / 1024**3)
            self.assertAlmostEqual(result['daily'], result['camera_daily'] + result['fallback_daily'])
            self.assertEqual(result['assumed'], 1)
            self.assertEqual(result['names'], ['Test 1', 'Test 2'])
            self.assertFalse(continuous_forecast(state, self.status(b))['historical'])
        self.probe.assert_not_called()

    def test_profile_discovery_is_manual_read_only_and_inconclusive_on_error(self):
        cid = self.add(1, camera_user='local', camera_password='test-only', ptz_inverted=1)
        path = f'/cameras/{cid}'
        endpoint = path + '/check-ptz'
        self.db.save_camera_check(self.status(cid), None, 'stream', True, {'onvif': True})
        caps = ('<Envelope><GetCapabilitiesResponse><Capabilities><Device/>'
                '<Media><XAddr>http://other.invalid/media</XAddr></Media>{}'
                '</Capabilities></GetCapabilitiesResponse></Envelope>')
        profiles = '<Envelope><GetProfilesResponse><Profiles token="a">{}</Profiles></GetProfilesResponse></Envelope>'
        ptz = '<PTZ><XAddr>http://other.invalid/ptz</XAddr></PTZ>'
        config = '<PTZConfiguration/>'
        with patch('akealens.onvif_transport.soap') as soap:
            self.assertIn('name="ptz_inverted"', self.admin.get(path).text)
            self.assertEqual(self.user.post(endpoint, data=dict(csrf_token='test')).status_code, 403)
            self.assertEqual(self.admin.post(endpoint).status_code, 400)
            soap.assert_not_called()
            for service, profile, expected in [(ptz, config, True), ('', '', False), ('', config, None),
                                                (ptz, '', None), ('', '', False)]:
                soap.reset_mock()
                soap.side_effect = [caps.format(service), profiles.format(profile)]
                self.assertEqual(self.post(endpoint).status_code, 303)
                self.assertEqual(soap.call_count, 2)
                self.assertTrue(all(call.args[1].startswith('http://192.0.2.1:2020/') and
                                    call.args[2].startswith(('<GetCapabilities', '<GetProfiles'))
                                    for call in soap.call_args_list))
                check = self.db.camera_checks(self.status(cid), None)['ptz']
                self.assertIs(check['data']['supported'], expected)
                self.assertEqual('name="ptz_inverted"' in self.admin.get(path).text, expected is not False)
                self.assertTrue(self.status(cid)['ptz_inverted'])
                self.assertEqual('data-fixed="1"' in self.admin.get('/').text, expected is False)
                self.assertEqual(soap.call_count, 2)
            self.db._run("UPDATE camera_checks SET tested_at=0 WHERE kind='ptz'")
            self.assertNotIn('data-fixed="1"', self.admin.get('/').text)
            self.assertIn('name="ptz_inverted"', self.admin.get(path).text)
            soap.side_effect = TimeoutError('private')
            self.assertEqual(self.post(endpoint).status_code, 303)
            self.assertIn('name="ptz_inverted"', self.admin.get(path).text)
            self.db.deactivate(cid)
            soap.reset_mock()
            self.assertEqual(self.post(endpoint).status_code, 409)
            self.assertNotIn('check-ptz', self.admin.get(path).text)
            soap.assert_not_called()
        self.probe.assert_not_called()

    def test_camera_evidence_uses_effective_grants_rules_and_freshness(self):
        import time
        from akealens.camera_evidence import access_counts
        cid = self.add(1, camera_user='local', camera_password='test-only')
        self.db.save_preferences(self.owner, language='en')
        self.db.set_camera_status(cid, enabled=1)
        role, _, _ = self.db.save_role(None, 'Gate', {'local.1':['live']})
        uid = self.db.add_user('local', 'gate', 'Gate', role)
        self.db.add_user('local', 'spare', 'Spare', role)
        self.db._run('UPDATE users SET active=0 WHERE id=?', (uid,))
        counts = access_counts(self.db, cid)
        self.assertEqual(counts['total'], 3)
        self.assertEqual({key:n for key, _, n in counts['actions']},
                         dict(live=3, archive=2, talk=2, delete=2, purge=1,
                              rights_ptz_management=1, rights_ptz_control=1))
        self.db.save_role(role, 'Gate', {})
        self.assertEqual(access_counts(self.db, cid)['total'], 2)
        self.state['settings'].save(dict(motion_events='IsPeople'))
        camera = self.status(cid)
        self.db.save_camera_check(camera, None, 'stream', False, {'onvif': True, 'rtsp': False})
        self.db.save_camera_check(camera, None, 'camera', True, {'person':{'enabled':False, 'sensitivity':None},
                                                               'info':{'model':'Synthetic', 'firmware':'Example'}})
        self.state['health'].current.update(at=time.time(), cameras={cid:dict(
            notification=dict(state='unverified', at=None), archive=dict(state='healthy', at=time.time()))})
        page = lambda: self.admin.get(f'/cameras/{cid}').text.split('<main',1)[-1]
        self.assertIn('data-check="rtsp" data-state="failed"', page())
        self.assertIn('data-check="onvif" data-state="ok"', page())
        self.assertIn('data-observation="notification"', page())
        self.assertIn('data-detection-conflict', page())
        self.assertIn('Synthetic', page())
        self.state['settings'].save(dict(motion_events='Continuous'))
        self.assertNotIn('data-detection-conflict', page())
        self.state['settings'].save(dict(motion_events='IsMotion'))
        self.assertNotIn('data-detection-conflict', page())
        self.db.save_recording_options(cid, {'motion_events':'IsPeople'})
        self.assertIn('data-detection-conflict', page())
        self.db._run('UPDATE camera_checks SET tested_at=0')
        self.assertNotIn('data-detection-conflict', page())
        self.assertIn('data-check="api" data-state="stale"', page())
        self.assertEqual(self.user.get(f'/cameras/{cid}').status_code, 403)
        self.probe.assert_not_called()

    def recording_edit(self, cid, **options):
        html = self.admin.get(f'/cameras/{cid}').text
        stamp = re.search('name="recording_version" value="([0-9a-f]+)"', html)[1]
        return dict(csrf_token='test', recording_version=stamp, **options)

    def submit_recording(self, cid, data, status=200):
        result = self.admin.post(f'/cameras/{cid}/recording', data=data, headers={'X-Review': 'camera'})
        self.assertEqual(result.status_code, status)
        return result.get_json(silent=True)

    def test_recording_action_without_a_request(self):
        from concurrent.futures import ThreadPoolExecutor

        cid = self.add(1, camera_user='fixture', camera_password='test-only')
        self.db.set_camera_status(cid, enabled=1)
        form = MultiDict(self.recording_edit(cid, stream='stream2', motion_post_seconds='19'))

        def save():
            return camera_recording.save(self.state, self.app.secret_key, cid, form,
                                         lambda: self.db.user_by_id(self.owner))

        def read_while_probing():
            for lock in (self.state['camera_access_lock'], self.state['settings'].lock, self.db._lock):
                self.assertTrue(lock.acquire(timeout=1))
                lock.release()
            return self.status(cid)

        def probe(ctx, **kwargs):
            # A different thread must be able to read the committed pause during the check.
            with ThreadPoolExecutor(max_workers=1) as pool:
                row = pool.submit(read_while_probing).result(timeout=5)
            self.assertEqual((ctx.stream, row['stream'], row['resume_after_check']), ('stream2', 'stream2', 1))
            self.assertEqual(row['recording']['motion_post_seconds'], 19)
            return ProbeResult(True, False, False, 'The connection test failed.')

        self.probe.side_effect = probe
        preview = save()
        self.assertIsInstance(preview, camera_recording.Review)
        self.assertEqual(preview.quality, ('stream1', 'stream2'))
        self.assertEqual(self.status(cid)['recording'], {})
        self.probe.assert_not_called()
        form['review'] = preview.token
        saved = save()
        self.assertIsInstance(saved, camera_recording.Saved)
        self.assertIs(saved.probe_ok, False)
        with self.assertRaises(camera_actions.StaleEdit):
            save()
        form = MultiDict(self.recording_edit(cid, stream='stream2'))
        self.assertIsNone(save().probe_ok)
        self.probe.assert_called_once()
        self.probe.side_effect = None
        form = MultiDict(self.recording_edit(cid, stream='stream1'))
        self.assertIs(save().probe_ok, True)
        self.assertEqual(self.probe.call_count, 2)
        self.assertTrue(self.status(cid)['enabled'])

    def test_recording_save_during_webrtc_offer_preserves_both_viewers(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from akealens.gateway import Gateway
        from test_gateway import sdp

        cid = self.add(1, camera_user='local', camera_password='test-only')
        self.db.set_camera_status(cid, enabled=1)
        other = self.app.test_client()
        with other.session_transaction() as session:
            authenticate_fixture(self.db, session, self.viewer)
            other_sid = session['sid']
        gateway = self.state['gateway'] = Gateway()
        gateway.enabled = True
        gateway.proc = Mock(poll=lambda: None)
        gateway.registered['example'] = ['test']
        entered, resume = Event(), Event()

        def delayed(*args, **kwargs):
            entered.set()
            self.assertTrue(resume.wait(5))
            return b'v=0'

        def offer(client):
            return client.post(f'/cameras/{cid}/webrtc', data=dict(csrf_token='test', sdp=sdp(), quality='sd'))

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(gateway, '_terminate') as terminate, \
                patch.object(gateway, 'source', return_value='example'), \
                patch('akealens.gateway.api', return_value=b'v=0') as api:
            for client in (self.user, other):
                self.assertEqual(offer(client).status_code, 200)
            form = self.recording_edit(cid, stream='stream2', native_audio='1', motion_post_seconds='17')
            form['review'] = self.submit_recording(cid, form)['review']
            api.side_effect = delayed
            waiting = pool.submit(offer, self.user)
            try:
                self.assertTrue(entered.wait(3))
                self.assertTrue(self.submit_recording(cid, form)['saved'])
            finally:
                resume.set()
            result = waiting.result(timeout=5)
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.json['reason'], 'stream_changed')
            self.assertNotIn('sdp', result.json)
            self.assertEqual(set(gateway.viewers), {(self.viewer, cid, sid) for sid in (self.sid, other_sid)})
            self.assertEqual(offer(self.user).status_code, 200)
            terminate.assert_not_called()
            self.assertEqual(self.post(f'/cameras/{cid}/deactivate', confirm='yes').status_code, 303)
            terminate.assert_called_once()
            self.assertFalse(gateway.viewers)
            self.assertEqual(offer(other).status_code, 409)
        self.probe.assert_called_once()

    def test_review_atomic_commit_and_single_supervisor_restart(self):
        from types import SimpleNamespace
        starts, stops = [], []
        def worker(ctx, report):
            def stop():
                stops.append(ctx.name)
                instance.alive = False

            instance = SimpleNamespace(ctx=ctx, alive=True, start=lambda: starts.append(ctx.name), stop=stop)
            return instance

        self.sup.worker_factory = worker
        a = self.add(1, camera_user='local', camera_password='test-only', save_local_default=1)
        b = self.add(2)
        for cid in (a, b):
            self.db.set_camera_status(cid, enabled=1)
        self.sup.sync()
        self.assertEqual(starts, ['camera-1', 'camera-2'])
        starts.clear()
        form = self.recording_edit(a, stream='stream2', native_audio='1', motion_post_seconds='17',
                                   motion_events='IsPeople', motion_pre_seconds='0')
        self.submit_recording(a, dict(form, motion_post_seconds='601'), 400)
        self.submit_recording(a, dict(form, motion_pre_seconds=''), 400)
        self.submit_recording(a, dict(form, inherit_motion_pre_seconds='1'), 400)
        self.submit_recording(a, dict(form, stream=['stream2', 'stream1']), 400)
        self.submit_recording(a, dict(form, motion_events='IsPeople,IsMotion'), 400)
        review = self.submit_recording(a, form)
        for value in ('Test 1', 'stream2', 'G.711', '17 s'):
            self.assertIn(value, review['warning'])
        approved = dict(form, review=review['review'])
        self.submit_recording(a, dict(approved, motion_post_seconds='18'), 409)
        self.assertEqual(self.status(a)['stream'], 'stream1')
        self.assertEqual(self.status(a)['recording'], {})
        self.probe.assert_not_called()
        self.assertFalse(stops)
        # Force a failure after the stream and verification state were updated.
        with self.db._conn:
            self.db._conn.execute("""CREATE TRIGGER stop_write BEFORE INSERT ON camera_recording
                                   BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.submit_recording(a, approved)
        with self.db._conn:
            self.db._conn.execute('DROP TRIGGER stop_write')
        self.assertTrue(self.status(a)['enabled'])
        self.assertEqual(self.status(a)['stream'], 'stream1')
        self.assertEqual(self.status(a)['recording'], {})
        with patch.object(self.state['live_manager'], 'invalidate') as invalidate:
            self.assertTrue(self.submit_recording(a, approved)['saved'])
            invalidate.assert_not_called()
            self.gateway.revoke.assert_not_called()
        self.submit_recording(a, approved, 409)
        self.sup.sync()
        self.sup.sync()
        self.assertEqual(stops, ['camera-1'])
        self.assertEqual(starts, ['camera-1'])
        self.assertEqual(self.probe.call_count, 1)
        self.assertEqual(self.probe.call_args.args[0].stream, 'stream2')
        ctx = self.sup.running[a]['worker'].ctx
        self.assertEqual((ctx.stream, ctx.native_audio, ctx.post, ctx.pre), ('stream2', True, 17, 0))
        self.assertEqual(ctx.motion_events, {'ispeople'})
        reopened = self.open_db()
        self.assertEqual(reopened.camera_by_id(a)['recording'],
                         dict(native_audio=1, motion_pre_seconds=0, motion_post_seconds=17, motion_events='IsPeople'))
        self.assertEqual(reopened.camera_by_id(b)['recording'], {})
        self.assertEqual(reopened.camera_by_id(b)['stream'], 'stream1')
        self.assertTrue(self.submit_recording(a, self.recording_edit(a, stream='stream2', native_audio='1'))['saved'])
        self.sup.sync()
        self.assertEqual(stops, ['camera-1'])
        self.assertEqual(starts, ['camera-1'])
        self.assertEqual(self.probe.call_count, 1)

    def test_stream_preservation_concurrent_edits_and_paused_retry(self):
        cid = self.add(1, stream='stream2', camera_user='local', camera_password='test-only')
        self.db.set_camera_status(cid, enabled=1)
        self.assertEqual(self.post('/cameras/1', name='Renamed', host=self.status(cid)['host']).status_code, 302)
        self.assertEqual(self.status(cid)['stream'], 'stream2')
        self.probe.assert_not_called()
        settings = self.state['settings']
        settings.save(dict(motion_events='IsPeople'))
        first = self.recording_edit(cid, motion_pre_seconds=0)
        stale = self.recording_edit(cid, motion_post_seconds=2)
        self.submit_recording(cid, first)
        self.submit_recording(cid, stale, 409)
        old = self.recording_edit(cid, motion_events='IsMotion')
        settings.save(dict(motion_events='Continuous'))
        self.submit_recording(cid, old, 409)
        form = self.recording_edit(cid, stream='stream1', native_audio=0)
        self.probe.return_value = ProbeResult(True, False, True, 'unavailable')
        review = self.submit_recording(cid, form)
        result = self.submit_recording(cid, dict(form, review=review['review']))
        self.assertTrue(result['target'].endswith('#overview'))
        self.assertEqual(self.status(cid)['recording'], dict(motion_pre_seconds=0, native_audio=0))
        self.assertTrue(self.status(cid)['resume_after_check'])
        self.assertFalse(self.status(cid)['enabled'])
        self.probe.return_value = self.success
        self.assertEqual(self.post('/cameras/1/test').status_code, 200)
        self.assertTrue(self.status(cid)['enabled'])
        settings.save(dict(motion_events='IsPeople'))
        self.assertIn('data-recording-mode="IsPeople"', self.admin.get('/cameras/1').text)
        settings.save(dict(motion_events='IsMotion'))
        self.assertIn('data-recording-mode="IsMotion"', self.admin.get('/cameras/1').text)
        self.assertTrue(self.db.deactivate(cid))
        self.probe.reset_mock()
        self.state['resolver'].reset_mock()
        change = self.recording_edit(cid, stream='stream2', native_audio=1, motion_events='Continuous')
        self.assertTrue(self.submit_recording(cid, change)['saved'])
        self.assertTrue(self.open_db().camera_by_id(cid)['manually_disabled'])
        self.sup.sync()
        self.probe.assert_not_called()
        self.state['resolver'].assert_not_called()

    def test_timing_change_during_event_and_people_qualification(self):
        from queue import Queue
        from dataclasses import replace
        from test_recording_integrity import run_controller, Receipt
        from akealens.cameras import context_for, recording_snapshot
        cid = self.add(1, camera_user='local', camera_password='test-only')
        self.db.set_camera_status(cid, enabled=1)
        self.state['settings'].save(dict(motion_events='IsPeople', motion_post_seconds=4, motion_pre_seconds=0))
        ctx = context_for(self.status(cid), self.vault, self.state['settings'])
        snapshot = recording_snapshot(self.state['settings'], lambda: self.db.recording_options(cid))
        ctx = replace(ctx, rotation_settings=snapshot, policy_slot=[ctx])
        ctx.ensure_dirs()
        events, starts, clips = Queue(), [], []
        for at, name, state in [(0,'ismotion',True), (1,'ispeople',True), (2,'ispeople',False), (3,'ismotion',False),
                                (10,'ismotion',True), (11,'ismotion',False), (20,'ismotion',True),
                                (21,'ispeople',True), (22,'ispeople',False), (23,'ismotion',False)]:
            events.put((Receipt(1000+at, 1000+at), name, state, '', 'changed'))
        edit = self.recording_edit(cid, motion_post_seconds=1)
        def report(kind, detail):
            if kind == 'motion':
                starts.append(ctx.policy_slot[0].post)
                if len(starts) == 1:
                    self.submit_recording(cid, edit)
        run_controller(ctx, events, Receipt(1050, 1050), report, archive=lambda c, event: clips.append(event))
        self.assertEqual(starts, [4, 1, 1])
        self.assertEqual([(c.start, c.end) for c in clips], [(1000, 1007), (1020, 1024)])
        self.assertEqual(self.status(cid)['recording'], {'motion_post_seconds': 1})
        self.assertFalse(self.sup.wake.is_set())
        self.probe.assert_not_called()

    def test_default_rotation_pinned_profiles_deactivation_and_restart(self):
        a = self.add(1, camera_user='first', camera_password='local-secret', tapo_password='speaker-secret',
                     save_local_default=1, save_tapo_default=1)
        old = self.db.credential_default('local')['id']
        talk = self.db.credential_default('tapo')['id']
        b = self.add(2)
        c = self.add(3, local_mode=f'profile:{old}', tapo_mode='none')
        d = self.add(4, local_mode='individual', camera_user='private', camera_password='private-secret',
                     tapo_mode=f'profile:{talk}')
        self.assertTrue(self.status(a)['inherit_local'])
        self.assertTrue(self.status(b)['inherit_tapo'])
        self.assertFalse(self.status(c)['inherit_local'])
        self.assertIsNone(self.db.talk_secret(c))
        self.db.save_recording_options(b, {'motion_events': 'Continuous', 'native_audio': 1})
        for cid in (a, b, c, d):
            self.db.set_camera_status(cid, enabled=1, status='online')
        self.assertTrue(self.db.hls_allowed(self.viewer, b, self.sid))
        archive = self.db.open_media_access(self.viewer, b, self.sid)
        self.assertTrue(archive.allowed())
        with patch.object(self.state['live_manager'], 'invalidate') as invalidate:
            self.assertEqual(self.post(f'/cameras/{b}/deactivate', confirm='yes').status_code, 303)
            invalidate.assert_called_once_with([b])
        self.gateway.revoke.assert_called_once_with(camera_id=b)
        self.assertFalse(self.db.hls_allowed(self.viewer, b, self.sid))
        self.assertTrue(archive.allowed())
        self.db.close_media_access(archive)
        self.assertTrue(self.db.camera_session_expiry(self.viewer, b, self.sid, 'export'))
        self.assertEqual(self.user.get(f'/api/timeline/{b}').status_code, 200)
        self.assertNotIn('Test 2', continuous_forecast(self.state, self.status(b))['names'])
        self.assertEqual(len(self.db.all_enabled_cameras()), 3)
        self.sup._on_status(b, 'offline', 'late notice')
        self.assertEqual(self.status(b)['status'], 'disabled')
        self.assertFalse(self.db.events_for_camera(b))
        new = self.create('local', 'New profile', 'new-secret')
        self.profile('local', action='default', profile_id=new, affected=[a])  # stale preview
        self.assertEqual(self.db.credential_default('local')['id'], old)
        self.profile('local', action='default', profile_id=new, affected=[a, b])
        self.probe.assert_called_once()
        self.assertEqual(self.probe.call_args.args[0].password, 'new-secret')
        self.assertEqual(self.probe.call_args.args[0].host, '192.0.2.1')
        self.assertTrue(self.status(a)['enabled'])
        self.assertTrue(self.status(b)['manually_disabled'])
        self.assertEqual(self.vault.decrypt(self.status(c)['password_enc']), 'local-secret')
        self.assertEqual(self.vault.decrypt(self.status(d)['password_enc']), 'private-secret')
        self.profile('local', action='delete', profile_id=old, affected=[c])
        self.assertIn(old, self.db.profiles('local'))
        self.profile('local', action='unset', profile_id=new, affected=[a, b])
        self.assertEqual(self.db.credential_default('local')['id'], new)
        self.profile('local', action='save', profile_id=new, name='New label',
                     username='account', password='new-secret', affected=[a, b])
        self.profile('tapo', action='save', profile_id=talk, name='Audio', password='updated-speaker',
                     affected=[a, b, d])
        self.assertEqual(self.vault.decrypt(self.db.talk_secret(d)), 'updated-speaker')
        self.probe.assert_called_once()
        self.assertEqual(self.user.get('/admin/credentials').status_code, 403)
        self.assertEqual(self.admin.get('/settings?view=camera-credentials').location, '/admin/credentials')
        for path in ('/admin/credentials', '/cameras/new', f'/cameras/{b}', '/diagnostics'):
            page = self.admin.get(path)
            self.assertEqual(page.status_code, 200, path)
            for secret in ('local-secret', 'private-secret', 'speaker-secret', 'new-secret', 'updated-speaker',
                           self.status(b)['password_enc'], self.db.talk_secret(b)):
                self.assertNotIn(secret, page.text)
        reopened = self.open_db()
        self.assertEqual(reopened.camera_by_id(b)['recording'], {'motion_events': 'Continuous', 'native_audio': 1})
        self.assertTrue(reopened.camera_by_id(b)['manually_disabled'])
        self.assertEqual(self.vault.decrypt(reopened.camera_by_id(b)['password_enc']), 'new-secret')
        self.assertEqual(self.vault.decrypt(reopened.talk_secret(b)), 'updated-speaker')
        self.assertEqual([row['id'] for row in reopened.all_enabled_cameras()], [a, c, d])
        self.probe.assert_called_once()

    def test_blank_individual_fields_cannot_detach_inherited_credentials(self):
        cid = self.add(1, camera_user='user', camera_password='test-only', tapo_password='speaker',
                       save_local_default=1, save_tapo_default=1)
        original = self.status(cid)
        for edit in (dict(local_mode='individual', camera_user='user', camera_password=''),
                     dict(tapo_mode='individual', tapo_password='')):
            response = self.post(f'/cameras/{cid}', name=original['name'], host=original['host'], **edit)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(self.status(cid), original)
        self.probe.assert_not_called()

    def test_reactivation_requires_fresh_success_and_rejects_stale_probe(self):
        cid = self.add(1, camera_user='user', camera_password='original')
        path = f'/cameras/{cid}'
        self.db.set_camera_status(cid, enabled=1)
        for endpoint in (path + '/deactivate', '/admin/credentials/local', path + '/test'):
            self.assertEqual(self.user.post(endpoint, data={'csrf_token': 'test'}).status_code, 403)
            self.assertEqual(self.admin.post(endpoint).status_code, 400)
        self.assertEqual(self.post(path + '/deactivate').status_code, 400)
        snapshot = self.status(cid)
        self.assertEqual(self.post(path + '/deactivate', confirm='yes').status_code, 303)
        self.assertFalse(self.db.save_camera_check(snapshot, None, 'stream', True, {}, activation_error=''))
        self.state['resolver'].reset_mock()
        for action, fields in (('test', {}), ('test', dict(setup=1, reactivate='yes')),
                               ('info', dict(action='read')), ('live/ptz', dict(direction='left')),
                               ('live/start', {})):
            self.assertIn(self.post(path + '/' + action, **fields).status_code, (404, 409, 503))
        self.assertEqual(self.post(path, name='Renamed', host=snapshot['host'], camera_user='user',
                                   camera_password='renewed').status_code, 302)
        self.probe.assert_not_called()
        self.state['resolver'].assert_not_called()
        self.probe.return_value = ProbeResult(False, False, False, 'no response')
        self.assertEqual(self.post(path + '/test', reactivate='yes').status_code, 200)
        self.assertTrue(self.status(cid)['manually_disabled'])
        self.assertFalse(self.status(cid)['enabled'])
        self.assertEqual(self.status(cid)['last_error'], 'no response')
        self.probe.return_value = self.success
        self.assertEqual(self.post(path + '/test', reactivate='yes').status_code, 200)
        self.assertTrue(self.status(cid)['enabled'])
        self.assertFalse(self.status(cid)['manually_disabled'])
        self.assertEqual(self.probe.call_args.args[0].password, 'renewed')
        self.assertTrue(self.sup.wake.is_set())

    def test_type_checks_rollback_no_recurring_profile_queries_or_equivalent_restart(self):
        talk = self.create('tapo', 'Speaker', 'talk-password')
        self.assertEqual(self.post('/cameras/new', name='Wrong', host='192.0.2.5',
                                   local_mode=f'profile:{talk}').status_code, 400)
        self.assertEqual(self.post('/cameras/new', name='Stale', host='192.0.2.5', camera_user='a',
                                   camera_password='b', tapo_password='c', save_local_default=1,
                                   save_tapo_default=1).status_code, 400)
        self.assertIsNone(self.db.credential_default('local'))
        self.assertEqual(self.db.camera_count(), 0)
        local = self.create('local', 'Account', 'same-value')
        self.profile('local', action='default', profile_id=local)
        cid = self.add(1, camera_user='account', camera_password='same-value')
        self.db.set_camera_status(cid, enabled=1, status='online')
        before = self.status(cid)
        response = self.post('/cameras/1', name=before['name'], host=before['host'], local_mode='default',
                             tapo_mode=f'profile:{talk}')
        self.assertEqual(response.status_code, 302)
        self.probe.assert_not_called()
        self.assertTrue(self.status(cid)['enabled'])
        self.assertTrue(self.status(cid)['inherit_local'])
        self.assertEqual(self.vault.decrypt(self.db.talk_secret(cid)), 'talk-password')
        from akealens.storage import resolve
        worker = Mock(alive=True)
        self.sup.running[cid] = dict(signature=_signature(before), worker=worker,
                                     recording=self.sup._recording_signature(),
                                     storage=resolve(self.sup.settings, self.db, self.vault, 0).signature())
        trace = []
        self.db._conn.set_trace_callback(trace.append)
        for _ in range(5):
            self.sup.sync()
            self.db.camera_for_user(self.viewer, cid)
        self.db._conn.set_trace_callback(None)
        self.assertFalse([sql for sql in trace if 'credential_profiles' in sql])
        self.assertIs(self.sup.running[cid]['worker'], worker)
        self.assertFalse(self.sup.stopping)
        self.assertTrue(check_profiles(self.db._conn))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db._run("DELETE FROM credential_profiles WHERE id=?", (talk,))
        self.post('/cameras/1', name=before['name'], host=before['host'], local_mode='default', tapo_mode='none')
        self.profile('tapo', action='delete', profile_id=talk)
        self.assertFalse(self.db.profiles('tapo'))

    def test_shared_failure_correction_and_deactivation_during_check(self):
        a = self.add(1, camera_user='user', camera_password='original', save_local_default=1)
        b = self.add(2)
        c = self.add(3)
        for cid in (a, b):
            self.db.set_camera_status(cid, enabled=1)
        pid = self.db.credential_default('local')['id']
        def rotate(secret):
            self.profile('local', action='save', profile_id=pid, name='Shared', password=secret, affected=[a, b, c])
        def probe(ctx):
            if ctx.host == '192.0.2.1':
                return ProbeResult(True, False, True, 'unavailable')
            self.db.deactivate(b)
            return self.success
        self.probe.side_effect = probe
        rotate('rotated')
        self.assertEqual(self.probe.call_count, 2)
        self.assertEqual(self.status(a)['status'], 'unreachable')
        self.assertFalse(self.status(a)['enabled'])
        self.assertTrue(self.status(b)['manually_disabled'])
        self.assertFalse(self.status(c)['enabled'])
        self.probe.side_effect = None
        rotate('corrected')
        self.assertEqual(self.probe.call_count, 3)
        self.assertTrue(self.status(a)['enabled'])
        self.assertFalse(self.status(b)['enabled'])
        self.assertFalse(self.status(c)['enabled'])
        self.assertEqual(self.vault.decrypt(self.status(b)['password_enc']), 'corrected')
        self.assertFalse(self.db._all('PRAGMA foreign_key_check'))
