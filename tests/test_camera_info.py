"""Tapo camera control regression coverage without a physical camera."""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.tapo_camera_worker import detector, run


from akealens.camera_controls import CONTROLS, DETECTORS


class CameraFixture:
    def __init__(self):
        self.basicInfo = {'device_info': {'basic_info': {
            'device_model': 'C200', 'hw_version': '5.0', 'password': 'secret'}}}
        self.settings = {
            'motion': {'enabled': 'on', 'digital_sensitivity': '50'},
            'person': {'enabled': 'off', 'sensitivity': '20'},
        }
        self.names = {spec: key for key, spec in {**DETECTORS, **CONTROLS}.items()}
        self.writes = []
        self.close = Mock()
        self.call = Mock(return_value={})
        self.night_modes = Mock(return_value=[])
        self.normalize = False

    def read(self, spec):
        return self.settings[self.names[spec]].copy()

    def write(self, spec, fields):
        kind = self.names[spec]
        self.writes.append((kind, fields.copy()))
        self.settings[kind].update(fields)
        if self.normalize:
            self.settings[kind][spec.field] = '80'


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.camera = CameraFixture()
        self.factory = Mock(return_value=self.camera)

    def run_control(self, **changes):
        return run(dict(host='192.168.1.2', user='local', password='secret', **changes), self.factory)

    def test_read_only_allowlist_and_unavailable(self):
        data = self.run_control()
        self.assertEqual(data['info'], {'model':'C200', 'hardware':'5.0'})
        self.assertEqual(data['motion'], {'enabled':True, 'sensitivity':50})
        self.assertEqual(data['person'], {'enabled':False, 'sensitivity':20})
        self.assertIsNone(data['pet'])
        self.assertEqual(self.camera.writes, [])
        self.camera.close.assert_called_once()
        self.assertIsNone(detector({'enabled':'unknown'}, 'motion'))

    def test_numeric_sensitivity_and_exact_wire_fields(self):
        for kind in ('motion', 'person', 'pet', 'vehicle'):
            field = 'digital_sensitivity' if kind == 'motion' else 'sensitivity'
            self.camera.settings[kind] = {'enabled':'off', field:'30'}
            for level in range(1, 11):
                result = self.run_control(kind=kind, enabled=True, sensitivity=level*10)
                self.assertEqual(result['message'], 'camera_info_saved')
                self.assertEqual(self.camera.writes[-1], (kind, {'enabled':'on', field:str(level*10)}))
                self.assertEqual(result[kind]['sensitivity'], level*10)

    def test_unavailable_unchanged_and_normalized(self):
        for args, message in [
            (dict(kind='pet', enabled=True), 'camera_info_unavailable'),
            (dict(kind='motion', enabled=True, sensitivity=50), 'camera_info_saved')]:
            self.assertEqual(self.run_control(**args)['message'], message)
        self.assertEqual(self.camera.writes, [])
        self.camera.normalize = True
        data = self.run_control(kind='person', enabled=True, sensitivity=100)
        self.assertEqual(data['message'], 'camera_info_unverified')
        self.assertEqual(data['person']['sensitivity'], 80)

    def test_motion_tracking_requires_verified_readback(self):
        self.assertIsNone(self.run_control()['tracking'])
        self.camera.settings['tracking'] = {'enabled': 'off'}
        self.assertEqual(self.run_control(kind='tracking', value='on')['message'], 'camera_info_saved')
        self.assertEqual(self.camera.writes, [('tracking', {'enabled': 'on'})])
        self.camera.normalize = True
        self.assertEqual(self.run_control(kind='tracking', value='off')['message'], 'camera_info_unverified')

    def test_invalid_worker_values_before_connection(self):
        for raw in (0, 65, 110, '90', True):
            with self.assertRaises(ValueError):
                self.run_control(kind='motion', enabled=True, sensitivity=raw)
        self.factory.assert_not_called()

    def test_patrol_queries_are_passive_and_sweeps_need_exact_evidence(self):
        from akealens.tapo_local.errors import SettingRejected, UnsupportedSetting
        self.camera.settings['tracking'] = {'enabled': 'off'}
        build = self.camera.basicInfo['device_info']['basic_info']
        calls = self.camera.call
        replies = dict(
            getAppComponentList={'app_component': {'app_component_list': [{'name': 'patrol', 'version': 1}]}},
            getPatrolAction={'patrol': {'patrol': {'action': 'idle'}}},
            getPatrolSchedule={'patrol': {'patrol': {'enabled': 'off', 'patrol_schedule': 'private'}}},
            cruiseMove={}, cruiseStop={})
        calls.side_effect = lambda method, params: replies[method]
        self.assertEqual(self.run_control()['patrol'], {'action':'idle', 'enabled':'off'})
        self.assertEqual(self.run_control(sweep='horizontal')['message'], 'camera_info_unavailable')
        build['sw_version'] = '1.5.7 Build 260918 Rel.63858n'
        self.assertTrue(self.run_control()['patrol']['sweep'])
        for tracking, schedule, action in [('on','off','idle'), ('off','on','idle'), ('off','off','patrol')]:
            self.camera.settings['tracking']['enabled'] = tracking
            replies['getPatrolSchedule']['patrol']['patrol']['enabled'] = schedule
            replies['getPatrolAction']['patrol']['patrol']['action'] = action
            self.assertEqual(self.run_control(sweep='vertical')['message'], 'tapo_conflict')
        self.assertTrue(all(call.args[0].startswith('get') for call in calls.call_args_list))
        replies['getPatrolAction']['patrol']['patrol']['action'] = 'idle'
        for direction, axis in [('vertical','y'), ('horizontal','x')]:
            result = self.run_control(sweep=direction)
            self.assertEqual(result['message'], 'tapo_sweep_sent')
            calls.assert_called_with('cruiseMove', {'motor': {'cruise': {'coord':axis}}})
        self.run_control(sweep='stop')
        calls.assert_called_with('cruiseStop', {'motor': {'cruise_stop': {}}})
        self.assertFalse(self.camera.writes)
        calls.side_effect = UnsupportedSetting()
        self.assertEqual(self.run_control()['patrol'], {'unsupported':True})
        calls.side_effect = SettingRejected()
        self.assertEqual(self.run_control()['patrol'], {})
        with self.assertRaises(ValueError):
            self.run_control(sweep='setPatrolStatus')

    def test_multi_field_preflight_and_verified_readback(self):
        changes = [dict(kind='motion', enabled=False, sensitivity=None,
                        before=dict(enabled=True, sensitivity=50)),
                   dict(kind='person', enabled=True, sensitivity=60,
                        before=dict(enabled=False, sensitivity=30))]
        self.assertEqual(self.run_control(changes=changes)['message'], 'camera_edit_stale')
        self.assertFalse(self.camera.writes)
        changes[1]['before']['sensitivity'] = 20
        self.assertEqual(self.run_control(changes=changes)['message'], 'camera_info_saved')
        self.assertEqual(self.camera.writes, [('motion',dict(enabled='off')),
                                              ('person',dict(enabled='on',sensitivity='60'))])

    def test_baby_presets_and_missing_sensitivity(self):
        self.camera.settings['baby'] = {'enabled':'off', 'sensitivity':'low'}
        self.assertEqual(self.run_control(kind='baby', enabled=True, sensitivity='high')['message'], 'camera_info_saved')
        self.assertEqual(self.camera.writes[-1], ('baby', {'enabled':'on','sensitivity':'high'}))
        self.camera.settings['pet'] = {'enabled':'off'}
        self.assertEqual(self.run_control(kind='pet', enabled=True, sensitivity=20)['message'], 'camera_info_unavailable')
        self.assertEqual(self.run_control(kind='pet', enabled=True)['message'], 'camera_info_saved')

    def test_audio_image_and_night_capability(self):
        for kind, spec in CONTROLS.items():
            first, second = spec.options[:2]
            raw = self.camera.settings[kind] = {spec.field:first}
            if kind == 'alarm':
                raw.update(alarm_mode=['sound'], alarm_type='7', light_type='1')
            if kind == 'night_vision':
                self.camera.night_modes.return_value = [first, second]
                blocked = self.run_control(kind=kind, value=spec.options[-1])
                self.assertEqual(blocked['message'], 'camera_info_unavailable')
            result = self.run_control(kind=kind, value=second)
            self.assertEqual(result['message'], 'camera_info_saved', kind)
            self.assertEqual(result[kind], second)
            if kind == 'alarm':
                self.assertEqual(self.camera.writes[-1][1]['alarm_mode'], ['sound'])

    def test_legacy_discovery_and_device_info_without_preset_probe(self):
        from akealens.tapo_local import client
        transport = client.LegacyTransport
        reply = {'result': {'responses': [{'result': {'device_info': {'basic_info': {}}}}]}}
        discovery = {'error_code': -40413, 'result': {'data': {'encrypt_type': ['3']}}}
        with patch.object(client.requests, 'get', return_value=Mock(text='', status_code=200)), \
             patch.object(client, 'discover_login', return_value=discovery), \
             patch.object(client, 'rejects_legacy_login', return_value=False), \
             patch.object(transport, 'authenticate', new_callable=AsyncMock), \
             patch.object(transport, 'send', new_callable=AsyncMock, return_value=reply) as send:
            camera = client.Camera('192.168.1.2','local','secret')
            camera.close()
            requests = send.call_args.args[0]['params']['requests']
            self.assertEqual([r['method'] for r in requests], ['getDeviceInfo'])
            send.assert_awaited_once()

    def test_rpc_envelope_and_cache_invalidation(self):
        from akealens.tapo_local.client import Camera
        cam = Camera.__new__(Camera)
        cam.klap = False
        cam.cache = {}
        cam.send = Mock(return_value={'result':{'responses':[{'result':{
            'audio_config':{'microphone':{'mute':'off'}, 'speaker':{'volume':34}}}, 'error_code':0}]}})
        cam.read(CONTROLS['mic_mute'])
        self.assertEqual(cam.send.call_args.args[0]['params']['requests'][0]['params']['audio_config']['name'], ['microphone'])
        cam.read(CONTROLS['mic_mute'])
        self.assertEqual(cam.send.call_count, 1)
        cam.write(CONTROLS['speaker_volume'], {'volume':'57'})
        self.assertEqual(cam.send.call_args.args[0]['params']['requests'], [
            {'method':'setSpeakerVolume', 'params':{'method':'set','audio_config':{'speaker':{'volume':57}}}}])
        cam.read(CONTROLS['speaker_volume'])
        self.assertEqual(cam.send.call_count, 3)
        cam.send.return_value = {'result':{'responses':[{'error_code':-1}]}}
        with self.assertRaises(ValueError):
            cam.call('getDeviceInfo', {})


