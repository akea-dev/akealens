"""Web requests, restore staging, schedule state and SMB ownership boundaries."""
import hashlib
import io
import json
import os
import time
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import test_admin_overview as fixture
from akealens import backup, backup_i18n, backup_schedule, i18n
from akealens.backup_schedule import Scheduler, most_recent_slot
from akealens.backup_ui import Upload

BASE = '/admin/backup'


class BackupUI(unittest.TestCase):
    def setUp(self):
        fixture.AdminOverview.setUp(self)
        self.jobs = self.state['backup_scheduler']
        self.cfg = dict(revision='', host='nas.lan', share='backup', folder='db',
                        user='lab-user', password='lab-pass', require_encryption='1',
                        backup_password='x', confirmation='x', keep='2')
        self.op = self.enterContext(patch('akealens.nas.operation', return_value='0' * 64))

    def post(self, route, **kwargs):
        if route == '/download':
            kwargs.setdefault('admin_confirm_password', 'admin-fixture')
        return self.admin.post(BASE + route, data=dict(csrf_token='test', **kwargs))

    def send_file(self, data):
        token = ''
        for offset in range(0, len(data), 1024):
            response = self.admin.post(BASE + '/upload', data=data[offset:offset + 1024],
                                       content_type='application/octet-stream',
                                       headers={'X-CSRF-Token': 'test', 'X-Upload-Id': token,
                                                'X-Upload-Size': str(len(data)), 'X-Upload-Offset': str(offset)})
            self.assertEqual(200, response.status_code)
            token = response.json['id']
        return token

    def test_access_and_translations(self):
        for path in ['/download', '/validate', '/upload', '/restore', '/schedule']:
            self.assertEqual(self.viewer.post(BASE + path, data={'csrf_token': 'test'}).status_code, 403)
            self.assertEqual(self.admin.post(BASE + path).status_code, 400)
        self.assertEqual(self.viewer.get(BASE).status_code, 403)
        for row in backup_i18n.MESSAGES.values():
            self.assertEqual(len(row), 8)
            self.assertTrue(all(row))
        for lang in i18n.LANGUAGES:
            self.db.save_preferences(self.admin_id, language=lang)
            with self.admin.get(BASE) as page:
                self.assertEqual(page.status_code, 200)
                self.assertIn('12', page.text)
                self.assertIn('backup-restore', page.text)
                self.assertTrue(page.cache_control.no_store)

    def test_first_camera_setup_offers_restore_for_signed_in_admin_only(self):
        self.assertTrue(self.db.delete_camera(self.admin_id, self.cid))
        page = self.admin.get('/cameras')
        self.assertEqual(page.status_code, 200)
        self.assertIn('href="/admin/backup#restore"', page.text)
        self.assertIn('Restore backup', page.text)
        self.assertIn('id="restore"', self.admin.get(BASE).text)
        for other in (self.viewer, self.app.test_client()):
            for path in ('/cameras', BASE):
                response = other.get(path)
                self.assertIn(response.status_code, {302, 403})
                self.assertNotIn('id="backup-restore"', response.text)

    def test_password_required_for_each_download(self):
        fields = dict(csrf_token='test', confirm_clear='1')
        with patch('akealens.backup.create_backup') as create:
            self.assertEqual(self.admin.post(BASE + '/download', data=fields).status_code, 302)
            self.assertEqual(self.post('/download', admin_confirm_password='wrong', backup_password='x',
                                       confirmation='x').status_code, 302)
            create.assert_not_called()
            self.assertFalse(self.jobs.record)
        with self.post('/download', confirm_clear='1') as response:
            self.assertEqual(response.status_code, 200)
        with patch('akealens.backup.create_backup') as create:
            self.assertEqual(self.admin.post(BASE + '/download', data=fields).status_code, 302)
            for _ in range(4):
                self.post('/download', admin_confirm_password='wrong', confirm_clear='1')
            self.assertEqual(self.post('/download', confirm_clear='1').status_code, 302)
            create.assert_not_called()

    def test_guard_blank_password_mismatch_and_disabled(self):
        for fields in ({}, dict(backup_password='z'), dict(confirmation='z'),
                       dict(backup_password='x', confirmation='y', confirm_clear='1')):
            self.assertEqual(self.post('/download', **fields).status_code, 302)
        self.assertFalse(self.jobs.record)
        for word in ('', 'x', ' ', '本い•', 'elevenchars'):
            with self.post('/download', backup_password=word, confirmation=word, confirm_clear='1') as r:
                self.assertEqual(r.status_code, 200)
                self.assertIn('.akeabackup', r.headers['Content-Disposition'])
                self.assertTrue(r.cache_control.no_store)
                self.assertEqual(backup.is_encrypted(io.BytesIO(r.data)), bool(word))
        with self.jobs.exclusive():
            self.assertEqual(self.post('/download', confirm_clear='1').status_code, 302)

    def test_backup_password_layout(self):
        page, origin = fixture.AdminOverview.camera_browser(self)
        page.goto(origin + '/settings')
        page.locator(f'.settings-tabs a[href="{BASE}"]').click()
        page.locator('#automatic summary').click()
        for width in (1280, 320):
            page.set_viewport_size({'width': width, 'height': 800})
            for selector in ('[data-backup]:not([data-auto])', '[data-auto]'):
                with self.subTest(width=width, form=selector):
                    form = page.locator(selector)
                    self.assertTrue(form.locator('[data-help-key=backup_password]').is_visible())
                    password = form.locator('[name=backup_password]').bounding_box()
                    confirm = form.locator('[name=confirmation]').bounding_box()
                    for key in ('width', 'height'):
                        self.assertAlmostEqual(password[key], confirm[key], delta=1)
                    if width == 1280:
                        self.assertAlmostEqual(password['y'], confirm['y'], delta=1)
                        self.assertGreater(confirm['x'], password['x'] + password['width'])
                    else:
                        self.assertAlmostEqual(password['x'], confirm['x'], delta=1)
                        self.assertGreater(confirm['y'], password['y'] + password['height'])

    def test_browser_warning_and_restore_detection(self):
        from threading import Thread
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        server = make_server('127.0.0.1', 0, self.app)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        name = self.app.config['SESSION_COOKIE_NAME']
        with sync_playwright() as api:
            browser = api.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            page = browser.new_page(viewport={'width': 390, 'height': 780})
            page.context.add_cookies([{'name': name, 'value': self.admin.get_cookie(name).value, 'url': origin}])
            page.set_default_timeout(5000)
            errors = []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.goto(origin + BASE)
            manual = page.locator('form[action$="/download"]')
            warning = page.locator('#backup-warning')
            identity = manual.locator('[name=admin_confirm_password]')
            identity.fill('admin-fixture')
            manual.locator('button[type=submit]').click()
            expect(warning).to_be_visible()
            warning.locator('[value=cancel]').click()
            self.assertFalse(self.jobs.record)
            expect(identity).to_have_value('')
            for password in ('', 'x'):
                identity.fill('admin-fixture')
                if password:
                    manual.locator('[name=backup_password]').fill(password)
                    manual.locator('[name=confirmation]').fill(password)
                    manual.locator('[data-show]').check()
                    expect(manual.locator('[name=backup_password]')).to_have_attribute('type', 'text')
                with page.expect_download() as received:
                    manual.locator('button[type=submit]').click()
                    if not password:
                        warning.locator('[value=accept]').click()
                expect(identity).to_have_value('')
                path = self.root / received.value.suggested_filename
                received.value.save_as(path)
                expect(manual.locator('[name=backup_password]')).to_have_attribute('type', 'password')
                form = page.locator('#backup-restore')
                expect(form.locator('button[type=submit]')).to_be_disabled()
                form.locator('[data-help-key=backup_format]').click()
                expect(page.locator('#setting-help-text')).to_contain_text('.akeabackup')
                page.keyboard.press('Escape')
                form.locator('[type=file]').set_input_files(path)
                expect(form.locator('button[type=submit]')).to_be_enabled()
                field = form.locator('[name=backup_password]')
                if password:
                    expect(field).to_be_visible()
                    field.fill(password)
                else:
                    expect(field).to_be_hidden()
                form.locator('button[type=submit]').click()
                expect(page.locator('[data-confirm-restore]')).to_be_visible()
                page.locator('button[value=cancel]').click()
                expect(manual).to_be_visible()
            page.locator('#automatic summary').click()
            auto = page.locator('[data-auto]')
            for key in ('host', 'share', 'folder', 'user', 'password'):
                auto.locator(f'[name={key}]').fill(self.cfg[key])
            auto.locator('[value=save]').click()
            expect(warning.locator('[data-auto-note]')).to_be_visible()
            warning.locator('[value=accept]').click()
            expect(page.locator('[value=run]')).to_be_visible()
            self.assertFalse(self.jobs.cfg['encrypted'])
            self.assertEqual(errors, [])
            browser.close()

    def test_upload_requires_owner_offsets_and_bounds(self):
        upload = Upload(self.jobs.settings)
        token = upload.append('admin1', '', 0, 6, b'abc')
        self.addCleanup(upload._close)
        with self.assertRaises(ValueError):
            upload.take('admin1', token)
        with self.assertRaises(ValueError):
            upload.append('admin2', token, 3, 6, b'def')
        with self.assertRaises(ValueError):
            upload.append('admin1', token, 2, 6, b'def')
        with self.assertRaises(ValueError):
            upload.append('admin1', '', 0, backup.MAX_UPLOAD + 1, b'abc')
        upload.append('admin1', token, 3, 6, b'def')
        with upload.take('admin1', token) as stream:
            self.assertEqual(stream.read(), b'abcdef')
        with self.assertRaises(ValueError):
            upload.take('admin1', token)

    def test_preview_cancel_confirm_and_wrong_password(self):
        with self.post('/download', backup_password='x', confirmation='x') as downloaded:
            data = downloaded.data
        invalid = self.post('/validate', upload=self.send_file(data), backup_password='y')
        self.assertEqual(invalid.status_code, 302)
        self.assertFalse((self.root / '.restore-pending').exists())
        for action in ('cancel', 'restore'):
            response = self.post('/validate', upload=self.send_file(data), backup_password='x')
            self.assertIn('Integrity verified', response.text)
            self.assertNotIn('local-secret', response.text)
            with self.admin.session_transaction() as s:
                token = s['backup_preview']
            self.assertEqual(400, self.post('/restore', action=action, token='other').status_code)
            restart = self.state['restart_for_restore'] = Mock()
            result = self.post('/restore', action=action, token=token, confirm='1')
            self.assertFalse((self.root / ('.restore-preview-' + token)).exists())
            if action == 'cancel':
                self.assertEqual(result.status_code, 302)
                restart.assert_not_called()
            else:
                self.assertIn('Restarting Akealens', result.text)
                restart.assert_called_once()
                self.assertTrue((self.root / '.restore-pending').is_dir())
            self.assertTrue((self.root / 'tapo.db').exists())

    def test_schedule_password_policy_and_no_secrets(self):
        blank = dict(self.cfg, backup_password='', confirmation='')
        with self.assertRaises(ValueError):
            self.jobs.configure(blank)
        self.assertFalse(self.jobs.path.exists())
        self.jobs.configure(self.cfg)
        saved = self.jobs.cfg
        self.assertTrue(saved['encrypted'])
        self.assertNotIn('lab-pass', self.jobs.path.read_text())
        self.assertNotIn('lab-user', self.admin.get(BASE).text)
        self.assertNotIn(saved['protected'], self.admin.get(BASE).text)
        blank.update(user='', password='', revision=saved['revision'])
        self.jobs.configure(dict(blank, keep='3'))
        self.assertEqual(self.jobs.cfg['protected'], saved['protected'])
        with self.assertRaises(ValueError):
            self.jobs.configure(blank)
        blank.update(revision=self.jobs.cfg['revision'])
        self.jobs.configure(dict(blank, backup_password='new', confirmation='new'))
        self.assertNotEqual(self.jobs.cfg['protected'], saved['protected'])
        protected = self.jobs.cfg['protected']
        with self.post('/download', confirm_clear='1') as r, zipfile.ZipFile(io.BytesIO(r.data[8:])) as z:
            settings = z.read(backup_schedule.CONFIG)
            backup_schedule.validate_settings(settings)
            self.assertNotIn(protected.encode(), settings)
            self.assertNotIn(b'protected', settings)
            self.assertFalse(json.loads(settings)['enabled'])
            self.assertTrue(json.loads(settings)['encrypted'])
        blank.update(disable_encryption='1', revision=self.jobs.cfg['revision'])
        with self.assertRaises(ValueError):
            self.jobs.configure(blank)
        self.jobs.configure(dict(blank, confirm_clear='1'))
        self.assertFalse(self.jobs.cfg['encrypted'])
        self.assertNotIn('protected', self.jobs.cfg)

    def test_probe_copy_credentials_pause_and_invalid_paths(self):
        self.state['nas'].configure(dict(self.cfg, mode='primary', days='90'), True)
        with self.assertRaises(ValueError):
            self.jobs.configure(dict(self.cfg, reuse='1'))
        self.jobs.configure(dict(self.cfg, folder='config', reuse='1'), test=True)
        self.assertFalse(self.jobs.cfg)
        for invalid in ('..', '../dir', '/dir', 'dir//bad', r'foo\other'):
            with self.assertRaises(ValueError):
                self.jobs.configure(dict(self.cfg, folder=invalid))
        self.jobs.configure(dict(self.cfg, folder='config', reuse='1'))
        self.assertEqual(self.jobs.cfg['secret'], self.state['nas'].config['secret'])
        self.jobs.pause()
        self.assertFalse(self.jobs.cfg['enabled'])
        self.assertTrue(self.jobs.cfg['encrypted'])
        with self.assertRaises(ValueError):
            self.jobs.request_run()

    def test_restart_and_retention_only_after_success(self):
        self.jobs.configure(self.cfg)
        received = {}
        removed = []

        def server(target, op, key, **fields):
            self.assertNotIn('protected', target)
            if op == 'upload':
                data = Path(fields['source']).read_bytes()
                self.assertTrue(backup.is_encrypted(io.BytesIO(data)))
                if key in received:
                    self.assertEqual(received[key], data)
                received[key] = data
                if len(received) == 3 and not removed:
                    removed.append('disconnect')
                    raise OSError('nas_offline')
                return hashlib.sha256(data).hexdigest()
            self.assertEqual(op, 'prune_backup')
            self.assertEqual(hashlib.sha256(received[key]).hexdigest(), fields['checksum'])
            removed.append(key)
            return True

        self.op.side_effect = server
        now = time.time()
        self.jobs.step(now)
        self.assertFalse(received)
        for day in (1, 2, 3):
            self.jobs.step(now + day * 86400)
            self.jobs.step(now + day * 86400)
            self.assertEqual(len(received), day)
        self.assertEqual(removed, ['disconnect'])
        self.assertEqual(self.jobs.snapshot()['error'], 'nas_offline')
        restarted = Scheduler(self.state)
        restarted.step(now + 3 * 86400 + 300)
        self.assertEqual(removed, ['disconnect', next(iter(received))])
        self.assertIsNone(restarted.snapshot()['error'])
        self.assertEqual(len(restarted.record['issued']), 2)
        self.assertEqual(3, len(received))

    def test_weekly_and_daily_schedule(self):
        cfg = dict(frequency='weekly', clock='03:00', weekday=0)
        monday = datetime(2026, 12, 21, 3)
        self.assertEqual(most_recent_slot(cfg, monday.timestamp() - 1), monday - timedelta(days=7))
        self.assertEqual(most_recent_slot(cfg, monday.timestamp()), monday)
        cfg['frequency'] = 'daily'
        self.assertEqual(most_recent_slot(cfg, monday.timestamp() - 1), monday - timedelta(days=1))
