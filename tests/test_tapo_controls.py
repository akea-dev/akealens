"""Per-device Tapo controls. No camera, credentials or external service needed."""
import asyncio
import copy
import os
import re
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_camera_info as controls
from akealens import tapo_restart
from akealens.camera_controls import CONTROLS, DETECTORS
from akealens.tapo_camera_worker import apply, read_setting, run
from akealens.tapo_dispatch import guarded_worker
from akealens.tapo_local import client
from akealens.tapo_local.errors import (AuthenticationFailure, Lockout, ProtocolError,
                                        SettingRejected, UnsupportedSetting)
from akealens.tapo_options import changed_group, read_group, schedule


def fixture():
    camera = client.Camera.__new__(client.Camera)
    camera.klap = False
    camera.cache = {}
    camera.basicInfo = {'model': 'Fixture'}
    camera.close = Mock()
    return camera


PLAN = dict(enabled='off', day='7', time='03:00:00', random_range='30')


class FeatureTests(unittest.TestCase):
    def test_baby_toggle_preserves_level_when_omission_resets_it_to_low(self):
        from akealens.tapo_panel import edits
        from werkzeug.datastructures import MultiDict
        camera = fixture()
        status = dict(enabled='on', sensitivity='medium')
        writes = []
        def rpc(method, params):
            if method == 'setBCDConfig':
                fields = params['sound_detection']['bcd']
                writes.append(fields)
                # An acknowledged write can reset omitted sensitivity on C200 V5.
                status.update(enabled=fields['enabled'], sensitivity=fields.get('sensitivity', 'low'))
                return {}
            self.assertEqual(method, 'getBCDConfig')
            return {'sound_detection': {'bcd': status.copy()}}
        camera.call = rpc
        authorize = Mock()
        for enabled, chosen, expected in [('off', None, 'medium'), ('on', 'medium', 'medium'),
                                          ('off', None, 'medium'), ('on', 'low', 'low'),
                                          ('on', 'high', 'high'), ('off', None, 'high')]:
            form = MultiDict({'set-baby':enabled})
            if chosen:
                form['level-baby'] = chosen
            if enabled == 'off':
                form['confirm'] = 'yes'
            [change] = edits(form, dict(baby=read_setting(camera, 'baby')))
            self.assertEqual(apply(camera, 'baby', change, [], authorize), 'camera_info_saved')
            self.assertEqual(writes[-1], {'enabled':enabled, 'sensitivity':expected})
            self.assertEqual(status, writes[-1])
        self.assertEqual(len(writes), 6)
        self.assertEqual(authorize.call_count, 6)

    def test_baby_unknown_level_and_failed_or_coupled_readback(self):
        camera = controls.CameraFixture()
        camera.settings['baby'] = {'enabled':'off'}
        payload = dict(host='', user='', password='', kind='baby', enabled=True)
        self.assertEqual(run(payload, lambda *_:camera)['message'], 'camera_info_saved')
        self.assertEqual(camera.writes, [('baby', {'enabled':'on'})])
        camera.settings['baby'] = {'enabled':'off', 'sensitivity':'medium'}
        camera.normalize = True
        self.assertEqual(run(payload, lambda *_:camera)['message'], 'camera_info_unverified')
        self.assertEqual(len(camera.writes), 2)
        camera.normalize = False
        camera.settings.update(baby={'enabled':'off', 'sensitivity':'medium'}, led={'enabled':'on'})
        write = camera.write
        def coupled(spec, fields):
            write(spec, fields)
            if spec == CONTROLS['led']:
                camera.settings['baby']['sensitivity'] = 'low'
        camera.write = coupled
        changes = [dict(kind='baby', enabled=True, sensitivity=None, before=dict(enabled=False, sensitivity='medium')),
                   dict(kind='led', value='off', before='on')]
        result = run(dict(host='', user='', password='', changes=changes), lambda *_:camera)
        self.assertEqual(result['message'], 'camera_info_unverified')
        self.assertEqual(result['failed'], 'baby')
        self.assertEqual(len(camera.writes), 4)

    def test_direct_read_variants_and_malformed_partial_success(self):
        camera = fixture()
        raw = {'audio_config': {'microphone': {'volume': '8'}, 'record_audio': {'enabled': 'off'}}}
        def audio(method, params):
            self.assertEqual(method, 'getAudioConfig')
            if 'method' in params:
                raise SettingRejected()
            return raw
        camera.call = Mock(side_effect=audio)
        self.assertEqual(read_setting(camera, 'mic_volume'), '8')
        self.assertEqual(camera.call.call_count, 3)
        self.assertIsNone(read_setting(camera, 'mic_noise'))
        self.assertEqual(camera.call.call_count, 3)
        self.assertEqual(read_setting(camera, 'record_audio'), 'off')
        self.assertIsNone(read_setting(camera, 'speaker_volume'))
        self.assertEqual(camera.call.call_count, 9)
        camera.cache.clear()
        camera.call = Mock(side_effect=[SettingRejected(), SettingRejected(), SettingRejected(), raw])
        self.assertEqual(read_setting(camera, 'mic_volume'), '8')
        self.assertEqual(camera.call.call_count, 4)
        self.assertEqual(camera.call.call_args.args[1], {
            'audio_config': {'name': ['speaker', 'microphone', 'record_audio']}})
        camera.cache.clear()
        camera.call = Mock(return_value={'audio_config': {'speaker': {'volume': True}}})
        self.assertIsNone(read_setting(camera, 'speaker_volume'))
        camera.call.assert_called_once()

    def test_alarm_preserves_unknowns_modes_and_light_type(self):
        camera = fixture()
        raw = {'enabled':'off', 'alarm_mode':['sound', 'light'], 'light_type':'1',
               'alarm_duration':'0', 'alarm_volume':'high', 'another_flag':'on',
               'light_alarm_enabled':'on', 'sound_alarm_enabled':'on'}
        def rpc(method, params):
            self.assertEqual(method, 'getAlertConfig')
            return {'msg_alarm': {'capability': {'alarm_func':['sound','light']},
                                  'chn1_msg_alarm_info':copy.deepcopy(raw)}}
        camera.call = rpc
        def write(data, **kw):
            self.assertEqual(data['method'], 'set')
            raw.update(data['msg_alarm']['chn1_msg_alarm_info'])
        camera.send = Mock(side_effect=write)
        before = read_group(camera,'alert')[0]
        self.assertEqual(before['choices']['mode'], ['sound', 'light', 'both'])
        change = dict(kind='alert', fields={'mode':'sound'}, before=before['values'])
        self.assertEqual(changed_group(camera, change, lambda: None), 'camera_info_saved')
        self.assertEqual(raw['alarm_mode'], ['sound'])
        self.assertEqual(raw['light_alarm_enabled'], 'off')
        self.assertEqual(raw['light_type'], '1')
        self.assertEqual(raw['another_flag'], 'on')
        self.assertEqual(raw['enabled'], 'off')
        self.assertEqual(changed_group(camera, change, lambda: None), 'camera_edit_stale')
        camera.send.assert_called_once()
        for target in ('on', 'off'):
            args = dict(host='', user='', password='', kind='alarm', value=target, before=raw['enabled'])
            old = copy.deepcopy(raw)
            self.assertEqual(apply(camera, 'alarm', args, [], lambda: None), 'camera_info_saved')
            self.assertEqual(raw, dict(old, enabled=target))
        camera.cache.clear()
        camera.call = Mock(side_effect=[SettingRejected(), UnsupportedSetting(),
            {'msg_alarm': {'chn1_msg_alarm_info': raw}}])
        self.assertEqual(read_setting(camera, 'alarm'), 'off')
        self.assertEqual(camera.call.call_args.args[0], 'getLastAlarmInfo')
        self.assertEqual(camera.call.call_count, 3)

    def test_alternatives_stop_on_auth_transport_or_protocol_errors(self):
        for kind in ('alarm', 'pet', 'vehicle', 'mic_mute', 'speaker_volume'):
            for error in (Lockout(50), AuthenticationFailure(), ProtocolError(), TimeoutError()):
                cam = fixture()
                cam.call = Mock(side_effect=error)
                with self.assertRaises(type(error)):
                    read_setting(cam, kind)
                cam.call.assert_called_once()

    def test_sources_ignore_unknown_entries_but_keep_them_intact(self):
        camera = fixture()
        table = [dict(name='future_source', enabled='off', metadata={'vendor':'custom'}),
                 dict(name='sound_detection', enabled='off', other=42)]
        expected = copy.deepcopy(table)
        expected[1]['enabled'] = 'on'
        def rpc(method, params):
            if method == 'setAlertEventType':
                self.assertEqual(params['msg_alarm']['msg_alarm_type'], expected)
                table[:] = copy.deepcopy(expected)
            else:
                self.assertEqual(method, 'getAlertEventType')
            return dict(msg_alarm=dict(msg_alarm_type=copy.deepcopy(table)))
        camera.call = Mock(side_effect=rpc)
        before = read_group(camera, 'sources')[0]['values']
        self.assertEqual(before, {'sound':'off'})
        self.assertEqual(changed_group(camera, dict(kind='sources', fields={'sound':'on'}, before=before),
                                       lambda: None), 'camera_info_saved')
        self.assertEqual(table, expected)

    def test_per_device_per_channel_detector_and_absent_sensitivity(self):
        camera = fixture()
        camera.call = Mock(side_effect=[SettingRejected(), {'pet_detection': {'detection_chn': {
            '1': {'enabled': 'off'}, '2': {'enabled':'on','sensitivity':'20'}}}},
            UnsupportedSetting(), {'vehicle_detection': {'detection_chn': {'2': {'enabled':'on'}}}}, {}])
        self.assertEqual(read_setting(camera, 'pet'), dict(enabled=False, sensitivity=None))
        self.assertIsNone(read_setting(camera, 'vehicle'))
        camera.write(DETECTORS['pet'], {'enabled':'on'})
        self.assertEqual(camera.call.call_args.args, ('setPetDetectionConfig', {
            'pet_detection': {'chn_id': [1], 'detection_chn': {'1':{'enabled':'on'}}}}))
        camera = fixture()
        camera.call = Mock(return_value={'vehicle_detection':{'detection':{'enabled':'on','sensitivity':'70'}}})
        self.assertEqual(read_setting(camera, 'vehicle'), dict(enabled=True, sensitivity=70))
        self.assertIsNone(read_setting(camera, 'pet'))

    def test_schedule_preserves_wire_values_requires_device_choices(self):
        camera = fixture()
        for group, original in [('reboot', PLAN), ('upgrade', dict(enabled='off', time='03:00', random_range=120))]:
            plan = copy.deepcopy(original)
            section, key = ('timing_reboot', 'reboot') if group == 'reboot' else ('auto_upgrade', 'common')
            def rpc(method, params):
                self.assertIn(method, ('getReboot', 'setReboot', 'getFirmwareAutoUpgradeConfig',
                                       'setFirmwareAutoUpgradeConfig'))
                if method.startswith('set'):
                    self.assertEqual(params[section][key], dict(original, enabled='on'))
                    plan.update(params[section][key])
                return {section: {key: copy.deepcopy(plan)}}
            camera.call = Mock(side_effect=rpc)
            snapshot = read_group(camera, group)[0]
            self.assertEqual(set(snapshot['choices']), {'enabled'})
            change = dict(kind=group, fields={'random_range':'15'}, before=snapshot['values'])
            self.assertEqual(changed_group(camera, change, lambda: None), 'camera_info_unavailable')
            change['fields'] = {'enabled':'on'}
            self.assertEqual(changed_group(camera, change, lambda: None), 'camera_info_saved')
            self.assertEqual(plan, dict(original, enabled='on'))
        advertised = schedule('reboot', dict(PLAN, day_options=['1','7'], random_range_options=[15,30],
                                             time_options=['03:00:00','04:00:00']))
        self.assertEqual(set(advertised['choices']), {'enabled', 'day', 'random_range', 'time'})
        window = dict(PLAN, day_options=['1','7'], random_range_options=[15,30],
                      time_options=['03:00:00','04:00:00'], other='kept')
        def mutate(method, params):
            if method == 'setReboot':
                self.assertEqual(params['timing_reboot']['reboot'],
                                 dict(enabled='off', time='04:00:00', day='1', random_range='15'))
                window.update(params['timing_reboot']['reboot'])
            return {'timing_reboot': {'reboot': copy.deepcopy(window)}}
        camera.call = mutate
        change = dict(kind='reboot', before=advertised['values'],
                      fields={'time':'04:00:00', 'day':'1', 'random_range':'15'})
        self.assertEqual(changed_group(camera, change, lambda: None), 'camera_info_saved')
        self.assertEqual(window['other'], 'kept')
        self.assertFalse(schedule('upgrade', dict(PLAN, random_range='fixed'))['choices'])
        with self.assertRaises(ValueError):
            schedule('reboot', dict(PLAN, time='25:80'))

    def test_normal_reads_do_not_install_search_restart_or_raise_alarm(self):
        camera = fixture()
        def rpc(method, params):
            self.assertTrue(method.startswith('get'))
            if method == 'getFirmwareUpdateStatus':
                return {'cloud_config': {'upgrade_status': {'state':'normal'}}}
            if method == 'getClockStatus':
                return {'system': {'clock_status': {'local_time':'2025-01-01 23:59:59'}}}
            if method == 'getMsgPushConfig':
                return {'msg_push': {'chn1_msg_push_info': {'notification_enabled':'off',
                                                           'rich_notification_enabled':'on'}}}
            raise UnsupportedSetting()
        camera.call = Mock(side_effect=rpc)
        reply = run(dict(host='', user='', password=''), Mock(return_value=camera))
        self.assertEqual(reply['push_rich'], 'on')
        self.assertEqual(reply['push'], 'off')
        self.assertEqual(reply['firmware_state'], 'normal')
        self.assertEqual(reply['camera_clock'], '2025-01-01 23:59:59')
        self.assertIsNone(reply['pet'])
        self.assertIsNone(reply['vehicle'])
        self.assertIn('vehicle', reply['unsupported'])
        self.assertNotIn('getLatestFirmware', [call.args[0] for call in camera.call.call_args_list])

    def test_worker_partial_failure_and_recheck_before_each_write(self):
        camera = controls.CameraFixture()
        camera.settings.update(push=dict(notification_enabled='off', rich_notification_enabled='on'),
                               record_audio=dict(enabled='off'))
        choices = dict(host='',user='',password='',changes=[dict(kind=kind, before='off',value='on')
                                                           for kind in ('push','record_audio')])
        authorize = Mock(side_effect=[None,PermissionError()])
        with self.assertRaises(PermissionError):
            run(choices, Mock(return_value=camera), authorize)
        self.assertEqual(camera.writes, [('push', {'notification_enabled':'on'})])
        self.assertEqual(camera.settings['push']['rich_notification_enabled'], 'on')
        self.assertEqual(authorize.call_count, 2)

    def test_restart_identity_and_no_retry(self):
        for klap, expected in ((True,'device_reboot'), (False,'rebootDevice')):
            camera = fixture()
            camera.klap = klap
            camera.call = Mock(side_effect=TimeoutError())
            args = dict(host='', user='', password='', restart=True, expected_info={'model':'old'})
            self.assertEqual(run(args, Mock(return_value=camera))['message'],'camera_edit_stale')
            camera.call.assert_not_called()
            args['expected_info'] = {'model':'Fixture'}
            with self.assertRaises(TimeoutError):
                run(args, Mock(return_value=camera))
            camera.call.assert_called_once()
            self.assertEqual(camera.call.call_args.args[0], expected)

    def test_child_process_requires_a_new_grant_and_has_a_deadline(self):
        script = ("import sys,time,json\ninput()\n"
                  "for i in range(2):\n print('authorize',flush=True)\n assert input()=='allow'\n"
                  "print(json.dumps({'ok': True}))")
        grant = Mock(side_effect=[True,False])
        self.assertEqual(guarded_worker([sys.executable,'-c',script], {}, grant, {}, os.getcwd()),
                         {'error':'tapo_denied'})
        self.assertEqual(grant.call_count, 2)
        self.assertEqual(guarded_worker([sys.executable,'-c',script], {}, lambda:True, {}, os.getcwd()), {'ok':True})
        with self.assertRaises(subprocess.TimeoutExpired):
            guarded_worker([sys.executable,'-c','import time; time.sleep(1)'], {}, lambda:True, {}, os.getcwd(), .1)

    def test_transport_writes_are_never_replayed(self):
        from test_tapo_transports import HOST, SECRET, TPAP_DISCOVERY
        from akealens.tapo_local import tpap, legacy
        command = {'method':'multipleRequest','params':{'requests':[{'method':'rebootDevice'}]}}
        transport = tpap.Tpap(HOST,443,'local',SECRET,discovery=TPAP_DISCOVERY)
        self.addCleanup(lambda: asyncio.run(transport.close()))
        with patch.object(transport, '_loggedIn', return_value=True), patch.object(
                transport, '_roundTrip', side_effect=tpap.TpapError(-40401)) as rpc:
            with self.assertRaises(ProtocolError):
                transport._sendSync(command)
            rpc.assert_called_once()
        transport = legacy.LegacyTransport(HOST,443,'local',SECRET)
        with patch.object(transport,'authenticate'), patch.object(transport,'_getHostURL'), \
                patch.object(transport,'_isSecureConnectionAsync',return_value=False), \
                patch.object(transport,'_requestAsync',side_effect=ValueError()) as rpc:
            with self.assertRaises(ValueError):
                asyncio.run(transport.send(command))
            rpc.assert_called_once()


