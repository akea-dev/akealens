"""Site-local capability checks and orientation settings, with no device writes."""
import unittest
from unittest.mock import Mock, patch

from flask import has_request_context

import test_managed_cameras as managed
from akealens import camera_actions, camera_checks


CAPS = ('<Envelope><GetCapabilitiesResponse><Capabilities><Device/>'
        '<Media><XAddr>http://camera.invalid/media</XAddr></Media>{}'
        '</Capabilities></GetCapabilitiesResponse></Envelope>')
PTZ = '<PTZ><XAddr>http://camera.invalid/ptz</XAddr></PTZ>'
PROFILES = '<Envelope><GetProfilesResponse>{}</GetProfilesResponse></Envelope>'
PROFILE = '<Profiles token="one">{}</Profiles>'


class CameraPTZActions(unittest.TestCase):
    def setUp(self):
        fx = self.fx = managed.ManagementTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.state, self.db = fx.b.state, fx.b.db
        self.soap = self.enterContext(patch('akealens.onvif_transport.soap'))
        self.home = self.enterContext(patch('akealens.ptz_position.setup_home'))
        self.save = self.enterContext(patch.object(self.db, 'save_camera_check', wraps=self.db.save_camera_check))
        self.change = self.enterContext(patch.object(self.db, 'set_camera_status', wraps=self.db.set_camera_status))
        self.before = fx.a.db.camera_by_id(1)

    def tearDown(self):
        self.home.assert_not_called()
        self.fx.b.state['probe'].assert_not_called()
        self.fx.a.state['probe'].assert_not_called()
        self.assertEqual(self.fx.a.db.camera_by_id(1), self.before)
        self.assertEqual(self.fx.a.db.camera_checks(self.before, None), {})

    def authorize(self):
        return self.db.user_by_id(self.fx.fx.owner)

    def test_discovery_without_request_never_enables_camera(self):
        self.assertFalse(has_request_context())
        self.db.set_camera_status(1, enabled=0)
        samples = [
            (PTZ, PROFILE.format('<PTZConfiguration/>'), True),
            ('', PROFILE.format(''), False),
            (PTZ, PROFILE.format(''), None),
            ('', '<Profiles/>', None),
            ('', '', None),
            (PTZ, TimeoutError(), None),
        ]
        for service, profile, expected in samples:
            with self.subTest(service=service, profile=profile):
                self.soap.reset_mock()
                self.soap.side_effect = [CAPS.format(service), PROFILES.format(profile)
                                         if isinstance(profile, str) else profile]
                self.assertIs(camera_checks.check_ptz(self.state, 1, self.authorize), expected)
                self.assertEqual([c.args[2].split()[0] for c in self.soap.call_args_list],
                                 ['<GetCapabilities', '<GetProfiles'])
                camera = self.db.camera_by_id(1)
                self.assertFalse(camera['enabled'])
                self.assertTrue(self.db.needs_ptz_setup(1))
                check = self.db.camera_checks(camera, None)['ptz']
                self.assertIs(check['data']['supported'], expected)
                self.assertIs(check['ok'], expected is not None)
        self.assertEqual(self.save.call_count, len(samples))

    def test_lost_session_during_discovery_drops_inconclusive_evidence(self):
        def revoke(*args, **kwargs):
            self.db.revoke_login_sessions(self.fx.fx.owner)
            raise TimeoutError()

        self.soap.side_effect = revoke
        response = self.fx.fx.issuer.post('/cameras/1/check-ptz', data=dict(csrf_token='test'))
        self.assertEqual(response.status_code, 403)
        self.soap.assert_called_once()
        self.save.assert_not_called()

    def test_remote_revocation_after_profiles_blocks_publication(self):
        fx = self.fx
        fx.case.manage()
        url = fx.button(fx.page(), 'check')

        def revoke(ctx, service, request, **kwargs):
            if request.startswith('<GetCapabilities'):
                return CAPS.format(PTZ)
            fx.b.change('in', fx.case.site, None)
            return PROFILES.format(PROFILE.format('<PTZConfiguration/>'))

        self.soap.side_effect = revoke
        self.assertEqual(fx.post(url).status_code, 403)
        self.assertEqual(self.soap.call_count, 2)
        self.save.assert_not_called()

    def test_orientation_is_local_and_needs_one_value(self):
        self.assertFalse(has_request_context())
        for values in ([], [''], ['2'], ['1', '1'], ['0', '1'], [1]):
            with self.assertRaises(camera_checks.InvalidOrientation):
                camera_checks.set_orientation(self.state, 1, self.authorize, values=values)
        with self.assertRaises(camera_actions.AccessDenied):
            camera_checks.set_orientation(self.state, 1, lambda: None, values=['1'])
        self.change.assert_not_called()
        camera_checks.set_orientation(self.state, 1, self.authorize, values=['1'])
        self.change.assert_called_once_with(1, ptz_inverted=1)
        self.db.begin_camera_deletion(1, self.fx.fx.tmp)
        with self.assertRaises(camera_actions.StaleEdit):
            camera_checks.set_orientation(self.state, 1, self.authorize, values=['0'])
        self.change.assert_called_once()
        self.soap.assert_not_called()
        self.save.assert_not_called()

    def test_local_html_ajax_and_duplicate_orientation(self):
        def submit(value, ajax=False):
            return self.fx.fx.issuer.post('/cameras/1/orientation', data=dict(csrf_token='test', ptz_inverted=value),
                                          headers={'X-Review': 'camera' if ajax else ''})

        self.assertEqual(submit(['1', '1']).status_code, 400)
        self.assertEqual(submit('on', True).status_code, 400)
        response = submit('1')
        self.assertEqual((response.status_code, response.location), (302, '/cameras/1#features'))
        self.assertEqual(self.db.camera_by_id(1)['ptz_inverted'], 1)
        self.assertEqual(submit('0', True).json, dict(saved=True, target='/cameras/1#features'))
        self.assertEqual(self.db.camera_by_id(1)['ptz_inverted'], 0)
        self.assertEqual(self.change.call_count, 2)
        self.soap.assert_not_called()
        self.save.assert_not_called()

    def test_remote_actions_bypass_post_views_and_cannot_be_replayed(self):
        fx = self.fx
        fx.case.manage()
        forbidden = Mock(side_effect=AssertionError('local POST view called'))
        self.soap.side_effect = [CAPS.format(PTZ), PROFILES.format(PROFILE.format('<PTZConfiguration/>'))]
        check = fx.button(fx.page(), 'check')
        target = fx.root + '1#features'
        with patch.dict(fx.fx.edge.view_functions, camera_check_ptz=forbidden, camera_orientation=forbidden):
            self.assertEqual(fx.post(check).json, dict(saved=True, target=target))
            self.assertEqual(fx.post(check).status_code, 409)
            self.assertTrue(self.db.camera_checks(self.db.camera_by_id(1), None)['ptz']['data']['supported'])
            for value in (['1', '0'], ['1', '1'], '01'):
                url = fx.button(fx.page(), 'orientation')
                self.assertEqual(fx.post(url, ptz_inverted=value).status_code, 400)
            url = fx.button(fx.page(), 'orientation')
            response = fx.post(url, '', ptz_inverted='1')
            self.assertEqual((response.status_code, response.location), (303, target))
            self.assertEqual(self.db.camera_by_id(1)['ptz_inverted'], 1)
            self.assertEqual(fx.post(url, ptz_inverted='0').status_code, 409)
            response = fx.post(fx.button(fx.page(), 'orientation'), ptz_inverted='0')
            self.assertEqual(response.json, dict(saved=True, target=target))
            self.assertEqual(self.db.camera_by_id(1)['ptz_inverted'], 0)
        forbidden.assert_not_called()
        self.assertEqual((self.soap.call_count, self.save.call_count, self.change.call_count), (2, 1, 2))
