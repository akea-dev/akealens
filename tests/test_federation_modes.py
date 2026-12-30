"""Exercise both sites over signed HTTPS using the existing two-app fixture."""
import re
import unittest
import test_federation_sites as sites
from akealens.auth_local import hash_password
from akealens.federation_transport import FederationError


class ModeTest(unittest.TestCase):
    def setUp(self):
        fx = self.fx = sites.FederationTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.a, self.b = fx.fed, fx.remote
        self.site = self.a.config['site']
        self.edge = self.b.config['site']

    def form(self, op, **values):
        path = '/settings/federation'
        revision = re.search(r'name="revision" value="([^"]+)"', self.fx.issuer.get(path).text)[1]
        return self.fx.issuer.post(path, data=dict(operation=op, csrf_token='test',
                                                    revision=revision, **values))

    def review(self, mode='managed', **values):
        if mode == 'managed':
            values['handover'] = 'yes'
        page = self.form('issue', mode=mode, **values)
        self.assertEqual(page.status_code, 200)
        code = self.b.pairing[0]
        self.assertIn(code, page.text)
        page = self.fx.client.post('/settings/federation', data=dict(self.fx.addr,
            operation='prepare', csrf_token='test', code=code))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(code, page.text)
        return self.a.pending[2]

    def confirm(self, ticket):
        return self.fx.client.post('/settings/federation', data=dict(operation='pair', ticket=ticket,
                                                                      csrf_token='test'))

    def manage(self):
        ticket = self.review()
        self.assertEqual(self.form('approve', site=self.site).status_code, 302)
        self.assertEqual(self.confirm(ticket).status_code, 302)
        return self.a.config['out'][self.edge]

    def test_modes(self):
        for mode in ('live', 'recordings'):
            ticket = self.review(mode, selected='1', **{'camera-1': ['purge','delete']})
            self.assertFalse(self.b.config['in'])
            self.assertEqual(self.confirm(ticket).status_code, 302)
            rights = self.a.inventory(self.fx.admin)[0]['grants']
            self.assertEqual(rights, ['live'] if mode == 'live' else ['archive','export','live'])
            self.assertEqual(self.form('revoke', site=self.site).status_code, 302)
            self.a.change('out', self.edge, None)
        self.assertEqual(self.form('issue', mode='live', selected='1',
                                   **{'level-1':'management'}).status_code, 400)

    def test_empty_then_dynamic_and_revoke(self):
        self.b.db._run('DELETE FROM cameras')
        p = self.manage()
        self.assertEqual(self.a.inventory(self.fx.admin), [])
        cid = self.b.db.add_camera(0, 'second', '192.168.1.2', 554, 2020, 'stream1',
                                   self.b.vault.encrypt('dummy'), self.b.vault.encrypt('dummy'))
        self.b.db.set_camera_status(cid, enabled=1)
        self.a.refresh(p)
        self.assertIn('ptz_home', self.a.inventory(self.fx.admin)[0]['grants'])
        rights = self.a.inventory(self.fx.regular)[0]['grants']
        self.assertNotIn('ptz_home', rights)
        self.assertTrue({'ptz','ptz_patrol','ptz_recall'} <= set(rights))
        self.assertNotIn('delete', self.a.inventory(self.fx.admin)[0]['grants'])
        self.assertEqual(self.form('issue', mode='managed', handover='yes').status_code, 400)
        self.assertEqual(self.form('revoke', site=self.site).status_code, 403)
        self.b.db._run("UPDATE users SET password_hash=? WHERE id=?", (hash_password("Temporary123"), self.fx.owner))
        self.assertEqual(self.form('revoke', site=self.site, admin_confirm_password='Temporary123').status_code, 302)
        with self.assertRaises(FederationError):
            self.a.post(p, 0, 'inventory', {})

    def test_conversion_needs_approval_and_invalidates_old_pair(self):
        old = self.fx.pair(('live',))
        ticket = self.review()
        self.assertEqual(self.confirm(ticket).status_code, 400)
        self.assertEqual(self.b.config['in'][self.site]['grants'], {'1':['live']})
        new = self.manage()
        self.assertNotEqual(old['auth'],new['auth'])
        with self.assertRaises(FederationError):
            self.a.post(old, 0, 'inventory', {})
        self.assertEqual(self.b.config['in'][self.site]['mode'],'managed')
        self.assertEqual(self.form('share', site=self.site).status_code,403)
