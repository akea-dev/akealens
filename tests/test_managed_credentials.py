"""Two real Flask installations and a signed, certificate-pinned HTTPS link.

All accounts, probes and device responses are disposable fixtures.
"""
import os
import re
import threading
import unittest
from unittest.mock import Mock, patch

import test_managed_cameras as cameras
from akealens.cameras import ProbeResult, safe_context
from akealens.credential_profiles import check_profiles
from akealens.db import Database
from akealens.federation_transport import FederationError
from akealens.i18n import CATALOGS, LANGUAGES
from test_federation_sites import Quiet
from test_tapo_controls import device_data


class ManagedCredentials(unittest.TestCase):
    def setUp(self):
        self.fx = fx = cameras.ManagementTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.a, self.b = fx.a, fx.b
        self.add_defaults(self.a, 'example-a')
        self.peer = fx.case.manage()
        self.a.db.save_preferences(fx.fx.admin, language='en')
        self.b.state['probe'] = Mock(return_value=ProbeResult(True, True, True, ''))

    def add_defaults(self, site, marker):
        for kind in ('local', 'tapo'):
            site.db.change_credential_default(
                kind, site.vault.encrypt(marker + '-user') if kind == 'local' else None,
                site.vault.encrypt(marker + '-' + kind), None, set(), vault=site.vault)

    def form(self, cid='new', kinds=('local', 'tapo')):
        page = self.fx.page(cid)
        url = self.fx.button(page, 'create' if cid == 'new' else 'connection')
        fields = dict(name='Fixture', host='192.168.5.8', stream='stream1',
                      connection_version=re.search(r'name="connection_version" value="([^"]+)"', page)[1])
        for kind in kinds:
            pid = self.a.db.credential_default(kind)['id']
            mode = 'copy:' + str(pid)
            fields[kind + '_mode'] = mode
            fields['copy_' + kind] = re.search(r'value="' + mode + r'" data-consent="([^"]+)"', page)[1]
        self.assertNotIn('example-a-', page)
        return url, fields

    def test_copy_to_empty_site_activate_and_reopen_offline(self):
        self.b.db._run('DELETE FROM cameras')
        url, fields = self.form()
        with self.assertLogs('akealens.managed_edge', level='INFO') as logs:
            added = self.fx.post(url, **fields)
        self.assertEqual(added.status_code, 200)
        self.assertNotIn('example-a-', added.text + str(logs.output))
        self.assertTrue(added.json['saved'])
        self.assertEqual(self.fx.post(url, **fields).status_code, 409)
        self.assertEqual(self.b.db.camera_count(), 1)
        cam = self.b.db.all_cameras()[0]
        cid = cam['id']
        self.assertFalse(cam['enabled'])
        self.b.state['probe'].assert_not_called()
        self.assertEqual(self.b.db.profiles('local'), {})
        self.assertEqual(self.b.db.profiles('tapo'), {})
        self.assertNotEqual(cam['password_enc'], self.a.db.credential_default('local')['password_enc'])
        self.assertEqual(self.b.vault.decrypt(self.b.db.talk_secret(cid)), 'example-a-tapo')
        page = self.fx.page(cid)
        self.assertNotIn('example-a-', page)
        self.assertEqual(self.fx.post(self.fx.button(page, 'test'), '').status_code, 303)
        self.b.state['probe'].assert_called_once()
        self.assertTrue(self.b.db.camera_by_id(cid)['enabled'])
        for site in (self.a, self.b):
            self.assertNotIn(b'example-a-', site.db._conn.serialize())
            self.assertTrue(check_profiles(site.db._conn))
        # A's profiles may rotate independently. Neither site needs the other
        # to resolve the recorder's RTSP and event credentials after restart.
        with patch.object(self.a, 'post', side_effect=FederationError()):
            self.a.refresh(self.peer)
        self.assertFalse(self.a.snapshots[self.peer['site']]['ok'])
        self.a.db.change_credential_default('local', None, self.a.vault.encrypt('next-local'),
                                            None, set(), vault=self.a.vault)
        for site, directory, expected in ((self.a, 'base', 'dummy'), (self.b, 'edge', 'example-a-local')):
            db = Database(self.fx.fx.tmp / directory / 'tapo.db')
            try:
                db.migrate()
                db.migrate()
                [row] = db.all_enabled_cameras()
                context = safe_context(row, site.vault, site.state['settings'], resolver=site.state['resolver'])
                self.assertEqual(context.password, expected)
                if site is self.b:
                    self.assertEqual(site.vault.decrypt(db.talk_secret(cid)), 'example-a-tapo')
            finally:
                db.close()
        self.a.refresh(self.peer)
        self.assertTrue(self.a.snapshots[self.peer['site']]['ok'])
        self.assertIn('Fixture', self.fx.page(cid))

    def test_different_defaults_same_ids_and_names_individual_override(self):
        self.add_defaults(self.b, 'example-b')
        before = [site.db._all('SELECT * FROM credential_profiles') for site in (self.a, self.b)]
        url, fields = self.form(kinds=())
        self.assertTrue(self.fx.post(url, **fields).json['saved'])
        cid = self.b.db.all_cameras()[-1]['id']
        self.assertTrue(self.b.db.camera_by_id(cid)['inherit_local'])
        self.assertTrue(self.b.db.camera_by_id(cid)['inherit_tapo'])
        self.assertEqual(self.b.vault.decrypt(self.b.db.talk_secret(cid)), 'example-b-tapo')
        url, fields = self.form(cid, ('tapo',))
        local = self.b.db.credential_default('local')
        fields['local_mode'] = 'profile:' + str(local['id'])
        result = self.fx.post(url, **fields)
        self.assertIn('review', result.json)
        self.assertEqual(self.b.vault.decrypt(self.b.db.talk_secret(cid)), 'example-b-tapo')
        fields['review'] = result.json['review']
        self.assertTrue(self.fx.client.post(url, data=dict(fields, csrf_token='test'),
                                           headers={'X-Review':'camera'}).json['saved'])
        cam = self.b.db.camera_by_id(cid)
        self.assertEqual(cam['local_profile'], local['id'])
        self.assertEqual(self.b.vault.decrypt(cam['password_enc']), 'example-b-local')
        self.assertEqual(self.b.vault.decrypt(self.b.db.talk_secret(cid)), 'example-a-tapo')
        url, fields = self.form(cid, ())
        fields.update(name='Renamed', tapo_mode='individual', tapo_password='')
        self.assertTrue(self.fx.post(url, **fields).json['saved'])
        self.assertEqual(self.b.vault.decrypt(self.b.db.talk_secret(cid)), 'example-a-tapo')
        self.assertEqual(before, [site.db._all('SELECT * FROM credential_profiles') for site in (self.a, self.b)])
        self.b.state['probe'].assert_not_called()

    def test_named_profile_only_copies_the_selected_kind(self):
        self.a.db.edit_profile('tapo', 'save', None, set(), self.a.vault,
                               name='Other account', password_enc=self.a.vault.encrypt('example-a-alt'))
        other = next(row for row in self.a.db.profiles('tapo').values() if not row['is_default'])
        page = self.fx.page()
        url = self.fx.button(page, 'connection')
        mode = 'copy:' + str(other['id'])
        consent = re.search(r'value="' + mode + r'" data-consent="([^"]+)"', page)[1]
        original = self.b.db.camera_by_id(1)
        with patch.object(self.a, 'post', wraps=self.a.post) as post:
            response = self.fx.post(url, name=original['name'], host=original['host'], tapo_mode=mode,
                                    copy_tapo=consent, local_mode='individual', camera_user='', camera_password='')
        self.assertTrue(response.json['saved'])
        self.assertNotIn('example-a-', page + response.text)
        requests = [c.args[3] for c in post.call_args_list if c.args[2] == 'manage']
        self.assertEqual([item['op'] for item in requests], ['check_copy', 'connection'])
        self.assertNotIn('example-a-local', str(requests))
        self.assertNotIn('Other account', str(requests))
        self.assertEqual(self.b.db.camera_by_id(1)['password_enc'], original['password_enc'])
        self.assertEqual(self.b.vault.decrypt(self.b.db.talk_secret(1)), 'example-a-alt')
        self.b.state['probe'].assert_not_called()

    def test_copy_of_equivalent_logins_preserves_home_and_checks_until_rotation(self):
        self.add_defaults(self.b, 'example-a')
        db, ptz = self.b.db, self.b.state['ptz']
        url, fields = self.form(kinds=())
        profile = db.credential_default('tapo')['id']
        self.assertTrue(self.fx.post(url, **fields, local_mode='default', tapo_mode=f'profile:{profile}').json['saved'])
        cid = db.all_cameras()[-1]['id']
        self.assertEqual(self.fx.post(self.fx.button(self.fx.page(cid), 'test'), '').status_code, 303)
        camera = db.camera_by_id(cid)
        ptz.store(camera, dict(ptz.load(camera), mode='fixed', fixed=[.2, .4], delay=60, reconnect=True,
                               presets={'gate': dict(name='Gate', position=[.1, .2])}))
        config = ptz.load(camera)
        for mode in ('camera', 'tapo'):
            self.assertTrue(db.save_camera_check(camera, db.talk_secret(cid), mode, True, device_data()))
        checks = db.camera_checks(camera, db.talk_secret(cid))
        self.assertEqual(set(checks), {'stream', 'camera', 'tapo'})
        grants = db.rights('user', cid)

        def copy():
            url, fields = self.form(cid)
            review = self.fx.post(url, **fields).json['review']
            result = self.fx.client.post(url, data=dict(fields, csrf_token='test', review=review),
                                         headers={'X-Review': 'camera'})
            self.assertTrue(result.json['saved'])
            return db.camera_by_id(cid)

        detached = copy()
        self.assertFalse(detached['inherit_local'])
        self.assertIsNone(detached['tapo_profile'])
        self.assertEqual(ptz.load(detached), config)
        self.assertEqual(db.camera_checks(detached, db.talk_secret(cid)), checks)
        self.assertEqual(db.rights('user', cid), grants)
        self.b.state['probe'].assert_called_once()

        for kind in ('local', 'tapo'):
            self.a.db.change_credential_default(kind, None, self.a.vault.encrypt('changed-' + kind),
                                                None, set(), vault=self.a.vault)
        self.assertEqual(db.camera_checks(db.camera_by_id(cid), db.talk_secret(cid)), checks)
        changed = copy()
        self.assertEqual(ptz.load(changed)['revision'], 0)
        self.assertEqual(set(db.camera_checks(changed, db.talk_secret(cid))), {'stream'})
        self.assertEqual(self.b.state['probe'].call_count, 2)
        self.assertEqual(db.rights('user', cid), grants)

    def test_no_transfer_without_matching_consent_session_grant_or_current_profiles(self):
        url, fields = self.form()
        before = self.b.db.camera_count()
        with patch.object(self.a, 'post', wraps=self.a.post) as post:
            self.assertEqual(self.fx.fx.viewer.post(url, data=dict(fields, csrf_token='test')).status_code, 403)
            self.assertEqual(self.fx.client.post(url, data=fields).status_code, 400)
            another = self.fx.fx.browser(self.fx.fx.base, self.fx.fx.admin)
            self.assertEqual(another.post(url, data=dict(fields, csrf_token='test')).status_code, 409)
            for overrides in (dict(copy_local=''), dict(copy_tapo=fields['copy_local']),
                              dict(local_mode=fields['tapo_mode']), dict(camera_user='ambiguous'),
                              dict(tapo_mode=['none', 'copy:2']), dict(copy_local=['x', 'y'])):
                self.assertIn(self.fx.post(url, **dict(fields, **overrides)).status_code, (400, 409))
            self.a.db.change_credential_default('tapo', None, self.a.vault.encrypt('rotated'),
                                                None, set(), vault=self.a.vault)
            self.assertEqual(self.fx.post(url, **fields).status_code, 409)
            post.assert_not_called()
        url, fields = self.form()
        self.add_defaults(self.b, 'example-b')
        with patch.object(self.a, 'post', wraps=self.a.post) as post:
            self.assertEqual(self.fx.post(url, **fields).status_code, 409)
            self.assertEqual([c.args[3]['op'] for c in post.call_args_list], ['check_copy'])
            self.assertNotIn('values', post.call_args.args[3])
        url, fields = self.form()
        self.b.change('in', self.fx.case.site, None)
        with patch.object(self.a, 'post', wraps=self.a.post) as post:
            self.assertEqual(self.fx.post(url, **fields).status_code, 403)
            self.assertEqual([c.args[3]['op'] for c in post.call_args_list], ['check_copy'])
        self.assertEqual(self.b.db.camera_count(), before)

    def test_old_site_or_profile_rotation_before_dispatch(self):
        post = self.a.post
        def legacy(peer, cid, op, body, **kw):
            result = post(peer, cid, op, body, **kw)
            result.pop('credential_copy', None)
            return result

        with patch.object(self.a, 'post', side_effect=legacy):
            self.assertNotIn('value="copy:', self.fx.page('new'))
            self.assertNotIn('value="copy:', self.fx.page(1))
        url, fields = self.form()
        def rotate(peer, cid, op, body, **kw):
            if op == 'manage' and body['op'] == 'create':
                self.a.db.change_credential_default('local', None, self.a.vault.encrypt('rotated'),
                                                    None, set(), vault=self.a.vault)
            return post(peer, cid, op, body, **kw)

        with patch.object(self.a, 'post', side_effect=rotate):
            self.assertEqual(self.fx.post(url, **fields).status_code, 409)
        self.assertEqual(self.b.db.camera_count(), 1)

    def test_managed_form_error_and_failed_automatic_stream_probe(self):
        url, fields = self.form(kinds=())
        error = self.fx.post(url, local_mode='default', **fields)
        self.assertEqual(error.status_code, 400)
        self.assertEqual(error.json['error'], CATALOGS['en']['credential_defaults_missing'])
        self.b.state['probe'].return_value = ProbeResult(False, False, False, 'unavailable')
        url, fields = self.form(1)
        fields['review'] = self.fx.post(url, **fields).json['review']
        result = self.fx.client.post(url, data=dict(fields, csrf_token='test'), headers={'X-Review':'camera'})
        self.assertTrue(result.json['saved'])
        self.assertFalse(self.b.db.camera_by_id(1)['enabled'])
        self.assertIn(CATALOGS['en']['camera_recheck'], self.fx.page(1))
        self.assertTrue(self.a.db.camera_by_id(1)['enabled'])
        self.b.state['probe'].assert_called_once()

    def test_disable_keeps_credentials_and_active_change_still_needs_review(self):
        url, fields = self.form(1)
        result = self.fx.post(url, **fields)
        self.assertIn('review', result.json)
        self.assertEqual(self.b.vault.decrypt(self.b.db.camera_by_id(1)['password_enc']), 'dummy')
        self.b.state['probe'].assert_not_called()
        changed = self.fx.client.post(url, data=dict(fields, csrf_token='test', review=result.json['review'],
                                                    host='192.168.5.9'), headers={'X-Review':'camera'})
        self.assertIn('review', changed.json)
        fields['review'] = result.json['review']
        self.assertTrue(self.fx.client.post(url, data=dict(fields, csrf_token='test'),
                                           headers={'X-Review':'camera'}).json['saved'])
        self.b.state['probe'].assert_called_once()
        self.fx.post(self.fx.button(self.fx.page(), 'disable'), '', confirm='yes')
        url, fields = self.form(1)
        self.assertTrue(self.fx.post(url, **fields).json['saved'])
        self.assertTrue(self.b.db.camera_by_id(1)['manually_disabled'])
        self.b.state['probe'].assert_called_once()

    def test_alternate_login_cannot_relabel_a_concurrent_read(self):
        self.b.db.set_talk_secret(1, self.b.vault.encrypt('fixture-alternate'))
        self.b.state['tapo_control'] = Mock(return_value=dict(device_data(), led='off'))
        url = self.fx.button(self.fx.page(), 'device')
        post = self.a.post

        def interleave(peer, cid, op, body, **kw):
            result = post(peer, cid, op, body, **kw)
            if op == 'manage' and body['op'] == 'device':
                # The owner runs another valid read while A requests the fresh editor.
                self.b.db.save_camera_check(self.b.db.camera_by_id(cid), None, 'camera', True,
                                            dict(device_data(), led='on'))
            return result

        with patch.object(self.a, 'post', side_effect=interleave):
            response = self.fx.post(url, 'device', action='read', auth='tapo')
        self.assertEqual(response.status_code, 409)
        self.assertNotIn('html', response.json)
        self.b.state['tapo_control'].assert_called_once()

    def test_correct_account_read_apply_rejection_and_lockout(self):
        self.b.db.set_talk_secret(1, self.b.vault.encrypt('fixture-alternate'))
        calls = []
        def device(body, *, authorize=None):
            calls.append((body['user'], body['password'], bool(authorize)))
            response = dict(device_data(), led='on')
            if authorize:
                self.assertTrue(authorize())
                response.update(message='camera_info_unverified', failed='led')
            return response

        self.b.state['tapo_control'] = device
        url = self.fx.button(self.fx.page(), 'device')
        form = self.fx.post(url, 'device', action='read', auth='tapo').json['html']
        checked = re.search(r'name="checked" value="([^"]+)"', form)[1]
        self.assertNotIn('fixture-alternate', form)
        fields = {'action':'apply', 'checked':checked, 'set-led':'off'}
        self.assertEqual(self.fx.post(self.fx.button(form,'device'), 'device',
                                      auth='camera', **fields).status_code, 409)
        url = self.fx.button(self.fx.page(), 'device')
        self.assertEqual(self.fx.fx.viewer.post(url, data=dict(fields, csrf_token='test'),
                                               headers={'X-Review':'device'}).status_code, 403)
        answer = self.fx.post(url, 'device', auth='tapo', **fields)
        self.assertEqual(answer.status_code, 200)
        self.assertFalse(answer.json['verified'])
        self.assertIn(CATALOGS['en']['cam_led'] + ' ·', answer.json['html'])
        self.assertEqual(calls, [('admin', 'fixture-alternate', False), ('admin', 'fixture-alternate', True)])
        receipt = self.fx.post(url.replace('/device?', '/status?')).json
        self.assertEqual(receipt['state'], 'unverified')
        self.assertFalse(receipt['verified'])
        self.assertNotIn('fixture-alternate', str(receipt) + answer.text)
        url = self.fx.button(answer.json['html'], 'device')
        self.assertEqual(self.fx.post(url, 'device', action='read', auth='camera').status_code, 200)
        self.assertEqual(calls[-1], ('dummy', 'dummy', False))
        self.b.state['tapo_control'] = Mock(return_value=dict(error='camera_info_auth_failed',
                                                           detail='fixture-must-not-escape'))
        error = self.fx.post(url, 'device', action='read', auth='tapo')
        self.assertEqual(error.status_code, 502)
        for key in ('camera_info_auth_failed', 'credential_device_retry', 'camera_info_tapo_account'):
            self.assertIn(CATALOGS['en'][key], error.json['error'])
        self.assertNotIn('fixture-must-not-escape', error.text)
        self.assertEqual(self.fx.post(url, 'device', action='read', auth='camera').status_code, 429)
        self.b.state['tapo_control'].assert_called_once()

    def test_revoke_managed_grant_before_tapo_dispatch(self):
        def device(body, *, authorize=None):
            if authorize:
                self.b.change('in', self.fx.case.site, None)
                self.assertFalse(authorize())
                return {'error': 'tapo_denied'}
            return dict(device_data(), led='on')
        self.b.state['tapo_control'] = device
        url = self.fx.button(self.fx.page(), 'device')
        read = self.fx.post(url, 'device', action='read', auth='camera').json
        result = self.fx.post(self.fx.button(read['html'], 'device'), 'device', action='apply',
                              checked=str(read['checked']), auth='camera', **{'set-led':'off'})
        self.assertEqual(result.status_code, 403)

    def test_lost_unverified_device_receipt_never_replays_or_claims_success(self):
        writes = []
        def device(body, *, authorize=None):
            result = dict(device_data(), led='on')
            if authorize:
                self.assertTrue(authorize())
                writes.append(True)
                result.update(message='camera_info_unverified', failed='led')
            return result

        post = self.a.post
        def lost(peer, cid, op, body, **kw):
            if full_outage and body.get('op') == 'status':
                raise FederationError()
            result = post(peer, cid, op, body, **kw)
            if body.get('op') == 'device':
                raise FederationError()
            return result

        self.b.state['tapo_control'] = device
        for full_outage in (False, True):
            url = self.fx.button(self.fx.page(), 'device')
            read = self.fx.post(url, 'device', action='read', auth='camera').json
            with patch.object(self.a, 'post', side_effect=lost):
                result = self.fx.post(self.fx.button(read['html'], 'device'), 'device', action='apply',
                                      checked=str(read['checked']), auth='camera', **{'set-led':'off'})
            if full_outage:
                self.assertEqual(result.status_code, 503)
                receipt = self.fx.fx.prefix + '/manage/receipt'
                self.assertIn(receipt, self.fx.page())
                outcome = self.fx.post(receipt)
                self.assertEqual(outcome.status_code, 303)
                self.assertTrue(outcome.location.endswith('/1#features'))
                page = self.fx.page()
                self.assertIn(CATALOGS['en']['camera_info_unverified'], page.split('<main')[1].split('</main>')[0])
                self.assertNotIn(receipt, page)
            else:
                self.assertEqual(result.status_code, 409)
                self.assertFalse(result.json['verified'])
                self.assertEqual(result.json['error'], CATALOGS['en']['camera_info_unverified'])
        self.assertEqual(writes, [True, True])

    def test_lost_apply_reply_requires_explicit_verification_in_the_receipt(self):
        writes = []
        def device(body, *, authorize=None):
            if authorize:
                self.assertTrue(authorize())
                writes.append(True)
                return dict(device_data(), led='off', message='camera_info_saved')
            return dict(device_data(), led='on')

        post = self.a.post
        def lost(peer, cid, op, body, **kw):
            result = post(peer, cid, op, body, **kw)
            if body.get('op') == 'device':
                raise FederationError()
            if legacy and body.get('op') == 'status':
                result.pop('verified')
            return result

        self.b.state['tapo_control'] = device
        for legacy in (False, True):
            url = self.fx.button(self.fx.page(), 'device')
            read = self.fx.post(url, 'device', action='read', auth='camera').json
            with patch.object(self.a, 'post', side_effect=lost):
                result = self.fx.post(self.fx.button(read['html'], 'device'), 'device', action='apply',
                                      checked=str(read['checked']), auth='camera', **{'set-led':'off'})
            if legacy:
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.json, dict(error=CATALOGS['en']['site_uncertain']))
            else:
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json, dict(verified=True, read_required=True,
                                                   message=CATALOGS['en']['camera_info_recovered']))
        self.assertEqual(writes, [True, True])

    def test_browser_copy_confirmation_and_full_tapo_form(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        app = self.fx.fx.base
        server = make_server('127.0.0.1', 0, app, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        cookie = app.config['SESSION_COOKIE_NAME']
        calls = []
        def device(body, *, authorize=None):
            calls.append((body['user'], body['password'], bool(authorize)))
            current = dict(device_data(), led='off', tracking='off', motion=dict(enabled=True, sensitivity=60))
            if authorize:
                if not authorize():
                    return dict(error='tapo_denied')
                current.update(message='camera_info_saved', led=body['changes'][0]['value'])
            return current
        self.b.state['tapo_control'] = device
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            page = browser.new_page(has_touch=True, is_mobile=True)
            page.set_default_timeout(5000)
            page.context.add_cookies([dict(name=cookie, value=self.fx.client.get_cookie(cookie).value, url=origin)])
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('dialog', lambda dialog: (errors.append(dialog.message), dialog.dismiss()))
            for lang in LANGUAGES:
                for width, theme in ((320, 'dark'), (1280, 'light')):
                    self.a.db.save_preferences(self.fx.fx.admin, language=lang, theme=theme)
                    page.set_viewport_size(dict(width=width, height=800))
                    page.goto(origin + self.fx.root + 'new')
                    expect(page.locator('#local-mode')).to_have_value('individual')
                    expect(page.locator('#tapo-mode')).to_have_value('none')
                    for kind in ('local', 'tapo'):
                        pid = self.a.db.credential_default(kind)['id']
                        box = page.locator('[name=copy_' + kind + ']')
                        expect(box).to_be_hidden()
                        page.locator('#' + kind + '-mode').select_option('copy:' + str(pid))
                        expect(box).to_be_visible()
                        expect(box).not_to_be_checked()
                        self.assertTrue(box.evaluate('e=>e.required'))
                        box.tap() if width == 320 else box.press('Space')
                        expect(box).to_be_checked()
                    self.assertNotIn('example-a-', page.content())
                    self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'))
                    page.locator('#local-mode').select_option('individual')
                    page.locator('#tapo-mode').select_option('none')
            page.locator('#name').fill('New camera')
            for kind in ('local','tapo'):
                pid = self.a.db.credential_default(kind)['id']
                page.locator('#' + kind + '-mode').select_option('copy:' + str(pid))
                page.locator('[name=copy_' + kind + ']').check()
            page.locator('#host').fill('192.168.5.9')
            self.assertFalse(page.locator('form[data-camera-create]').evaluate('el=>el.checkValidity()'))
            for kind in ('local', 'tapo'):
                box = page.locator('[name=copy_' + kind + ']')
                expect(box).not_to_be_checked()
                box.check()
            page.locator('[data-camera-create] button[type=submit]').click()
            page.wait_for_url('**/manage/cameras/2#overview')
            page.locator('#tab-connection').click()
            expect(page.locator('#local-mode')).to_have_value('individual')
            expect(page.locator('#tapo-mode')).to_have_value('individual')
            self.assertNotIn('example-a-', page.content())
            self.assertEqual(calls, [])
            page.locator('#tab-features').click()
            page.locator('[data-tapo-read]').filter(has=page.locator('[name=auth][value=tapo]')).locator('button').click()
            expect(page.locator('[data-tapo] [name=auth]')).to_have_value('tapo')
            page.locator('[name=set-led][value=on]').check()
            page.locator('[data-tapo] [value=apply]').click()
            expect(page.locator('#camera-controls .alert-success')).to_be_visible()
            self.assertEqual(calls, [('admin', 'example-a-tapo', False), ('admin', 'example-a-tapo', True)])
            post = self.a.post
            def lost(peer, cid, op, body, **kw):
                result = post(peer, cid, op, body, **kw)
                if body.get('op') == 'device':
                    raise FederationError()
                return result
            with patch.object(self.a, 'post', side_effect=lost):
                page.locator('[name=set-led][value=off]').check()
                page.locator('[data-tapo] [value=apply]').click()
                expect(page.locator('#camera-controls [role=status].alert-success')).to_have_text(
                    CATALOGS[lang]['camera_info_recovered'])
            expect(page.locator('#camera-controls .tapo-stamp')).to_be_focused()
            expect(page.locator('[data-tapo] [value=apply]')).to_be_disabled()
            expect(page.locator('[name=set-led][value=on]')).to_be_disabled()
            self.assertEqual([write for _, _, write in calls], [False, True, True])
            page.locator('[data-tapo-read]').filter(has=page.locator('[name=auth][value=tapo]')).locator('button').click()
            expect(page.locator('[name=set-led][value=off]')).to_be_enabled()
            expect(page.locator('[name=set-led][value=off]')).to_be_checked()
            expect(page.locator('[data-tapo] [value=apply]')).to_be_disabled()
            self.assertEqual([write for _, _, write in calls], [False, True, True, False])
            self.assertNotIn('example-a-', page.content())
            self.assertEqual(errors, [])
            browser.close()