class RouteTests(unittest.TestCase):
    def setUp(self):
        from akealens.app import create_app
        from akealens.config import Settings
        from akealens.crypto import Vault
        from akealens.db import Database
        from akealens.auth_local import hash_password
        from session_fixture import authenticate_fixture
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        key = Vault.generate_key()
        vault = Vault(key)
        settings = Settings(data_dir=root, secret_key='test-key', encryption_key=key,
                            allow_private_hosts=True)
        db = Database(root / 'tapo.db')
        self.addCleanup(db.close)
        db.migrate()
        admin = db.add_user('local', 'admin', 'Admin', 'admin', hash_password('admin-test-pw'))
        viewer = db.add_user('local', 'viewer', 'Viewer', 'user', hash_password('viewer-test-pw'))
        cid = db.add_camera(admin, 'Test C200', '192.168.1.2', 554, 2020, 'stream1',
                            vault.encrypt('local-user'), vault.encrypt('local-secret'))
        db.set_talk_secret(cid, vault.encrypt('tapo-secret'))
        self.app = create_app(settings, db)
        self.app.testing = True
        self.client = self.app.test_client()
        self.viewer = self.app.test_client()
        for client, uid in ((self.client, admin), (self.viewer, viewer)):
            with client.session_transaction() as sess:
                authenticate_fixture(db, sess, uid)
        self.url = f'/cameras/{cid}/info'
        self.state = self.app.extensions['akealens']
        self.state['resolver'] = lambda host, port: [(2, 1, 6, '', (host, 0))]
        self.control = Mock(return_value={'info': {'model': 'C200'}, 'motion': {
            'enabled': True, 'sensitivity': 50}, 'person': None})
        self.state['tapo_control'] = self.control

    def post(self, **kwargs):
        return self.client.post(self.url, data=dict(csrf_token='test', **kwargs))

    def test_tracking_is_explicit_admin_only_and_does_not_change_recording(self):
        self.assertNotIn(b'control-tracking', self.post(action='read').data)
        self.control.return_value.update(tracking='off')
        self.assertIn(b'control-tracking', self.post(action='read').data)
        self.control.reset_mock()
        self.assertIn(b'control-tracking', self.client.get('/cameras/1').data)
        self.assertEqual(self.viewer.post(self.url, data=dict(csrf_token='test',action='tracking',
                                                               confirm='yes',value='on')).status_code,403)
        self.assertEqual(self.post(action='tracking',value='invalid',confirm='yes').status_code,400)
        with self.state['ptz'].channel(1).lock:
            self.assertEqual(self.post(action='tracking',value='on',confirm='yes').status_code,409)
        self.control.assert_not_called()
        before = self.state['db'].recording_options(1)
        self.control.return_value.update(tracking='on',message='camera_info_saved')
        self.assertEqual(self.post(action='tracking',value='on',confirm='yes').status_code,200)
        self.assertEqual(self.control.call_args.args[0]['kind'],'tracking')
        self.assertEqual(self.state['db'].recording_options(1),before)

    def test_tracking_editor_status_and_verified_disable(self):
        def call(action, client=self.client, **fields):
            return client.post(self.url, headers={'X-Review':'tracking'},
                               data=dict(action=action, csrf_token='test', **fields))
        self.assertEqual(call('status').json, dict(status='unknown', checked=None))
        self.assertEqual(call('refresh').status_code, 409)
        self.control.assert_not_called()
        self.control.return_value.update(tracking='on')
        self.post(action='read')
        self.control.reset_mock()
        self.assertEqual(call('status').json['status'], 'on')
        self.assertTrue(call('status').json['checked'].endswith('+00:00'))
        self.assertEqual(call('disable').status_code,409)
        self.assertEqual(call('disable', self.viewer, confirm='yes').status_code,403)
        self.control.assert_not_called()
        with patch('akealens.camera_info.CHECK_MAX_AGE', -1):
            self.assertEqual(call('status').json['status'], 'stale')
            self.assertEqual(call('disable', confirm='yes').status_code,409)
        self.control.return_value.update(message='camera_info_unverified')
        self.assertEqual(call('disable', confirm='yes').status_code,409)
        self.control.return_value.update(tracking='off',message='camera_info_saved')
        self.assertEqual(call('disable', confirm='yes').json['status'], 'off')
        self.assertEqual(self.control.call_args.args[0]['value'], 'off')
        self.control.return_value.update(tracking=None, tracking_unsupported=True)
        self.assertEqual(call('refresh').json['status'], 'unsupported')
        self.assertNotIn('kind', self.control.call_args.args[0])

    def test_sweep_needs_permission_current_revision_and_idle_automation(self):
        db = self.state['db']
        db.set_camera_status(1,enabled=1)
        self.control.return_value.update(patrol=dict(sweep=True,action='idle',enabled='off'), tracking='off')
        self.post(action='read')
        self.control.reset_mock()
        before = db.camera_checks(db.camera_by_id(1), None)['camera']
        fields = dict(action='sweep',checked=str(before['at']),direction='horizontal',confirm='yes')
        self.assertEqual(self.viewer.post(self.url, data=dict(fields,csrf_token='test')).status_code,403)
        self.assertEqual(self.post(**dict(fields,checked='stale')).status_code,409)
        self.assertEqual(self.post(**dict(fields,confirm='no')).status_code,400)
        with patch.object(db,'rights',return_value=['ptz']):
            self.assertEqual(self.post(**fields).status_code,403)
        with self.state['ptz'].channel(1).lock:
            self.assertEqual(self.post(**fields).status_code,409)
        self.state['ptz'].channel(1).next_stop = 1
        self.assertEqual(self.post(**fields).status_code,409)
        self.control.assert_not_called()
        self.control.return_value.update(message='tapo_stop_sent')
        self.assertEqual(self.post(**dict(fields,direction='stop')).status_code,200)
        self.assertEqual(self.state['ptz'].channel(1).next_stop,1)
        self.state['ptz'].channel(1).next_stop = 0
        self.control.return_value.update(message='tapo_sweep_sent')
        self.assertEqual(self.post(**fields).status_code,200)
        self.assertEqual(self.control.call_args.args[0]['sweep'],'horizontal')
        self.assertEqual(db.camera_checks(db.camera_by_id(1), None)['camera'],before)

    def test_controls_in_camera_settings(self):
        page = self.client.get(self.url.removesuffix('/info'))
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'id="camera-controls"', page.data)
        self.assertIn(b'/settings/checks#camera-1', page.data)
        self.control.assert_not_called()
        self.control.return_value.update(mic_volume='30', flip='center')
        page = self.post(action='read')
        for field in (b'id="camera_user"', b'id="control-mic_volume"', b'id="control-flip"'):
            self.assertIn(field, page.data)
        page = self.post(action='flip', value='off', confirm='yes')
        self.assertIn(b'id="camera-controls"', page.data)
        self.assertEqual(self.control.call_args.args[0]['kind'], 'flip')

    def test_get_and_permissions(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.control.assert_not_called()
        self.assertEqual(self.viewer.get(self.url).status_code, 403)
        self.assertEqual(self.viewer.post(self.url, data={'csrf_token':'test','action':'read'}).status_code, 403)
        self.assertEqual(self.app.test_client().get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.url, data={'action':'read'}).status_code, 400)
        self.control.assert_not_called()

    def revision(self):
        page = self.client.get('/settings/checks').get_data(as_text=True)
        return re.search(r'name="tapo_revision" value="([0-9a-f]+)"', page)[1]

    def adopt(self, password, revision=None):
        return self.post(action='read', auth='tapo', setup='1', password=password,
                         adopt='yes', tapo_revision=revision or self.revision())

    def test_candidate_checks_are_temporary_for_every_assignment(self):
        from akealens.db import Database
        db, vault = self.state['db'], self.state['vault']
        db.change_credential_default('tapo', None, vault.encrypt('shared-secret'), None, set(), vault=vault)
        profile = db.credential_default('tapo')
        gateway = self.state['gateway'] = Mock()
        for inherit, pinned, individual in [(1, None, None), (0, profile['id'], None),
                                            (0, None, vault.encrypt('individual-fixture-secret')), (0, None, None)]:
            with self.subTest(inherit=inherit, pinned=pinned, configured=bool(individual)):
                with db._lock, db._conn:
                    db._set_talk_secret(1, individual, inherit, pinned)
                secret = db.talk_secret(1)
                if secret:
                    self.assertEqual(self.post(action='read', auth='tapo', setup='1', password='').status_code, 303)
                    self.assertEqual(self.control.call_args.args[0]['cloud_password'], vault.decrypt(secret))
                before = db._all('SELECT * FROM camera_checks')
                for candidate in ['temporary-fixture', vault.decrypt(secret) if secret else 'first-use']:
                    response = self.post(action='read', auth='tapo', setup='1', password=candidate)
                    self.assertEqual(response.status_code, 303)
                    self.assertEqual(self.control.call_args.args[0]['cloud_password'], candidate)
                    self.assertNotIn(candidate.encode(), self.client.get('/settings/checks').data)
                self.control.return_value = {'error':'camera_info_failed'}
                self.assertEqual(self.adopt('rejected').status_code, 502)
                self.control.return_value = {'info': {'model':'C210'}}
                reopened = Database(db.path)
                try:
                    camera = reopened.camera_by_id(1)
                    self.assertEqual((camera['inherit_tapo'], camera['tapo_profile']), (inherit, pinned))
                    self.assertEqual(reopened.talk_secret(1), secret)
                    self.assertEqual(reopened._all('SELECT * FROM camera_checks'), before)
                finally:
                    reopened.close()
        gateway.forget.assert_not_called()
        self.assertEqual(self.adopt('new-fixture').status_code, 303)
        self.assertEqual(vault.decrypt(db.talk_secret(1)), 'new-fixture')
        self.assertEqual(db.credential_default('tapo'), profile)
        gateway.forget.assert_called_once_with(1)

    def test_diagnostic_test_is_default_and_adoption_can_be_cancelled(self):
        from playwright.sync_api import expect, sync_playwright
        from threading import Thread
        from werkzeug.serving import make_server

        db, vault = self.state['db'], self.state['vault']
        db.change_credential_default('tapo', None, vault.encrypt('original'), None, set(), vault=vault)
        db.set_talk_secret(1, None, inherit=True)
        db.save_preferences(1, language='en')
        server = make_server('127.0.0.1', 0, self.app)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width': 375, 'height': 740}, has_touch=True)
            page.set_default_timeout(5000)
            page.goto(origin + '/login?next=/diagnostics')
            page.fill('#username', 'admin')
            page.fill('#password', 'admin-test-pw')
            page.click('form[action="/login"] button[type=submit]')
            page.locator('#camera-1').evaluate('el => el.open=true')
            page.locator('[data-camera-auth]').evaluate("el => el.closest('details').open=true")
            page.select_option('#api-mode-1', 'tapo')
            page.fill('#api-password-1', 'browser-only-fixture')
            button = page.locator('[name=adopt]')
            expect(button).to_be_visible()
            warnings = []

            def cancel(dialog):
                warnings.append(dialog.message)
                dialog.dismiss()

            page.on('dialog', cancel)
            button.tap()
            self.assertIn('Test C200', warnings[0])
            self.assertIn('Default', warnings[0])
            self.control.assert_not_called()
            with page.expect_navigation():
                page.locator('#api-password-1').press('Enter')
            expect(page.locator('body')).to_contain_text('Saved credentials are unchanged')
            self.assertEqual(self.control.call_args.args[0]['password'], 'browser-only-fixture')
            self.assertTrue(db.camera_by_id(1)['inherit_tapo'])
            self.assertEqual(vault.decrypt(db.talk_secret(1)), 'original')
            browser.close()

    def test_adoption_checks_exact_source_before_and_after_contact(self):
        db, vault = self.state['db'], self.state['vault']
        rev = self.revision()
        db.change_credential_default('tapo', None, vault.encrypt('shared-secret'), None, set(), vault=vault)
        db.set_talk_secret(1, None, inherit=True)
        self.assertEqual(self.adopt('new-fixture', rev).status_code, 409)
        self.assertEqual(self.adopt('').status_code, 400)
        self.control.assert_not_called()
        profile = db.credential_default('tapo')

        def switch(payload):
            with db._lock, db._conn:
                db._set_talk_secret(1, None, False, profile['id'])
            return {'info': {'model':'C200'}}

        self.control.side_effect = switch
        self.assertEqual(self.adopt('new-fixture').status_code, 409)
        self.assertEqual(db.camera_by_id(1)['tapo_profile'], profile['id'])
        self.assertEqual(db.talk_secret(1), profile['password_enc'])
        self.assertEqual(db._all('SELECT * FROM camera_checks'), [])
        self.control.side_effect = None
        self.assertEqual(self.adopt('new-fixture').status_code, 303)
        self.assertIsNone(db.camera_by_id(1)['tapo_profile'])
        self.assertEqual(vault.decrypt(db.talk_secret(1)), 'new-fixture')
        self.assertEqual(db.credential_default('tapo'), profile)

    def test_setup_verification_survives_navigation_and_invalidates_on_change(self):
        self.assertEqual(self.viewer.get('/settings/checks').status_code, 403)
        self.assertEqual(self.client.get('/settings/checks').status_code, 200)
        self.control.assert_not_called()
        self.control.return_value['led'] = 'on'
        self.assertEqual(self.adopt('candidate').status_code, 303)
        db, vault = self.state['db'], self.state['vault']
        self.assertEqual(vault.decrypt(db.talk_secret(1)), 'candidate')
        self.control.reset_mock()
        settings = self.client.get('/cameras/1')
        self.assertIn(b'id="control-led"', settings.data)
        self.assertNotIn(b'id="camera-info-auth"', settings.data)
        self.control.assert_not_called()
        self.post(action='read')
        self.assertEqual(self.control.call_args.args[0]['cloud_password'], 'candidate')
        self.control.return_value = {'error':'camera_info_failed'}
        self.assertEqual(self.post(action='read', auth='tapo', setup='1', password='invalid').status_code, 502)
        self.assertEqual(vault.decrypt(db.talk_secret(1)), 'candidate')
        self.assertIn(b'id="control-led"', self.client.get('/cameras/1').data)
        db.set_talk_secret(1, vault.encrypt('new'))
        self.assertNotIn(b'id="control-led"', self.client.get('/cameras/1').data)
        self.assertEqual(self.post(action='led',value='off',confirm='yes').status_code, 409)

    def test_setup_auth_summary_and_masked_saved_password(self):
        from akealens.camera_info import PASSWORD_MASK
        admin = self.state['db'].user_by_username('local', 'admin')
        self.state['db'].save_preferences(admin['id'], language='en')
        self.assertEqual(self.adopt('verified-fixture').status_code, 303)
        page = self.client.get('/settings/checks').get_data(as_text=True).split('<main', 1)[1]
        self.assertIn('data-check="api" data-state="ok"', page)
        self.assertIn('value="tapo" selected', page)
        self.assertIn(f'placeholder="{PASSWORD_MASK}"', page)
        self.assertIn('Password saved', page)
        self.assertNotIn('verified-fixture', page)
        for password in ('', PASSWORD_MASK):
            self.assertEqual(self.post(action='read', auth='tapo', setup='1', password=password).status_code, 303)
            self.assertEqual(self.control.call_args.args[0]['cloud_password'], 'verified-fixture')
        self.control.return_value = {'error':'camera_info_auth_failed'}
        page = self.post(action='read', auth='camera', setup='1').get_data(as_text=True).split('<main', 1)[1]
        self.assertIn('data-check="api" data-state="ok"', page)
        self.assertIn('value="camera" selected', page)
        self.assertIn('value="tapo" selected', self.client.get('/settings/checks').get_data(as_text=True))

    def test_sanitized_lockout_feedback_persists_and_blocks_other_auth_modes(self):
        from akealens.i18n import t
        self.control.return_value = {'error': 'camera_info_lockout', 'retry_after': 37,
                                     'detail': 'fixture-private-reply'}
        page = self.post(action='read', auth='tapo', setup='1', password='invalid')
        self.assertEqual(page.status_code, 502)
        self.assertIn(b'37', page.data)
        self.assertIn(t('camera_info_lockout').encode(), page.data)
        self.assertNotIn(b'fixture-private-reply', page.data)
        db, vault = self.state['db'], self.state['vault']
        self.assertEqual(vault.decrypt(db.talk_secret(1)), 'tapo-secret')
        page = self.post(action='read', auth='camera')
        self.assertEqual(page.status_code, 429)
        self.assertIn(t('camera_info_retry_after', seconds=37).encode(), page.data)
        self.control.assert_called_once()
        self.assertFalse(db.camera_checks(db.camera_by_id(1), db.talk_secret(1)))
        page = self.client.get('/settings/checks')
        self.assertIn(t('camera_info_lockout').encode(), page.data)
        self.control.assert_called_once()
        guard = self.state['tapo_auth_guard']
        from akealens.camera_info import AuthGuard
        from akealens.db import Database
        reopened = Database(db.path)
        self.addCleanup(reopened.close)
        after_expiry = lambda: guard.clock() + 40
        self.assertEqual(AuthGuard(reopened).status('192.168.1.2')['error'], 'camera_info_lockout')
        self.assertEqual(AuthGuard(reopened, after_expiry).status('192.168.1.2')['error'], 'camera_info_manual_retry')
        self.assertIsNone(AuthGuard(reopened, after_expiry).status('192.168.1.2', manual=True))
        guard.clock = after_expiry = lambda now=guard.clock(): now + 40
        self.control.return_value = {'info': {'model': 'C210'}}
        page = self.adopt('corrected-password')
        self.assertEqual(page.status_code, 303)
        self.assertEqual(vault.decrypt(db.talk_secret(1)), 'corrected-password')
        self.assertIsNone(db.tapo_auth_state('192.168.1.2'))
        self.assertNotIn(b'corrected-password', self.client.get('/settings/checks').data)

    def test_missing_cooldown_transient_backoff_and_concurrent_calls(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        db = self.state['db']
        guard = self.state['tapo_auth_guard']
        now = [guard.clock()]
        guard.clock = lambda: now[0]
        started, resume = threading.Event(), threading.Event()
        def locked(_):
            started.set()
            if not resume.wait(3):
                raise RuntimeError('fixture timeout')
            return {'error': 'camera_info_lockout'}
        self.control.side_effect = locked
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.post, action='read', auth='camera')
            try:
                self.assertTrue(started.wait(3))
                other = self.app.test_client()
                with other.session_transaction() as sess:
                    from session_fixture import authenticate_fixture
                    authenticate_fixture(db, sess, 1)
                concurrent = other.post('/cameras/1/info', data={'csrf_token': 'test', 'action': 'read'})
                self.assertEqual(concurrent.status_code, 409)
            finally:
                resume.set()
            self.assertEqual(first.result().status_code, 502)
        self.control.assert_called_once()
        self.assertEqual(guard.status('192.168.1.2', manual=True)['app_retry_after'], 900)
        second_addr = '192.168.1.8'
        transient = lambda: {'error': 'camera_info_connectivity'}
        for delay in (2, 4, 8, 16, 32, 60, 60):
            result, called = guard.run(second_addr, True, transient)
            self.assertTrue(called)
            self.assertEqual(result['app_retry_after'], delay)
            self.assertEqual(result['error'], 'camera_info_connectivity')
            now[0] += delay

    def test_worker_boundary_keeps_credentials_out_of_argv_and_proxy_environment(self):
        from akealens.camera_info import control
        payload = {'host': '192.168.1.2', 'user': 'local', 'password': 'fixture-only-secret'}
        with patch.dict('os.environ', {'HTTPS_PROXY':'http://proxy.example', 'HTTP_PROXY':'http://proxy.example'}), \
             patch('akealens.camera_info.subprocess.run', return_value=Mock(stdout='{"error":"camera_info_lockout","retry_after":"secret"}')) as process:
            self.assertEqual(control(payload), {'error':'camera_info_lockout'})
            args, kwargs = process.call_args
            self.assertNotIn('fixture-only-secret', str(args))
            self.assertIn('fixture-only-secret', kwargs['input'])
            self.assertEqual(kwargs['timeout'], 35)
            self.assertEqual(kwargs['env']['NO_PROXY'], '*')
            self.assertNotIn('HTTPS_PROXY', kwargs['env'])
            self.assertNotIn('HTTP_PROXY', kwargs['env'])

    def test_camera_credentials_are_prefilled_and_unchanged_saves_preserve_checks(self):
        from akealens.cameras import ProbeResult
        self.state['probe'] = Mock(side_effect=[ProbeResult(True, False, False, 'failed'),
                                                ProbeResult(True, True, True, 'ok')])
        db, vault = self.state['db'], self.state['vault']
        db.set_camera_status(1, enabled=1, status='online')
        before = db.camera_by_id(1)
        self.assertTrue(db.save_camera_check(before, None, 'stream', True, {'rtsp': True}))
        for url in ('/cameras/1', self.url):
            page = self.client.get(url)
            self.assertIn(b'value="local-user"', page.data)
            self.assertIn('placeholder="••••••••"', page.get_data(as_text=True))
            self.assertNotIn(b'local-secret', page.data)
            self.assertNotIn(before['password_enc'].encode(), page.data)
        form = dict(csrf_token='test', name=before['name'], host=before['host'],
                    stream=before['stream'], camera_user='local-user', camera_password='')
        self.assertEqual(self.viewer.post('/cameras/1', data=form).status_code, 403)
        self.assertEqual(self.client.post('/cameras/1', data={**form, 'csrf_token': ''}).status_code, 400)
        for name, password in ((before['name'], ''), ('New name', ''), ('New name', 'local-secret')):
            self.assertEqual(self.client.post('/cameras/1', data={**form, 'name': name, 'camera_password': password}).status_code, 302)
            current = db.camera_by_id(1)
            self.assertEqual(current['username_enc'], before['username_enc'])
            self.assertEqual(current['password_enc'], before['password_enc'])
            self.assertTrue(current['enabled'])
            self.assertEqual(current['status'], 'online')
            self.assertIn('stream', db.camera_checks(current, None))
        self.assertEqual(current['name'], 'New name')
        invalid = self.client.post('/cameras/1', data={**form, 'name': '', 'camera_password': 'unsaved-secret'})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn(b'value="local-user"', invalid.data)
        self.assertNotIn(b'unsaved-secret', invalid.data)
        update = {**form, 'camera_user':'changed'}
        self.assertEqual(self.client.post('/cameras/1', data=update).status_code,409)
        review = self.client.post('/cameras/1',data=update,headers={'X-Review':'camera'}).json
        self.assertTrue(db.camera_by_id(1)['enabled'])
        self.assertEqual(self.client.post('/cameras/1', data={**update,'review':review['review']}).status_code,302)
        current = db.camera_by_id(1)
        self.assertEqual(vault.decrypt(current['username_enc']), 'changed')
        self.assertEqual(current['password_enc'], before['password_enc'])
        self.assertFalse(current['enabled'])
        self.assertFalse(db.camera_checks(current, None)['stream']['ok'])
        self.assertEqual(self.state['probe'].call_count, 1)
        self.assertEqual(self.client.post('/cameras/1', data={**form, 'camera_user': 'changed', 'camera_password': 'new-secret'}).status_code, 302)
        updated = db.camera_by_id(1)
        self.assertTrue(updated['enabled'])
        self.assertTrue(db.camera_checks(updated, None)['stream']['ok'])
        self.assertEqual(self.state['probe'].call_count, 2)
        self.assertEqual(updated['username_enc'], current['username_enc'])
        self.assertEqual(vault.decrypt(updated['password_enc']), 'new-secret')

    def test_stream_check_records_separate_results_without_enabling_recording(self):
        from akealens.cameras import ProbeResult
        self.state['probe'] = Mock(return_value=ProbeResult(True,True,False,'unavailable'))
        response = self.client.post('/cameras/1/test',data={'csrf_token':'test','setup':'1'})
        self.assertEqual(response.status_code, 303)
        db = self.state['db']
        camera = db.camera_by_id(1)
        self.assertFalse(camera['enabled'])
        result = db.camera_checks(camera, None)['stream']
        self.assertTrue(result['data']['rtsp'])
        self.assertFalse(result['data']['onvif'])
        db.set_camera_status(1, host='192.168.1.4')
        self.assertEqual(db.camera_checks(db.camera_by_id(1), None), {})
        self.assertFalse(db.save_camera_check(camera,None,'stream',True,{}))

    def test_live_read_and_explicit_auth(self):
        response = self.post(action='read', auth='camera')
        self.assertEqual(response.status_code, 200)
        self.control.assert_called_once_with({'host':'192.168.1.2','user':'local-user','password':'local-secret'})
        self.assertNotIn(b'local-secret', response.data)
        self.assertNotIn(b'tapo-secret', response.data)
        self.assertIn(b'motion-sensitivity', response.data)
        self.assertIn(b'<option value="50" selected>', response.data)
        for level in range(1, 11):
            self.assertIn(f'<option value="{level*10}"'.encode(), response.data)
        self.assertIn(b'>5</option>', response.data)
        self.assertIn(b'>10</option>', response.data)
        self.assertNotIn(b'person-sensitivity', response.data)
        self.control.reset_mock()
        self.assertEqual(self.post(action='read', auth='tapo').status_code, 200)
        self.control.assert_called_once_with({'host':'192.168.1.2','user':'admin',
                                              'password':'tapo-secret','cloud_password':'tapo-secret'})

    def test_model_controls_render_and_validate(self):
        self.control.return_value.update(pet={'enabled':False, 'sensitivity':80},
            baby={'enabled':True, 'sensitivity':'medium'}, mic_volume='0', led='off',
            night_vision='inf_night_vision', night_modes=['inf_night_vision'])
        response = self.post(action='read')
        for name in ('pet-sensitivity','baby-sensitivity','control-mic_volume','control-led','control-night_vision'):
            self.assertIn(name.encode(), response.data)
        self.assertNotIn(b'control-flip', response.data)
        self.assertNotIn(b'value="md_night_vision"', response.data)
        for action, value in [('mic_volume','101'),('led','maybe'),('flip','180'),('unknown','on')]:
            self.assertEqual(self.post(action=action,value=value,confirm='yes').status_code,400)
        self.assertEqual(self.post(action='baby',enabled='on',sensitivity='70',confirm='yes').status_code,400)
        self.assertEqual(self.post(action='led',value='on',confirm='yes').status_code,200)
        self.assertEqual(self.control.call_args.args[0]['value'],'on')

    def test_preserve_nonstandard_sensitivity(self):
        self.control.return_value['motion']['sensitivity'] = 65
        response = self.post(action='read')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<option value="" selected>', response.data)
        self.assertIn(b'(65)', response.data)
        self.assertEqual(self.post(action='motion', enabled='off', sensitivity='', confirm='yes').status_code, 200)
        self.assertIsNone(self.control.call_args.args[0]['sensitivity'])

    def test_changes_and_local_scope(self):
        self.assertEqual(self.post(action='motion', enabled='off', sensitivity='0').status_code, 400)
        self.assertEqual(self.post(action='motion', enabled='off', sensitivity='101', confirm='yes').status_code, 400)
        self.control.assert_not_called()
        for invalid in ('0','9','51','110','abc'):
            self.assertEqual(self.post(action='motion', enabled='off', sensitivity=invalid, confirm='yes').status_code, 400)
        self.control.assert_not_called()
        self.assertEqual(self.post(action='motion', enabled='off', sensitivity='10', confirm='yes').status_code, 409)
        self.post(action='read')
        for value in range(10,101,10):
            self.assertEqual(self.post(action='motion', enabled='off', sensitivity=str(value), confirm='yes').status_code, 200)
            self.assertEqual(self.control.call_args.args[0]['sensitivity'], value)
        self.assertFalse(self.control.call_args.args[0]['enabled'])
        self.control.reset_mock()
        self.state['resolver'] = lambda host, port: [(2, 1, 6, '', ('8.8.8.8', 0))]
        self.assertEqual(self.post(action='read').status_code, 400)
        self.control.assert_not_called()
        self.state['resolver'] = lambda host, port: [(2, 1, 6, '', ('127.0.0.1', 0))]
        self.assertEqual(self.post(action='read').status_code, 400)
        self.control.assert_not_called()


if __name__ == '__main__':
    unittest.main()
