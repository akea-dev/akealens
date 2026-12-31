"""A lost manual test response must never cause a second camera command."""
import unittest
from unittest.mock import patch

import test_managed_cameras as managed
from akealens.cameras import ProbeResult
from akealens.federation_transport import FederationError
from akealens.i18n import CATALOGS


class TestReceipt(unittest.TestCase):
    def setUp(self):
        fx = self.fx = managed.ManagementTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.case.manage()
        fx.a.db.save_preferences(fx.fx.admin, language='en')
        fx.b.db.save_preferences(fx.fx.owner, language='de')
        self.before = fx.a.db.camera_by_id(1)
        self.db = fx.b.db
        self.probe = fx.b.state['probe']
        self.receipt_url = fx.fx.prefix + '/manage/receipt'

    def submit(self, *, lose=True, status=None, direct=None):
        fx = self.fx
        url = fx.button(fx.page(), 'test')
        send, calls = fx.a.post, []
        self.probe.reset_mock()

        def transport(peer, cid, action, body, **kw):
            answer = send(peer, cid, action, body, **kw)
            if action == 'manage':
                calls.append(body['op'])
                if body['op'] == 'test':
                    if direct:
                        return direct(answer).copy()
                    if lose:
                        raise FederationError()
                if body['op'] == 'status' and status:
                    return status(answer)
            return answer

        with patch.object(fx.a, 'post', side_effect=transport):
            response = fx.client.post(url, data={'csrf_token': 'test'})
        self.assertEqual(calls, ['test', 'status'] if lose else ['test'])
        self.probe.assert_called_once()
        fx.a.state['probe'].assert_not_called()
        self.assertEqual(fx.a.db.camera_by_id(1), self.before)
        return response

    def deactivate(self, *args, **kwargs):
        self.assertTrue(self.db.deactivate(1))
        return ProbeResult(True, True, True, '')

    def pending(self, expected):
        with self.fx.client.session_transaction() as session:
            self.assertEqual('site_receipt' in session, expected)
        page = self.fx.client.get('/cameras').text
        self.assertEqual(('</strong> · ' + CATALOGS['en']['site_uncertain']) in page, expected)
        self.assertEqual(self.receipt_url in page, expected)

    def rejected(self, lose):
        self.probe.side_effect = self.deactivate
        response = self.submit(lose=lose)
        self.assertFalse(self.db.camera_by_id(1)['enabled'])
        self.assertTrue(self.db.camera_by_id(1)['manually_disabled'])
        receipt = self.fx.local_receipt()
        self.assertEqual((receipt['operation'], receipt['state'], receipt['http']), ('test', 'rejected', 409))
        self.assertEqual((response.status_code, response.location), (409, None))
        self.pending(False)
        self.assertEqual(response.json, {'error': CATALOGS['en']['camera_edit_stale']})

    def test_direct_rejection(self):
        self.rejected(False)

    def test_rejection_confirmed_after_response_loss(self):
        self.rejected(True)

    def test_outage_preserves_ticket_until_matching_status(self):
        def outage(_):
            raise FederationError()

        self.probe.side_effect = self.deactivate
        response = self.submit(status=outage)
        self.assertEqual((response.status_code, response.location), (303, '/cameras'))
        self.pending(True)
        self.assertTrue(self.db.camera_by_id(1)['manually_disabled'])
        with patch.object(self.fx.a, 'post', return_value=dict(operation='delete', state='completed', http=200)):
            self.fx.post(self.receipt_url)
        self.pending(True)
        response = self.fx.post(self.receipt_url)
        self.assertEqual(response.status_code, 303)
        self.assertIn('role="alert">' + CATALOGS['en']['camera_edit_stale'] + '</div>',
                      self.fx.client.get(response.location).text)
        self.pending(False)
        self.probe.assert_called_once()

    def test_incomplete_or_unrelated_receipt_stays_pending(self):
        for changes in ({'operation': 'connection'}, {'state': 'uncertain'}, {'camera': 2},
                        {'actor': -1}, {'actor': True}, {'camera': True}, {'site': 'not-the-controller'},
                        {'probe_ok': None}, {'probe_ok': 1},
                        {'probe_skipped': True}, {'state': 'rejected', 'http': 502}):
            with self.subTest(changes=changes):
                response = self.submit(status=lambda result: dict(result, **changes))
                self.assertEqual(response.location, '/cameras')
                self.pending(True)
                self.fx.post(self.receipt_url, dismiss='yes')

    def test_missing_outcome_uses_one_status_read(self):
        for result in (dict(http=200, saved=True), dict(http=200, saved=True, probe_ok='false')):
            with self.subTest(reply=result):
                response = self.submit(direct=lambda _: result)
                self.assertEqual(response.location, self.fx.root + '1#overview')
                self.pending(False)
        response = self.submit(direct=lambda _: dict(http=200), status=lambda _: {})
        self.assertEqual(response.location, '/cameras')
        self.pending(True)

    def test_confirmed_check_reports_the_actual_result(self):
        for ok, label in ((True, 'Connection OK. Recording is enabled.'), (False, 'The connection test failed.')):
            with self.subTest(ok=ok):
                self.probe.return_value = ProbeResult(ok, ok, ok, 'private detail')
                response = self.submit()
                self.assertEqual(response.location, self.fx.root + '1#overview')
                page = self.fx.client.get(response.location).text
                self.assertIn('role="alert">' + CATALOGS['en'][label] + '</div>', page)
                self.assertNotIn('private detail', page)
                self.pending(False)
