"""Archive role enforcement and cache invalidation, using isolated fixtures."""
import importlib.util
import shutil
import threading
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from timeline_metadata import file_key, write_metadata


@unittest.skipUnless(importlib.util.find_spec('flask'), 'Flask required')
class RecordingDeletion(unittest.TestCase):
    def setUp(self):
        from akealens.app import create_app
        from akealens.cameras import camera_data_dir
        from akealens.timeline import connect_index
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.settings=Settings(data_dir=self.root,secret_key='test',encryption_key=Vault.generate_key())
        self.db=Database(self.root/'tapo.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.admin=self.db.add_user('local','admin','Admin','admin','hash')
        self.user=self.db.add_user('local','viewer','Viewer','user','hash')
        self.cid=self.db.add_camera(0,'Cam','localhost',554,2020,'stream1','u','p')
        self.app=create_app(self.settings,self.db); self.app.testing=True
        self.day='2024-10-01'
        self.work=camera_data_dir(self.settings,self.db.camera_by_id(self.cid));self.work.mkdir(parents=True)
        folder=Path(self.settings.local_root)/'0'/f'camera-{self.cid}'/f'Tapo {self.day}';folder.mkdir(parents=True)
        self.a=folder/f'Tapo {self.day} event 10-00-00.mp4'
        self.b=folder/f'Tapo {self.day} event 10-10-00.mp4'
        for p in (self.a,self.b):p.write_bytes(b'test fixture')
        self.index=self.work/'timeline-index.sqlite3'
        with closing(connect_index(self.index)) as cache,cache:
            cache.executemany('INSERT INTO durations VALUES(?,?,?)', [(file_key(p),3,time.time()) for p in (self.a,self.b)])
        self.url=f'/api/timeline/{self.cid}?day={self.day}'
        self.a_client=self.client(self.admin);self.u_client=self.client(self.user)

    def client(self,uid):
        from session_fixture import authenticate_fixture
        cl=self.app.test_client()
        with cl.session_transaction() as session:authenticate_fixture(self.db,session,uid)
        return cl

    def get(self,cl):
        return cl.get(self.url).get_json()

    def action(self,cl,event,action,csrf=True):
        return cl.post(event['action_url'],json={'action':action,'identity':event['identity'],'confirm':True},
                       headers={'X-CSRF-Token':'test'} if csrf else {})

    def test_shifted_pending_source_without_metadata_blocks_hide_and_purge(self):
        from akealens.recordings import recording_identity

        path = self.a.with_name(f'Tapo {self.day} event 10-00-00_1127.mov')
        path.write_bytes(b'archive')
        pending = self.work / 'events' / '20241001' / '100000_1000.mov'
        pending.parent.mkdir(parents=True)
        pending.write_bytes(b'archive')
        event = dict(action_url=f'/api/recordings/{self.cid}/{self.day}/{path.name}',
                     identity=recording_identity(path))
        for client, action in ((self.u_client, 'delete'), (self.a_client, 'purge')):
            self.assertEqual(self.action(client, event, action).status_code, 409)
            self.assertEqual(pending.read_bytes(), path.read_bytes())
            self.assertFalse(self.db._all('SELECT * FROM recording_deletions'))

        # An offset of 128, a different clock or another format cannot republish this file.
        for name in ('100000_999.mov', '100001_1127.mov', '100000_1127.mp4'):
            pending.with_name(name).write_bytes(b'other')
        pending.unlink()
        self.assertEqual(self.action(self.a_client, event, 'purge').status_code, 200)
        self.assertFalse(path.exists())
        self.assertEqual(len(list(pending.parent.iterdir())), 3)

    def test_restored_episode_requires_a_matching_current_index_entry(self):
        from timeline_index import connect_index, store_duration, current_key
        from recording_validation import Media, media_identity
        episode = 'a'*32
        at = datetime.fromisoformat(self.day+'T10:00:00').timestamp()
        metadata = dict(version=1, episode_version=1, episode_id=episode, start=at, motion=at,
                        requested_end=at+3, episode_start=at, part=0, final=True, continuous=True)
        write_metadata(self.a, metadata)
        old = current_key(self.a)
        other = self.a.with_suffix('.copy')
        shutil.copy2(self.a, other)
        other.replace(self.a)
        key = current_key(self.a)
        self.assertNotEqual(old, key)
        with closing(connect_index(self.index)) as cache, cache:
            cache.execute('INSERT INTO episode_parts VALUES (?,?,0,1)', (old, episode))
            cache.execute('INSERT INTO durations VALUES (?,?,?)', (key, 3, time.time()))
            cache.execute('INSERT INTO episode_parts VALUES (?,?,0,1)', (key, episode))
        event = self.get(self.a_client)['events'][0]

        def scope():
            return self.a_client.post(event['action_url'], json=dict(action='scope',
                identity=event['identity'], episode=episode), headers={'X-CSRF-Token':'test'})

        self.assertEqual(scope().get_json()['count'], 1)
        with closing(connect_index(self.index)) as cache, cache:
            cache.execute('DELETE FROM episode_parts WHERE key=?', (key,))
        self.assertEqual(scope().status_code, 409)
        self.assertTrue(store_duration(self.index, self.a, key, Media(3, ()), metadata, media_identity(self.a.stat())))
        with closing(connect_index(self.index)) as cache:
            self.assertEqual(cache.execute('SELECT key FROM episode_parts').fetchall(), [(key,)])
            self.assertTrue(cache.execute('SELECT 1 FROM durations WHERE key=?', (current_key(self.b),)).fetchone())
        self.assertEqual(scope().get_json()['count'], 1)

    def test_deletion_survives_cold_file_restore(self):
        from akealens.app import create_app
        from timeline_index import store_duration
        from recording_validation import Media, media_identity
        from akealens.recordings import recording_identity
        events = self.get(self.u_client)['events']
        for event in events:
            self.assertEqual(self.action(self.u_client, event, 'delete').status_code, 200)
        # Exercise both an existing Beta 7–11 row and a new deletion.
        self.db._run('UPDATE recording_deletions SET identity=? WHERE path=?',
                     (recording_identity(self.a), str(self.a)))
        self.db.close()
        for path in (self.root/'tapo.db', self.index, self.a, self.b):
            copy = path.with_suffix('.copy')
            shutil.copy2(path, copy)
            self.assertNotEqual(path.stat().st_ino, copy.stat().st_ino)
            copy.replace(path)
        self.db = Database(self.root/'tapo.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.app = create_app(self.settings, self.db)
        self.app.testing = True
        user, admin = self.client(self.user), self.client(self.admin)
        for event, path in zip(events, (self.a, self.b)):
            self.assertEqual(user.get(event['url']).status_code, 404)
            self.assertTrue(store_duration(self.index, path, file_key(path), Media(3, ()), None,
                                           media_identity(path.stat())))
            self.assertEqual(user.get(event['preview']).status_code, 404)
            self.assertEqual(self.action(admin, event, 'purge').status_code, 409)
        self.assertFalse(self.get(user)['events'])
        restored = self.get(admin)['events']
        self.assertEqual(len(restored), 2)
        for item in restored:
            self.assertTrue(item['deleted'])
            self.assertEqual(self.action(admin, item, 'restore').status_code, 200)
        self.assertEqual(len(self.get(user)['events']), 2)

    def test_scope_uses_timeline_clock_uncertainty(self):
        from timeline_index import store_duration
        from recording_validation import Media, media_identity
        start = datetime.fromisoformat(self.day+'T10:00:00').timestamp()
        for clock in ('receive', 'rtp', None):
            meta = dict(version=1, start=start, motion=start, requested_end=start+3, segments=[[start, 3]])
            if clock:
                meta['clock'] = clock
            write_metadata(self.a, meta)
            self.assertTrue(store_duration(self.index, self.a, file_key(self.a), Media(3, ()), meta,
                                           media_identity(self.a.stat())))
            self.app.extensions['akealens']['invalidate_archive'](self.cid)
            event = self.get(self.a_client)['events'][0]
            scope = self.action(self.a_client, event, 'scope').json
            self.assertEqual(event['approx'], clock != 'receive')
            self.assertEqual(scope['approximate'], event['approx'])

    def test_playback_join_preserves_export_offsets_and_real_gap(self):
        from akealens.export_range import source_ranges

        at = datetime.fromisoformat(self.day+'T10:00:00').timestamp()
        meta = dict(version=1, episode_version=1, episode_id='a'*32, episode_start=at,
                    part=0, final=True, start=at, motion=at, requested_end=at+5, clock='receive',
                    segments=[[at, 1], [at+1.125, 1], [at+4, 1]])
        write_metadata(self.a, meta)
        events = [e for e in self.get(self.a_client)['events'] if e['title'] == self.a.name]
        self.assertEqual([(e['start']-at, e['end']-at, e['offset'], e['duration']) for e in events],
                         [(0, 2.125, 0, 2), (4, 5, 2, 1)])
        self.assertEqual(events[0]['mapping'], [[at, 1, 0], [at+1.125, 1, 1]])
        self.assertEqual([span[:3] for span in source_ranges(self.a, 3, 10, meta)],
                         [(at, 1, 0), (at+1.125, 1, 1), (at+4, 1, 2)])

    def test_action_scope_is_episode_wide_and_rechecked(self):
        from timeline_index import connect_index
        midnight = datetime.fromisoformat('2024-10-02').timestamp()
        episode = 'e'*32
        with closing(connect_index(self.index)) as cache, cache:
            for part, path in enumerate((self.a, self.b)):
                start = midnight-3+part*3
                write_metadata(path, dict(version=1, episode_version=1, episode_id=episode,
                    start=start, motion=start, requested_end=start+3, episode_start=midnight-3,
                    part=part, final=bool(part)))
                cache.execute('INSERT INTO episode_parts VALUES (?,?,?,?)', (file_key(path), episode, part, part))
        event = self.get(self.a_client)['events'][0]
        def send(client, action, **extra):
            return client.post(event['action_url'], json=dict(action=action, identity=event['identity'],
                episode=episode, confirm=True, **extra), headers={'X-CSRF-Token':'test'})
        preview = send(self.a_client, 'scope').json
        self.assertEqual(preview['count'], 2)
        self.assertIn('23:59:57', preview['start'])
        self.assertIn('00:00:03', preview['end'])
        self.assertEqual(send(self.a_client, 'purge', scope_token='stale').status_code, 409)
        self.assertEqual(send(self.u_client, 'delete', scope_token=preview['token']).status_code, 200)
        self.assertTrue(self.a.exists() and self.b.exists())
        self.assertEqual(send(self.u_client, 'scope').status_code, 404)
        self.assertEqual(send(self.a_client, 'restore', scope_token=preview['token']).status_code, 200)

    def test_known_after_repeated_expiry_keeps_live_data(self):
        initial = self.get(self.a_client)
        url = self.url+'&known='+initial['revision']
        now = time.monotonic()
        for index in (1, 2):
            self.db.set_camera_status(self.cid, name=f'Camera {index}')
            with patch('akealens.timeline.time.monotonic', return_value=now+index*125):
                response = self.a_client.get(url).json
                self.assertNotIn('events', response)
                self.assertEqual(response['camera']['name'], f'Camera {index}')
                self.assertEqual(response['revision'], initial['revision'])
        self.assertIn('events', self.u_client.get(url).json)
        self.assertEqual(self.action(self.a_client, initial['events'][0], 'delete').status_code, 200)
        self.assertIn('events', self.a_client.get(url).json)

    def test_range_export_after_restoring_an_archive(self):
        from timeline_index import connect_index
        restored = self.a.with_suffix('.copy')
        shutil.copy2(self.a, restored)
        restored.replace(self.a)
        def request_export():
            return self.a_client.post(f'/api/export/{self.cid}', headers={'X-CSRF-Token':'test'},
                                      json={'start':self.day+'T09:00','end':self.day+'T11:00'})
        with patch.object(self.app.extensions['akealens']['exports'], 'start', return_value='fixture') as start:
            self.assertEqual(request_export().status_code, 409)
            start.assert_not_called()
            with closing(connect_index(self.index)) as cache, cache:
                cache.execute('INSERT INTO durations VALUES (?,?,?)', (file_key(self.a),3,time.time()))
            self.assertEqual(request_export().status_code, 202)
            self.assertEqual([clip.path for clip in start.call_args.args[3]], [self.a, self.b])

    def test_sequence_export(self):
        self.check_sequence_export(False)

    def test_sequence_export_with_staged_nas_member(self):
        self.check_sequence_export(True)

    def test_shared_prefix_from_authorized_timeline_to_download(self):
        from akealens_motion import join
        from recording_fixture import recording_segments
        from recording_validation import media_identity, validated_media
        from timeline_index import store_duration
        start = datetime.fromisoformat(self.day+'T10:00').timestamp()
        _, parts = recording_segments(self.root/'overlap',duration=12,segment=2,audio=True)
        for i,path in enumerate([self.a,self.b]):
            path.unlink()
            stamp = start+2*i
            meta = dict(version=1,start=stamp,motion=stamp,requested_end=stamp+4,
                        episode_id='ab'[i]*32,episode_version=1,episode_start=stamp,
                        part=0,final=True,segments=[[stamp,2],[stamp+2,2]],clock='receive',
                        head_clock=['a'*16,i+1,stamp,.05,.05])
            write_metadata(path,meta)
            join(parts[i+1:i+3],path)
            self.assertTrue(store_duration(self.index,path,file_key(path),validated_media(path,meta),
                                           meta,media_identity(path.stat())))
        first,last = self.get(self.u_client)['events']
        self.assertEqual(first['sequence_token'],last['sequence_token'])
        self.assertEqual(last['sequence_skip'],2)
        self.assertNotIn('_segments',last)
        job = self.u_client.post(f'/api/export/{self.cid}',headers={'X-CSRF-Token':'test'},
                                 json=dict(sequence=last['sequence_token'],day=self.day))
        self.assertEqual(job.status_code,202,job.json)
        for _ in range(200):
            status=self.u_client.get(job.json['status_url']).json
            if status['status']!='running':
                break
            time.sleep(.1)
        self.assertEqual(status['status'],'ready',status)
        self.assertAlmostEqual(status['seconds'],6,delta=.2)
        self.assertEqual(self.a_client.get(status['download']).status_code,404)
        with self.u_client.get(status['download']) as response:
            self.assertEqual(response.status_code,200)

    def check_sequence_export(self, remote):
        from recording_fixture import recording_segments
        from recording_validation import media_identity, validated_media
        from timeline_index import store_duration
        source, _ = recording_segments(self.root/'seq', duration=4, keyframes=2)
        start = datetime.fromisoformat(self.day+'T10:00').timestamp()
        for i, path in enumerate([self.a, self.b]):
            shutil.copyfile(source, path)
            stamp = start + 4.15*i
            meta = dict(version=1, start=stamp, motion=stamp, requested_end=stamp+4,
                        episode_id=('ab'[i])*32, episode_version=1, episode_start=stamp,
                        part=0, final=True, segments=[[stamp,4]], clock='receive')
            write_metadata(path,meta)
            self.assertTrue(store_duration(self.index,path,file_key(path),validated_media(path,meta),
                                           meta,media_identity(path.stat())))
        if remote:
            import json
            from timeline_metadata import receipt_path
            marker = receipt_path(self.b)
            marker.write_text(json.dumps(dict(identity=media_identity(self.b.stat()))))
            self.b.unlink()
            staged = []
            def stage(path, target, reserve, *, check):
                check()
                staged.append(path)
                shutil.copyfile(source, target)
            self.app.extensions['akealens']['exports'].nas = SimpleNamespace(stage=stage)
        a,b = self.get(self.u_client)['events']
        self.assertEqual(b['remote'],remote)
        self.assertEqual(a['sequence_token'], b['sequence_token'])
        def submit(token):
            return self.u_client.post(f'/api/export/{self.cid}', json=dict(sequence=token,day=self.day),
                                      headers={'X-CSRF-Token':'test'})
        self.assertEqual(submit('0'*64).status_code,409)
        job = submit(b['sequence_token'])
        self.assertEqual(job.status_code,202,job.json)
        for _ in range(200):
            status = self.u_client.get(job.json['status_url']).json
            if status['status'] != 'running':
                break
            time.sleep(.1)
        self.assertEqual(status['status'],'ready',status)
        self.assertEqual(status['count'],2)
        self.assertAlmostEqual(status['seconds'],8,delta=.2)
        self.assertEqual(self.a_client.get(status['download']).status_code,404)
        if remote:
            self.assertEqual(staged,[self.b])
            marker.unlink()
        else:
            self.b.unlink()
        self.assertEqual(submit(a['sequence_token']).status_code,409)

    def test_outward_export_job_and_invalidation(self):
        from recording_fixture import recording_segments
        from recording_validation import media_identity, validated_media
        from timeline_index import store_duration
        from zoneinfo import ZoneInfo
        from akealens.archive_time import archive_zone
        from shutil import copyfile
        source,_ = recording_segments(self.root/'input',duration=10,keyframes=2)
        base = datetime.fromisoformat(self.day+'T10:00').replace(tzinfo=ZoneInfo(archive_zone())).timestamp()
        for path, stamp in [(self.a,base),(self.b,base+20)]:
            copyfile(source,path)
            meta = dict(version=1,start=stamp,motion=stamp,requested_end=stamp+10,segments=[[stamp,10]])
            write_metadata(path,meta)
            self.assertTrue(store_duration(self.index,path,file_key(path),validated_media(path,meta),
                                           meta,media_identity(path.stat())))
        for align in [False,True,None]:
            data = dict(start=self.day+'T10:00:03',end=self.day+'T10:00:23')
            if align is not None:
                data['align']=align
            job=self.u_client.post(f'/api/export/{self.cid}',json=data,headers={'X-CSRF-Token':'test'})
            self.assertEqual(job.status_code,202,job.json)
            url=job.json['status_url']
            self.assertEqual(self.a_client.get(url).status_code,404)
            for _ in range(250):
                status=self.u_client.get(url).json
                if status['status']!='running':
                    break
                time.sleep(.1)
            self.assertEqual(status['status'],'ready',status)
            self.assertEqual(status['coverage']['source'],[base+2,base+24])
            self.assertEqual(status['coverage']['missing'],10)
            self.assertAlmostEqual(status['seconds'],12,places=2)
            with self.u_client.get(status['download']) as response:
                self.assertEqual(response.status_code,200)
            self.assertEqual(source.read_bytes(),self.a.read_bytes())
        self.assertEqual(self.action(self.u_client,self.get(self.u_client)['events'][0],'delete').status_code,200)
        self.assertEqual(self.u_client.get(status['download']).status_code,404)

    def test_three_contiguous_clips_retain_requested_frames(self):
        import subprocess
        from recording_fixture import recording_segments
        from recording_validation import media_identity, validated_media
        from timeline_index import store_duration
        from zoneinfo import ZoneInfo
        from akealens.archive_time import archive_zone
        from shutil import copyfile

        def frames(path):
            raw = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-an',
                                           '-fps_mode','passthrough','-f','framemd5','-'])
            return [line.split(b',')[-1] for line in raw.splitlines() if not line.startswith(b'#')]

        source,_ = recording_segments(self.root/'sequence',duration=6,keyframes=2)
        original = frames(source)
        base = datetime.fromisoformat(self.day+'T10:00').replace(tzinfo=ZoneInfo(archive_zone())).timestamp()
        for n in range(3):
            path = self.a.with_name(f'Tapo {self.day} event 10-00-{6*n:02d}.mp4')
            copyfile(source,path)
            stamp = base+6*n
            meta = dict(version=1,start=stamp,motion=stamp,requested_end=stamp+6,segments=[[stamp,6]])
            write_metadata(path,meta)
            self.assertTrue(store_duration(self.index,path,file_key(path),validated_media(path,meta),
                                           meta,media_identity(path.stat())))
        job = self.u_client.post(f'/api/export/{self.cid}',headers={'X-CSRF-Token':'test'},
            json=dict(start=self.day+'T10:00:03', end=self.day+'T10:00:15'))
        self.assertEqual(job.status_code,202,job.json)
        for _ in range(250):
            status = self.u_client.get(job.json['status_url']).json
            if status['status']!='running':
                break
            time.sleep(.1)
        self.assertEqual(status['status'],'ready',status)
        self.assertEqual(status['coverage']['source'],[base+2,base+16])
        self.assertEqual(status['coverage']['missing'],0)
        result = self.root/'result.mp4'
        with self.u_client.get(status['download']) as response:
            self.assertEqual(response.status_code,200)
            result.write_bytes(response.data)
        self.assertEqual(frames(result),original[40:]+original+original[:80])

    def test_independent_local_methods_and_stale_confirmation(self):
        event, second = self.get(self.u_client)['events']
        key = f'local.{self.cid}'
        def allow(*rights):
            self.db.save_role('user', 'user', {key: ['archive', *rights]})
        allow()
        for action in ('scope', 'delete', 'purge', 'restore'):
            self.assertEqual(self.action(self.u_client, event, action).status_code, 403)
        allow('delete')
        self.assertEqual(self.action(self.u_client, event, 'purge').status_code, 403)
        self.assertEqual(self.action(self.u_client, event, 'delete').status_code, 200)
        self.assertTrue(self.a.exists())
        allow('purge')
        self.assertEqual(self.action(self.u_client, event, 'purge').status_code, 404)
        self.assertEqual(self.action(self.u_client, event, 'restore').status_code, 403)
        self.assertEqual(self.action(self.u_client, second, 'delete').status_code, 403)
        self.assertEqual(self.action(self.a_client, event, 'restore').status_code, 200)
        preview = self.action(self.u_client, event, 'scope').json
        self.assertEqual(preview['actions'], ['purge'])
        allow('delete')
        stale = dict(action='purge', scope_token=preview['token'], identity=event['identity'], confirm=True)
        headers = {'X-CSRF-Token':'test'}
        self.assertEqual(self.u_client.post(event['action_url'], json=stale, headers=headers).status_code, 403)
        self.assertTrue(self.a.exists() and self.b.exists())
        self.assertEqual(len(self.get(self.u_client)['events']), 2)
        allow('purge')
        self.assertEqual(self.action(self.u_client, event, 'purge').status_code, 200)
        self.assertFalse(self.a.exists())
        allow('delete', 'purge')
        self.assertEqual(self.action(self.u_client, second, 'scope').json['actions'], ['delete', 'purge'])
        self.assertEqual(self.action(self.u_client, second, 'delete').status_code, 200)
        self.assertTrue(self.b.exists())
        self.assertEqual(self.action(self.a_client, second, 'restore').status_code, 200)
        self.assertEqual(self.action(self.u_client, second, 'purge').status_code, 200)
        self.assertFalse(self.b.exists())

    def test_deactivation_during_episode_check_prevents_purge(self):
        from akealens.recordings import deletion_rows
        self.db.save_role('user', 'user', {f'local.{self.cid}': ['archive', 'purge']})
        event = self.get(self.u_client)['events'][0]
        def revoke(*args):
            self.db.manage_user(self.user, active=False)
            return deletion_rows(*args)
        with patch('akealens.recordings.deletion_rows', side_effect=revoke) as called:
            self.assertEqual(self.action(self.u_client, event, 'purge').status_code, 403)
            called.assert_called_once()
        self.assertTrue(self.a.exists())
        self.assertFalse(deletion_rows(self.db, self.cid))

    def test_role_cache_persistence_restore_and_purge(self):
        u=self.get(self.u_client);a=self.get(self.a_client)
        self.assertEqual(len(u['events']),2);self.assertNotEqual(u['revision'],a['revision'])
        event=u['events'][0]
        self.assertEqual(self.action(self.u_client,event,'purge').status_code,403)
        self.assertEqual(self.action(self.u_client,event,'delete',csrf=False).status_code,400)
        # A ready export must become unusable immediately.
        mgr=self.app.extensions['akealens']['exports'];jid='a'*32
        jobdir=mgr.root/jid;jobdir.mkdir(parents=True);(jobdir/'day.mp4').write_bytes(b'export')
        mgr.jobs[jid]=dict(uid=(self.user,self.db.user_by_id(self.user)['auth_version']),cid=self.cid,day=self.day,status='ready',updated=time.time(),count=2)
        self.assertEqual(self.action(self.u_client,event,'delete').status_code,200)
        self.assertTrue(self.a.exists())
        self.assertEqual(self.u_client.get(event['url']).status_code,404)
        self.assertEqual(self.u_client.get(event['preview']).status_code,404)
        self.assertEqual(self.u_client.get('/api/export/download/'+jid).status_code,404)
        self.assertEqual(len(self.u_client.get(self.url+'&known='+u['revision']).json['events']),1)
        # The admin revision cannot be used to suppress the normal-user response.
        admin=self.get(self.a_client);deleted=admin['events'][0]
        self.assertTrue(deleted['deleted'])
        self.assertIn('events',self.u_client.get(self.url+'&known='+admin['revision']).json)
        with self.a_client.get(deleted['url']) as response:
            self.assertEqual(response.status_code,200)
        self.assertEqual(self.action(self.u_client,deleted,'restore').status_code,403)
        from akealens.app import create_app
        self.db=Database(self.root/'tapo.db')
        self.addCleanup(self.db.close)
        self.db.migrate()
        self.app=create_app(self.settings,self.db);self.app.testing=True
        self.a_client=self.client(self.admin);self.u_client=self.client(self.user)
        self.assertEqual(len(self.get(self.u_client)['events']),1)
        with patch.object(self.app.extensions['akealens']['exports'],'start',return_value='fixture') as start:
            self.assertEqual(self.a_client.post(f'/api/export/{self.cid}',json={'start':self.day+'T09:00','end':self.day+'T11:00'},headers={'X-CSRF-Token':'test'}).status_code,202)
            self.assertEqual([clip.path for clip in start.call_args.args[3]], [self.b])
        self.assertEqual(self.action(self.a_client,deleted,'restore').status_code,200)
        self.assertEqual(len(self.get(self.u_client)['events']),2)
        chapters=self.a.with_suffix('.chapters.txt');chapters.write_text('fixture')
        meta=self.a.with_suffix('.timeline.json');meta.write_text('{}')
        self.assertEqual(self.action(self.a_client,deleted,'purge').status_code,200)
        self.assertFalse(self.a.exists());self.assertFalse(chapters.exists());self.assertFalse(meta.exists());self.assertTrue(self.b.exists())
        self.assertEqual(self.u_client.get(deleted['url']).status_code,404)

    def test_hide_during_export_admission_never_opens_media(self):
        from recorder import finalization
        from akealens.export_core import concat_files
        event = self.get(self.u_client)['events'][0]
        manager = self.app.extensions['akealens']['exports']
        entered, prepared = threading.Event(), threading.Event()

        def observe(*args, **kwargs):
            entered.set()
            return concat_files(*args, **kwargs)

        with finalization.slot(), patch('akealens.daily_export.concat_files', side_effect=observe), \
                patch.object(manager, 'prepare', side_effect=lambda *args: prepared.set()):
            response = self.u_client.post(f'/api/export/{self.cid}',
                                          json={'start':self.day+'T09:00','end':self.day+'T11:00'},
                                          headers={'X-CSRF-Token':'test'})
            self.assertEqual(response.status_code, 202)
            status = response.json['status_url']
            jid = status.rsplit('/', 1)[1]
            self.assertTrue(entered.wait(5))
            self.assertFalse(prepared.wait(.25))
            self.assertEqual(self.action(self.u_client, event, 'delete').status_code, 200)
            self.assertEqual(self.u_client.get(status).status_code, 404)
            deadline = time.monotonic() + 3
            while (manager.root / jid).exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse((manager.root / jid).exists())
            self.assertFalse(prepared.is_set())

    def test_hide_invalidates_running_export_before_publication(self):
        event = self.get(self.u_client)['events'][0]
        started, resume = threading.Event(), threading.Event()
        manager = self.app.extensions['akealens']['exports']

        def remux(clips, work, *args, **kwargs):
            started.set()
            if not resume.wait(5):
                raise AssertionError('deletion race timed out')
            (work / 'day.mp4').write_bytes(b'export result')
            return len(clips)

        with patch('akealens.daily_export.concat_files', side_effect=remux):
            response = self.u_client.post(f'/api/export/{self.cid}', json={'start':self.day+'T09:00','end':self.day+'T11:00'},
                                          headers={'X-CSRF-Token':'test'})
            self.assertEqual(response.status_code, 202)
            status = response.json['status_url']
            jid = status.rsplit('/', 1)[1]
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.action(self.u_client, event, 'delete').status_code, 200)
                self.assertEqual(self.u_client.get(status).status_code, 404)
            finally:
                resume.set()
            deadline = time.monotonic() + 5
            while (manager.root / jid).exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse((manager.root / jid).exists())
            self.assertEqual(self.u_client.get(f'/api/export/download/{jid}').status_code, 404)
            self.assertTrue(self.a.exists())

    def test_stale_identity_and_storage_failure(self):
        from akealens.timeline import connect_index
        event=self.get(self.u_client)['events'][0]
        self.assertEqual(self.action(self.u_client,event,'delete').status_code,200)
        old=self.a.with_suffix('.old');self.a.rename(old);self.a.write_bytes(b'replacement')
        with closing(connect_index(self.index)) as cache,cache:
            cache.execute('INSERT INTO durations VALUES(?,?,?)',(file_key(self.a),3,time.time()))
        self.assertEqual(self.action(self.a_client,event,'purge').status_code,409)
        with self.u_client.get(event['url']) as response:
            self.assertEqual(response.status_code,200)
        fresh=self.get(self.a_client)['events'][0]
        original=Path.unlink
        def denied(path,*args,**kwargs):
            if path==self.a:raise PermissionError('read only')
            return original(path,*args,**kwargs)
        with patch.object(Path,'unlink',denied):
            self.assertEqual(self.action(self.a_client,fresh,'purge').status_code,409)
        self.assertTrue(self.a.exists())
        self.assertEqual(self.u_client.get(event['url']).status_code,404)
        self.assertEqual(self.action(self.a_client,fresh,'purge').status_code,200)
        self.assertTrue(old.exists());self.assertTrue(self.b.exists())

    def test_cache_revalidation_and_clock_rollback(self):
        from akealens.timeline import connect_index
        # Simulate pre-upgrade duration cache.
        with closing(connect_index(self.index)) as cache,cache:
            cache.execute('PRAGMA user_version=0')
        with closing(connect_index(self.index)) as cache:
            self.assertEqual(cache.execute('SELECT COUNT(*) FROM durations').fetchone()[0],0)
            with cache:
                cache.executemany('INSERT INTO durations VALUES(?,?,?)',[(file_key(p),3,time.time()) for p in (self.a,self.b)])
        full=self.get(self.a_client);self.assertEqual(len(full['events']),2)
        now=full['events'][0]['start']+1
        with patch('akealens.timeline.time',SimpleNamespace(time=lambda:now,monotonic=time.monotonic)):
            clipped=self.a_client.get(self.url+'&known='+full['revision']).json
        self.assertNotEqual(full['revision'],clipped['revision'])
        self.assertEqual(len(clipped['events']),1)
        self.assertLessEqual(clipped['events'][0]['end'],now)

    def test_range_cap_before_enumeration_and_episode_actions(self):
        self.app.extensions['akealens']['settings'].save({'max_export_hours':4})
        from timeline_index import store_duration
        from recording_validation import Media, media_identity
        episode = 'a'*32
        start = datetime.fromisoformat(self.day+'T10:00').timestamp()
        def index_part(path, part, final):
            stamp = start+part*3
            meta = dict(version=1, start=stamp, motion=stamp, requested_end=stamp+3,
                        episode_id=episode, episode_version=1, episode_start=start, part=part,
                        final=final, segments=[[stamp,3]])
            write_metadata(path,meta)
            self.assertTrue(store_duration(self.index,path,file_key(path),Media(3,()),meta,
                                           media_identity(path.stat())))
        def request_export(**body):
            return self.u_client.post(f'/api/export/{self.cid}',json=body,headers={'X-CSRF-Token':'test'})
        def mutate(client,item,action):
            return client.post(item['action_url'],json=dict(action=action,identity=item['identity'],
                               episode=episode,confirm=True),headers={'X-CSRF-Token':'test'})
        with patch('akealens.daily_export.candidates',side_effect=AssertionError):
            self.assertEqual(request_export(start=self.day+'T09:00',end=self.day+'T13:00:01').status_code,400)
            self.assertEqual(request_export(day=self.day).status_code,400)
        index_part(self.a,0,False)
        first=self.get(self.u_client)['events'][0]
        self.assertFalse(first['closed'])
        self.assertEqual(mutate(self.u_client,first,'delete').status_code,409)
        index_part(self.b,1,True)
        self.app.extensions['akealens']['invalidate_archive'](self.cid)
        items=self.get(self.u_client)['events']
        self.assertTrue(all(e['closed'] and e['episode']==episode for e in items))
        with patch.object(self.app.extensions['akealens']['exports'],'start',return_value='fixture') as start_job:
            self.assertEqual(request_export(start=self.day+'T09:00',end=self.day+'T13:00').status_code,202)
            self.assertEqual(request_export(episode=episode).status_code,202)
            self.assertEqual([c.path for c in start_job.call_args.args[3]],[self.a,self.b])
        self.assertEqual(mutate(self.u_client,items[1],'delete').status_code,200)
        self.assertFalse(self.get(self.u_client)['events'])
        for item in items:
            self.assertEqual(self.u_client.get(item['url']).status_code,404)
        self.assertEqual(request_export(episode=episode).status_code,404)
        self.assertEqual(mutate(self.a_client,items[0],'restore').status_code,200)
        self.assertEqual(len(self.get(self.u_client)['events']),2)
        self.assertEqual(mutate(self.a_client,items[0],'purge').status_code,200)
        self.assertFalse(self.a.exists() or self.b.exists())
