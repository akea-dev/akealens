"""Exercise authenticated File View against real temporary archive indexes."""
import unittest
import test_recording_deletion as fixtures
from datetime import datetime
from zoneinfo import ZoneInfo

from recording_validation import Media, media_identity
from timeline_index import store_duration
from timeline_metadata import file_key, write_metadata
from akealens.file_view import boundary


class FileView(unittest.TestCase):
    setUp = fixtures.RecordingDeletion.setUp
    client = fixtures.RecordingDeletion.client

    def publish(self, path, offset=0, **fields):
        start = datetime.fromisoformat(self.day+'T10:00').timestamp()+offset
        meta = dict(version=1,start=start,motion=start,requested_end=start+3,**fields)
        write_metadata(path, meta)
        self.assertTrue(store_duration(self.index,path,file_key(path),Media(3,()),meta,
                                       media_identity(path.stat())))

    def send(self, op, status=200, client=None, **kwargs):
        body = dict(op=op,key=getattr(self,'key',None),version=getattr(self,'version',0))
        res = (client or self.a_client).post('/api/files',json={**body,**kwargs},headers={'X-CSRF-Token':'test'})
        self.assertEqual(res.status_code,status)
        if status == 200 and 'version' in res.json:
            self.key, self.version = res.json['key'], res.json['version']
        return res.json

    def test_snapshot_connection_outlives_eviction_only_while_in_use(self):
        import gc
        import sqlite3
        from akealens.file_view import Snapshot

        active = Snapshot('viewer', False)
        cache = {'key': active}
        connection = active.sql
        cache.clear()
        self.assertEqual(connection.execute('SELECT 1').fetchone()[0], 1)
        del active
        gc.collect()
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute('SELECT 1')

    def test_regular_action_copy_in_file_view(self):
        from akealens.i18n import CATALOGS
        self.db.save_preferences(self.user, language='en')
        html = self.u_client.get('/?view=list').text.split('<body', 1)[1]
        self.assertIn(CATALOGS['en']['recording_user_delete'], html)
        self.assertIn('id="file-scope-help" hidden', html)
        self.assertIn('id="file-manage" hidden', html)
        self.assertNotIn('data-choice="restore"', html)
        self.assertNotIn(CATALOGS['en']['recording_confirm_delete'], html)

    def test_concurrent_tabs_and_low_space_before_execution(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        self.publish(self.a)
        first = self.send('open')
        second = self.send('open')
        self.assertNotEqual(first['key'], second['key'])
        self.key = first['key']
        self.assertEqual(self.send('page', sort='large')['total'], 1)
        self.send('select', ids='all', value=True)
        ticket = self.send('prepare', action='purge')['ticket']
        with patch('akealens.file_view.shutil.disk_usage', return_value=SimpleNamespace(free=1)):
            self.send('execute', 413, ticket=ticket, action='purge', confirm=True, permanent=True)
            self.send('open', 413)
        self.assertTrue(self.a.exists())
        self.send('cancel')
        with patch('akealens.file_view.TOTAL_LIMIT', 1):
            self.send('open', 413)

    def test_boundaries(self):
        zone=ZoneInfo('Europe/Zurich')
        for day,hours in [('2026-03-29',23),('2026-10-25',25),('2026-10-25T02:10',1)]:
            self.assertEqual(boundary(day,True,zone)-boundary(day,False,zone),hours*3600)
        with self.assertRaises(ValueError):
            boundary('2026-03-29T02:30',False,zone)
        self.publish(self.a)
        self.publish(self.b,60)
        self.assertEqual(self.send('open',start=self.day,end=self.day+'T10:01')['total'],1)
        self.assertEqual(self.send('open',start=self.day+'T10:01')['total'],1)

    def test_permissions_and_snapshot(self):
        self.publish(self.a)
        self.assertEqual(self.u_client.post('/api/files',json={'op':'open'}).status_code,400)
        self.send('open',404,camera=99999)
        self.assertEqual(self.u_client.get('/?view=list&camera=99999').status_code,404)
        user=self.u_client
        self.send('open',403,user,hidden=True)
        row=self.send('open',client=user)['rows'][0]
        self.send('page',409)
        self.send('select',400,user,ids=['../x'],value=True)
        self.send('select',client=user,ids='all',value=True)
        self.send('prepare',403,user,action='purge')
        ticket=self.send('prepare',client=user,action='delete')['ticket']
        self.publish(self.b,60)
        self.send('execute',409,user,ticket=ticket,action='purge',confirm=True)
        self.assertEqual(self.send('execute',client=user,ticket=ticket,action='delete',confirm=True)['done'],1)
        self.send('execute',409,user,ticket=ticket,action='delete',confirm=True)
        self.assertEqual([r['name'] for r in self.send('open',client=user)['rows']],[self.b.name])
        self.assertTrue(self.a.exists())
        hidden=self.send('open',hidden=True)['rows']
        self.assertEqual([r['name'] for r in hidden],[row['name']])
        ticket=self.send('prepare',id=hidden[0]['id'],action='restore')['ticket']
        self.assertEqual(self.send('execute',ticket=ticket,action='restore',confirm=True)['done'],1)

    def test_bulk_intersection_covers_other_pages_and_stale_grants(self):
        from akealens.cameras import camera_data_dir
        from unittest.mock import patch
        from akealens.file_view import PAGE
        user = self.u_client
        other = self.db.add_camera(0, 'Second', 'localhost', 555, 2020, 'stream2', 'u', 'p')
        work = camera_data_dir(self.settings, self.db.camera_by_id(other))
        work.mkdir(parents=True)
        path = self.a.parents[2] / f'camera-{other}' / self.a.parent.name / self.a.name
        path.parent.mkdir(parents=True)
        path.write_bytes(b'another camera')
        with patch.object(self, 'index', work/'timeline-index.sqlite3'):
            self.publish(path)
        for offset in range(PAGE):
            clip = self.a.with_name(f'Tapo {self.day} event 10-00-00_{offset}.mp4')
            clip.write_bytes(b'fixture')
            self.publish(clip, offset+1)

        def grant(first, second):
            self.db.save_role('user', 'user', {f'local.{self.cid}': ['archive', *first],
                                               f'local.{other}': ['archive', *second]})

        grant(['delete'], ['purge'])
        view = self.send('open', client=user)
        self.assertEqual(view['total'], PAGE+1)
        self.assertTrue(all(row['actions'] == ['delete'] for row in view['rows']))
        self.assertEqual(self.send('page', client=user, page=1)['rows'][0]['actions'], ['purge'])
        self.assertEqual(self.send('select', client=user, ids='all', value=True)['actions'], [])
        for method in ('purge', 'delete'):
            self.send('prepare', 403, user, action=method)
        self.assertTrue(path.exists() and clip.exists())
        grant(['delete', 'purge'], ['purge'])
        self.send('open', client=user)
        self.assertEqual(self.send('select', client=user, ids='all', value=True)['actions'], ['purge'])
        self.send('prepare', 403, user, action='delete')
        preview = self.send('prepare', client=user, action='purge')
        self.assertEqual(len(preview['scope']), 2)
        self.assertEqual(preview['count'], PAGE+1)
        self.send('execute', 409, user, ticket=preview['ticket'], action='purge', confirm=True)
        grant(['delete', 'purge'], ['delete'])
        self.send('execute', 409, user, ticket=preview['ticket'], action='purge', confirm=True, permanent=True)
        self.assertTrue(path.exists() and clip.exists())
        self.send('open', client=user)
        self.assertEqual(self.send('select', client=user, ids='all', value=True)['actions'], ['delete'])
        ticket = self.send('prepare', client=user, action='delete')['ticket']
        while ticket:
            result = self.send('execute', client=user, ticket=ticket, action='delete', confirm=True)
            ticket = result['ticket']
        self.assertEqual(result['done'], PAGE+1)
        self.assertTrue(path.exists() and clip.exists())
        self.assertEqual(self.send('open', client=user)['total'], 0)

    def test_file_delete_methods_and_revocation_between_batches(self):
        from akealens.file_view import BATCH
        user = self.u_client
        for n in range(BATCH+1):
            path = self.a.with_name(f'Tapo {self.day} event 10-00-00_{n}.mp4')
            path.write_bytes(b'fixture')
            self.publish(path, n)
        self.db.save_role('user', 'user', {f'local.{self.cid}': ['archive']})
        row = self.send('open', client=user)['rows'][0]
        self.assertFalse(row['actions'])
        for method in ('delete', 'purge'):
            self.send('prepare', 403, user, id=row['id'], action=method)
        self.db.save_role('user', 'user', {f'local.{self.cid}': ['archive', 'delete', 'purge']})
        self.send('open', client=user)
        self.assertEqual(self.send('select', client=user, ids='all', value=True)['actions'], ['delete', 'purge'])
        ticket = self.send('prepare', client=user, action='purge')['ticket']
        first = self.send('execute', client=user, ticket=ticket, action='purge', confirm=True, permanent=True)
        self.assertEqual(first['done'], BATCH)
        self.db.save_role('user', 'user', {})
        self.send('execute', 409, user, ticket=first['ticket'], action='purge', confirm=True, permanent=True)
        self.assertEqual(self.send('open', client=user)['total'], 1)
        self.assertEqual(self.send('open', hidden=True)['total'], 0)

    def test_purge_replacement_pending_and_retry(self):
        self.publish(self.a)
        self.publish(self.b,60)
        self.send('open')
        self.send('select',ids='all',value=True)
        ticket=self.send('prepare',action='purge')['ticket']
        self.send('execute',409,ticket=ticket,action='purge',confirm=True)
        self.b.write_bytes(b'replaced')
        pending=self.work/'events'/'20241001'/'100000.mp4'
        pending.parent.mkdir(parents=True,exist_ok=True)
        pending.write_bytes(b'pending')
        result=self.send('execute',ticket=ticket,action='purge',confirm=True,permanent=True)
        self.assertEqual((result['done'],result['skipped'],result['failed']),(0,1,1))
        pending.unlink()
        ticket=self.send('prepare',action='purge')['ticket']
        result=self.send('execute',ticket=ticket,action='purge',confirm=True,permanent=True)
        self.assertEqual(result['done'],1)
        self.assertFalse(self.a.exists())
        self.assertTrue(self.b.exists())

    def test_shifted_pending_part_blocks_bulk_changes_to_whole_episode(self):
        episode = 'a'*32
        fields = dict(episode_version=1, episode_id=episode,
                      episode_start=datetime.fromisoformat(self.day+'T10:00').timestamp())
        tail = self.b.with_name(f'Tapo {self.day} event 10-10-00_1001.mp4')
        tail.write_bytes(b'tail')
        self.publish(self.a, part=0, final=False, **fields)
        self.publish(tail, 600, part=1, final=True, **fields)
        self.send('open')
        self.send('select', ids='all', value=True)
        pending = self.work / 'events' / '20241001' / '101000_1000.mp4'
        pending.parent.mkdir(parents=True)
        pending.write_bytes(tail.read_bytes())
        marker = pending.with_name(f'.{pending.name}.{episode}.1.archive')
        marker.write_bytes(b'1')
        for action in ('delete', 'purge'):
            ticket = self.send('prepare', action=action)['ticket']
            result = self.send('execute', ticket=ticket, action=action, confirm=True, permanent=True)
            self.assertEqual((result['done'], result['failed']), (0, 2))
            self.assertTrue(self.a.exists() and tail.exists() and pending.exists())
            self.assertFalse(self.db._all('SELECT * FROM recording_deletions'))

        pending.unlink()
        marker.unlink()
        ticket = self.send('prepare', action='purge')['ticket']
        self.assertEqual(self.send('execute', ticket=ticket, action='purge',
                                   confirm=True, permanent=True)['done'], 2)
        self.assertFalse(self.a.exists() or tail.exists())
        self.assertTrue(self.b.exists())

    def test_episode_scope_and_cancellation(self):
        fields=dict(episode_version=1,episode_id='a'*32,episode_start=datetime.fromisoformat(self.day+'T10:00').timestamp())
        self.publish(self.a,part=0,final=False,**fields)
        self.assertEqual(self.send('open')['total'],0)
        self.publish(self.b,60,part=1,final=True,**fields)
        row=self.send('open')['rows'][0]
        preview=self.send('prepare',action='delete',id=row['id'])
        self.assertEqual(preview['count'],2)
        self.send('cancel')
        self.send('execute',409,ticket=preview['ticket'],action='delete',confirm=True)
        row=self.send('open',start=self.day+'T10:01')['rows'][0]
        ticket=self.send('prepare',action='delete',id=row['id'])['ticket']
        self.assertEqual(self.send('execute',ticket=ticket,action='delete',confirm=True)['skipped'],1)

    def test_global_numeric_sort_and_page_selection(self):
        for n in range(43):
            path=self.a.with_name(f'Tapo {self.day} event 10-00-00_{n}.mp4')
            path.write_bytes(b'x'*(n+9))
            self.publish(path,n)
        self.send('open')
        for order,size in [('old',9),('new',51),('small',9),('large',51)]:
            rows=self.send('page',sort=order)['rows']
            self.assertEqual(rows[0]['size'],size)
        self.assertEqual(self.send('select',ids=[r['id'] for r in rows],value=True)['count'],40)
        self.assertEqual(self.send('page',page=1,sort='small')['count'],40)
        self.assertEqual(self.send('select',ids='all',value=True)['bytes'],sum(range(9,52)))
        self.assertEqual(self.send('open')['count'],0)


    def test_browser_confirmation(self):
        import os
        import threading
        from werkzeug.serving import make_server
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('Playwright unavailable')
        self.publish(self.a)
        self.publish(self.b,60)
        server=make_server('127.0.0.1',0,self.app)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url=f'http://127.0.0.1:{server.server_port}'
        cookie=self.a_client.get_cookie(self.app.config['SESSION_COOKIE_NAME'])
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),args=['--no-sandbox'])
            for width in (390,1180):
                page=browser.new_page(viewport=dict(width=width,height=980),has_touch=width==390)
                page.set_default_timeout(5000)
                page.context.add_cookies([dict(url=url,name=cookie.key,value=cookie.value)])
                page.goto(url+f'/?view=list&camera={self.cid}&day={self.day}')
                page.locator('.file-entry').first.wait_for()
                page.evaluate('(theme)=>document.documentElement.dataset.theme=theme','dark' if width==390 else 'light')
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
                check=page.locator('#file-visible')
                if width==390:
                    check.tap()
                else:
                    check.focus()
                    page.keyboard.press('Space')
                page.locator("#file-total",has_text="2 ·").wait_for()
                if os.getenv('FILE_SCREENSHOTS'):
                    page.screenshot(path=f'docs/screenshots/files-{width}.png')
                page.locator('#file-manage').click()
                page.locator('[data-choice=purge]').click()
                page.locator('#file-apply').wait_for()
                self.assertTrue(page.locator('#file-apply').is_disabled())
                page.locator('#file-cancel').click()
                page.locator('#file-confirm').wait_for(state='hidden')
                self.assertTrue(self.a.exists() and self.b.exists())
                page.close()
            # Exercise each regular-user flow with the actual endpoint,
            # including revocation from another session before confirmation.
            from akealens.i18n import CATALOGS
            cookie = self.u_client.get_cookie(self.app.config['SESSION_COOKIE_NAME'])
            page = browser.new_page(viewport=dict(width=320, height=800), has_touch=True)
            page.set_default_timeout(5000)
            page.context.add_cookies([dict(url=url, name=cookie.key, value=cookie.value)])
            for rights in [(), ('delete',), ('purge',), ('delete','purge')]:
                self.db.save_role('user', 'user', {f'local.{self.cid}': ['archive', *rights]})
                page.goto(url+f'/?view=list&camera={self.cid}&day={self.day}')
                page.locator('.file-entry').first.wait_for()
                messages = CATALOGS[page.locator('html').get_attribute('lang')]
                page.locator('#file-visible').tap()
                page.locator('#file-total', has_text='2 ·').wait_for()
                if not rights:
                    self.assertFalse(page.locator('#file-manage').is_visible())
                    self.assertFalse(page.locator('.file-entry button[aria-label]').count())
                    self.assertTrue(page.locator('#file-mixed').is_visible())
                    continue
                page.locator('#file-manage').tap()
                if len(rights) == 2:
                    self.assertTrue(page.locator('[data-choice=delete]').is_visible())
                    page.locator('[data-choice=purge]').tap()
                page.locator('#file-apply').wait_for()
                self.assertFalse(page.locator('#file-choices').is_visible())
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
                if 'purge' in rights:
                    self.assertTrue(page.locator('#file-apply').is_disabled())
                    self.assertIn(messages['files_confirm_purge'], page.locator('#file-danger').text_content())
                    page.locator('#file-danger input').check()
                    self.assertTrue(page.locator('#file-apply').is_enabled())
                else:
                    self.assertEqual(page.locator('#file-warning').text_content(), messages['files_confirm_delete'])
                    self.assertFalse(page.locator('#file-danger').is_visible())
                if len(rights) == 2:
                    self.db.save_role('user', 'user', {})
                    page.locator('#file-apply').tap()
                    page.locator('#file-result', has_text=messages['recording_action_failed']).wait_for()
                else:
                    page.locator('#file-cancel').tap()
            self.assertTrue(self.a.exists() and self.b.exists())
            page.close()
            browser.close()


    def test_revoked_camera(self):
        self.publish(self.a)
        self.db.add_camera(0,'Second','localhost',555,2020,'stream2','u','p')
        user=self.u_client
        row=self.send('open',client=user)['rows'][0]
        ticket=self.send('prepare',client=user,action='delete',id=row['id'])['ticket']
        self.db.save_role('user', 'user', {f'local.{self.cid}': []})
        self.send('execute',409,user,ticket=ticket,action='delete',confirm=True)
        self.send('open',404,user,camera=self.cid)
        self.assertEqual(self.send('open',client=user)['total'],0)
        self.assertEqual(self.send('open')['total'],1)

    def test_large_index_only(self):
        from contextlib import closing
        import time
        from timeline_index import connect_index
        from unittest.mock import patch
        # Only index hints. No physical clips or probing during global ordering.
        n=20000
        with closing(connect_index(self.index)) as cache,cache:
            keys=[f'{self.a.parent}/Tapo {self.day} event 10-00-00_{i}.mp4|{i}|{i+10000}|1' for i in range(n)]
            cache.executemany('INSERT INTO durations VALUES(?,3,1)',[(k,) for k in keys])
            cache.executemany("INSERT INTO export_media VALUES(?,1,'{}','[]')",[(k,) for k in keys])
            cache.executemany('INSERT INTO coverage_media VALUES(?,?,?)',[(k,1700000000+i,1700000003+i) for i,k in enumerate(keys)])
        start=time.monotonic()
        with patch('subprocess.run', side_effect=AssertionError('unexpected media probe')):
            data=self.send('open',sort='large')
            self.assertEqual((data['total'],len(data['rows'])),(n,40))
            self.assertEqual(self.send('page',page=499,sort='small')['rows'][-1]['size'],29999)
        print('20k index open and last page (seconds)',round(time.monotonic()-start,3))

    def test_continuation_token_cannot_be_replayed(self):
        for n in range(17):
            path=self.a.with_name(f'Tapo {self.day} event 10-00-00_{n}.mp4')
            path.write_bytes(b'fixture')
            self.publish(path,n)
        self.send('open')
        self.send('select',ids='all',value=True)
        token=self.send('prepare',action='delete')['ticket']
        first=self.send('execute',ticket=token,confirm=True,action='delete')
        self.assertEqual(first['done'],16)
        self.assertNotEqual(first['ticket'],token)
        self.send('execute',409,ticket=token,confirm=True,action='delete')
        last=self.send('execute',ticket=first['ticket'],confirm=True,action='delete')
        self.assertEqual(last['done'],17)
        self.assertIsNone(last['ticket'])
        self.assertEqual(self.send('open',hidden=True)['total'],17)
