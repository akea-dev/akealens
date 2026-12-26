"""Network archive policy, media and recovery without requiring a live NAS."""

import hashlib
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
import test_admin_overview as fixture
from akealens.nas import NetworkArchive
from akealens.daily_export import Recording
from akealens.retention import run_local_retention
from akealens.timeline import safe_day_files
from akealens_storage.local import LocalStorage
from recording_validation import media_identity, Media
from timeline_index import store_duration, current_key
from timeline_metadata import receipt_path


class NetworkStorage(unittest.TestCase):
    def setUp(self):
        fixture.AdminOverview.setUp(self)
        self.nas = self.state['nas']
        self.settings = self.nas.settings
        object.__setattr__(self.settings, 'local_keep_days', 30)
        self.cfg = dict(
            mode='primary',
            days='90',
            host='nas.home',
            share='clips',
            user='test-nas',
            password='hidden-password',
            csrf_token='test',
        )
        self.data = b'0123456789'
        self.hash = hashlib.sha256(self.data).hexdigest()
        self.storage = LocalStorage(
            Path(self.settings.local_root) / str(self.admin_id) / f'camera-{self.cid}', 'Tapo'
        )
        self.index = self.nas.index(self.cid, self.admin_id)
        self.index.parent.mkdir(parents=True, exist_ok=True)
        self.op = self.enterContext(
            patch(
                'akealens.nas.operation',
                return_value=dict(dialect='2.1', encrypted=False, signed=True, free=10000000),
            )
        )

    def clip(self, age=0):
        day = (date.today() - timedelta(days=age)).isoformat()
        path = self.storage._folder(day) / f'Tapo {day} event 12-00-00.mp4'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.data)
        self.key = current_key(path)
        self.assertTrue(
            store_duration(self.index, path, self.key, Media(10, ()), None, media_identity(path.stat()))
        )
        self.nas.enqueue(path)
        self.url = f'/media/{self.cid}/{day}/{path.name}'
        return path

    def enable(self, **options):
        self.nas.configure(dict(self.cfg, **options), True)
        self.op.return_value = self.hash

    def test_release_marker(self):
        from akealens import __version__

        self.assertEqual(__version__, (Path(__file__).resolve().parents[1] / 'VERSION').read_text().strip())
        self.assertIn(__version__, self.admin.get('/settings/storage').get_data(as_text=True))

    def test_encryption_policy_survives_upgrade_and_reconnect(self):
        self.nas.configure(self.cfg, True)
        self.assertFalse(self.nas.config['require_encryption'])
        old = dict(self.nas.config)
        del old['require_encryption']
        self.nas.config = old
        self.assertTrue(self.nas.snapshot()['require_encryption'])
        self.nas.configure(dict(self.cfg, user='', password=''), True)
        self.assertTrue(self.op.call_args.args[0]['require_encryption'])
        self.assertTrue(NetworkArchive(self.state).config['require_encryption'])
        self.nas.configure(dict(self.cfg, encryption_control='1'), True)
        self.assertFalse(self.nas.config['require_encryption'])

    def test_forms_and_credentials(self):
        self.nas.start()
        self.assertIsNone(self.nas.worker)
        self.nas.running = False
        url = '/settings/storage/smb'
        self.assertEqual(self.viewer.post(url, data=self.cfg).status_code, 403)
        self.assertEqual(self.admin.post(url, data=dict(self.cfg, csrf_token='')).status_code, 400)
        self.op.assert_not_called()
        self.admin.post(url, data=dict(self.cfg, action='test'))
        self.assertFalse(self.nas.active)
        self.admin.post(url, data=self.cfg)
        self.assertTrue(self.nas.active)
        html = self.admin.get('/settings/storage').get_data(as_text=True)
        self.assertIn('nas.home', html)
        for key in ('password', 'user'):
            self.assertNotIn(self.cfg[key], html)
            self.assertNotIn(
                self.cfg[key], self.db._one("SELECT value FROM application_meta WHERE key='nas'")['value']
            )
        self.clip()
        with self.assertRaises(OSError):
            self.enable(host='other.home')
        for values in (
            dict(share='../x'),
            dict(folder='..'),
            dict(host='nas/x'),
            dict(host='other', password=''),
        ):
            with self.assertRaises(ValueError):
                self.enable(**values)

    def test_segment_finishes_while_archive_upload_fails(self):
        from camera_context import CameraContext
        from recording_buffer import MemoryBudget, SegmentSpool

        self.enable()
        clip = self.clip()
        ctx = CameraContext("camera-1", "offline", data_dir=self.settings.data_dir / "spool",
                            disk_min_free_gb=1)
        ctx.ensure_dirs()
        budget = MemoryBudget(self.settings, ctx.data_dir / "ram", lambda _: False)
        spool = SegmentSpool(ctx, budget)
        self.addCleanup(spool.close)
        name = "20260101_000000Z.mp4"

        def chunks():
            yield b"first"
            self.op.side_effect = OSError("nas_offline")
            self.assertFalse(self.nas.step())
            yield b"last"

        spool.receive(name, chunks())
        self.assertEqual(self.nas.row(clip)["attempts"], 1)
        self.assertEqual(clip.read_bytes(), self.data)
        self.assertEqual(spool.completed, 1)
        self.assertEqual((ctx.buffer_dir / name).read_bytes(), b"firstlast")

    def test_outage_restart_guard_and_verification(self):
        self.enable()
        path = self.clip(40)
        self.op.side_effect = OSError('nas_offline')
        self.assertFalse(self.nas.step())
        self.assertFalse(self.nas.step())
        self.assertEqual(self.nas.row(path)['attempts'], 1)
        run_local_retention(
            self.settings, self.db, self.state['vault'], self.state['resolver'], datetime.now()
        )
        self.assertTrue(path.exists())
        self.op.side_effect = None
        resumed = NetworkArchive(self.state)
        self.db._run('UPDATE nas_jobs SET retry=0')
        self.assertTrue(resumed.step())
        self.assertFalse(path.exists())
        self.assertEqual(current_key(path), self.key)
        self.assertEqual(resumed.row(path)['status'], 'remote')
        self.assertEqual(safe_day_files(self.storage, path.parent.name[5:]), [path])

    def test_primary_range_offline_and_export(self):
        self.enable()
        # The fixture records at noon. Today's noon can still be in the future.
        path = self.clip(age=1)
        self.assertTrue(self.nas.step())
        self.assertFalse(path.exists())
        self.assertEqual(self.admin.head(self.url).content_length, 10)
        self.assertEqual(self.admin.get(self.url, headers={'Range': 'bytes=10-'}).status_code, 416)
        self.db.add_camera(0, 'Other', '192.168.1.98', 554, 2020, 'stream1', 'u', 'p')
        self.db.update_camera_permissions({(self.viewer_id, self.cid): False})
        with patch('akealens.nas.download', side_effect=OSError):
            self.assertEqual(self.viewer.get(self.url).status_code, 404)
            self.assertEqual(self.admin.get(self.url).status_code, 503)

        def get(cfg, key, size, start, length):
            yield self.data[start : start + length]

        with patch('akealens.nas.download', get):
            with self.admin.get(self.url, headers={'Range': 'bytes=2-5'}) as result:
                self.assertEqual(result.status_code, 206)
                self.assertEqual(result.data, b'2345')
                self.assertEqual(result.headers['Content-Range'], 'bytes 2-5/10')
            target = self.root / 'copy.mp4'
            result = self.state['exports'].prepare(
                Recording.select(path), target, path.parent.name[5:], self.index, lambda: None
            )
            self.assertEqual(result[1], media_identity(target.stat()))
            self.assertEqual(target.read_bytes(), self.data)
        self.nas.configure(dict(mode='local'), True)
        self.assertFalse(self.nas.step())
        self.assertTrue(receipt_path(path).exists())

    def test_backup_local_preferred_and_expiry(self):
        self.enable(mode='backup', days='15')
        path = self.clip(20)
        self.assertTrue(self.nas.step())
        self.assertTrue(path.exists())
        with self.admin.get(self.url) as response:
            self.assertEqual(response.data, self.data)
        self.assertTrue(self.nas.step())
        self.assertFalse(receipt_path(path).exists())
        self.assertTrue(path.exists())
        self.assertFalse(self.nas.step())
        object.__setattr__(self.settings, 'local_keep_days', 10)
        self.assertTrue(self.nas.step())
        self.assertFalse(path.exists())

    def test_pressure_cannot_evict_a_last_copy_after_short_backup_retention(self):
        self.enable(mode='backup', days='15', overflow='on')
        object.__setattr__(self.settings, 'disk_min_free_gb', 10**6)
        path = self.clip(20)
        self.assertTrue(self.nas.step())
        self.assertTrue(self.nas.step())
        self.assertTrue(self.nas.pressure)
        self.assertFalse(self.nas.step())
        self.assertEqual(path.read_bytes(), self.data)
        self.assertEqual(self.nas.row(path)['status'], 'expired')
        self.op.return_value = dict(dialect='3.1.1', encrypted=True, signed=False, free=1000000)
        self.enable(mode='backup', days='90')
        self.assertEqual(self.nas.row(path)['status'], 'waiting')

    def test_archive_overflow_and_expiry(self):
        self.enable(mode='archive', overflow='on')
        path = self.clip(10)
        self.assertFalse(self.nas.step())
        object.__setattr__(self.settings, 'disk_min_free_gb', 10**6)
        self.assertTrue(self.nas.step())
        self.assertFalse(path.exists())
        self.assertTrue(self.nas.pressure)
        older = self.clip(95)
        self.assertTrue(self.nas.step())
        self.assertTrue(self.nas.step())
        self.assertFalse(receipt_path(older).exists())
        self.assertIsNone(self.nas.row(older))

    def test_purge_race_and_changed_source(self):
        self.enable()
        path = self.clip()

        def during(*args, **kwargs):
            self.nas.purge(path)
            path.unlink()
            return self.hash

        self.op.side_effect = during
        self.assertTrue(self.nas.step())
        self.assertFalse(receipt_path(path).exists())
        self.op.side_effect = None
        self.assertTrue(self.nas.step())
        self.assertIsNone(self.nas.row(path))
        path = self.clip(1)
        path.write_bytes(b'new recording')
        self.assertFalse(self.nas.step())
        self.assertTrue(path.exists())

    def test_mobile_network_form(self):
        import os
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
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox']
            )
            try:
                page = browser.new_page(viewport={'width': 360, 'height': 780})
                page.context.add_cookies(
                    [dict(name='session', value=self.admin.get_cookie('session').value, url=origin)]
                )
                page.goto(origin + '/settings/storage')
                form = page.locator('#nas-form')
                expect(form.locator('[name=host]')).to_be_hidden()
                form.locator('select').select_option('backup')
                expect(form.locator('[name=overflow]')).to_be_visible()
                for key in ('host', 'share', 'user', 'password'):
                    form.locator(f'[name={key}]').fill(self.cfg[key])
                form.locator('button[value=test]').click()
                expect(form.locator('output')).to_contain_text('SMB 2.1 · Signed but unencrypted')
                self.assertFalse(self.nas.active)
                form.locator('button[value=save]').click()
                expect(form.locator('[name=password]')).to_have_value('')
                self.assertEqual(self.nas.config['mode'], 'backup')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 360)
                form.locator('select').select_option('primary')
                expect(form.locator('[name=overflow]')).to_be_hidden()
                form.locator('select').select_option('local')
                form.locator('button[value=save]').click()
                expect(form.locator('[name=host]')).to_be_hidden()
                self.assertFalse(self.nas.active)
            finally:
                browser.close()
