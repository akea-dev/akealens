"""Network archive policy, media and recovery without requiring a live NAS."""

import hashlib
import sqlite3
import unittest
from contextlib import closing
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

    def clip(self, age=0, media=None):
        day = (date.today() - timedelta(days=age)).isoformat()
        path = self.storage._folder(day) / f'Tapo {day} event 12-00-00.mp4'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.data)
        self.key = current_key(path)
        self.assertTrue(
            store_duration(self.index, path, self.key, media or Media(10, ()), None, media_identity(path.stat()))
        )
        self.nas.enqueue(path)
        self.url = f'/media/{self.cid}/{day}/{path.name}'
        return path

    def enable(self, **options):
        self.nas.configure(dict(self.cfg, **options), True)
        self.op.return_value = self.hash

    def test_paused_camera_cleanup_stays_local(self):
        from akealens import backup
        from akealens.cameras import remove_camera_files
        self.enable(mode='backup')
        path = self.clip()
        self.assertTrue(self.nas.step())
        obj = self.nas.row(path)['object']
        self.enable(mode='local')
        other = self.root / 'untouched.mp4'
        other.write_bytes(self.data)
        remove_camera_files(self.settings, self.db, self.db.camera_by_id(self.cid), None, self.admin_id)
        self.assertEqual(self.nas.row(path)['status'], 'delete')
        archive = self.root / 'clean'
        backup.create_backup(self.settings, archive, 'test')
        restored = self.restore_backup(archive)
        self.assertIsNone(restored.row(path))
        self.assertFalse(restored.step())
        self.enable(mode='backup')
        self.assertTrue(self.nas.step())
        self.op.assert_called_with(self.nas.credentials(self.nas.config), 'remove', key=obj)
        self.assertIsNone(self.nas.row(path))
        self.assertEqual(other.read_bytes(), self.data)

    def test_restored_inode_requires_full_local_and_remote_match(self):
        import os
        import shutil
        from akealens import backup
        self.enable(mode='backup')
        path, other = self.clip(), self.clip(1)
        self.assertTrue(self.nas.step())
        self.assertTrue(self.nas.step())
        original = self.nas.row(path)
        archive = self.root / 'config'
        backup.create_backup(self.settings, archive, 'test')
        dst = self.restore_backup(archive)
        replacement = path.with_suffix('.tmp')
        shutil.copy2(path, replacement)
        replacement.replace(path)
        modified = path.stat().st_mtime_ns
        self.assertNotEqual(path.stat().st_ino, self.original_inode(original))
        path.write_bytes(self.data[:-1] + b'!')
        os.utime(path, ns=(modified, modified))
        with self.assertRaisesRegex(OSError, 'nas_invalid'):
            dst.reader(path)
        self.assertEqual(dst.row(path), original)
        self.assertTrue(path.exists())
        path.write_bytes(self.data)
        os.utime(path, ns=(modified, modified))
        with patch('akealens.nas.operation', side_effect=OSError('nas_invalid')):
            with self.assertRaisesRegex(OSError, 'nas_invalid'):
                dst.reader(path)
        self.assertEqual(dst.row(path), original)
        with patch('akealens.nas.download', return_value=(block for block in [self.data])):
            dst.stage(path, self.root/'restaged', lambda: 0)
        self.assertEqual((self.root/'restaged').read_bytes(), self.data)
        self.assertEqual(self.original_inode(dst.row(path)), path.stat().st_ino)
        backup.create_backup(dst.settings, self.root/'next', '')
        self.assertEqual(other.read_bytes(), self.data)
        # The normal timeline scan validates local media on the new filesystem.
        for clip in (path, other):
            index = dst.index(self.cid, self.admin_id)
            index.parent.mkdir(exist_ok=True, parents=True)
            self.assertTrue(store_duration(index, clip, current_key(clip), Media(10, ()),
                                           None, media_identity(clip.stat())))
        dst.configure(self.cfg, True)
        for _ in range(2):
            self.assertTrue(dst.step())
        self.assertFalse(path.exists())
        self.assertEqual(dst.row(path)['status'], 'remote')

    @staticmethod
    def original_inode(row):
        import json
        return json.loads(row['identity'])[1]

    def test_connection_refusal_is_offline_and_pauses_all_uploads(self):
        from akealens import smb_io
        self.enable(mode='backup')
        first, second = self.clip(1), self.clip()
        cfg = dict(self.cfg, host='192.168.1.2')
        with patch('socket.create_connection', side_effect=ConnectionRefusedError()):
            with self.assertRaises(ConnectionError):
                smb_io.execute(cfg, 'upload')
        with self.assertRaises(ValueError):
            smb_io.execute(dict(cfg, host='127.0.0.1'), 'upload')
        with self.assertRaises(PermissionError):
            smb_io.execute(dict(cfg, user=''), 'upload')
        self.op.side_effect = OSError('nas_offline')
        with patch('akealens.nas.time.time', return_value=100):
            self.assertFalse(self.nas.step())
        self.assertEqual(self.nas.backoff, 130)
        self.assertEqual(self.nas.row(first)['retry'], 115)
        self.assertEqual(self.nas.row(second)['attempts'], 0)
        self.assertEqual(first.read_bytes(), second.read_bytes())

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
        self.admin.post(url, data=dict(self.cfg, action='save', confirm='1',
                                       revision=self.nas.snapshot()['revision']))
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
        budget = MemoryBudget(self.settings, ctx.data_dir / "ram", lambda _: False, constraints=lambda: ())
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
        self.assertEqual(spool.reason, "memory_unknown")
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
        self.db.save_role('user', 'user', {f'local.{self.cid}': []})
        with patch('akealens.nas.download', side_effect=OSError):
            self.assertEqual(self.viewer.get(self.url).status_code, 404)
            self.assertEqual(self.admin.get(self.url).status_code, 503)

        def get(cfg, key, size, start, length, *, check=None):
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

    def reopen(self):
        self.db.close()
        self.db = fixture.Database(self.db.path)
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.nas = NetworkArchive(dict(self.state, db=self.db))

    def test_expiry_writer_lock_restart_and_backup_restore(self):
        from akealens import backup

        object.__setattr__(self.settings, 'disk_min_free_gb', 0)
        self.enable()
        old, keep = self.clip(40), self.clip(1)
        self.assertTrue(self.nas.step())
        self.assertTrue(self.nas.step())
        retained = self.nas.row(keep)
        proof = receipt_path(keep).read_bytes()
        backup.create_backup(self.settings, self.root / 'before', '')
        self.enable(days=30)
        self.op.reset_mock()
        with closing(sqlite3.connect(self.index)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            self.assertFalse(self.nas.step())
            self.assertEqual(self.nas.row(old)['attempts'], 1)
            self.assertTrue(receipt_path(old).is_file())
            self.op.assert_not_called()
        self.reopen()
        with patch('akealens.nas.time.time', return_value=self.nas.row(old)['retry'] + 1):
            self.assertTrue(self.nas.step())
        self.reopen()
        self.assertFalse(self.nas.step())
        self.assertIsNone(self.nas.row(old))
        self.assertFalse(receipt_path(old).exists())
        with closing(sqlite3.connect(self.index)) as cache:
            self.assertEqual(cache.execute('SELECT key FROM durations').fetchall(), [(current_key(keep),)])
        self.assertEqual(self.nas.row(keep), retained)
        self.assertEqual(receipt_path(keep).read_bytes(), proof)

        archive = self.root / 'after'
        backup.create_backup(self.settings, archive, 'test')
        nas = self.restore_backup(archive)
        self.assertIsNone(nas.row(old))
        self.assertEqual(nas.row(keep), retained)
        with patch('akealens.nas.download', return_value=(b for b in [self.data])) as read:
            nas.stage(keep, self.root / 'staged.mp4', lambda: 0)
            self.assertEqual(read.call_args.args[1], retained['object'])
        self.assertEqual((self.root / 'staged.mp4').read_bytes(), self.data)

    def restore_backup(self, archive):
        from akealens import backup, backup_restore
        from akealens.runtime_settings import RuntimeSettings
        from akealens.startup import installation_keys

        raw = fixture.Settings(data_dir=self.root / 'restored', storage_local_root=self.settings.local_root,
                               disk_min_free_gb=0)
        dst = RuntimeSettings(installation_keys(raw), {})
        with closing(fixture.Database(dst.data_dir / 'tapo.db')) as db:
            db.migrate()
        token = '1' * 32
        with archive.open('rb') as src:
            backup.validate_backup(dst, src, 'test', token)
        backup.queue_restore(dst, token)
        backup_restore.finish_shutdown(dst, True)
        backup_restore.begin_startup(raw)
        self.assertTrue(backup.review_required(raw))
        backup_restore.commit_startup(raw)
        dst = RuntimeSettings(installation_keys(raw), {})
        backup.finish_review(dst)
        db = self.enterContext(closing(fixture.Database(dst.data_dir / 'tapo.db')))
        return NetworkArchive(dict(self.state, db=db, settings=dst, vault=fixture.Vault(dst.encryption_key)))

    def test_backup_expiry_after_restore_without_local_media(self):
        from akealens import backup

        object.__setattr__(self.settings, 'disk_min_free_gb', 0)
        self.enable(mode='backup', days=60)
        path = self.clip(20)
        self.assertTrue(self.nas.step())
        archive = self.root / 'snapshot'
        backup.create_backup(self.settings, archive, 'test')
        self.storage.root.rename(self.root / 'originals')
        nas = self.restore_backup(archive)
        object.__setattr__(nas.settings, 'local_keep_days', 30)
        self.op.return_value = dict(dialect='3.1.1', encrypted=True)
        nas.configure(dict(self.cfg, mode='backup', days=15), True)
        self.op.reset_mock()
        self.assertFalse(path.exists())
        self.assertTrue(receipt_path(path).is_file())
        self.assertFalse(nas.step())
        self.op.assert_not_called()
        self.assertEqual(nas.row(path)['status'], 'copy')
        with patch('akealens.nas.download', return_value=(block for block in [self.data])):
            nas.stage(path, self.root / 'readback.mp4', lambda: 0)
        self.assertEqual((self.root / 'readback.mp4').read_bytes(), self.data)
        backup.create_backup(nas.settings, self.root / 'recovered', 'test')

    def test_backup_expiry_requires_matching_local_original(self):
        import os
        from akealens import backup

        object.__setattr__(self.settings, 'disk_min_free_gb', 0)
        self.enable(mode='backup', days=60)
        path, other = self.clip(20), self.clip(1)
        self.assertTrue(self.nas.step())
        self.assertTrue(self.nas.step())
        job, retained = self.nas.row(path), self.nas.row(other)
        proof = receipt_path(path).read_bytes()
        self.enable(mode='backup', days=15)
        self.op.reset_mock()
        info = path.stat()

        def retry():
            self.reopen()
            if not self.nas.row(path)['retry']:
                return self.nas.step()
            with patch('akealens.nas.time.time', return_value=self.nas.row(path)['retry'] + 1):
                return self.nas.step()

        def protected(expected=proof):
            self.assertFalse(retry())
            self.op.assert_not_called()
            self.assertEqual(receipt_path(path).read_bytes(), expected)
            self.assertEqual(self.nas.row(path)['status'], 'copy')
            self.assertEqual(self.nas.row(path)['object'], job['object'])
            self.assertEqual(self.nas.row(path)['error'], 'nas_invalid')
            self.assertEqual(self.nas.row(other), retained)

        original = path.rename(self.root / 'offline.mp4')
        protected()
        backup.create_backup(self.settings, self.root / 'deferred', 'test')
        path.write_bytes(self.data)
        protected()  # Different inode at the same path.
        path.unlink()
        original.rename(path)
        path.write_bytes(self.data[::-1])
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(media_identity(path.stat()), media_identity(info))
        protected()  # Matching size and timestamp, changed bytes.
        path.write_bytes(self.data)
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        other_proof = receipt_path(other).read_bytes()
        receipt_path(path).write_bytes(other_proof)
        protected(other_proof)  # Conflicting receipt, intact original.
        receipt_path(path).write_bytes(proof)
        self.assertTrue(retry())
        self.op.assert_called_once()
        self.assertEqual((self.op.call_args.args[1], self.op.call_args.kwargs['key']), ('remove', job['object']))
        self.assertEqual(path.read_bytes(), self.data)
        self.assertFalse(receipt_path(path).exists())
        self.assertEqual(self.nas.row(path)['status'], 'expired')
        self.assertFalse(self.nas.step())
        self.assertEqual(self.nas.row(other), retained)
        self.assertEqual(other.read_bytes(), self.data)
        backup.create_backup(self.settings, self.root / 'complete', 'test')

    def test_pressure_cannot_reclassify_a_missing_backup_original(self):
        self.enable(mode='backup', days=15, overflow='on')
        path = self.clip(10)
        self.assertTrue(self.nas.step())
        proof = receipt_path(path).read_bytes()
        path.unlink()
        self.op.reset_mock()
        object.__setattr__(self.settings, 'disk_min_free_gb', 10**6)
        self.assertFalse(self.nas.step())
        self.assertTrue(self.nas.pressure)
        self.op.assert_not_called()
        self.assertEqual(self.nas.row(path)['status'], 'copy')
        self.assertEqual(receipt_path(path).read_bytes(), proof)

    def test_local_rotation_and_late_upload_during_backup_expiry(self):
        from concurrent.futures import ThreadPoolExecutor

        self.enable(mode='backup', days=15, overflow='on')
        path = self.clip(20)
        self.assertTrue(self.nas.step())
        original = self.nas.row(path)
        object.__setattr__(self.settings, 'disk_min_free_gb', 10**6)

        def compete():
            with self.nas.lock:
                state = run_local_retention(self.settings, self.db, self.state['vault'],
                                            self.state['resolver'], datetime.now(), lambda volume: 0)
                self.assertTrue(state['disk_low'])
            self.nas.upload(self.nas.config, original)
            self.assertEqual(self.nas.row(path), original)
            self.assertEqual(path.read_bytes(), self.data)

        def operation(cfg, op, **args):
            self.assertEqual(op, 'remove')
            self.assertTrue(self.nas.deleting)
            pool.submit(compete).result(timeout=5)
            return True

        self.op.side_effect = operation
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertTrue(self.nas.step())
        self.assertEqual(self.nas.row(path)['status'], 'expired')
        self.assertFalse(self.nas.deleting)
        self.assertEqual(path.read_bytes(), self.data)

    def test_interrupted_expiry_after_receipt_unlink(self):
        # RC1 could leave exactly this state when index cleanup failed.
        self.enable()
        path = self.clip(95)
        self.assertTrue(self.nas.step())
        original = self.nas.row(path)
        execute = self.db._run

        def interrupt(sql, args=()):
            if sql.startswith('DELETE FROM nas_jobs'):
                raise SystemExit
            return execute(sql, args)

        with patch.object(self.db, '_run', side_effect=interrupt), self.assertRaises(SystemExit):
            self.nas.step()
        self.assertFalse(receipt_path(path).exists())
        self.reopen()
        self.assertEqual(self.nas.row(path), original)
        self.op.reset_mock()
        self.op.return_value = True
        self.assertTrue(self.nas.step())
        self.assertEqual(self.op.call_args.args[1], 'missing')
        self.assertEqual(self.op.call_args.kwargs['key'], original['object'])
        self.reopen()
        self.assertFalse(self.nas.step())
        self.assertIsNone(self.nas.row(path))

    def test_rc1_stale_job_does_not_block_backups_on_second_index_lock(self):
        from akealens.backup import create_backup

        object.__setattr__(self.settings, 'disk_min_free_gb', 0)
        self.enable()
        path = self.clip(95)
        self.assertTrue(self.nas.step())
        receipt_path(path).unlink()
        self.reopen()
        self.op.return_value = True
        with closing(sqlite3.connect(self.index)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            with self.assertLogs('akealens.storage', 'WARNING'):
                self.assertTrue(self.nas.step())
        self.assertIsNone(self.nas.row(path))
        create_backup(self.settings, self.root / 'after', '')

    def test_outage_and_new_writer_during_expiry_leave_a_retryable_receipt(self):
        self.enable(mode='archive')
        path = self.clip(95)
        self.assertTrue(self.nas.step())
        proof = receipt_path(path).read_bytes()
        self.op.side_effect = OSError('nas_offline')
        self.assertFalse(self.nas.step())
        with closing(sqlite3.connect(self.index)) as writer:
            self.assertEqual(writer.execute('SELECT key FROM durations').fetchall(), [(current_key(path),)])

            def remove(cfg, op, **kwargs):
                self.assertEqual(op, 'remove')
                writer.execute('BEGIN IMMEDIATE')
                return True

            self.op.side_effect = remove
            with patch('akealens.nas.time.time', return_value=self.nas.row(path)['retry'] + 1):
                self.assertFalse(self.nas.step())
            self.assertEqual(receipt_path(path).read_bytes(), proof)
            self.assertEqual(self.nas.row(path)['attempts'], 2)
        self.reopen()
        self.op.side_effect = None
        with patch('akealens.nas.time.time', return_value=self.nas.row(path)['retry'] + 1):
            self.assertTrue(self.nas.step())
        self.assertIsNone(self.nas.row(path))
        self.assertFalse(receipt_path(path).exists())

    def test_missing_proof_cannot_authorize_removal(self):
        self.enable()
        path = self.clip(95)
        self.assertTrue(self.nas.step())
        receipt_path(path).unlink()
        self.op.reset_mock()
        self.op.return_value = False
        self.assertFalse(self.nas.step())
        self.op.assert_called_once()
        self.assertEqual(self.op.call_args.args[1], 'missing')
        self.assertEqual(self.nas.row(path)['status'], 'remote')
        self.op.reset_mock()
        receipt_path(path).write_bytes(b'broken')
        with patch('akealens.nas.time.time', return_value=self.nas.row(path)['retry'] + 1):
            self.assertFalse(self.nas.step())
        self.op.assert_not_called()
        self.assertEqual(receipt_path(path).read_bytes(), b'broken')
        self.assertEqual(self.nas.row(path)['status'], 'remote')

    def test_missing_retained_backup_original_is_not_completed_expiry(self):
        self.enable(mode='backup', days=15)
        path = self.clip(20)
        self.assertTrue(self.nas.step())
        path.unlink()
        receipt_path(path).unlink()
        self.op.reset_mock()
        self.op.return_value = True
        self.assertFalse(self.nas.step())
        self.op.assert_not_called()
        self.assertEqual(self.nas.row(path)['status'], 'copy')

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

    def test_pressure_outage_preserves_backlog_and_recovers_after_journal_reopen(self):
        import time
        from types import SimpleNamespace

        self.enable(mode='backup', overflow='on', require_encryption='1')
        path = self.clip(age=1)
        remote = self.root / 'simulated-share'
        partial = remote.with_suffix('.part')

        def upload(cfg, op, *, source, **job):
            self.assertEqual(op, 'upload')
            self.assertTrue(cfg['require_encryption'])
            self.assertEqual(cfg['password'], self.cfg['password'])
            data = Path(source).read_bytes()
            if not partial.exists():
                partial.write_bytes(data[:3])
                raise OSError('nas_offline')
            partial.write_bytes(data)
            partial.replace(remote)
            return hashlib.sha256(remote.read_bytes()).hexdigest()

        self.op.side_effect = upload
        reserve = max(1, self.settings.disk_min_free_gb) * 1024**3
        with patch('akealens.nas.shutil.disk_usage', return_value=SimpleNamespace(free=reserve-1)):
            now = time.time()
            self.assertFalse(self.nas.step())
            job = self.nas.row(path)
            self.assertEqual((job['attempts'], job['error']), (1, 'nas_offline'))
            self.assertGreaterEqual(job['retry'], now + 15)
            self.assertGreaterEqual(self.nas.backoff, now + 30)
            self.assertTrue(self.nas.pressure)
            self.assertEqual(partial.read_bytes(), self.data[:3])
            self.assertEqual(path.read_bytes(), self.data)
            self.assertFalse(receipt_path(path).exists())
            db = fixture.Database(self.db.path)
            self.addCleanup(db.close)
            db.migrate()
            resumed = NetworkArchive(dict(self.state, db=db))
            self.assertEqual(resumed.config['secret'], self.nas.config['secret'])
            self.assertTrue(resumed.config['require_encryption'])
            snapshot = resumed.snapshot()
            self.assertEqual((snapshot['pending'], snapshot['failed'], snapshot['oldest']),
                             (1, 1, path.parent.name[5:]))
            self.assertFalse(resumed.step())
            self.assertEqual(resumed.row(path)['attempts'], 1)
            with patch('akealens.nas.time.time', return_value=self.nas.backoff + 1):
                self.assertTrue(resumed.step())
            self.assertEqual(remote.read_bytes(), self.data)
            self.assertFalse(path.exists())
            self.assertEqual(resumed.row(path)['checksum'], self.hash)
            self.assertEqual(resumed.snapshot()['pending'], 0)
            self.assertIsNone(resumed.snapshot()['oldest'])

    def test_interrupted_or_corrupt_remote_range_fails_before_publication_then_recovers(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from akealens.export_range import source_ranges
        from recording_fixture import recording_segments
        from recording_validation import validated_media

        source, _ = recording_segments(self.root / 'fixture', duration=4, audio=True)
        self.data = source.read_bytes()
        self.hash = hashlib.sha256(self.data).hexdigest()
        self.enable()
        media = validated_media(source, None)
        path = self.clip(age=1, media=media)
        self.assertTrue(self.nas.step())
        start = source_ranges(path, media.seconds, self.settings.legacy_pre_seconds, None)[0][0]
        clip = replace(Recording.select(path), requested=(start, start + media.seconds))
        manager = self.state['exports']
        work = self.root / 'output'

        def run(mode, error=None):
            def read(*args, **kwargs):
                yield self.data[:4]
                if mode == 'offline':
                    raise OSError('nas_offline')
                yield self.data[4:] if mode != 'corrupt' else bytes(len(self.data)-4)

            work.mkdir()
            manager.jobs['test'] = dict(status='running', progress={})
            with patch('akealens.nas.download', read):
                manager.run('test', [clip], work, self.index)
            job = manager.jobs['test']
            if error:
                self.assertEqual((job['status'], job['error']), ('error', error))
                self.assertFalse(work.exists())
            return job

        run('offline', 'nas_offline')
        run('corrupt', 'nas_invalid')
        free = manager.reserve_bytes() + 4
        with patch('akealens.nas.shutil.disk_usage', return_value=SimpleNamespace(free=free)):
            run('low-space', 'export_staging')
        receipt = receipt_path(path)
        proof = receipt.read_bytes()
        receipt.unlink()
        run('missing', 'recording_export_changed')
        receipt.write_bytes(proof)
        job = run('recovered')
        self.assertEqual(job['status'], 'ready', job)
        self.assertEqual((job['skipped'], job['coverage']['missing']), (0, 0))
        self.assertAlmostEqual(validated_media(work / 'day.mp4', None).seconds, media.seconds, delta=.1)

    def test_disconnect_and_revocation_release_stalled_smb_reads(self):
        import sys
        import time
        from threading import Event

        self.enable()
        path = self.clip(age=1)
        self.assertTrue(self.nas.step())
        slow = [sys.executable, '-c',
                'import sys,time; sys.stdin.read(); sys.stdout.buffer.write(b"012"); '
                'sys.stdout.flush(); time.sleep(10)']
        manager = self.state['exports']
        disconnected = Event()
        with patch('akealens.nas.CHILD', slow):
            env = {'waitress.client_disconnected': disconnected.is_set}
            with self.admin.get(self.url, environ_overrides=env) as reply:
                self.assertEqual(reply.content_length, len(self.data))
                chunks = iter(reply.response)
                self.assertEqual(next(chunks), self.data[:3])
                disconnected.set()
                start = time.monotonic()
                self.assertEqual(list(chunks), [])
                self.assertLess(time.monotonic() - start, 3)
            self.assertFalse(self.db._media_access)
            jid = manager.start((self.admin_id, 'fixture'), self.cid, 'test', [Recording.select(path)], self.index)
            work = manager.root / jid
            target = work / 'clip-00001.mp4'
            until = time.monotonic() + 3
            while not target.exists() and time.monotonic() < until:
                time.sleep(.02)
            self.assertTrue(target.exists())
            manager.invalidate(camera_id=self.cid)
            until = time.monotonic() + 3
            while work.exists() and time.monotonic() < until:
                time.sleep(.02)
            self.assertFalse(work.exists())
            self.assertNotIn(jid, manager.jobs)
            self.assertEqual(self.nas.row(path)['checksum'], self.hash)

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
                page.goto(origin + '/settings/storage?tab=settings')
                form = page.locator('#nas-form')
                expect(form.locator('[name=host]')).to_be_hidden()
                option = form.locator('[name=overflow]')
                help_text = form.locator('[data-help-key=nas_overflow]')
                for lang in (*[code for code in fixture.LANGUAGES if code != 'en'], 'en'):
                    self.db.save_preferences(self.admin_id, language=lang)
                    page.reload()
                    catalog = fixture.CATALOGS[lang]
                    expect(option).to_be_hidden()
                    for mode in ('backup', 'archive', 'primary', 'local', 'backup'):
                        form.locator('select').select_option(mode)
                        if mode in ('primary', 'local'):
                            expect(option).to_be_hidden()
                            expect(help_text).to_be_hidden()
                            continue
                        label = catalog['nas_overflow_' + mode]
                        expect(form.get_by_role('checkbox', name=label, exact=True)).to_be_visible()
                        self.assertNotIn(catalog['nas_overflow_' + mode + '_help'], form.inner_text())
                        help_text.click()
                        expect(page.locator('#setting-help-text')).to_have_text(catalog['nas_overflow_' + mode + '_help'])
                        expect(page.locator('#setting-help-title')).to_have_text(label)
                        page.keyboard.press('Escape')
                        if mode == 'backup' and not option.is_checked():
                            option.check()
                        expect(option).to_be_checked()
                        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 360)
                for key in ('host', 'share', 'user', 'password'):
                    form.locator(f'[name={key}]').fill(self.cfg[key])
                form.locator('button[value=test]').click()
                expect(form.locator('output')).to_contain_text('SMB 2.1 · Signed but unencrypted')
                self.assertFalse(self.nas.active)
                expect(form.locator('[name=confirm]')).to_be_visible()
                form.locator('[name=confirm]').check()
                form.locator('button[value=save]').click()
                expect(form.locator('[name=password]')).to_have_value('')
                self.assertEqual(self.nas.config['mode'], 'backup')
                self.assertTrue(self.nas.config['overflow'])
                expect(option).to_be_checked()
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 360)
                form.locator('select').select_option('primary')
                expect(form.locator('[name=overflow]')).to_be_hidden()
                form.locator('select').select_option('local')
                form.locator('button[value=save]').click()
                expect(form.locator('[name=host]')).to_be_hidden()
                self.assertFalse(self.nas.active)
            finally:
                browser.close()