def device_data():
    return dict(info={'model':'Fixture'}, mic_mute='off',mic_volume='63',record_audio='off',push='off',
                push_rich='on',alarm='off',firmware_state='normal',camera_clock='2026-01-01 12:30:00',
                groups={'reboot':schedule('reboot', PLAN), 'upgrade':schedule('upgrade', dict(PLAN,time='03:00')),
                        'sources':{'values':{'motion':'on'}, 'choices':{'motion':['on','off']}},
                        'alert':{'values':{'mode':'both'}, 'choices':{'mode':['sound','light','both']}}})


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.fx = fx = controls.RouteTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.db = fx.state['db']
        self.db.set_camera_status(1,enabled=1)
        self.camera = self.db.camera_by_id(1)
        self.fx.control.return_value = device_data()
        page = fx.post(action='read')
        self.assertEqual(page.status_code, 200)
        self.checked = re.search(r'name="checked" value="([^"]+)"',page.text)[1]
        self.ticket = re.search(r'data-restart="([^"]+)"',page.text)[1]
        self.fx.control.reset_mock()

    def post(self, action='restart', **kwargs):
        fields = dict(action=action, checked=self.checked, confirm='yes', csrf_token='test')
        if action=='restart':
            fields['ticket'] = self.ticket
        return self.fx.client.post(self.fx.url, data={**fields, **kwargs},headers={'X-Review':'device'})

    def test_invalid_restart_and_stale_apply_never_reach_camera(self):
        for bad in (dict(checked='0'),dict(ticket='invalid'),dict(confirm='no'),{'set-push':'on'}):
            self.assertEqual(self.post(**bad).status_code,409)
        with patch('akealens.camera_info.time.time',return_value=float(self.checked)+125):
            self.assertEqual(self.post().status_code,409)
        self.assertEqual(self.post('apply', **{'set-unknown':'on'}).status_code,400)
        self.assertEqual(self.post('apply', **{'set-reboot-day':'2'}).status_code,400)
        self.assertEqual(self.post('apply', confirm='no', **{'set-record_audio':'on'}).status_code,400)
        self.assertEqual(self.post('apply', checked='old', **{'set-record_audio':'on'}).status_code,409)
        self.fx.control.assert_not_called()

    def test_ambiguous_restart_and_duplicate_or_revoked_owner(self):
        def send(payload, *, authorize):
            self.assertTrue(authorize())
            self.assertFalse(authorize())
            return {'error':'camera_info_timeout'}
        self.fx.control.side_effect = send
        self.assertEqual(self.post().status_code,200)
        self.assertEqual(tapo_restart.previous(self.db,1)['status'],'uncertain')
        self.assertEqual(self.post().status_code,409)
        self.fx.control.assert_called_once()

    def test_owning_server_gate(self):
        def send(payload, *, authorize):
            self.assertFalse(authorize())
            return {'error':'tapo_denied'}
        self.fx.state['tapo_authorize_write'] = Mock(return_value=False)
        self.fx.control.side_effect = send
        self.assertEqual(self.post().status_code,403)
        self.assertIsNone(tapo_restart.previous(self.db,1))

    def test_recovery_requires_fresh_recording_and_mode_specific_evidence(self):
        state = self.fx.state
        row = dict(sent=10,checked=9,status='accepted')
        tapo_restart.remember(self.db,1,row)
        self.assertEqual(tapo_restart.recovery(state,self.camera,20),'tapo_accepted')
        self.db.add_event(1,'offline','fixture',ts=25)
        self.assertEqual(tapo_restart.recovery(state,self.camera,30),'tapo_disconnected')
        self.camera.update(status='online',last_seen=40)
        self.assertEqual(tapo_restart.recovery(state,self.camera,50),'tapo_reconnected')
        checks = {key:dict(state='healthy',at=45) for key in ('frame','subscription','segment','archive')}
        state['health'].current.update(at=47,cameras={1:checks})
        worker = SimpleNamespace(ctx=SimpleNamespace(policy_slot=[SimpleNamespace(motion_events={'continuous'})]))
        state['supervisor'] = SimpleNamespace(running={1:dict(worker=worker)})
        self.camera['last_upload'] = 9
        self.assertEqual(tapo_restart.recovery(state,self.camera,50),'tapo_reconnected')
        self.camera['last_upload'] = 45
        self.db.add_event(1, 'uploaded', 'fixture 1970-01-01 event 00-00-03_3000000', ts=41)
        self.assertEqual(tapo_restart.recovery(state,self.camera,50),'tapo_reconnected')
        self.db.add_event(1, 'uploaded', 'fixture 1970-01-01 event 00-00-42_42000000', ts=45)
        self.assertEqual(tapo_restart.recovery(state,self.camera,50),'tapo_recovered')
        worker.ctx.policy_slot[0].motion_events = {'ispeople'}
        self.assertEqual(tapo_restart.recovery(state,self.camera,50),'tapo_reconnected')
        checks['notification'] = dict(state='healthy',at=45)
        self.assertEqual(tapo_restart.recovery(state,self.camera,50),'tapo_recovered')
        self.assertEqual(tapo_restart.recovery(state,self.camera,800),'tapo_unresolved')


