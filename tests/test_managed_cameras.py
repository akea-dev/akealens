"""Management is site-bound, also when the two sites use identical numeric IDs."""
import re
from unittest.mock import patch
import unittest

import test_federation_modes as modes
from akealens.cameras import ProbeResult
from akealens.federation_transport import FederationError


class ManagementTest(unittest.TestCase):
    def setUp(self):
        case = modes.ModeTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.fx = case.fx
        self.a, self.b = case.a, case.b
        self.client = case.fx.client
        self.root = self.fx.prefix + '/manage/cameras/'

    def page(self, cid=1):
        page = self.client.get(self.root + str(cid))
        self.assertEqual(page.status_code, 200)
        return page.text

    def button(self, page, op):
        return re.search(r'(?:action|data-tracking)="([^"]+/' + op + r'\?edit=[^"#]+)', page)[1]

    def post(self, url, review='camera', **fields):
        return self.client.post(url, data=dict(csrf_token='test', **fields), headers={'X-Review':review})

    def test_managed(self):
        self.case.manage()
        page = self.page()
        self.assertIn('edge camera', page)
        self.assertNotIn('dummy', page)
        self.assertNotIn('action="/cameras/1', page)
        self.assertNotIn('/delete?edit=', page)
        self.assertIn(self.root + '1', self.client.get('/cameras').text)
        self.assertIn(self.root + 'new', self.client.get('/cameras/new').text)
        self.assertEqual(self.fx.viewer.get(self.root+'1').status_code, 403)
        url = self.button(page, 'orientation')
        self.assertEqual(self.post(url, ptz_inverted='1').status_code, 200)
        self.assertEqual(self.b.db.camera_by_id(1)['ptz_inverted'], 1)
        self.assertEqual(self.a.db.camera_by_id(1)['ptz_inverted'], 0)
        self.assertEqual(self.post(url, ptz_inverted='0').status_code, 409)
        self.assertEqual(self.post(self.button(page, 'disable'), confirm='yes').status_code, 409)

    def test_create_lost_reply(self):
        self.b.db._run('DELETE FROM cameras')
        self.case.manage()
        page = self.page('new')
        url = self.button(page, 'create')
        params = dict(name='First', stream='stream1', host='192.168.7.1', camera_user='test-account',
                      camera_password='not-a-real-password')
        send = self.a.post
        def lose(peer,cid,op,body,**kw):
            result = send(peer,cid,op,body,**kw)
            if op == 'manage' and body['op'] == 'create':
                raise FederationError()
            return result
        with patch.object(self.a, 'post', side_effect=lose):
            result = self.post(url, **params)
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json['saved'])
        self.assertEqual(self.post(url, **params).status_code, 409)
        self.assertEqual(self.b.db.camera_count(), 1)
        cid = self.b.db.all_cameras()[0]['id']
        page = self.page(cid)
        self.assertNotIn('not-a-real-password',page)
        self.assertNotIn('test-account',page)
        self.assertIn('First',page)
        self.assertEqual(self.post(url.replace('/create?', '/status?')).json['created'],cid)
        self.assertEqual(self.a.db.camera_count(), 1)
        self.assertNotIn(b'not-a-real-password', self.a.db._conn.serialize())

    def test_limited(self):
        ticket = self.case.review('recordings', selected='1')
        self.case.confirm(ticket)
        self.assertEqual(self.client.get(self.root+'new').status_code,403)
        self.assertEqual(self.post(self.root+'1/disable', confirm='yes').status_code,403)
        self.assertNotIn(self.root,self.client.get('/cameras').text)

    def test_target_and_local_change(self):
        self.case.manage()
        url = self.button(self.page(), 'connection')
        self.assertEqual(self.post(url,name='wrong',host='127.0.0.1').status_code,400)
        self.assertEqual(self.post(self.button(self.page(), 'connection'),name='wrong',
                                   host='192.168.20.1', local_mode='profile:999').status_code,400)
        url = self.button(self.page(),'connection')
        self.b.db._run("UPDATE cameras SET name='B edit' WHERE id=1")
        self.assertEqual(self.post(url, name='A edit', host='192.168.5.8').status_code, 409)
        self.assertEqual(self.b.db.camera_by_id(1)['name'],'B edit')
        url = self.button(self.page(), 'connection')
        self.assertEqual(self.post(url,name='Approved',host='192.168.5.8').status_code,200)
        self.assertEqual(self.b.db.camera_by_id(1)['name'],'Approved')
        self.assertEqual(self.a.db.camera_by_id(1)['name'],'base camera')
        self.b.change('in', self.case.site, None)
        self.assertEqual(self.post(url, name='wrong',host='192.168.5.8').status_code,403)

    def test_disable_and_reactivate(self):
        self.case.manage()
        self.assertEqual(self.post(self.button(self.page(),'disable'),'',confirm='yes').status_code,303)
        self.assertFalse(self.b.db.camera_by_id(1)['enabled'])
        self.assertTrue(self.a.db.camera_by_id(1)['enabled'])
        for ok in (False,True):
            self.b.state['probe'] = lambda *a, **kw: ProbeResult(True,ok,ok,'')
            test = self.button(self.page(),'test')
            self.assertEqual(self.post(test,'',reactivate='yes').status_code,303)
            self.assertEqual(bool(self.b.db.camera_by_id(1)['enabled']),ok)

    def test_device(self):
        self.case.manage()
        with patch.dict(self.b.state, tapo_control=lambda body:dict(info=dict(model='Test model'),tracking='off')):
            url = self.button(self.page(), 'device')
            read = self.post(url,'device', action='read',auth='camera')
            self.assertEqual(read.status_code,200)
            self.assertIn('Test model',read.json['html'])
            self.assertNotIn('action="/cameras/1',read.json['html'])
            self.assertEqual(self.post(url,'tracking',action='status').json['status'],'off')
