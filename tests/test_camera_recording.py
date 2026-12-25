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
                page.goto('http://localhost/cameras/1#recording')
                field = page.locator('#motion_pre_seconds')
                self.assertIn('17 s', field.get_attribute('placeholder'))
                field.fill('0')
                page.select_option('#motion_events', 'IsPeople')
                self.assertTrue(page.locator('#recording').evaluate(
                    'e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1'))
            browser.close()
