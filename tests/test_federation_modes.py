"""Exercise both sites over signed HTTPS using the existing two-app fixture."""
import re
import sqlite3
import unittest
from unittest.mock import patch
from werkzeug.exceptions import Conflict
import test_federation_sites as sites
from akealens.auth_local import hash_password
from akealens.federation_sites import Federation
from akealens.federation_transport import FederationError, send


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

    def controller(self, op, site=None):
        path = '/settings/federation'
        revision = re.search(r'name="revision" value="([^"]+)"', self.fx.client.get(path).text)[1]
        return self.fx.client.post(path, data=dict(operation=op, site=site or self.edge,
                                                   csrf_token='test', revision=revision))

    def break_pair(self, action, *, lose_reply):
        ticket = self.review()
        self.assertEqual(self.form('approve', site=self.site).status_code, 302)
        def interrupted(peer, payload, *args, **kwargs):
            if payload['action'] == action:
                if lose_reply:
                    send(peer, payload, *args, **kwargs).close()
                raise FederationError()
            return send(peer, payload, *args, **kwargs)
        with patch('akealens.federation_sites.send', side_effect=interrupted):
            page = self.confirm(ticket)
        self.assertEqual(page.status_code, 400)
        return page

    def test_lost_first_response_keeps_legacy_secret_and_exact_grants(self):
        old = self.fx.pair(('live','ptz'))
        inbound = self.b.config['in'][self.site]
        self.break_pair('pair', lose_reply=True)
        self.assertFalse(self.a.config.get('staged'))
        self.assertIs(self.a.config['out'][self.edge], old)
        self.assertIs(self.b.config['in'][self.site], inbound)
        self.assertEqual(self.a.post(old, 0, 'inventory', {})['cameras'][0]['grants'], ['live','ptz'])
        self.manage()

    def test_failed_controller_storage_preserves_old_share_or_durable_confirmation(self):
        old = self.fx.pair(('live',))
        inbound = self.b.config['in'][self.site]
        ticket = self.review()
        self.assertEqual(self.form('approve', site=self.site).status_code, 302)
        with patch.object(self.a, 'save', side_effect=sqlite3.OperationalError()):
            self.assertEqual(self.confirm(ticket).status_code, 400)
        self.assertIs(self.b.config['in'][self.site], inbound)
        self.assertIs(self.a.config['out'][self.edge], old)
        self.assertEqual(self.a.post(old, 0, 'inventory', {})['mode'], 'legacy')

        ticket = self.review()
        self.assertEqual(self.form('approve', site=self.site).status_code, 302)
        save = self.a.save
        def fail_final(**changes):
            if 'out' in changes:
                raise sqlite3.OperationalError()
            save(**changes)
        with patch.object(self.a, 'save', side_effect=fail_final):
            self.assertEqual(self.confirm(ticket).status_code, 400)
        accepted = self.b.config['in'][self.site]
        self.assertEqual(accepted['mode'], 'managed')
        self.assertIs(self.a.config['out'][self.edge], old)
        self.assertEqual(self.controller('resume_pair').status_code, 302)
        self.assertIs(self.b.config['in'][self.site], accepted)
        self.assertTrue(self.a.config['out'][self.edge]['converted'])

    def test_approval_cannot_replace_a_changed_inbound_share(self):
        self.fx.pair(('live',))
        self.break_pair('pair_ack', lose_reply=False)
        replacement = dict(self.b.config['in'][self.site], grants={})
        self.b.change('in', self.site, replacement)
        self.assertEqual(self.controller('resume_pair').status_code, 400)
        self.assertIs(self.b.config['in'][self.site], replacement)

    def test_lost_confirmation_recovers_with_new_signed_request_after_restart(self):
        old = self.fx.pair(('live',))
        page = self.break_pair('pair_ack', lose_reply=True)
        candidate = self.a.config['staged'][self.edge]
        self.assertIn('value="resume_pair"', page.text)
        self.assertNotIn(candidate['auth'], page.text)
        self.assertNotIn(self.a.vault.decrypt(candidate['auth']), page.text)
        self.assertIs(self.a.config['out'][self.edge], old)
        accepted = self.b.config['in'][self.site]
        self.assertEqual(accepted['mode'], 'managed')
        # Simulate controller restart. Reading config or polling must not finish the handover.
        with patch.object(Federation, '_snapshot'):
            restarted = Federation(self.a.state)
        self.assertEqual(restarted.config['out'][self.edge], old)
        restored = restarted.config['staged'][self.edge]
        restarted.finish_pair(self.edge, restored, lambda: True)
        self.assertFalse(restarted.config['staged'])
        self.assertIs(self.b.config['in'][self.site], accepted)
        self.assertEqual(restarted.config['out'][self.edge]['mode'], 'managed')
        self.assertTrue(restarted.config['out'][self.edge]['converted'])
        self.assertTrue(restarted.inventory(self.fx.admin)[0]['managed'])

    def test_lost_ack_request_does_not_authorize_candidate_or_lose_old_share(self):
        old = self.fx.pair(('live',))
        self.break_pair('pair_ack', lose_reply=False)
        candidate = self.a.config['staged'][self.edge]
        with self.assertRaises(FederationError):
            send(candidate, dict(site=self.site,action='inventory'), self.a.vault.decrypt(candidate['auth']))
        self.assertEqual(self.a.post(old, 0, 'inventory', {})['mode'], 'legacy')
        self.assertEqual(self.controller('resume_pair').status_code, 302)
        self.assertEqual(self.a.config['out'][self.edge]['mode'], 'managed')
        self.assertFalse(self.a.config['staged'])
        self.assertEqual(self.controller('resume_pair').status_code, 400)

    def test_expired_and_revoked_handover_cannot_be_replayed(self):
        old = self.fx.pair(('live',))
        self.break_pair('pair_ack', lose_reply=False)
        self.b.pairing = (self.b.pairing[0], 0, *self.b.pairing[2:])
        self.assertEqual(self.controller('resume_pair').status_code, 400)
        self.assertIs(self.a.config['out'][self.edge], old)
        self.assertEqual(self.controller('forget_pair').status_code, 302)
        self.assertEqual(self.a.post(old, 0, 'inventory', {})['mode'], 'legacy')
        self.break_pair('pair_ack', lose_reply=True)
        self.b.change('in', self.site, None)
        self.assertEqual(self.controller('resume_pair').status_code, 400)
        self.assertFalse(self.b.config['in'])

    def test_crossed_confirmations_preserve_one_direction(self):
        ticket = self.review()
        self.assertEqual(self.form('approve', site=self.site).status_code, 302)
        code = self.a.issue(self.a.db.user_by_id(self.fx.admin), self.a.local_name, {}, 'managed')
        reverse = dict(site=self.edge, name=self.b.local_name, code=code)
        self.a.accept(dict(reverse, action='identify'))
        self.assertEqual(self.controller('approve').status_code, 302)
        attempted = []
        def crossed(peer, payload, *args, **kwargs):
            if payload['action'] == 'pair':
                with self.assertRaises(Conflict):
                    self.a.accept(dict(reverse, action='pair', mode='managed', expected=self.site, ack=True))
                attempted.append(True)
            return send(peer, payload, *args, **kwargs)
        with patch('akealens.federation_sites.send', side_effect=crossed):
            self.assertEqual(self.confirm(ticket).status_code, 302)
        self.assertEqual(attempted, [True])
        self.assertFalse(self.a.connecting)
        self.assertFalse(self.a.config['in'])
        self.assertEqual(self.b.config['in'][self.site]['mode'], 'managed')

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
        self.assertFalse(p['converted'])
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
