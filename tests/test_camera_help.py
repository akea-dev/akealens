"""Localized camera help through the authenticated HTTP forms and production JS."""
import unittest

import test_admin_overview as overview


class CameraHelp(unittest.TestCase):
    def test_contextual_help_is_local_and_preserves_input(self):
        from playwright.sync_api import expect

        fx = overview.AdminOverview()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        camera = fx.db.camera_by_id(fx.cid)
        fx.db.save_camera_check(camera, None, 'camera', True, dict(
            info=dict(model='Test'), mic_mute='off', mic_volume='43', day_night='off',
            motion=dict(enabled=True, sensitivity=60)))
        page, origin = fx.camera_browser()
        errors, submitted = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda r: submitted.append(r.method) if r.method == 'POST' else None)
        dialog = page.locator('#setting-help-dialog')

        def check(key, text, width):
            opener = page.locator(f'[data-help-key="{key}"]').first
            expect(opener).to_be_visible()
            self.assertNotIn(text, page.locator('main').inner_text())
            self.assertEqual(opener.get_attribute('type'), 'button')
            if width == 320:
                opener.tap()
            else:
                opener.press('Enter')
            expect(dialog).to_be_visible()
            expect(dialog.locator('#setting-help-text')).to_contain_text(text)
            self.assertTrue(dialog.evaluate('d => d.scrollWidth <= d.clientWidth + 1'))
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))
            if width == 320:
                dialog.locator('.setting-help-done').tap()
            else:
                page.keyboard.press('Escape')
            expect(opener).to_be_focused()

        for language in overview.LANGUAGES:
            fx.db.save_preferences(fx.admin_id, language=language)
            messages = overview.CATALOGS[language]
            for width in (320, 1280):
                with self.subTest(language=language, width=width):
                    page.set_viewport_size(dict(width=width, height=720))
                    page.goto(origin + '/cameras/new')
                    expect(page.locator('html')).to_have_attribute('lang', language)
                    expect(page.locator('main')).to_contain_text(messages['camera_sharing'])
                    check('credential_local', messages['camera_account_help'], width)
                    check('credential_first_local', messages['credential_scope'], width)
                    expect(page.locator('[name=save_local_default]')).not_to_be_checked()

                    page.goto(f'{origin}/cameras/{fx.cid}#recording')
                    expect(page.locator('#policy-default')).to_contain_text(messages['recording_policy_all_motion'])
                    expect(page.locator('#native_audio option:checked')).to_contain_text('AAC')
                    check('motion_events', messages['camera_recording_hint'], width)
                    check('motion_pre_seconds', '0–120', width)
                    check('motion_post_seconds', '0–600', width)
                    page.locator('#tab-features').click()
                    check('ptz_inverted', messages['ptz_inverted_help'], width)
                    check('motion_sensitivity', messages['camera_info_sensitivity_note'].format(value=60), width)
                    check('cam_mic_volume', '0–100', width)
                    expect(page.locator('[data-camera-write] [name=confirm]').first).not_to_be_checked()
                    expect(page.locator('#features')).to_contain_text(messages['camera_physical'])
                    expect(page.locator('[data-form-dirty]')).to_have_count(0)

                    page.goto(origin + '/admin/credentials')
                    page.locator('#new-local > summary').click()
                    check('camera_profile_copy', messages['camera_profile_copy_note'], width)
                    check('camera_profile_name', messages['camera_text_limit'].format(count=60), width)
                    expect(page.locator('#new-local [name=confirm]')).not_to_be_checked()

                    page.goto(origin + '/diagnostics')
                    auth = page.locator('[data-camera-auth]')
                    auth.evaluate("""form => {
                        for (let el=form; el; el=el.parentElement) if (el.tagName==='DETAILS') el.open=true;
                    }""")
                    check('camera_api_auth', messages['camera_info_auth_note'], width)
                    auth.locator('[name=auth]').select_option('tapo')
                    password = auth.locator('[name=password]')
                    password.fill('fixture-value')
                    check('camera_api_password', messages['camera_trial_only'], width)
                    expect(password).to_have_value('fixture-value')
                    expect(auth.locator('[data-adopt-panel]')).to_be_visible()
                    self.assertNotIn('fixture-value', dialog.inner_text())
                    password.fill('')
        self.assertFalse(errors)
        self.assertFalse(submitted)
        fx.state['probe'].assert_not_called()
        fx.state['tapo_control'].assert_not_called()
