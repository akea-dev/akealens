"""Connection edits using isolated cameras with the same ID on both sites."""
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from unittest.mock import patch

from playwright.sync_api import expect
from werkzeug.datastructures import MultiDict

import test_managed_cameras as managed
from akealens import camera_actions
from akealens.cameras import ProbeResult
from akealens.federation_transport import FederationError
from akealens.i18n import CATALOGS, LANGUAGES


class CameraConnection(unittest.TestCase):
    def setUp(self):
        self.fx = managed.ManagementTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.a, self.b = self.fx.a, self.fx.b

    def follow_tapo(self):
        db = self.b.db
        db.change_credential_default('tapo', None, self.b.vault.encrypt('fixture-only'), None, set(), vault=self.b.vault)
        db.set_talk_secret(1, None, inherit=True)
        return db.credential_default('tapo')

    def test_cancelled_dialogs_use_controller_language(self):
        peer = self.fx.case.manage()
        site = 'Workshop North'
        self.a.change('out', peer['site'], dict(peer, name=site))
        db = self.b.db
        profile = self.follow_tapo()['name']
        original = [node.db.camera_by_id(1) for node in (self.a, self.b)]
        save = self.enterContext(patch.object(db, 'save_connection', wraps=db.save_connection))
        record = self.enterContext(patch.object(db, 'save_recording_options', wraps=db.save_recording_options))
        page, origin = self.enterContext(self.fx.camera_browser())
        messages = []

        def cancel(dialog):
            if dialog.type == 'beforeunload':
                dialog.accept()  # Discard the previous draft and fetch a fresh editor.
            else:
                messages.append((dialog.type, dialog.message))
                dialog.dismiss()

        page.on('dialog', cancel)
        for controller, edge in [*((lang, 'de') for lang in LANGUAGES), ('de', 'en')]:
            self.a.db.save_preferences(self.fx.fx.admin, language=controller)
            db.save_preferences(self.fx.fx.owner, language=edge)
            catalog = CATALOGS[controller]
            name = original[1]['name']
            for edit in ('connection', 'recording', 'detach'):
                tab = 'recording' if edit == 'recording' else 'connection'
                page.goto(f'{origin}{self.fx.root}1?case={controller}-{edge}-{edit}#{tab}')
                if edit == 'recording':
                    page.select_option('#stream', 'stream2')
                    expected = f"{name}\n{catalog['Video quality']} · stream1 → stream2\n{catalog['impact_camera']}"
                else:
                    page.fill('#host', '192.168.5.9')
                    expected = catalog['impact_camera']
                    if edit == 'detach':
                        page.select_option('#tapo-mode', 'individual')
                        page.fill('#tapo_password', 'replacement-only')
                        expected += '\n' + catalog['camera_detach'].format(name=name, profile=profile)
                messages.clear()
                submit = page.locator(f'[data-{tab}-review] button[type=submit]')
                submit.tap()
                expect(submit).to_be_enabled()
                with self.subTest(controller=controller, edge=edge, edit=edit):
                    self.assertEqual(messages, [('confirm', site + ' · ' + expected)])
        save.assert_not_called()
        record.assert_not_called()
        self.assertEqual([node.db.camera_by_id(1) for node in (self.a, self.b)], original)
        for node in (self.a, self.b):
            node.state['probe'].assert_not_called()

    def test_action_without_a_request_releases_locks_before_checking(self):
        from akealens import camera_connection

        state, db, secret = self.a.state, self.a.db, self.fx.fx.base.secret_key
        original = db.camera_by_id(1)
        form = MultiDict(dict(name=original['name'], host='192.168.5.9', camera_password='',
                              connection_version=camera_actions.connection_version(secret, db, original)))

        def save(actor=self.fx.fx.admin):
            return camera_connection.save(state, secret, 1, form, lambda: db.user_by_id(actor))

        def read_while_probing():
            for lock in (state['camera_access_lock'], state['settings'].lock, db._lock):
                self.assertTrue(lock.acquire(timeout=1))
                lock.release()
            return db.camera_by_id(1)

        def probe(ctx, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as pool:
                row = pool.submit(read_while_probing).result(timeout=5)
            self.assertEqual((ctx.host, row['host']), (form['host'], form['host']))
            self.assertEqual((row['enabled'], row['resume_after_check']), (0, 1))
            return ProbeResult(True, True, True, '')

        state['probe'].side_effect = probe
        write = self.enterContext(patch.object(db, 'save_connection', wraps=db.save_connection))
        with self.assertRaises(camera_actions.AccessDenied):
            save(self.fx.fx.regular)
        preview = save()
        self.assertIsInstance(preview, camera_connection.Review)
        self.assertTrue(preview.disruptive)
        self.assertIsNone(preview.detach_profile)
        form['review'] = preview.token
        form['name'] = 'Different draft'
        self.assertIsInstance(save(), camera_connection.Review)
        # A confirmation cannot be reused as an unreviewed rename.
        form['host'] = original['host']
        with self.assertRaises(camera_actions.StaleEdit):
            save()
        form['host'] = '192.168.5.9'
        self.assertEqual(db.camera_by_id(1), original)
        write.assert_not_called()
        state['probe'].assert_not_called()
        form['name'] = original['name']
        result = save()
        self.assertIsInstance(result, camera_connection.Saved)
        self.assertIs(result.probe_ok, True)
        with self.assertRaises(camera_actions.StaleEdit):
            save()
        row = db.camera_by_id(1)
        self.assertEqual((row['enabled'], row['resume_after_check']), (1, 0))
        self.assertEqual(row['password_enc'], original['password_enc'])
        db.begin_camera_deletion(1, 'unused')
        form = MultiDict(dict(name='Too late', host=row['host']))
        with self.assertRaises(camera_actions.StaleEdit):
            save()
        state['probe'].assert_called_once()
        write.assert_called_once()

    def test_detach_only_binds_the_current_profile_even_without_form_version(self):
        from akealens import camera_connection

        db, vault = self.b.db, self.b.vault
        profile = self.follow_tapo()
        row = db.camera_by_id(1)
        form = MultiDict(dict(name=row['name'], host=row['host'], tapo_mode='individual',
                              tapo_password='replacement-only'))

        def save():
            return camera_connection.save(self.b.state, self.fx.fx.edge.secret_key, 1, form,
                                          lambda: db.user_by_id(self.fx.fx.owner))

        write = self.enterContext(patch.object(db, 'save_connection', wraps=db.save_connection))
        preview = save()
        self.assertFalse(preview.disruptive)
        self.assertEqual(preview.detach_profile, profile['name'])
        form['review'] = preview.token
        db.edit_profile('tapo', 'save', profile['id'], {1}, vault, name='Changed profile')
        updated = save()
        self.assertIsInstance(updated, camera_connection.Review)
        self.assertEqual(updated.detach_profile, 'Changed profile')
        self.assertNotEqual(updated.token, preview.token)
        write.assert_not_called()
        form['review'] = updated.token
        self.assertIsNone(save().probe_ok)
        write.assert_called_once()
        self.assertFalse(db.camera_by_id(1)['inherit_tapo'])
        self.assertEqual(vault.decrypt(db.talk_secret(1)), 'replacement-only')
        self.assertEqual(db.camera_by_id(1)['password_enc'], row['password_enc'])
        self.assertTrue(db.camera_by_id(1)['enabled'])
        self.b.state['probe'].assert_not_called()

    def form(self, **changes):
        page = self.fx.page()
        revision = re.search(r'name="connection_version" value="([^"]+)"', page)[1]
        fields = dict(name='edge camera', host='192.168.5.9', camera_user='', camera_password='',
                      connection_version=revision)
        return self.fx.button(page, 'connection'), {**fields, **changes}

    def submit(self, url, fields):
        return self.fx.client.post(url, data=dict(fields, csrf_token='test'), headers={'X-Review': 'camera'})

    def status(self, url):
        return self.fx.post(url.replace('/connection?', '/status?')).json

    @contextmanager
    def lost_reply(self, *, lose_status=False):
        """Let B finish the command before dropping its reply on the link to A."""
        send = self.a.post
        calls = []

        def transport(peer, cid, action, body, **kwargs):
            result = send(peer, cid, action, body, **kwargs)
            if action == 'manage' and body['op'] in ('connection', 'status'):
                calls.append(body['op'])
                if 'review' not in result and (body['op'] == 'connection' or lose_status):
                    raise FederationError()
            return result

        with patch.object(self.a, 'post', side_effect=transport):
            yield calls

    def test_managed_confirmation_without_language_hint_is_single_use(self):
        peer = self.fx.case.manage()
        self.a.db.save_preferences(self.fx.fx.admin, language='fr')
        self.b.db.save_preferences(self.fx.fx.owner, language='en')
        original = self.a.db.camera_by_id(1)
        db, edge = self.b.db, self.fx.fx.edge
        url, fields = self.form(camera_user='fixture-user', camera_password='fixture-secret')
        self.assertEqual(self.fx.fx.viewer.post(url, data=dict(fields, csrf_token='test')).status_code, 403)
        send = self.a.post

        def old_controller(peer, cid, action, body, **kwargs):
            if action == 'manage':
                body.pop('language', None)
            return send(peer, cid, action, body, **kwargs)

        with patch.object(self.a, 'post', side_effect=old_controller), \
                patch.object(edge, 'test_request_context', wraps=edge.test_request_context) as local, \
                patch.object(db, 'save_connection', wraps=db.save_connection) as write:
            preview = self.submit(url, fields).json
            self.assertEqual(set(preview), {'review', 'warning'})
            self.assertEqual(preview['warning'], peer['name'] + ' · ' + CATALOGS['en']['impact_camera'])
            self.assertEqual(self.status(url), {'state': 'unknown'})
            write.assert_not_called()
            self.b.state['probe'].assert_not_called()
            fields['review'] = preview['review']
            saved = self.submit(url, fields)
            self.assertEqual(saved.json, dict(saved=True, target=self.fx.root + '1#connection'))
            self.assertEqual(self.submit(url, fields).status_code, 409)
            local.assert_not_called()
            write.assert_called_once()
        receipt = self.status(url)
        self.assertEqual(set(receipt), {'at', 'actor', 'site', 'camera', 'operation', 'state', 'http', 'probe_ok'})
        self.assertEqual((receipt['operation'], receipt['state']), ('connection', 'completed'))
        self.assertIs(receipt['probe_ok'], True)
        self.assertEqual(self.fx.local_receipt(), dict(receipt, settings_written=True))
        page = self.fx.page()
        for secret in ('fixture-user', 'fixture-secret'):
            self.assertNotIn(secret, str((preview, receipt, page)))
            self.assertNotIn(secret.encode(), self.a.db._conn.serialize())
        row = db.camera_by_id(1)
        self.assertEqual((row['host'], row['enabled'], row['resume_after_check']), (fields['host'], 1, 0))
        self.assertEqual(self.b.vault.decrypt(row['password_enc']), fields['camera_password'])
        self.b.state['probe'].assert_called_once()
        self.a.state['probe'].assert_not_called()
        self.assertEqual(self.a.db.camera_by_id(1), original)

    def test_blank_individual_fields_preserve_both_logins_and_skip_checks(self):
        self.fx.case.manage()
        db = self.b.db
        talk = self.b.vault.encrypt('fixture-talk')
        db.set_talk_secret(1, talk)
        original = db.camera_by_id(1)
        for name, host, disabled, writes in (
                ('Renamed', original['host'], False, 1),
                ('Renamed', original['host'], False, 0),
                ('Renamed', '192.168.5.9', True, 1)):
            with self.subTest(host=host, writes=writes):
                if disabled:
                    self.assertTrue(db.deactivate(1))
                url, fields = self.form(name=name, host=host, local_mode='individual',
                                        tapo_mode='individual', tapo_password='')
                with self.lost_reply() as calls, patch.object(db, 'save_connection', wraps=db.save_connection) as write:
                    response = self.submit(url, fields)
                    self.assertEqual(response.json, dict(saved=True, target=self.fx.root + '1#connection'))
                    self.assertEqual(write.call_count, writes)
                self.assertEqual(calls, ['connection', 'status'])
                receipt = self.status(url)
                self.assertIs(receipt.get('probe_skipped'), True)
                self.assertNotIn('probe_ok', receipt)
                self.assertIs(self.fx.local_receipt()['settings_written'], bool(writes))
                row = db.camera_by_id(1)
                self.assertEqual((row['name'], row['host'], bool(row['manually_disabled'])), (name, host, disabled))
                self.assertEqual((row['username_enc'], row['password_enc'], db.talk_secret(1)),
                                 (original['username_enc'], original['password_enc'], talk))
        self.b.state['probe'].assert_not_called()
        self.a.state['probe'].assert_not_called()

    def test_lost_rejections_stale_profile_and_revoked_confirmation_cannot_write(self):
        self.fx.case.manage()
        db = self.b.db
        write = self.enterContext(patch.object(db, 'save_connection', wraps=db.save_connection))
        for values, status in ((dict(connection_version='stale'), 409), (dict(local_mode='profile:999'), 400)):
            url, fields = self.form(**values)
            with self.lost_reply() as calls:
                self.assertEqual(self.submit(url, fields).status_code, status)
            self.assertEqual(calls, ['connection', 'status'])
            self.assertEqual(self.status(url)['state'], 'rejected')
            self.assertIs(self.fx.local_receipt()['settings_written'], False)
            with self.fx.client.session_transaction() as session:
                self.assertNotIn('site_receipt', session)
        profile = self.follow_tapo()
        url, fields = self.form()
        fields['review'] = self.submit(url, fields).json['review']
        db.edit_profile('tapo', 'save', profile['id'], {1}, self.b.vault, name=profile['name'],
                        password_enc=self.b.vault.encrypt('rotated'))
        self.assertEqual(self.submit(url, fields).status_code, 409)
        url, fields = self.form()
        fields['review'] = self.submit(url, fields).json['review']
        self.b.change('in', self.fx.case.site, None)
        self.assertEqual(self.submit(url, fields).status_code, 403)
        write.assert_not_called()
        self.b.state['probe'].assert_not_called()

    def test_revocation_during_probe_does_not_reactivate(self):
        self.fx.case.manage()
        url, fields = self.form()
        fields['review'] = self.submit(url, fields).json['review']

        def revoke(ctx, **kwargs):
            self.b.change('in', self.fx.case.site, None)
            return ProbeResult(True, True, True, '')

        db = self.b.db
        self.b.state['probe'].side_effect = revoke
        with patch.object(db, 'save_camera_check', wraps=db.save_camera_check) as check, \
                patch.object(db, 'save_connection', wraps=db.save_connection) as write:
            self.assertEqual(self.submit(url, fields).status_code, 403)
            write.assert_called_once()
            check.assert_not_called()
        self.fx.assert_activation_blocked(url, 'connection')
        row = db.camera_by_id(1)
        self.assertEqual((row['host'], row['enabled'], row['resume_after_check']), (fields['host'], 0, 1))
        self.b.state['probe'].assert_called_once()
        self.a.state['probe'].assert_not_called()

    def test_lost_reply_with_unfinished_receipt_does_not_repeat_write(self):
        self.fx.case.manage()
        db = self.b.db
        url, fields = self.form()
        fields['review'] = self.submit(url, fields).json['review']
        # Simulate an interruption after the camera edit but before the final receipt is persisted.
        db._run("""CREATE TEMP TRIGGER interrupt_receipt BEFORE UPDATE OF value ON application_meta
                   WHEN OLD.key GLOB 'managed-op:*' BEGIN SELECT RAISE(IGNORE); END""")
        with self.lost_reply() as calls, patch.object(db, 'save_connection', wraps=db.save_connection) as write:
            self.assertEqual(self.submit(url, fields).status_code, 503)
            self.assertEqual(calls, ['connection', 'status'])
            write.assert_called_once()
        receipt = self.fx.local_receipt()
        self.assertEqual(set(receipt), {'at', 'actor', 'site', 'camera', 'operation', 'state'})
        self.assertEqual(receipt['state'], 'uncertain')
        self.assertEqual(self.status(url), receipt)
        self.b.state['probe'].assert_called_once()

    def test_revocation_cannot_interleave_between_authorization_and_activation(self):
        self.fx.case.manage()
        url, fields = self.form()
        fields['review'] = self.submit(url, fields).json['review']
        db = self.b.db
        publish = db.save_camera_check
        interleaved = []

        def try_revoke():
            # Federation publishes grant changes under this same lock.
            if not db._lock.acquire(blocking=False):
                return False
            try:
                self.b.change('in', self.fx.case.site, None)
                return True
            finally:
                db._lock.release()

        def save(*args, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as pool:
                interleaved.append(pool.submit(try_revoke).result(timeout=5))
            return publish(*args, **kwargs)

        with patch.object(db, 'save_camera_check', side_effect=save):
            response = self.submit(url, fields)
        self.assertEqual(interleaved, [False])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(db.camera_by_id(1)['enabled'])
        self.b.state['probe'].assert_called_once()

    def test_outage_recovers_a_failed_check_from_the_receipt_only(self):
        self.fx.case.manage()
        url, fields = self.form()
        fields['review'] = self.submit(url, fields).json['review']
        self.b.state['probe'].return_value = ProbeResult(True, False, False, 'The connection test failed.')
        db = self.b.db
        with patch.object(db, 'save_connection', wraps=db.save_connection) as write:
            with self.lost_reply(lose_status=True) as calls:
                self.assertEqual(self.submit(url, fields).status_code, 503)
            self.assertEqual(calls, ['connection', 'status'])
            receipt = self.status(url)
            self.assertEqual(receipt['state'], 'completed')
            self.assertIs(receipt['probe_ok'], False)
            pending = self.fx.fx.prefix + '/manage/receipt'
            self.assertEqual(self.fx.post(pending).location, self.fx.root + '1#overview')
            self.assertEqual(self.fx.post(pending).status_code, 404)
            write.assert_called_once()
        self.b.state['probe'].assert_called_once()

    def test_legacy_site_only_reports_unsuccessful_checks(self):
        self.fx.case.manage()
        send = self.a.post

        def legacy(peer, cid, action, body, **kwargs):
            result = send(peer, cid, action, body, **kwargs)
            if action == 'manage' and body['op'] in ('connection', 'status'):
                result.pop('probe_skipped', None)
                if result.get('probe_ok') is True:
                    result.pop('probe_ok')
            return result

        with patch.object(self.a, 'post', side_effect=legacy):
            for host, ok, anchor in [('192.168.5.9', True, '#connection'), ('192.168.5.10', False, '#overview')]:
                self.b.state['probe'].return_value = ProbeResult(True, ok, ok, '')
                url, fields = self.form(host=host)
                fields['review'] = self.submit(url, fields).json['review']
                with self.lost_reply() as calls:
                    result = self.submit(url, fields)
                self.assertEqual(result.json, dict(saved=True, target=self.fx.root + '1' + anchor))
                self.assertEqual(calls, ['connection', 'status'])
        self.assertEqual(self.b.state['probe'].call_count, 2)

    def test_first_page_after_failure_offers_a_visible_working_retry(self):
        peer = self.fx.case.manage()
        self.a.change('out', peer['site'], dict(peer, name='Workshop and maintenance north'))
        self.a.db.save_preferences(self.fx.fx.admin, language='en')
        self.b.db.save_preferences(self.fx.fx.owner, language='de')
        mobile, origin = self.enterContext(self.fx.camera_browser())
        desktop = mobile.context.browser.new_page(storage_state=mobile.context.storage_state())
        desktop.set_default_timeout(5000)
        catalog = CATALOGS['en']
        for page, width, height, host in [(desktop, 1280, 800, '192.168.5.9'), (mobile, 360, 800, '192.168.5.10'),
                                          (mobile, 320, 680, '192.168.5.11'), (mobile, 844, 390, '192.168.5.12')]:
            page.set_viewport_size(dict(width=width, height=height))
            press = page.tap if page is mobile else page.click
            for site, other, path in [(self.a, self.b, '/cameras/1'), (self.b, self.a, self.fx.root + '1')]:
                with self.subTest(width=width, path=path):
                    original = other.db.camera_by_id(1)
                    probe = site.state['probe']
                    probe.reset_mock()
                    other.state['probe'].reset_mock()
                    probe.return_value = ProbeResult(True, False, False, 'The connection test failed.')
                    page.goto(origin + path + '#connection')
                    page.fill('#host', host)
                    page.once('dialog', lambda dialog: dialog.accept())
                    lose = site is self.b and page is mobile
                    with (self.lost_reply() if lose else nullcontext()) as calls, \
                            patch.object(site.db, 'save_connection', wraps=site.db.save_connection) as write:
                        with page.expect_event('load'):
                            press('[data-connection-review] button[type=submit]')
                        write.assert_called_once()
                    if lose:
                        self.assertEqual(calls, ['connection', 'connection', 'status'])
                    probe.assert_called_once()
                    self.assertEqual(probe.call_args.args[0].host, host)
                    row = site.db.camera_by_id(1)
                    self.assertEqual((row['host'], row['enabled'], row['resume_after_check']), (host, 0, 1))
                    self.assertEqual(page.url, origin + path + '#overview')
                    warning = page.get_by_text(catalog['camera_recheck'], exact=True)
                    retry = page.locator('#summary button[type=submit]')
                    expect(warning).to_be_visible()
                    expect(warning).to_be_in_viewport(ratio=.99)
                    expect(retry).to_have_text(catalog['camera_activate'])
                    expect(retry).to_be_in_viewport(ratio=.99)
                    expect(retry).to_be_enabled()
                    expect(page.get_by_text(catalog['camera_settings_saved'], exact=True)).to_have_count(0)
                    # A rename while already paused must keep the retry action available.
                    press('#tab-connection')
                    page.fill('#name', f'Renamed {width}')
                    with page.expect_event('load'):
                        press('[data-connection-review] button[type=submit]')
                    self.assertEqual(site.db.camera_by_id(1)['name'], f'Renamed {width}')
                    probe.assert_called_once()
                    expect(warning).to_be_in_viewport(ratio=.99)
                    expect(retry).to_be_in_viewport(ratio=.99)
                    # Only an explicit retry may start a second check.
                    probe.return_value = ProbeResult(True, True, True, '')
                    with page.expect_event('load'):
                        press('#summary button[type=submit]')
                    self.assertEqual(probe.call_count, 2)
                    self.assertTrue(site.db.camera_by_id(1)['enabled'])
                    expect(warning).to_have_count(0)
                    other.state['probe'].assert_not_called()
                    self.assertEqual(other.db.camera_by_id(1), original)
