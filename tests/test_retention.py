"""Retention fault injection on real temporary archives."""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens import retention as r
from akealens_storage.local import LocalStorage, sidecar_name
from timeline_metadata import file_key, metadata_path
from timeline_index import connect_index
from contextlib import closing


class Rotation(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = LocalStorage(root / 'videos/0/camera-1', 'Tapo')
        self.index = root / 'users/0/camera-1/timeline-index.sqlite3'
        self.index.parent.mkdir(parents=True)
        self.db = Mock()
        self.mark = self.enterContext(patch.object(r, 'mark_removal'))
        self.enterContext(patch.object(r, 'local_storages', return_value=[self.store]))
        folder = self.store._folder('2026-12-01')
        folder.mkdir(parents=True)
        self.old, self.new = [folder / f'Tapo 2026-12-01 event 0{i}-00-00.mp4' for i in (1, 2)]
        for path in (self.old, self.new):
            path.write_bytes(bytes(1024))
        self.settings = SimpleNamespace(local_root=root, data_dir=root, local_keep_days=0,
                                        local_quota_gb=1500/r.GB, disk_min_free_gb=0)

    def rotate(self, free=None):
        return r.run_local_retention(self.settings, self.db, None, None, datetime(2026,12,2),
                                     free_bytes=free)

    def test_preview_detects_concurrent_publication(self):
        steps = []
        def visit():
            steps.append(1)
            if len(steps)==2:
                folder = self.old.parent
                (folder/'new.mp4').touch()
                import os
                os.utime(folder,(10,10))
        with self.assertRaises(OSError):
            self.store.inventory(visit=visit)
        self.assertTrue(self.old.exists() and self.new.exists())

    def test_read_only_estimate_matches_cleanup(self):
        from akealens.impact import estimate
        meta = metadata_path(self.old)
        meta.write_bytes(b' ' * 128)
        self.old.with_suffix('.part').write_bytes(bytes(4096))
        state = dict(settings=self.settings, db=self.db, vault=None, resolver=None)
        old = dict(local_keep_days=0, local_quota_gb=0, disk_min_free_gb=0)
        with patch('akealens.impact.local_storages',return_value=[self.store]):
            preview = estimate(state, old, vars(self.settings))
            self.assertEqual(preview['additional'],1152)
            self.assertEqual(preview['risk']['count'],1)
            self.assertTrue(self.old.exists() and meta.exists())
            self.mark.assert_not_called()
            with patch('akealens.impact._free_bytes',return_value=None):
                self.assertTrue(estimate(state,old,old)['incomplete'])
        self.assertEqual(self.rotate()['shared']['used'],preview['used']-preview['additional'])
        self.assertFalse(self.old.exists())
        self.assertTrue(self.new.exists())

    def test_previews(self):
        key = file_key(self.old)
        others = {key+'0|1', file_key(self.new)+'|0', 'other-camera|0'}
        with closing(connect_index(self.index)) as db, db:
            db.executemany('INSERT INTO previews VALUES (?, ?, 0)',
                           [(k, b'jpeg') for k in others | {key+'|0',key+'|20'}])
            db.execute('INSERT INTO durations VALUES (?, 10, 0)', (key,))
        self.rotate()
        self.assertFalse(self.old.exists())
        with closing(connect_index(self.index)) as db:
            self.assertEqual({row[0] for row in db.execute('SELECT key FROM previews')}, others)
            self.assertEqual(db.execute('SELECT count(*) FROM durations').fetchone()[0],0)

    def test_locked_preview_cache(self):
        with closing(connect_index(self.index)) as db:
            db.execute('BEGIN EXCLUSIVE')
            self.rotate()
            self.assertFalse(self.old.exists())
            self.assertTrue(self.new.exists())

    def test_normal(self):
        self.assertEqual(self.rotate()['shared']['used'], 1024)
        self.assertFalse(self.old.exists())
        self.assertTrue(self.new.exists())

    def test_quiet_boundary_and_active_nas_skip_ordering(self):
        self.settings.local_keep_days = 1  # Exact cutoff day is retained.
        self.settings.local_quota_gb = 2048/r.GB
        self.settings.disk_min_free_gb = 1
        self.old.with_suffix('.part').write_bytes(bytes(1024))
        with patch.object(r, 'recording_order', side_effect=AssertionError('unexpected sort')):
            state = self.rotate(lambda _: r.GB)['shared']
            self.assertEqual((state['used'], state['unresolved'], state['trimmed']), (3072, 1024, 0))
            self.db.nas = Mock(active=True)
            self.settings.local_quota_gb = 1/r.GB
            self.assertTrue(self.rotate(lambda _: 0)['disk_low'])
            self.assertEqual(self.db.nas.used, 2048)
            self.db.nas.wake.set.assert_called_once_with()
        self.assertTrue(self.old.exists() and self.new.exists())

    def test_shared_age_quota_and_reserve_with_mov(self):
        other = LocalStorage(self.store.root.parent/'camera-2', 'Tapo')
        folder = other._folder('2026-11-30')
        folder.mkdir(parents=True)
        expired = folder/'Tapo 2026-11-30 event 23-59-59.mov'
        expired.write_bytes(bytes(1024))
        self.new = self.new.rename(self.new.with_suffix('.mov'))
        self.settings.local_keep_days = 1
        self.settings.disk_min_free_gb = 1
        # Age evicts the second camera's clip, quota the earlier MP4.
        # Reserve alone requires deleting the last MOV.
        free = Mock(side_effect=[0, 1, 2, r.GB])
        with patch.object(r, 'local_storages', return_value=[self.store, other]):
            state = self.rotate(free)['shared']
        self.assertEqual((state['used'], state['trimmed']), (0, 1))
        self.assertEqual([call.args[3] for call in self.mark.call_args_list],
                         [expired.name, self.old.name, self.new.name])

    def test_missing_oldest_suspends_quota_but_keeps_aging(self):
        self.settings.local_keep_days = 1
        self.settings.local_quota_gb = 1/r.GB
        folder = self.store._folder('2026-11-30')
        folder.mkdir(parents=True)
        missing = folder/'Tapo 2026-11-30 event 00-00-00.mp4'
        expired = folder/'Tapo 2026-11-30 event 00-00-01.mp4'
        missing.touch()
        expired.touch()
        def key(path):
            if path == missing:
                path.unlink()
            return file_key(path)
        with patch.object(r, 'file_key', key):
            state = self.rotate()['shared']
        self.assertEqual((state['used'], state['trimmed']), (2048, 0))
        self.assertFalse(expired.exists())
        self.assertTrue(self.old.exists() and self.new.exists())

    def partial(self, sidecar):
        sidecar.write_bytes(bytes(2048))
        key = file_key(self.old)
        with closing(connect_index(self.index)) as db, db:
            db.execute('INSERT INTO durations VALUES (?,10,0)', (key,))
        unlink = Path.unlink
        def fail_one(path, *args, **kwargs):
            if path == sidecar:
                raise PermissionError('simulated sidecar failure')
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', fail_one):
            state = self.rotate()['shared']
        self.assertFalse(self.old.exists())
        self.assertTrue(self.new.exists())
        self.assertEqual(state['used'], 3072)
        self.assertEqual(state['unresolved'], 2048)
        self.mark.assert_called_once()
        self.db._run.assert_called_once()
        with closing(connect_index(self.index)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM durations').fetchone()[0], 0)
        self.rotate()
        self.assertTrue(self.new.exists())
        self.mark.assert_called_once()

    def test_chapter_error(self):
        self.partial(self.old.with_name(sidecar_name(self.old.name)))

    def test_metadata_error(self):
        self.partial(metadata_path(self.old))

    def test_orphan_part(self):
        self.settings.local_quota_gb = 2048/r.GB
        part = self.old.with_suffix('.mp4.part')
        part.write_bytes(bytes(3072))
        other = self.new.with_suffix('.pending')
        other.write_bytes(b'x')
        self.rotate()
        self.assertTrue(all(p.exists() for p in (part, other, self.old, self.new)))
        self.settings.disk_min_free_gb = 1
        self.rotate(Mock(side_effect=[r.GB-1, r.GB+100]))
        self.assertFalse(self.old.exists())
        self.assertTrue(self.new.exists())
        self.assertTrue(part.exists())

    def test_free_recovered(self):
        self.settings.local_quota_gb = 0
        self.settings.disk_min_free_gb = 1
        for final in (r.GB, r.GB+1023, None):
            self.old.write_bytes(bytes(1024))
            measure = Mock(side_effect=[r.GB-1,final])
            result = self.rotate(measure)
            self.assertEqual(result['disk_low'], final is None)
            self.assertEqual(result['free_gb'], None if final is None else 1.0)
            self.assertEqual(measure.call_count, 2)
            self.assertFalse(self.old.exists())
            self.assertTrue(self.new.exists())

    def test_disabled_and_persistent_low_space(self):
        self.settings.local_quota_gb = 0
        measure = Mock(return_value=r.GB-1)
        self.assertFalse(self.rotate(measure)['disk_low'])
        measure.assert_not_called()
        self.settings.disk_min_free_gb = 1
        self.assertIsNone(self.rotate(Mock(return_value=None))['free_gb'])
        self.assertTrue(self.old.exists())
        status = self.rotate(measure)
        self.assertTrue(status['disk_low'])
        self.assertEqual(status['free_gb'], 1.0)
        self.assertFalse(self.new.exists())

    def test_attached_metadata_counts(self):
        self.settings.local_quota_gb = 2048/r.GB
        metadata_path(self.old).write_bytes(b'x')
        self.assertEqual(self.rotate()['shared']['used'], 1024)
        self.assertFalse(self.old.exists())

    def test_zurich(self):
        self.old.unlink()
        self.new.unlink()
        import time
        self.addCleanup(time.tzset)
        self.enterContext(patch.dict("os.environ", TZ="Europe/Zurich"))
        time.tzset()
        from zoneinfo import ZoneInfo
        from akealens.retention import recording_order
        zone = ZoneInfo('Europe/Zurich')
        times = [datetime(2026,10,25,2,55,tzinfo=zone),
                 datetime(2026,10,25,2,5,fold=1,tzinfo=zone)]
        def name(t):
            return f'Tapo {t:%Y-%m-%d} event {t:%H-%M-%S}_{round(t.timestamp()*1e6)}.mp4'
        other = LocalStorage(self.store.root.parent / 'camera-2', 'Tapo')
        for reserve in (False, True):
            paths = []
            for storage, t in zip((self.store,other),times):
                path = storage._folder('2026-10-25') / name(t)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(bytes(1024))
                paths.append(path)
            self.settings.disk_min_free_gb = int(reserve)
            self.settings.local_quota_gb = 0 if reserve else 1500/r.GB
            with patch.object(r,'local_storages',return_value=[other,self.store]):
                self.rotate(Mock(side_effect=[r.GB-1,r.GB+1]))
            self.assertFalse(paths[0].exists())
            self.assertTrue(paths[1].exists())
        def key(day, filename, store=self.store):
            return recording_order((SimpleNamespace(day=day,name=filename),store))
        day = '2026-10-25'
        self.assertLess(key(day,name(times[0])), key(day,name(times[0]),other))
        self.assertLess(key(day,name(times[0])), key(day,name(times[1]).replace('.mp4', '.mov'),other))
        self.assertLess(key(day,'Tapo 2026-10-25 event 00-01-00.mp4'),key(day,name(times[0])))
        self.assertLess(key(day,name(times[1])),key(day,'Tapo 2026-10-25 event 23-00-00_999.mp4'))
        self.assertLess(key(day,'legacy.mp4'),key('2026-10-26','00.mp4'))
        spring = [datetime(2026,3,29,h,m,tzinfo=zone) for h,m in [(1,59),(3,0)]]
        self.assertLess(*(key('2026-03-29',name(t)) for t in spring))
