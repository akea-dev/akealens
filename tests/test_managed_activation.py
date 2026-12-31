"""First activation over signed loopback HTTPS, with camera I/O replaced."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

import test_managed_cameras as managed
from akealens.cameras import ProbeResult


class ManagedActivation(unittest.TestCase):
    def setUp(self):
        fx = self.fx = managed.ManagementTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.case.manage()
        create = fx.button(fx.page('new'), 'create')
        reply = fx.post(create, name='New camera', host='192.168.5.9',
                        camera_user='fixture', camera_password='fixture-only')
        self.assertEqual(reply.json['target'], fx.root + '2#overview')
        self.db = fx.b.db
        self.assertFalse(self.db.camera_by_id(2)['enabled'])
        self.assertTrue(self.db.needs_ptz_setup(2))
        self.probe = fx.b.state['probe']
        self.probe.assert_not_called()
        self.result = ProbeResult(True, True, True, '', ptz_services=('media', 'ptz'))
        self.probe.return_value = self.result
        self.home = self.enterContext(patch('akealens.ptz_position.setup_home', return_value=None))
        self.write = self.enterContext(patch.object(self.db, 'save_camera_check', wraps=self.db.save_camera_check))

    def activate(self, status=303, **fields):
        url = self.fx.button(self.fx.page(2), 'test')
        response = self.fx.post(url, '', **fields)
        self.assertEqual(response.status_code, status)
        self.fx.a.state['probe'].assert_not_called()

    def revoke(self, *args, **kwargs):
        self.fx.b.change('in', self.fx.case.site, None)
        return self.result

    def assert_inactive(self):
        self.assertEqual((self.probe.call_count, self.write.call_count), (1, 0))
        self.assertFalse(self.db.camera_by_id(2)['enabled'])
        self.assertTrue(self.db.needs_ptz_setup(2))

    def test_revoked_during_probe_never_requests_home(self):
        self.probe.side_effect = self.revoke
        self.activate(403)
        self.assert_inactive()
        self.assertEqual(self.home.call_count, 0)

    def test_revoked_during_home_cannot_publish(self):
        def revoke_in_parallel():
            self.assertTrue(self.db._lock.acquire(timeout=1))
            try:
                self.revoke()
            finally:
                self.db._lock.release()

        def withdraw(*args):
            # A separate thread must be able to acquire the DB lock while
            # the optional position read is in progress.
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(revoke_in_parallel).result(timeout=3)

        self.home.side_effect = withdraw
        self.activate(403)
        self.home.assert_called_once()
        self.assert_inactive()

    def test_first_home_reuses_services_and_is_not_repeated(self):
        self.home.return_value = dict(mode='fixed', fixed=[.1, -.3], delay=60, reconnect=True, revision=1)
        self.activate()
        self.assertEqual(self.home.call_count, 1)
        self.assertTrue(self.home.call_args.args[0] is self.probe.call_args.args[0])
        self.assertEqual(self.home.call_args.args[1], self.result.ptz_services)
        self.probe.assert_called_once()
        self.write.assert_called_once()
        camera = self.db.camera_by_id(2)
        self.assertTrue(camera['enabled'])
        self.assertFalse(self.db.needs_ptz_setup(2))
        self.assertEqual(self.fx.b.state['ptz'].load(camera)['fixed'], [.1, -.3])
        self.activate()
        self.assertEqual((self.probe.call_count, self.write.call_count), (2, 2))
        self.home.assert_called_once()

    def test_without_ptz_activates_without_home(self):
        self.result.ptz_services = None
        self.activate()
        self.assertTrue(self.db.camera_by_id(2)['enabled'])
        self.probe.assert_called_once()
        self.write.assert_called_once()
        self.home.assert_not_called()

    def test_setup_check_does_not_activate_or_consume_first_home(self):
        from akealens.credential_ui import check_connection

        result, saved = check_connection(self.fx.b.state, self.db.camera_by_id(2), activate=False)
        self.assertTrue(saved and result.ok)
        self.assertEqual((self.probe.call_count, self.home.call_count, self.write.call_count), (1, 0, 1))
        self.assertFalse(self.db.camera_by_id(2)['enabled'])
        self.assertTrue(self.db.needs_ptz_setup(2))
        self.assertTrue(self.db.deactivate(2))
        self.activate(409)
        self.assertEqual((self.probe.call_count, self.home.call_count, self.write.call_count), (1, 0, 1))
        self.activate(reactivate='yes')
        self.assertEqual((self.probe.call_count, self.home.call_count, self.write.call_count), (2, 1, 2))
        self.assertTrue(self.db.camera_by_id(2)['enabled'])
