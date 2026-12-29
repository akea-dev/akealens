"""Global and storage controls through the authenticated application."""
import os
import re
import unittest
from threading import Thread
from unittest.mock import Mock, patch

from werkzeug.datastructures import MultiDict
from werkzeug.serving import make_server

import test_admin_overview as fixture
from akealens.i18n import CATALOGS
from akealens.runtime_settings import RuntimeSettings
from akealens.settings_form import editor, fields_for, proposal


class Workflow(unittest.TestCase):
    def setUp(self):
        fixture.AdminOverview.setUp(self)
        self.settings = self.state['settings']

    def test_source_is_preserved_and_included_in_revision(self):
        settings = RuntimeSettings(self.settings.base, {'MOTION_PRE_SECONDS': '0', 'BUFFER_SEGMENT_SECONDS': '7'})
        before = editor(settings, 'key', 'normal')
        self.assertEqual(before['origins']['motion_pre_seconds'], 'ENV')
        self.assertEqual(before['origins']['max_clip_seconds'], 'settings_auto')
        self.assertEqual(before['values']['max_clip_seconds'], 126)
        fields = fields_for('normal')
        form = MultiDict([('motion_pre_seconds', '0'), ('daily_export_enabled', '0')])
        updated, payload = proposal(form, fields, before['values'], {}, False)
        self.assertEqual(updated, {'daily_export_enabled': False})
        self.assertEqual(payload['motion_pre_seconds'], 0)
        settings.save({'motion_pre_seconds': 0})
        explicit = editor(settings, 'key', 'normal')
        self.assertEqual(explicit['values'], before['values'])
        self.assertNotEqual(explicit['revision'], before['revision'])
        self.assertEqual(explicit['origins']['motion_pre_seconds'], 'settings_override')
        settings.reset(['motion_pre_seconds'])
        self.assertEqual(editor(settings, 'key', 'normal')['revision'], before['revision'])

    def test_summary_is_private_and_shows_dormant_policy_and_pending_restart(self):
        url = '/settings?tab=effective'
        self.assertEqual(self.viewer.get(url).status_code, 403)
        section = lambda: self.admin.get(url).text.split('<section class="nvr-page settings-page">')[1].split('<script')[0]
        self.assertIn('No overrides', section())
        self.db.save_recording_options(self.cid, dict(motion_events='IsPeople', native_audio=1, motion_pre_seconds=0))
        self.settings.save(dict(motion_events='Continuous', go2rtc_enabled=False,
                                go2rtc_lan_ip='192.168.123.45', local_keep_days=30))
        before = self.settings.path.read_bytes()
        html = section()
        self.assertNotIn('192.168.123.45', html)
        for key in ('settings_restart_pending', 'settings_dormant', 'audio_native',
                    'recording_policy_people_only', 'recording_policy_continuous', 'setting_local_keep_days'):
            self.assertIn(CATALOGS['en'][key], html)
        self.assertIn('/cameras/1#recording', html)
        self.db.save_recording_options(self.cid, dict(motion_events='Continuous'))
        self.assertGreaterEqual(section().count(CATALOGS['en']['recording_policy_continuous']), 3)
        self.assertEqual(self.settings.path.read_bytes(), before)
        new = RuntimeSettings(self.settings.base, {})
        self.assertFalse(editor(new, 'key', 'effective')['restart_pending'])
        self.assertFalse(new.go2rtc_enabled)
        self.state['probe'].assert_not_called()

    def test_unversioned_or_stale_reset_does_not_expand_after_upgrade(self):
        expected = dict(motion_pre_seconds=11, local_keep_days=4, max_export_hours=7,
                        daily_export_retention_minutes=90, hls_max_cameras=3)
        self.settings.save(expected)
        saved = self.settings.path.read_bytes()
        supervisor = Mock()
        with patch.dict(self.state, supervisor=supervisor), patch('akealens.settings_page.estimate') as estimate, \
                patch.object(self.settings, '_commit') as commit:
            for group in ('normal', 'advanced', 'remote', 'storage'):
                token = editor(self.settings, self.app.secret_key, group)['revision']
                # A 50f6548 reset contains the old tab and fields, but no revision.
                form = dict(csrf_token='test', tab=group, action='reset')
                if group == 'normal':
                    form.update(motion_events='IsMotion', motion_pre_seconds='11',
                                motion_post_seconds='25', local_keep_days='4')
                elif group == 'advanced':
                    form.update(max_export_hours='7', daily_export_retention_minutes='90')
                for extra in ({}, {'revision': ''}, {'revision': 'obsolete'},
                              {'revision': [token, 'obsolete']}):
                    response = self.admin.post('/settings', data=form | extra)
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(self.settings.path.read_bytes(), saved)
            self.admin.post('/diagnostics/options', data=dict(csrf_token='test', action='reset'))
            commit.assert_not_called()
            estimate.assert_not_called()
            supervisor.wake.set.assert_not_called()
        restarted = RuntimeSettings(self.settings.base, {})
        self.assertEqual(restarted.overrides, expected)
        origins = editor(restarted, self.app.secret_key, 'normal')['origins']
        self.assertTrue(all(origins[k] == 'settings_override' for k in expected))
        # Legacy partial saves remain valid and cannot reset other fields.
        self.admin.post('/settings', data=dict(csrf_token='test', tab='normal', action='save',
                                               motion_pre_seconds='12'))
        self.assertEqual(RuntimeSettings(self.settings.base, {}).overrides,
                         dict(expected, motion_pre_seconds=12))

    def test_moved_settings_have_isolated_editors_and_resets(self):
        settings = self.settings
        general = dict(motion_pre_seconds=0, daily_export_enabled=False,
                       max_export_hours=7, daily_export_retention_minutes=90)
        remote = dict(turn_ttl_seconds=900)
        advanced = dict(hls_max_cameras=3)
        storage = dict(local_keep_days=14)
        settings.save(general | remote | advanced | storage)
        first = settings.path.read_bytes()
        html = self.admin.get('/settings?tab=effective').text
        for tab, category, keys in (
                ('normal', 'export', ('max_export_hours', 'daily_export_retention_minutes')),
                ('remote', 'remote', ('turn_ttl_seconds',))):
            for key in keys:
                link = f'/settings?tab={tab}#settings_category_{category}'
                self.assertIn(f'href="{link}">{CATALOGS["en"]["setting_" + key]}</a>', html)
        args = dict(csrf_token='test', action='save', tab='remote', turn_ttl_seconds='600')
        self.assertEqual(self.viewer.post('/settings', data=args).status_code, 403)
        for tab, bad in [('remote', dict(turn_ttl_seconds=599)),
                         ('normal', dict(max_export_hours=25, daily_export_retention_minutes=100)),
                         ('normal', dict(max_export_hours=4, daily_export_retention_minutes=29))]:
            self.admin.post('/settings', data=dict(tab=tab, csrf_token='test', action='save', **bad))
        self.assertEqual(settings.path.read_bytes(), first)

        # A reset from an older page cannot act on a newly expanded scope.
        with patch('akealens.settings_form.fields_for', return_value=[
                f for f in fields_for('normal') if f.key != 'max_export_hours']):
            old = editor(settings, self.app.secret_key, 'normal')['revision']
        self.admin.post('/settings', data=dict(tab='normal', action='reset', csrf_token='test', revision=old))
        self.assertEqual(settings.path.read_bytes(), first)

        self.admin.post('/settings', data=dict(args, max_export_hours=1, hls_max_cameras=2))
        self.assertEqual(settings.overrides, general | advanced | storage | dict(turn_ttl_seconds=600))
        self.admin.post('/settings', data=dict(csrf_token='test', action='save', tab='normal',
                                               daily_export_enabled='1', turn_ttl_seconds=700))
        general['daily_export_enabled'] = True
        for tab, expected in [('advanced', general | storage | dict(turn_ttl_seconds=600)),
                              ('remote', general | storage), ('normal', storage)]:
            token = editor(self.settings, self.app.secret_key, tab)['revision']
            response = self.admin.post('/settings', data=dict(csrf_token='test', tab=tab, action='reset',
                                                              revision=token))
            self.assertEqual(response.status_code, 302)
            self.assertEqual(RuntimeSettings(settings.base, {}).overrides, expected)

    def test_export_retention_review_returns_to_general(self):
        args = dict(csrf_token='test', tab='normal', action='save',
                    max_export_hours='5', daily_export_retention_minutes='60')
        before = self.settings.snapshot()
        review = self.admin.post('/settings', data=args)
        self.assertEqual(review.status_code, 200)
        self.assertIs(self.settings.snapshot(), before)
        args['review'] = re.search('name="review" value="([^"]+)"', review.text)[1]
        self.assertTrue(self.admin.post('/settings', data=args).location.endswith('/settings?tab=normal'))
        self.assertEqual(self.settings.overrides, dict(max_export_hours=5, daily_export_retention_minutes=60))

    def test_storage_review_and_scoped_reset_do_not_change_recording(self):
        self.settings.save(dict(motion_pre_seconds=0, daily_export_enabled=False))
        before = self.settings.snapshot()
        args = dict(csrf_token='test', action='save', tab='storage', motion_pre_seconds='28',
                    local_quota_gb='0', disk_min_free_gb='0', local_keep_days='0')
        review = self.admin.post('/settings', data=args)
        self.assertEqual(review.status_code, 200)
        self.assertIs(self.settings.snapshot(), before)
        args['review'] = re.search('name="review" value="([^"]+)"', review.text)[1]
        self.assertTrue(self.admin.post('/settings', data=args).location.endswith('/settings/storage?tab=settings'))
        self.assertEqual(self.settings.local_keep_days, 0)
        self.assertEqual(self.settings.disk_min_free_gb, 0)
        args = dict(csrf_token='test', action='reset', tab='storage',
                    revision=editor(self.settings, self.app.secret_key, 'storage')['revision'])
        review = self.admin.post('/settings', data=args)
        args['review'] = re.search('name="review" value="([^"]+)"', review.text)[1]
        self.assertEqual(self.admin.post('/settings', data=args).status_code, 302)
        self.assertEqual(self.settings.overrides, dict(motion_pre_seconds=0, daily_export_enabled=False))

    @patch('akealens.nas.operation', return_value=dict(encrypted=True, dialect='3', free=2048))
    def test_confirm_remote_policy_and_preserve_inactive_choices(self, operation):
        smb = self.state['nas']
        url = '/settings/storage/smb'

        def send(**values):
            data = dict(action='save', mode='archive', csrf_token='test', host='files.invalid',
                        share='clips', revision=smb.snapshot()['revision'])
            data.update(values)
            self.admin.post(url, data=data)

        credentials = dict(user='test-user', password='temporary')
        send(**credentials)
        send(**credentials, days='30', confirm='1')
        self.assertFalse(smb.active)
        operation.assert_not_called()
        send(**credentials, confirm='1', overflow='on', require_encryption='1')
        self.assertTrue(smb.active)
        initial = smb.config
        send(days='60')
        self.assertIs(smb.config, initial)
        send(mode='primary', confirm='1')
        self.assertEqual(smb.config['mode'], 'primary')
        self.assertTrue(smb.config['overflow'])
        self.assertTrue(smb.config['require_encryption'])
        self.assertEqual(smb.config['secret'], initial['secret'])
        send(mode='local', revision='stale')
        self.assertTrue(smb.active)
        send(confirm='1', overflow='0', require_encryption='0')
        self.assertFalse(smb.config['overflow'])
        self.assertFalse(smb.config['require_encryption'])
        send(mode='local')
        self.assertFalse(smb.active)
        self.assertEqual(smb.config['secret'], initial['secret'])

    def test_cached_memory_observations_do_not_start_work(self):
        supervisor = Mock(local_state={})
        supervisor.configuration_state.return_value = None
        self.state['supervisor'] = supervisor
        for reason in ('mount_unavailable', 'memory_pressure'):
            supervisor.buffer_budget.snapshot.return_value = dict(effective=0, reason=reason, fallbacks=3)
            page = self.admin.get('/settings?tab=advanced')
            self.assertIn(CATALOGS['en']['capacity_buffer_reason_' + reason], page.text)
        self.state['probe'].assert_not_called()
        supervisor.wake.set.assert_not_called()

    def test_global_layout_and_conditional_controls(self):
        from playwright.sync_api import sync_playwright
        server = make_server('127.0.0.1', 0, self.app)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        self.settings.save(dict(motion_events='Continuous', motion_pre_seconds=0, daily_export_enabled=False,
                                max_export_hours=7, daily_export_retention_minutes=90, turn_ttl_seconds=900,
                                ram_buffer_enabled=False, ram_buffer_mib=300))
        self.db.save_recording_options(self.cid, dict(motion_events='IsPeople', native_audio=1))
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            try:
                for width in (320, 1280):
                    page = browser.new_page(viewport={'width': width, 'height': 780}, has_touch=width == 320)
                    page.context.add_cookies([dict(name='session', value=self.admin.get_cookie('session').value,
                                                   url=origin)])
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    for lang in CATALOGS:
                        self.db.save_preferences(self.admin_id, language=lang)
                        for path in ('/settings', '/settings?tab=advanced', '/settings?tab=remote', '/settings?tab=effective', '/settings/storage', '/settings/storage?tab=settings'):
                            page.goto(origin + path)
                            self.assertEqual(page.locator('html').get_attribute('lang'), lang)
                            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'),
                                            (width, lang, path))
                            if path in ('/settings', '/settings?tab=advanced'):
                                self.assertEqual(page.locator('#local_keep_days,#disk_min_free_gb,#local_quota_gb').count(), 0)
                                self.assertFalse(page.locator('.settings-page a[href="/settings/storage"]').count())
                                self.assertFalse(page.locator('.settings-page a[href^="/profile"]').count())
                                self.assertFalse(page.locator('.settings-page .settings-shortcuts, .settings-page .settings-list').count())
                                self.assertFalse(page.locator('.settings-page a[href$="#settings_category_live"]').count())
                                self.assertEqual(page.locator('.settings-tabs a[href="/settings?tab=effective"]').count(), 1)
                            if path.endswith('effective'):
                                self.assertTrue(page.locator('.settings-origin').first.is_hidden())
                                page.locator('#show-setting-sources').check()
                                self.assertTrue(page.locator('.settings-origin').first.is_visible())
                                gap, size = page.evaluate('''() => {
                                    const nav = document.querySelector('.settings-tabs');
                                    const card = nav.nextElementSibling;
                                    return [card.getBoundingClientRect().top - nav.getBoundingClientRect().bottom,
                                            parseFloat(getComputedStyle(card.querySelector('.settings-list small')).fontSize)];
                                }''')
                                self.assertGreaterEqual(gap, 15, (width, lang))
                                self.assertGreaterEqual(size, 12, (width, lang))
                            if page.locator('form.settings-form').count():
                                self.assertNotIn('ENV', page.locator('form.settings-form').inner_text())
                                self.assertFalse(page.locator('.settings-source').count())
                                self.assertNotIn(CATALOGS[lang]['setting_step'] + ' 1', page.locator('form.settings-form').inner_text())
                                for key in ('setting_range', 'settings_scope'):
                                    self.assertNotIn(CATALOGS[lang][key], page.locator('form.settings-form').inner_text())
                            if path == '/settings':
                                self.assertTrue(page.locator('#motion_pre_seconds').is_disabled())
                                page.select_option('#motion_events', 'IsPeople')
                                self.assertTrue(page.locator('#motion_pre_seconds').is_enabled())
                                self.assertEqual(page.input_value('#motion_pre_seconds'), '0')
                                if width == 320:
                                    page.locator('#settings_category_export').tap()
                                switch = page.locator('#daily_export_enabled')
                                self.assertTrue(page.locator('#max_export_hours').is_disabled())
                                switch.tap() if width == 320 else switch.press('Space')
                                self.assertEqual(page.input_value('#max_export_hours'), '7')
                                self.assertEqual(page.input_value('#daily_export_retention_minutes'), '90')
                                page.fill('#max_export_hours', '6')
                                switch.uncheck()
                                self.assertFalse(page.locator('form.settings-form').evaluate(
                                    "f => new FormData(f).has('max_export_hours') || new FormData(f).has('daily_export_retention_minutes')"))
                                switch.check()
                                self.assertEqual(page.input_value('#max_export_hours'), '6')
                            elif path.endswith('remote'):
                                self.assertIn(CATALOGS[lang]['turn_status_missing'], page.locator('main').inner_text())
                                self.assertNotIn(CATALOGS[lang]['turn_not_configured'], page.locator('main').inner_text())
                                self.assertEqual(page.locator('[data-help-key=turn_proxy]').get_attribute('data-help-extra'),
                                                 CATALOGS[lang]['turn_not_configured'])
                                self.assertTrue(page.locator('#turn_ttl_seconds').is_disabled())
                                page.locator('#turn_enabled').check()
                                self.assertTrue(page.locator('#turn_ttl_seconds').is_enabled())
                                self.assertEqual(page.input_value('#turn_ttl_seconds'), '900')
                                self.assertTrue(page.locator('#turn_tls_enabled').is_disabled())
                            elif path.endswith('advanced'):
                                self.assertEqual(page.locator('#settings_category_export,#settings_category_remote').count(), 0)
                                if width == 320:
                                    page.locator('#settings_category_live').tap()
                                self.assertTrue(page.locator('#go2rtc_enabled').is_visible())
                                self.assertTrue(page.locator('#hls_profile').is_visible())
                                segment = page.locator('#buffer_segment_seconds')
                                segment.fill('7')
                                clip = page.locator('#max_clip_seconds')
                                clip.fill('126')
                                trigger = page.locator('[data-help-key=max_clip_seconds]')
                                trigger.tap() if width == 320 else trigger.press('Enter')
                                help_text = page.locator('#setting-help-text').inner_text()
                                self.assertIn('35–1799', help_text)
                                self.assertIn(CATALOGS[lang]['setting_step'] + ' 7', help_text)
                                self.assertIn('18', help_text)
                                page.keyboard.press('Escape')
                                page.locator('[data-help-key=buffer_segment_seconds]').press('Enter')
                                self.assertIn(CATALOGS[lang]['help_buffer_segment_seconds'],
                                              page.locator('#setting-help-text').inner_text())
                                page.keyboard.press('Escape')
                                clip.fill('127')
                                self.assertTrue(page.locator('#clip-count').is_visible())
                                self.assertTrue(page.locator('#clip-suggest').is_visible())
                                clip.fill('126')
                                self.assertTrue(page.locator('#clip-count').is_hidden())
                                ram = page.locator('#ram_buffer_enabled')
                                self.assertTrue(page.locator('#ram_buffer_mib').is_disabled())
                                if width == 320:
                                    ram.tap()
                                else:
                                    ram.press('Space')
                                self.assertEqual(page.input_value('#ram_buffer_mib'), '300')
                                self.assertTrue(page.locator('#ram_buffer_mib').is_enabled())
                    for fragment, target in (
                            ('turn_enabled', '?tab=remote#settings_category_remote'),
                            ('settings_category_remote', '?tab=remote#settings_category_remote'),
                            ('max_export_hours', '#settings_category_export'),
                            ('settings_category_export', '#settings_category_export')):
                        page.goto(origin + '/settings?tab=advanced#' + fragment)
                        page.wait_for_url(origin + '/settings' + target)
                        category = target.split('#')[1]
                        self.assertTrue(page.locator('#' + category).is_visible())
                        self.assertTrue(page.locator(f'details[data-settings-category="{category}"]').evaluate('e => e.open'))
                    for tab, fragment in (('', 'settings_category_retention'),
                                          ('?tab=advanced', 'settings_category_storage_protection'),
                                          ('', 'local_quota_gb')):
                        page.goto(origin + '/settings' + tab + '#' + fragment)
                        page.wait_for_url('**/settings/storage?tab=settings#' + fragment)
                        self.assertTrue(page.locator('#' + fragment).is_visible())
                    page.goto(origin + '/diagnostics?tab=tools#advanced-diagnostics')
                    page.wait_for_url('**/profile#advanced-diagnostics')
                    self.assertTrue(page.locator('#advanced-diagnostics').is_visible())
                    self.assertFalse(errors, errors)
                    page.close()
            finally:
                browser.close()
        self.state['probe'].assert_not_called()
        self.assertFalse(self.settings.ram_buffer_enabled)
        self.assertEqual(self.settings.motion_events, 'Continuous')
