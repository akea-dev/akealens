"""Per-camera recording on the public database baseline."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens import db
from akealens.app import create_app
from akealens.cameras import recording_snapshot
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.runtime_settings import RuntimeSettings
from session_fixture import authenticate_fixture


class CameraRecording(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / 'test.db'
        self.db = db.Database(self.path)
        self.addCleanup(self.db._conn.close)
        with patch.object(db, 'SCHEMA_VERSION', 20):
            self.db.migrate()
        self.admin = self.db.add_user('local', 'admin', 'Admin', 'admin', 'hash')
        self.user = self.db.add_user('local', 'viewer', 'Viewer', 'user', 'hash')
        for name in 'ABC':
            self.db.add_camera(self.admin, name, '192.168.1.10', 554, 2020, 'stream1', 'u', 'p')
        self.db.migrate()
        self.db.migrate()
        self.assertEqual(self.db._all('PRAGMA foreign_key_check'), [])
        self.settings = RuntimeSettings(Settings(data_dir=root, secret_key='test',
                                                 encryption_key=Vault.generate_key()),
                                        {'MOTION_PRE_SECONDS': '10', 'MOTION_POST_SECONDS': '25'})
        self.app = create_app(self.settings, self.db)
        self.app.testing = True
        self.client = self.app.test_client()
        self.login(self.admin)

    def login(self, uid):
        with self.client.session_transaction() as session:
            authenticate_fixture(self.db, session, uid)

    def save(self, camera, status=302, **values):
        response = self.client.post(f'/cameras/{camera}/recording', data={'csrf_token': 'test', **values})
        self.assertEqual(response.status_code, status)

    def test_permissions_and_atomic_validation(self):
        self.login(self.user)
        self.save(1, 403, motion_events='IsPeople')
        self.login(self.admin)
        self.save(1, 400, csrf_token='', motion_pre_seconds=0)
        for invalid in (dict(motion_pre_seconds=-1), dict(motion_pre_seconds=121),
                        dict(motion_post_seconds=601), dict(motion_events='unknown'),
                        dict(motion_post_seconds='1.5'), dict(motion_events=['IsMotion', 'IsPeople'])):
            self.save(1, 400, **{'motion_pre_seconds': 8, 'motion_post_seconds': 2, **invalid})
            self.assertEqual(self.db.recording_options(1), {})

    def test_audio_is_opt_in_independent_of_policy_and_persistent(self):
        from akealens.cameras import context_for
        from unittest.mock import Mock

        def enabled(cid):
            return context_for(self.db.camera_by_id(cid), Mock(), self.settings).native_audio

        def post(value, csrf='test'):
            return self.client.post('/cameras/1/audio', data={'csrf_token': csrf, 'native_audio': value}).status_code

        self.assertFalse(enabled(1))
        self.login(self.user)
        self.assertEqual(post('1'), 403)
        self.login(self.admin)
        for value in ('', 'true', '2', ['1', '0']):
            self.assertEqual(post(value), 400)
        self.assertEqual(post('1', ''), 400)
        self.settings.save(dict(motion_events='Continuous'))
        self.assertIn('id="native_audio"', self.client.get('/cameras/1').get_data(as_text=True))
        self.assertEqual(post('1'), 302)
        self.assertTrue(enabled(1))
        self.assertFalse(enabled(2))
        self.settings.save(dict(motion_events='IsPeople'))
        self.save(1, motion_pre_seconds=11)
        reopened = db.Database(self.path)
        self.addCleanup(reopened.close)
        reopened.migrate()
        self.assertEqual(reopened.recording_options(1), {'motion_pre_seconds': 11, 'native_audio': 1})
        self.assertEqual(post('0'), 302)
        self.assertFalse(enabled(1))
        self.assertEqual(self.db.recording_options(1), {'motion_pre_seconds': 11})

    def test_live_defaults_and_restart(self):
        readers = [recording_snapshot(self.settings, lambda i=i: self.db.recording_options(i))
                   for i in (1, 2, 3)]

        def policies():
            return [(v['motion_pre_seconds'], v['motion_post_seconds'], v['motion_events'])
                    for v in (read() for read in readers)]

        self.assertEqual(policies(), [(10, 25, 'IsMotion')] * 3)
        self.save(1, motion_pre_seconds=0, motion_events='IsPeople')
        self.save(2, motion_post_seconds=60)
        self.settings.save(dict(motion_pre_seconds=15, motion_post_seconds=30))
        self.assertEqual(policies(), [(0, 30, 'IsPeople'), (15, 60, 'IsMotion'), (15, 30, 'IsMotion')])
        self.settings.save(dict(motion_events='IsPeople'))
        self.assertTrue(all(row[2] == 'IsPeople' for row in policies()))
        self.save(2, motion_events='IsPeople')
        self.settings.save(dict(motion_events='IsMotion'))
        self.assertEqual([row[2] for row in policies()], ['IsPeople', 'IsPeople', 'IsMotion'])
        self.save(1, motion_events='')
        self.save(2, motion_post_seconds='')
        self.assertEqual(policies(), [(0, 30, 'IsMotion'), (15, 30, 'IsPeople'), (15, 30, 'IsMotion')])
        reopened = db.Database(self.path)
        self.addCleanup(reopened._conn.close)
        reopened.migrate()
        self.assertEqual([c['recording'] for c in reopened.all_cameras()],
                         [{'motion_pre_seconds': 0}, {'motion_events': 'IsPeople'}, {}])
        self.save(1, motion_pre_seconds='')
        self.assertEqual(policies()[0], policies()[2])

    def test_continuous_precedence_and_restore(self):
        reader = recording_snapshot(self.settings, lambda: self.db.recording_options(1))
        self.save(1, motion_pre_seconds=3, motion_post_seconds=0, motion_events='IsPeople')
        self.settings.save(dict(motion_events='Continuous'))
        self.assertEqual(reader()['motion_events'], 'Continuous')
        body = self.client.get('/cameras/1').get_data(as_text=True)
        self.assertNotIn('id="motion_events"', body)
        self.assertIn('data-recording-mode="Continuous"', body)
        self.save(1, 409, motion_events='IsMotion')
        self.settings.save(dict(motion_events='IsMotion'))
        self.assertEqual(reader()['motion_events'], 'IsPeople')
        body = self.client.get('/cameras/1').get_data(as_text=True)
        self.assertIn('data-recording-mode="IsPeople"', body)
        self.assertLess(body.index('id="motion_events"'), body.index('id="motion_pre_seconds"'))
        self.save(1, motion_events='Continuous')
        self.assertEqual(reader()['motion_events'], 'Continuous')
        self.save(1, motion_events='', inherit_motion_pre_seconds=1)
        self.assertEqual(self.db.recording_options(1), {'motion_post_seconds': 0})

    def test_global_form_and_diagnostics(self):
        from playwright.sync_api import sync_playwright
        from urllib.parse import urlsplit
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.set_default_timeout(4000)

            def serve(route):
                url = urlsplit(route.request.url)
                response = self.client.get(url.path + '?' + url.query)
                route.fulfill(status=response.status_code, content_type=response.content_type,
                              body=response.get_data())
                response.close()

            page.route('**/*', serve)
            page.goto('http://localhost/settings')
            page.select_option('#motion_events', 'Continuous')
            for key in ('motion_pre_seconds', 'motion_post_seconds'):
                self.assertTrue(page.locator('#'+key).is_disabled())
            values = page.locator('form.settings-form').evaluate('form=>Object.fromEntries(new FormData(form))')
            self.assertNotIn('motion_post_seconds', values)
            response = self.client.post('/settings', data={**values, 'action': 'save', 'csrf_token': 'test'})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(self.settings.motion_events, 'Continuous')
            self.assertEqual(self.settings.motion_post_seconds, 25)
            page.evaluate("""() => sessionStorage.setItem('live-path-1', JSON.stringify(
                Array.from({length:16},()=> '26/12/2026, 19:59:15 · WebRTC · HD · 1177 ms')))""")
            for width in (320, 1280):
                page.set_viewport_size(dict(width=width, height=800))
                page.goto('http://localhost/settings/checks')
                page.locator('#live-history summary').click()
                self.assertEqual(page.locator('#live-history li').count(), 16)
                self.assertTrue(page.locator('#live-history ol').evaluate(
                    'ol=>parseFloat(getComputedStyle(ol).paddingInlineStart)>=40 && ol.scrollWidth<=ol.clientWidth'))
                page.goto('http://localhost/settings/checks?tab=logs')
                self.assertEqual(page.locator('#app-logs summary').count(), 1)
                page.locator('#app-logs .setting-help-trigger').click()
                self.assertTrue(page.locator('#setting-help-dialog').is_visible())
                self.assertTrue(page.locator('#app-logs').evaluate('el=>el.open'))
                page.keyboard.press('Escape')
            browser.close()

    def test_camera_layout(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()

            def serve(route):
                from urllib.parse import urlsplit
                req = route.request
                path = urlsplit(req.url).path
                response = self.client.get(path)
                route.fulfill(status=response.status_code, content_type=response.content_type,
                              body=response.get_data())
                response.close()

            page.route('**/*', serve)
            self.settings.save({'motion_pre_seconds': 17})
            for width in (1280, 375, 320):
                page.set_viewport_size({'width': width, 'height': 800})
                page.goto(f'http://localhost/cameras/1?width={width}#recording')
                field = page.locator('#motion_pre_seconds')
                inherit = page.locator('[name=inherit_motion_pre_seconds]')
                self.assertTrue(inherit.is_checked() and field.is_disabled(), width)
                self.assertEqual(field.input_value(), '17')
                inherit.uncheck()
                field.fill('0')
                inherit.check()
                self.assertEqual(field.input_value(), '17')
                inherit.uncheck()
                self.assertEqual(field.input_value(), '0')
                page.select_option('#motion_events', 'Continuous')
                self.assertTrue(field.is_disabled() and inherit.is_disabled())
                self.assertTrue(page.locator('#motion_post_seconds').is_disabled())
                page.select_option('#motion_events', 'IsPeople')
                self.assertTrue(page.locator('#recording').evaluate(
                    'e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1'))
            browser.close()