class BrowserTests(unittest.TestCase):
    def test_whole_cards_follow_capabilities_and_tab_order(self):
        import test_admin_overview as overview
        from playwright.sync_api import expect

        fx = overview.AdminOverview()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.db.set_camera_status(fx.cid, enabled=1)
        camera = fx.db.camera_by_id(fx.cid)
        page, origin = fx.camera_browser()
        full = dict(device_data(), day_night='auto', flip='off', led='on', speaker_volume='49',
                    tracking='on', motion=dict(enabled=True, sensitivity=30))
        minimal = dict(info={'model': 'Fixture'})
        for count, data in ((5, full), (2, dict(minimal, led='on')), (1, minimal)):
            fx.db.save_camera_check(camera, None, 'camera', True, data)
            page.goto(f'{origin}/cameras/{fx.cid}?cards={count}#features')
            page.locator('#tab-features').click()
            panel = page.locator('.tapo-groups')
            cards = panel.locator('section.card')
            expect(cards).to_have_count(count)
            for width in (390, 1440):
                page.set_viewport_size(dict(width=width, height=840))
                box = panel.bounding_box()
                items = [card.bounding_box() for card in cards.all()]
                left = [r for r in items if r['x'] < box['x'] + 1]
                right = items[len(left):]
                self.assertEqual(bool(right), width > 980 and count > 1)
                for column in (left, right):
                    for prev, current in zip(column, column[1:]):
                        self.assertGreaterEqual(current['y'], prev['y'] + prev['height'] - 1)
                if right:
                    self.assertLessEqual(abs(left[0]['y'] - right[0]['y']), 1)
                    # Either column can be taller, but no more than one whole card.
                    bottoms = [column[-1]['y'] + column[-1]['height'] for column in (left, right)]
                    self.assertLessEqual(abs(bottoms[0] - bottoms[1]), max(r['height'] for r in items) + 1)
                    self.assertGreater(page.locator('.tapo-save').bounding_box()['y'], max(bottoms))
                else:
                    self.assertAlmostEqual(items[0]['width'], box['width'], delta=1)
            if count == 5:
                help_button = cards.nth(len(left)).locator('.setting-help-trigger').first
                help_button.focus()
                page.keyboard.press('Shift+Tab')
                self.assertTrue(cards.nth(len(left)-1).evaluate('el=>el.contains(document.activeElement)'))
                page.keyboard.press('Tab')
                expect(help_button).to_be_focused()
                page.keyboard.press('Enter')
                expect(page.locator('#setting-help-dialog')).to_be_visible()
                page.keyboard.press('Escape')
                expect(help_button).to_be_focused()
        fx.state['tapo_control'].assert_not_called()

    def test_effective_summary_cancel_and_keyboard_or_touch_draft(self):
        import test_admin_overview as overview
        from playwright.sync_api import expect

        fx = overview.AdminOverview()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.db.set_camera_status(fx.cid, enabled=1)
        camera = fx.db.camera_by_id(fx.cid)
        fx.db.save_camera_check(camera, None, 'camera', True, device_data())
        control = fx.state['tapo_control']
        control.return_value = dict(device_data(), message='camera_info_unverified')
        page, origin = fx.camera_browser()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        for lang in overview.LANGUAGES:
            fx.db.save_preferences(fx.admin_id, language=lang)
            for width, theme in ((320, 'dark'), (320, 'light'), (1280, 'light'), (1280, 'dark')):
                page.set_viewport_size({'width': width, 'height': 740})
                page.goto(f'{origin}/cameras/{fx.cid}?case={lang}-{width}-{theme}#features')
                page.evaluate('(theme)=>document.documentElement.dataset.theme=theme', theme)
                page.locator('#tab-features').click()
                restart = page.locator('[data-restart]')
                expect(restart).to_be_enabled()
                page.once('dialog', lambda dialog: dialog.dismiss())
                restart.tap() if width == 320 else restart.press('Enter')
                expect(restart).to_be_enabled()
                control.assert_not_called()
                consent = page.locator('[data-tapo-confirm] input')
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))
                toggle = page.locator('[name=set-reboot-enabled][value=on]')
                toggle.tap() if width == 320 else toggle.press('Space')
                expect(consent).to_be_visible()
                summary = page.locator('[data-consent-text]')
                for word in (camera['name'], '03:00:00', '30'):
                    expect(summary).to_contain_text(word)
                consent.check()
                page.locator('[name=set-record_audio][value=on]').check()
                expect(consent).not_to_be_checked()
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))
                if lang == 'de':
                    consent.check()
                    page.locator('[data-tapo] [value=apply]').click()
                    expect(page.locator('#camera-controls [role=status].alert')).to_be_visible()
                    expect(consent).not_to_be_checked()
                    expect(toggle).to_be_checked()
                    control.assert_called_once()
                    control.reset_mock()
        self.assertEqual(errors, [])
