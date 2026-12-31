"""Management is site-bound, also when the two sites use identical numeric IDs."""
import json
import re
from contextlib import contextmanager
from unittest.mock import Mock, patch
import unittest

import test_federation_modes as modes
from akealens.cameras import ProbeResult
from akealens.federation_transport import FederationError
from akealens.i18n import CATALOGS


class ManagementTest(unittest.TestCase):
    def setUp(self):
        case = modes.ModeTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.fx = case.fx
        self.a, self.b = case.a, case.b
        for site in (self.a, self.b):
            site.state['probe'] = Mock(return_value=ProbeResult(True, True, True, ''))
        self.client = case.fx.client
        self.root = self.fx.prefix + '/manage/cameras/'

    def page(self, cid=1):
        page = self.client.get(self.root + str(cid))
        self.assertEqual(page.status_code, 200)
        return page.text

    def button(self, page, op):
        return re.search(r'(?:action|data-tracking)="([^"]+/' + op + r'\?edit=[^"#]+)', page)[1]

    def post(self, url, review='camera', **fields):
        return self.client.post(url, data=dict(csrf_token='test', **fields), headers={'X-Review':review})

    def local_receipt(self):
        row = self.b.db._one("SELECT value FROM application_meta WHERE key GLOB 'managed-op:*' "
                             "ORDER BY rowid DESC LIMIT 1")
        self.assertIsNotNone(row)
        return json.loads(row['value'])

    def assert_activation_blocked(self, url, operation):
        receipt = self.local_receipt()
        self.assertEqual(set(receipt), {'at', 'actor', 'site', 'camera', 'operation', 'state', 'http',
                                        'settings_written', 'activation_blocked'})
        self.assertEqual((receipt['operation'], receipt['state'], receipt['http']), (operation, 'rejected', 403))
        self.assertIs(receipt['settings_written'], True)
        self.assertIs(receipt['activation_blocked'], True)
        self.assertEqual(self.post(url.replace(f'/{operation}?', '/status?')).status_code, 403)

    def test_managed(self):
        self.case.manage()
        page = self.page()
        self.assertIn('edge camera', page)
        self.assertNotIn('dummy', page)
        self.assertNotIn('action="/cameras/1', page)
        self.assertNotIn('/delete?edit=', page)
        self.assertIn(self.root + '1', self.client.get('/cameras').text)
        self.assertIn(self.root + 'new', self.client.get('/cameras/new').text)
        self.assertEqual(self.fx.viewer.get(self.root+'1').status_code, 403)
        url = self.button(page, 'orientation')
        self.assertEqual(self.post(url, ptz_inverted='1').status_code, 200)
        self.assertEqual(self.b.db.camera_by_id(1)['ptz_inverted'], 1)
        self.assertEqual(self.a.db.camera_by_id(1)['ptz_inverted'], 0)
        self.assertEqual(self.post(url, ptz_inverted='0').status_code, 409)
        self.assertEqual(self.post(self.button(page, 'disable'), confirm='yes').status_code, 409)

    def test_create_lost_reply(self):
        self.b.db._run('DELETE FROM cameras')
        self.case.manage()
        page = self.page('new')
        url = self.button(page, 'create')
        params = dict(name='First', stream='stream1', host='192.168.7.1', camera_user='test-account',
                      camera_password='not-a-real-password')
        send = self.a.post
        def lose(peer,cid,op,body,**kw):
            result = send(peer,cid,op,body,**kw)
            if op == 'manage' and body['op'] == 'create':
                raise FederationError()
            return result
        with patch.object(self.a, 'post', side_effect=lose), \
                patch.object(self.b.db, 'add_camera', wraps=self.b.db.add_camera) as write:
            result = self.post(url, **params)
            write.assert_called_once()
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json['saved'])
        self.assertEqual(self.post(url, **params).status_code, 409)
        self.assertEqual(self.b.db.camera_count(), 1)
        cid = self.b.db.all_cameras()[0]['id']
        self.assertEqual(result.json['target'], self.root + str(cid) + '#overview')
        page = self.page(cid)
        self.assertNotIn('not-a-real-password',page)
        self.assertNotIn('test-account',page)
        self.assertIn('First',page)
        self.assertEqual(self.post(url.replace('/create?', '/status?')).json['created'],cid)
        self.assertEqual(self.a.db.camera_count(), 1)
        self.assertNotIn(b'not-a-real-password', self.a.db._conn.serialize())

    def test_create_does_not_depend_on_the_local_editor_url(self):
        edge = self.fx.edge
        url_for = edge.url_for

        def renamed(endpoint, **kw):
            if endpoint == 'camera_view':
                return '/editor/' + str(kw['camera_id'])
            return url_for(endpoint, **kw)

        params = dict(name='Local', host='192.168.7.2', camera_user='fixture', camera_password='fixture-only')
        with patch.object(edge, 'url_for', side_effect=renamed):
            local = self.fx.issuer.post('/cameras/new', data=dict(params, csrf_token='test'),
                                        headers={'X-Review':'camera'})
            self.assertEqual(local.json['target'], '/editor/2')
            self.case.manage()
            url = self.button(self.page('new'), 'create')
            before = self.a.db.all_cameras()
            with patch.object(edge, 'test_request_context', wraps=edge.test_request_context) as local_request:
                response = self.post(url, **dict(params, name='Managed'))
            self.assertEqual(response.status_code, 200)
            local_request.assert_not_called()
            created = next(c['id'] for c in self.b.db.all_cameras() if c['name'] == 'Managed')
            self.assertEqual(response.json, dict(saved=True, target=self.root + str(created) + '#overview'))
            receipt = self.post(url.replace('/create?', '/status?')).json
            self.assertEqual((receipt['created'], receipt['state']), (created, 'completed'))
            self.assertNotIn('fixture-only', str(receipt))
            self.assertEqual(self.a.db.all_cameras(), before)
            self.b.state['probe'].assert_not_called()

    def test_create_rejects_missing_profile_and_stale_or_revoked_access(self):
        self.case.manage()
        params = dict(name='New', host='192.168.7.2', local_mode='profile:999')
        url = self.button(self.page('new'), 'create')
        self.assertEqual(self.fx.viewer.post(url, data=dict(params, csrf_token='test')).status_code, 403)
        self.assertEqual(self.post(url, **params).status_code, 400)
        self.assertEqual(self.post(url, **params).status_code, 409)
        url = self.button(self.page('new'), 'create')
        params = dict(name='New', host='192.168.7.2', camera_user='fixture', camera_password='fixture-only')
        self.assertEqual(self.post(url, connection_version='stale', **params).status_code, 409)
        url = self.button(self.page('new'), 'create')
        self.assertEqual(self.post(url, save_local_default='1', **params).status_code, 400)
        url = self.button(self.page('new'), 'create')
        self.b.change('in', self.case.site, None)
        self.assertEqual(self.post(url, **params).status_code, 403)
        self.assertEqual(self.b.db.camera_count(), 1)
        self.assertEqual(self.a.db.camera_count(), 1)

    def test_create_revoked_after_validation_cannot_insert(self):
        from akealens import credential_ui

        self.case.manage()
        url = self.button(self.page('new'), 'create')
        assignments = credential_ui.assignments

        def revoke(*args, **kwargs):
            values = assignments(*args, **kwargs)
            self.b.change('in', self.case.site, None)
            return values

        with patch.object(credential_ui, 'assignments', side_effect=revoke) as validate, \
                patch.object(self.b.db, 'add_camera', wraps=self.b.db.add_camera) as insert:
            response = self.post(url, name='Managed', host='192.168.7.2',
                                 camera_user='fixture', camera_password='fixture-only')
            self.assertEqual(response.status_code, 403)
            validate.assert_called_once()
            insert.assert_not_called()
        self.assertEqual(self.b.db.camera_count(), 1)

    def test_limited(self):
        ticket = self.case.review('recordings', selected='1')
        self.case.confirm(ticket)
        self.assertEqual(self.client.get(self.root+'new').status_code,403)
        self.assertEqual(self.post(self.root+'1/disable', confirm='yes').status_code,403)
        self.assertNotIn(self.root,self.client.get('/cameras').text)

    def test_target_and_local_change(self):
        self.case.manage()
        url = self.button(self.page(), 'connection')
        self.assertEqual(self.post(url,name='wrong',host='127.0.0.1').status_code,400)
        self.assertEqual(self.post(self.button(self.page(), 'connection'),name='wrong',
                                   host='192.168.20.1', local_mode='profile:999').status_code,400)
        url = self.button(self.page(),'connection')
        self.b.db._run("UPDATE cameras SET name='B edit' WHERE id=1")
        self.assertEqual(self.post(url, name='A edit', host='192.168.5.8').status_code, 409)
        self.assertEqual(self.b.db.camera_by_id(1)['name'],'B edit')
        url = self.button(self.page(), 'connection')
        self.assertEqual(self.post(url,name='Approved',host='192.168.5.8').status_code,200)
        self.assertEqual(self.b.db.camera_by_id(1)['name'],'Approved')
        self.assertEqual(self.a.db.camera_by_id(1)['name'],'base camera')
        self.b.change('in', self.case.site, None)
        self.assertEqual(self.post(url, name='wrong',host='192.168.5.8').status_code,403)

    def test_disable_and_reactivate(self):
        self.case.manage()
        self.assertEqual(self.post(self.button(self.page(),'disable'),'',confirm='yes').status_code,303)
        self.assertFalse(self.b.db.camera_by_id(1)['enabled'])
        self.assertTrue(self.a.db.camera_by_id(1)['enabled'])
        for ok in (False,True):
            self.b.state['probe'] = lambda *a, **kw: ProbeResult(True,ok,ok,'')
            test = self.button(self.page(),'test')
            self.assertEqual(self.post(test,'',reactivate='yes').status_code,303)
            self.assertEqual(bool(self.b.db.camera_by_id(1)['enabled']),ok)

    def test_device(self):
        self.case.manage()
        with patch.dict(self.b.state, tapo_control=lambda body:dict(info=dict(model='Test model'),tracking='off')):
            url = self.button(self.page(), 'device')
            read = self.post(url,'device', action='read',auth='camera')
            self.assertEqual(read.status_code,200)
            self.assertIn('Test model',read.json['html'])
            self.assertNotIn('action="/cameras/1',read.json['html'])
            self.assertEqual(self.post(url,'tracking',action='status').json['status'],'off')

    def recording_form(self, stream='stream2', *, managed=True, **options):
        page = self.page() if managed else self.client.get('/cameras/1').text
        revision = re.search(r'name="recording_version" value="([^"]+)"', page)[1]
        url = self.button(page, 'recording') if managed else '/cameras/1/recording'
        return url, dict(stream=stream, recording_version=revision, **options)

    def test_continuous_audio_review_and_wake_match_the_running_policy(self):
        from akealens.cameras import prefers_native_audio, recording_snapshot

        self.a.state['settings'].save(dict(motion_events='Continuous', native_audio=True))
        self.case.manage()
        for site in (self.a, self.b):
            settings = site.state['settings']
            policy = recording_snapshot(settings, lambda: site.db.recording_options(1))
            managed = site is self.b
            for choice, stored, changed in [('1', 1, False), ('0', 0, True), ('inherit', None, True)]:
                with self.subTest(managed=managed, choice=choice):
                    url, fields = self.recording_form('stream1', managed=managed, native_audio=choice)
                    before = site.db.recording_options(1).copy()
                    supervisor = Mock()
                    with patch.dict(site.state, supervisor=supervisor):
                        result = self.post(url, **fields)
                        self.assertEqual('review' in result.json, changed)
                        if changed:
                            supervisor.wake.set.assert_not_called()
                            self.assertEqual(site.db.recording_options(1), before)
                            result = self.client.post(url, headers={'X-Review': 'camera'},
                                data=dict(fields, csrf_token='test', review=result.json['review']))
                        self.assertTrue(result.json['saved'])
                        self.assertEqual(supervisor.wake.set.call_count, int(changed))
                    self.assertEqual(site.db.recording_options(1), {} if stored is None else {'native_audio': stored})
                    self.assertEqual(policy()['motion_events'], 'Continuous')
                    self.assertEqual(policy()['native_audio'], choice != '0')
                    self.assertIs(prefers_native_audio(site.db.camera_by_id(1), settings), choice != '0')
        self.a.state['probe'].assert_not_called()
        self.b.state['probe'].assert_not_called()

    def test_recording_and_review(self):
        peer = self.case.manage()
        self.a.db.save_preferences(self.fx.admin, language='en')
        self.b.db.save_preferences(self.fx.owner, language='de')
        url, fields = self.recording_form(motion_pre_seconds='15')
        self.assertEqual(self.fx.viewer.post(url, data=dict(fields, csrf_token='test')).status_code, 403)
        with patch.object(self.fx.edge, 'test_request_context', wraps=self.fx.edge.test_request_context) as local:
            result = self.post(url, **fields)
            local.assert_not_called()
        self.assertEqual(result.status_code,200)
        self.assertIn(peer['name'],result.json['warning'])
        self.assertIn(CATALOGS['en']['impact_camera'], result.json['warning'])
        status = url.replace('/recording?', '/status?')
        self.assertEqual(self.post(status).json['state'], 'unknown')
        self.assertEqual(self.b.db.camera_by_id(1)['stream'],'stream1')
        edited = self.post(url, **dict(fields, motion_pre_seconds='10'))
        self.assertIn('review',edited.json)
        fields['review'] = result.json['review']
        with patch.object(self.fx.edge, 'test_request_context', wraps=self.fx.edge.test_request_context) as local:
            saved = self.client.post(url, data=dict(csrf_token='test', **fields), headers={'X-Review':'camera'})
            local.assert_not_called()
        self.assertTrue(saved.json['saved'])
        self.assertEqual(self.client.post(url, data=dict(csrf_token='test', **fields)).status_code, 409)
        receipt = self.post(status).json
        self.assertEqual(receipt['state'], 'completed')
        self.assertIs(receipt['probe_ok'], True)
        self.assertNotIn('settings_written', receipt)
        self.assertEqual(self.local_receipt(), dict(receipt, settings_written=True))
        self.assertEqual(self.b.db.camera_by_id(1)['recording']['motion_pre_seconds'],15)
        self.assertEqual(self.a.db.camera_by_id(1)['stream'],'stream1')
        self.b.state['probe'].assert_called_once()
        self.a.state['probe'].assert_not_called()

    def test_recording_rejects_stale_and_revoked_edits(self):
        self.case.manage()
        original = self.a.db.camera_by_id(1)
        url = self.button(self.page(), 'recording')
        self.assertEqual(self.post(url, motion_pre_seconds='9', recording_version='old').status_code, 409)
        receipt = self.post(url.replace('/recording?', '/status?')).json
        self.assertEqual(receipt['state'], 'rejected')
        self.assertNotIn('settings_written', receipt)
        self.assertEqual(self.local_receipt(), dict(receipt, settings_written=False))
        url, fields = self.recording_form()
        fields['review'] = self.post(url, **fields).json['review']
        self.b.db.save_recording_options(1, dict(motion_pre_seconds=13))
        self.assertEqual(self.client.post(url, data=dict(fields, csrf_token='test')).status_code, 409)
        url = self.button(self.page(), 'recording')
        self.b.change('in', self.case.site, None)
        self.assertEqual(self.post(url, motion_pre_seconds='9').status_code, 403)
        self.assertEqual(self.b.db.camera_by_id(1)['stream'], 'stream1')
        self.assertEqual(self.b.db.recording_options(1), dict(motion_pre_seconds=13))
        self.b.state['probe'].assert_not_called()
        self.assertEqual(self.a.db.camera_by_id(1), original)

    def test_recording_revoked_during_check_cannot_reactivate(self):
        self.case.manage()
        url, fields = self.recording_form()
        fields['review'] = self.post(url, **fields).json['review']

        def revoke(ctx, **kwargs):
            self.b.change('in', self.case.site, None)
            return ProbeResult(True, True, True, '')

        self.b.state['probe'].side_effect = revoke
        with patch.object(self.b.db, 'save_camera_check', wraps=self.b.db.save_camera_check) as check, \
                patch.object(self.b.db, 'save_recording_options', wraps=self.b.db.save_recording_options) as write:
            result = self.client.post(url, data=dict(fields, csrf_token='test'), headers={'X-Review':'camera'})
            self.assertEqual(result.status_code, 403)
            write.assert_called_once()
            check.assert_not_called()
        self.assert_activation_blocked(url, 'recording')
        self.b.state['probe'].assert_called_once()
        row = self.b.db.camera_by_id(1)
        self.assertEqual((row['stream'], row['enabled'], row['resume_after_check']), ('stream2', 0, 1))
        self.assertEqual(self.a.db.camera_by_id(1)['stream'], 'stream1')

    def recording_failure(self, *, managed, lose=False, legacy=False):
        from playwright.sync_api import expect

        self.case.manage()
        self.a.db.save_preferences(self.fx.admin, language='de')
        site, other = (self.b, self.a) if managed else (self.a, self.b)
        original = other.db.camera_by_id(1)
        probe = site.state['probe']
        probe.return_value = ProbeResult(True, False, False, 'The connection test failed.')
        path = self.root + '1' if managed else '/cameras/1'
        page, origin = self.enterContext(self.camera_browser())
        page.set_viewport_size(dict(width=360 if lose else 1280, height=800))
        page.goto(origin + path + '#recording')
        page.select_option('#stream', 'stream2')
        calls = []
        send = self.a.post

        def transport(peer, cid, action, body, **kw):
            result = send(peer, cid, action, body, **kw)
            if action == 'manage' and body['op'] in ('recording', 'status'):
                calls.append(body['op'])
                if lose and body['op'] == 'recording' and 'review' in dict(body['values']):
                    raise FederationError()
                if legacy:
                    result.pop('probe_ok', None)
            return result

        submit = page.locator('[data-recording-review] button[type=submit]')
        with patch.object(self.a, 'post', side_effect=transport), \
                patch.object(site.db, 'save_recording_options', wraps=site.db.save_recording_options) as write:
            page.once('dialog', lambda dialog: dialog.dismiss())
            submit.tap()
            expect(submit).to_be_enabled()
            write.assert_not_called()
            probe.assert_not_called()
            self.assertEqual(site.db.camera_by_id(1)['stream'], 'stream1')
            page.once('dialog', lambda dialog: dialog.accept())
            with page.expect_event('load'):
                submit.tap()
            write.assert_called_once()
        expected = ['recording'] * 3 if managed else []  # cancelled preview, preview, confirmation
        self.assertEqual(calls, expected + (['status'] if lose else []))
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[0].stream, 'stream2')
        other.state['probe'].assert_not_called()
        self.assertEqual(other.db.camera_by_id(1), original)
        row = site.db.camera_by_id(1)
        self.assertEqual((row['stream'], row['enabled'], row['resume_after_check']), ('stream2', 0, 1))
        # The overview text is present in the DOM even when the recording tab hides it.
        warning = page.get_by_text(CATALOGS['de']['camera_recheck'], exact=True)
        expect(warning).to_be_visible()
        expect(warning).to_be_in_viewport()
        expect(page.get_by_text(CATALOGS['de']['camera_settings_saved'], exact=True)).to_have_count(0)
        self.assertEqual(page.url, origin + path + '#overview')

    def test_local_recording_failure(self):
        self.recording_failure(managed=False)

    def test_managed_recording_failure(self):
        self.recording_failure(managed=True)

    def test_managed_recording_failure_lost_reply(self):
        self.recording_failure(managed=True, lose=True)

    def test_managed_recording_failure_legacy_reply(self):
        self.recording_failure(managed=True, legacy=True)

    def test_managed_recording_failure_legacy_receipt(self):
        self.recording_failure(managed=True, lose=True, legacy=True)

    def test_recording_receipt_after_outage(self):
        self.case.manage()
        self.b.state['probe'].return_value = ProbeResult(True, False, False, 'The connection test failed.')
        url, fields = self.recording_form()
        fields['review'] = self.post(url, **fields).json['review']
        send = self.a.post

        def outage(peer, cid, action, body, **kw):
            send(peer, cid, action, body, **kw)
            raise FederationError()

        with patch.object(self.a, 'post', side_effect=outage):
            response = self.client.post(url, data=dict(csrf_token='test', **fields), headers={'X-Review':'camera'})
        self.assertEqual(response.status_code, 503)
        receipt = self.post(url.replace('/recording?', '/status?')).json
        self.assertEqual(receipt['state'], 'completed')
        self.assertIs(receipt.get('probe_ok'), False)
        self.assertEqual(self.local_receipt(), dict(receipt, settings_written=True))
        # A legacy site stored only the public fields. Recovery must still work after an upgrade.
        self.b.db._run("UPDATE application_meta SET value=? WHERE key GLOB 'managed-op:*'", (json.dumps(receipt),))
        self.assertEqual(self.post(url.replace('/recording?', '/status?')).json, receipt)
        check = self.post(self.fx.prefix + '/manage/receipt')
        self.assertEqual(check.location, self.root + '1#overview')
        self.b.state['probe'].assert_called_once()

    def test_lost_rejections_and_skipped_check_are_final(self):
        self.case.manage()
        send = self.a.post
        calls = []

        def lose(peer, cid, action, body, **kw):
            result = send(peer, cid, action, body, **kw)
            if action == 'manage' and body['op'] in ('create', 'recording', 'status'):
                calls.append(body['op'])
                if body['op'] != 'status':
                    raise FederationError()
            return result

        with patch.object(self.a, 'post', side_effect=lose):
            create = self.button(self.page('new'), 'create')
            missing = self.post(create, name='New', host='192.168.7.1', local_mode='profile:999')
            self.assertEqual(missing.status_code, 400)
            stale = self.button(self.page(), 'recording')
            self.assertEqual(self.post(stale, recording_version='old', stream='stream2').status_code, 409)
            url, fields = self.recording_form('stream1', motion_pre_seconds='15')
            response = self.post(url, **fields)
            self.assertEqual(response.json['target'], self.root + '1#recording')
        self.assertEqual(calls, ['create', 'status', 'recording', 'status', 'recording', 'status'])
        with self.client.session_transaction() as session:
            self.assertNotIn('site_receipt', session)
        self.assertEqual(self.b.db.camera_count(), 1)
        self.assertEqual(self.b.db.recording_options(1), dict(motion_pre_seconds=15))
        self.assertEqual(self.a.db.recording_options(1), {})
        self.b.state['probe'].assert_not_called()

    def test_recording_success_unchanged_and_disabled(self):
        self.case.manage()
        self.a.db.save_preferences(self.fx.admin, language='de')
        for stream, disabled, checks in [('stream2', False, 1), ('stream2', False, 0), ('stream1', True, 0)]:
            with self.subTest(stream=stream, disabled=disabled, checks=checks):
                if disabled:
                    self.assertTrue(self.b.db.deactivate(1))
                stream_changed = self.b.db.camera_by_id(1)['stream'] != stream
                self.b.state['probe'].reset_mock()
                url, fields = self.recording_form(stream)
                result = self.post(url, **fields)
                if checks:
                    result = self.client.post(url, data=dict(fields, csrf_token='test', review=result.json['review']),
                                              headers={'X-Review':'camera'})
                self.assertEqual(result.json['target'], self.root + '1#recording')
                self.assertNotIn(CATALOGS['de']['camera_recheck'], self.page())
                receipt = self.post(url.replace('/recording?', '/status?')).json
                self.assertIs(receipt.get('probe_ok'), True if checks else None)
                self.assertIs(receipt.get('probe_skipped'), None if checks else True)
                self.assertIs(self.local_receipt()['settings_written'], stream_changed)
                self.assertEqual(self.b.state['probe'].call_count, checks)
                self.assertEqual(self.b.db.camera_by_id(1)['stream'], stream)
                self.assertEqual(self.b.db.camera_by_id(1)['enabled'], not disabled)
                self.assertEqual(self.b.db.camera_by_id(1)['resume_after_check'], 0)
        self.a.state['probe'].assert_not_called()

    def test_managed_delete(self):
        peer = self.case.manage()
        page = self.page()
        url = self.button(page,'disable').replace('/disable?', '/delete?')
        self.assertEqual(self.post(url, confirm='yes').status_code,403)
        self.a.change('out', self.case.edge, dict(peer, removals={'admin':{'1':['purge']}}))
        page = self.page()
        url = self.button(page,'delete')
        self.assertEqual(self.post(url,confirm='yes',impact='invalid').status_code,409)
        page = self.page()
        url = self.button(page,'delete')
        impact = re.search(r'name="impact" value="([^"]+)"',page)[1]
        result = self.post(url,'',confirm='yes',impact=impact)
        self.assertEqual(result.status_code,303)
        self.assertIsNone(self.b.db.camera_by_id(1))
        self.assertTrue(self.a.db.camera_by_id(1))
        self.assertEqual(self.post(url.replace('/delete?', '/status?')).json['state'],'completed')

    def test_restart_consent_and_lost_reply(self):
        from test_tapo_controls import device_data
        peer = self.case.manage()
        calls = []
        def control(payload, *, authorize=None):
            if authorize is None:
                return device_data()
            self.assertTrue(authorize())
            calls.append(True)
            return {'error':'camera_info_timeout'}
        with patch.dict(self.b.state, tapo_control=control):
            read = self.post(self.button(self.page(),'device'),'device',action='read',auth='camera')
            self.assertEqual(read.status_code,200)
            page = read.json['html']
            self.assertIn('data-camera-label="'+peer['name'],page)
            url = self.button(page,'device')
            checked = re.search(r'name="checked" value="([^"]+)"',page)[1]
            ticket = re.search(r'data-restart="([^"]+)"',page)[1]
            fields = dict(action='restart',checked=checked,ticket=ticket,confirm='yes')
            self.assertEqual(self.post(url,'device',**dict(fields,confirm='no')).status_code,409)
            url = self.button(self.page(),'device')
            answer = self.post(url,'device',**fields)
            self.assertEqual(answer.status_code,200)
            self.assertEqual(self.post(url,'device',**fields).status_code,409)
            self.assertEqual(calls,[True])

    def test_revoke_during_probe(self):
        self.case.manage()
        self.post(self.button(self.page(),'disable'),'',confirm='yes')
        def revoke(*args, **kwargs):
            self.b.change('in',self.case.site,None)
            return ProbeResult(True,True,True,'')
        self.b.state['probe'] = revoke
        response = self.post(self.button(self.page(),'test'),'',reactivate='yes')
        self.assertEqual(response.status_code,403)
        self.assertFalse(self.b.db.camera_by_id(1)['enabled'])

    @contextmanager
    def camera_browser(self):
        import threading
        import os
        from playwright.sync_api import sync_playwright
        from werkzeug.serving import make_server
        from test_federation_sites import Quiet
        app = self.fx.base
        server = make_server('127.0.0.1', 0, app, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        cookie = app.config['SESSION_COOKIE_NAME']
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            page = browser.new_page(has_touch=True,is_mobile=True)
            page.set_default_timeout(5000)
            page.context.add_cookies([dict(name=cookie,value=self.client.get_cookie(cookie).value,url=origin)])
            yield page, origin
            browser.close()

    def test_managed_browser(self):
        from playwright.sync_api import expect
        from test_tapo_controls import device_data
        self.case.manage()
        self.b.state['tapo_control'] = lambda payload: device_data()
        with self.camera_browser() as (page, origin):
            errors = []
            page.on('pageerror',lambda error: errors.append(str(error)))
            for width, lang, theme in ((320,'de','dark'),(1280,'en','light')):
                self.a.db.save_preferences(self.fx.admin,language=lang,theme=theme)
                page.set_viewport_size(dict(width=width,height=800))
                page.goto(origin+'/cameras')
                self.assertIn(self.root+'1',page.locator('.camera-picker').first.inner_html())
                page.locator('.camera-picker summary').tap()
                link = page.locator('.camera-picker a').filter(has_text='edge camera')
                self.assertTrue(link.count(), (page.url,page.locator('.camera-picker').first.inner_html()[-530:]))
                self.assertTrue(link.get_attribute('href').split('#')[0].endswith(self.root+'1'), link.get_attribute('href'))
                link.tap()
                expect(page.locator('#summary h2')).to_contain_text('edge camera')
                page.locator('#tab-features').tap()
                page.locator('[data-tapo-read] button').first.tap()
                expect(page.locator('[data-tapo]')).to_be_visible()
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
                self.assertFalse(page.locator('main form[action^="/cameras/"]').count())
                page.locator('#tab-connection').tap()
                expect(page.locator('#camera_user')).to_have_value('')
                self.assertFalse(page.locator('#camera_user').evaluate('el=>el.required'))
                page.locator('#tab-recording').tap()
                expect(page.locator('#stream')).to_be_visible()
                page.locator('a.camera-add').tap()
                expect(page.locator('form[data-camera-create]')).to_have_attribute(
                    'action', re.compile(self.root+'0/create'))
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
            self.assertFalse(errors)

    def test_check_after_full_outage_without_replaying_create(self):
        self.case.manage()
        url = self.button(self.page('new'),'create')
        send = self.a.post
        def outage(peer,cid,op,body,**kw):
            if op == 'manage' and body['op'] == 'status':
                raise FederationError()
            result = send(peer,cid,op,body,**kw)
            if op == 'manage' and body['op'] == 'create':
                raise FederationError()
            return result
        with patch.object(self.a,'post',side_effect=outage):
            result = self.post(url,name='Outage', host='192.168.2.5',camera_user='alex',
                               camera_password='transient-only')
        self.assertEqual(result.status_code,503)
        receipt = self.fx.prefix+'/manage/receipt'
        self.assertIn(receipt,self.client.get('/cameras').text)
        with self.client.session_transaction() as session:
            self.assertNotIn('transient-only',str(session))
        check = self.post(receipt)
        self.assertEqual(check.status_code,303)
        self.assertIn(self.root,check.location)
        self.assertEqual(self.b.db.camera_count(),2)
        self.assertNotIn(receipt,self.client.get('/cameras').text)
