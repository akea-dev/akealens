"""Manual connection checks on a real site with only camera I/O replaced."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import Mock, patch

from flask import has_request_context

import test_managed_cameras as managed
from akealens import camera_actions, camera_checks
from akealens.cameras import ProbeResult


class ManualCheck(unittest.TestCase):
    def setUp(self):
        fx = self.fx = managed.ManagementTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.db, self.state = fx.b.db, fx.b.state
        self.db.set_camera_status(1, enabled=0, status='new')
        self.assertTrue(self.db.needs_ptz_setup(1))
        self.probe = self.state['probe']
        self.probe.return_value = ProbeResult(True, True, True, 'local diagnostic', ptz_services=('media', 'ptz'))
        self.home = self.enterContext(patch('akealens.ptz_position.setup_home', return_value=None))
        self.write = self.enterContext(patch.object(self.db, 'save_camera_check', wraps=self.db.save_camera_check))

    def authorize(self):
        return self.db.user_by_id(self.fx.fx.owner)

    def counts(self):
        return self.probe.call_count, self.home.call_count, self.write.call_count

    def local(self, **fields):
        return self.fx.fx.issuer.post('/cameras/1/test', data=dict(csrf_token='test', **fields))

    def test_setup_then_activation_outside_a_request(self):
        self.assertFalse(has_request_context())
        run = camera_checks.test_connection
        result = run(self.state, 1, self.authorize, setup=True, reactivate=True)
        self.assertTrue(result.probe.ok)
        self.assertFalse(result.camera['enabled'])
        self.assertEqual(self.counts(), (1, 0, 1))
        self.assertTrue(self.db.needs_ptz_setup(1))
        self.assertTrue(run(self.state, 1, self.authorize).camera['enabled'])
        self.assertEqual(self.counts(), (2, 1, 2))
        self.assertTrue(run(self.state, 1, self.authorize).camera['enabled'])
        self.assertEqual(self.counts(), (3, 1, 3))
        self.assertTrue(self.db.deactivate(1))
        for fields in ({}, {'setup': True, 'reactivate': True}):
            with self.assertRaises(camera_actions.StaleEdit):
                run(self.state, 1, self.authorize, **fields)
        self.assertEqual(self.counts(), (3, 1, 3))
        self.assertTrue(run(self.state, 1, self.authorize, reactivate=True).camera['enabled'])
        self.assertEqual(self.counts(), (4, 1, 4))

    def test_local_setup_and_diagnostics(self):
        response = self.local(setup='1')
        self.assertEqual((response.status_code, response.location), (303, '/settings/checks#camera-1'))
        self.assertEqual(self.counts(), (1, 0, 1))
        self.assertFalse(self.db.camera_by_id(1)['enabled'])
        response = self.local()
        self.assertEqual(response.status_code, 200)
        self.assertIn('local diagnostic', response.text)
        self.assertEqual(self.counts(), (2, 1, 2))

    def test_disabled_before_home_and_reactivation_requires_consent(self):
        def disable(*args):
            self.db.deactivate(1)
            return self.probe.return_value

        self.probe.side_effect = disable
        self.assertEqual(self.local().status_code, 409)
        self.assertEqual(self.local(reactivate=['yes', 'no']).status_code, 409)
        self.assertEqual(self.counts(), (1, 0, 0))
        self.assertTrue(self.db.camera_by_id(1)['manually_disabled'])

    def test_session_lost_in_probe_blocks_home(self):
        def revoke(*args):
            self.db.revoke_login_sessions(self.fx.fx.owner)
            return self.probe.return_value

        self.probe.side_effect = revoke
        self.assertEqual(self.local().status_code, 403)
        self.assertEqual(self.counts(), (1, 0, 0))
        self.assertFalse(self.db.camera_by_id(1)['enabled'])

    def test_deletion_while_reading_home_blocks_write(self):
        self.home.side_effect = lambda *args: self.db.begin_camera_deletion(1, self.fx.fx.tmp)
        self.assertEqual(self.local().status_code, 409)
        self.assertEqual(self.local().status_code, 409)
        self.assertEqual(self.counts(), (1, 1, 0))
        self.assertTrue(self.db.camera_deletion(1))

    def test_probe_serializes_only_this_camera(self):
        def available(lock):
            if lock.acquire(blocking=False):
                lock.release()
                return True
            return False

        def probe(*args):
            lock = self.state['live_manager'].camera_lock
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertEqual(list(pool.map(available, (lock(1), lock(2), self.db._lock))), [False, True, True])
            return self.probe.return_value

        self.probe.side_effect = probe
        self.assertTrue(camera_checks.test_connection(self.state, 1, self.authorize).probe.ok)
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_remote_uses_action_and_returns_only_the_outcome(self):
        fx = self.fx
        fx.case.manage()
        forbidden = Mock(side_effect=AssertionError('local POST view was called'))
        url = fx.button(fx.page(), 'test')
        answers = []
        send = fx.a.post

        def observe(peer, cid, action, body, **kwargs):
            answer = send(peer, cid, action, body, **kwargs)
            if action == 'manage' and body['op'] == 'test':
                answers.append(answer.copy())
            return answer

        with patch.dict(fx.fx.edge.view_functions, camera_test=forbidden), patch.object(fx.a, 'post', observe):
            self.assertEqual(fx.post(url, setup='1').status_code, 400)
            self.assertEqual(self.counts(), (0, 0, 0))
            url = fx.button(fx.page(), 'test')
            response = fx.post(url)
            self.assertEqual(response.json, dict(saved=True, target=fx.root + '1#overview'))
            self.assertEqual(fx.post(url).status_code, 409)
        forbidden.assert_not_called()
        self.assertEqual(answers[-1], dict(http=200, saved=True, probe_ok=True))
        self.assertEqual(self.counts(), (1, 1, 1))
        fx.a.state['probe'].assert_not_called()
