"""First activation, owner-side return and operator isolation. Synthetic ONVIF."""
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import test_camera_profiles as profiles
import test_ptz_controls as ptz
from akealens.cameras import ProbeResult, probe_camera
from akealens.ptz_control import home
from akealens.ptz_position import setup_home, Unconfirmed
from akealens.supervisor import Supervisor


def profile(field='DefaultAbsolutePantTiltPositionSpace'):
    option = f'<{field}>/PositionGenericSpace</{field}>' if field else ''
    return ('<Envelope><Profiles token="main"><PTZConfiguration token="config">'
            f'{option}</PTZConfiguration></Profiles></Envelope>')


def status(x='.2', moving='UNKNOWN'):
    return ('<Envelope><GetStatusResponse><PTZStatus>'
            f'<Position><PanTilt x="{x}" y="-.4"/></Position>'
            f'<MoveStatus><PanTilt>{moving}</PanTilt></MoveStatus>'
            '</PTZStatus></GetStatusResponse></Envelope>')


class FirstActivation(unittest.TestCase):
    def setUp(self):
        fx = self.fx = profiles.Profiles()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.cid = fx.add(1, camera_user='test', camera_password='test-only')
        fx.success.ptz_services = ('media', 'ptz')
        self.soap = self.enterContext(patch('akealens.ptz_position.soap'))
        self.enterContext(patch('akealens.ptz_position.time.sleep'))

    def check(self):
        fx = self.fx
        fx.post(f'/cameras/{self.cid}/test')
        return fx.state['ptz'].load(fx.status(self.cid))

    def test_reuse_explicit_test_and_pin_advertised_endpoints(self):
        ctx = SimpleNamespace(host='camera.invalid', port=554, onvif_netloc='camera.invalid:2020',
                              scrub=lambda text: text)
        caps = ('<Envelope><Capabilities><Events/><Media><XAddr>http://other.invalid/m</XAddr>'
                '</Media><PTZ><XAddr>http://other.invalid/p</XAddr></PTZ></Capabilities></Envelope>')
        with patch('akealens.onvif_transport.soap', return_value=caps) as call:
            result = probe_camera(ctx, connect=MagicMock(), recorder_evidence='fresh')
            call.assert_called_once()
            self.assertEqual(call.call_args.kwargs['timeout'], 10)
        self.assertEqual(result.ptz_services, ('http://camera.invalid:2020/m', 'http://camera.invalid:2020/p'))
        self.assertNotIn('camera.invalid', repr(result))
        self.assertTrue(result.ok)

    def test_first_success_saves_only_confirmed_position_and_never_refreshes(self):
        fx = self.fx
        fx.probe.return_value = ProbeResult(True, False, True, 'failed')
        self.assertEqual(self.check()['revision'], 0)
        self.soap.assert_not_called()
        self.assertTrue(fx.db.needs_ptz_setup(self.cid))
        fx.probe.return_value = fx.success
        self.soap.side_effect = [profile(), status('.5', 'MOVING'), status('.3'), status(), status()]
        cfg = self.check()
        self.assertEqual((cfg['mode'], cfg['delay'], cfg['reconnect'], home(cfg)),
                         ('fixed', 60, True, [.2, -.4]))
        self.assertFalse(fx.db.needs_ptz_setup(self.cid))
        self.assertTrue(fx.status(self.cid)['enabled'])
        self.assertEqual(self.check(), cfg)
        self.assertEqual([c.args[2].split()[0] for c in self.soap.call_args_list],
                         ['<GetProfiles'] + ['<GetStatus'] * 4)

    def test_unconfirmed_target_requires_explicit_home(self):
        self.soap.side_effect = [profile(), status(), OSError()]
        cfg = self.check()
        self.assertEqual((cfg['mode'], cfg['delay'], cfg['reconnect'], home(cfg)), ('fixed', 60, True, None))
        self.fx.db.set_camera_status(self.cid, enabled=0)
        self.assertEqual(self.check(), cfg)
        self.assertEqual(self.soap.call_count, 3)
        self.assertTrue(self.fx.status(self.cid)['enabled'])

    def test_no_absolute_space_or_profile_and_non_ptz_device(self):
        self.soap.side_effect = [profile(None), '<Envelope><Spaces/></Envelope>',
                                 '<Envelope><Profiles token="main"/></Envelope>']
        for _ in range(2):
            self.assertIsNone(setup_home(None, ('media', 'ptz')))
        self.fx.success.ptz_services = None
        self.assertEqual(self.check()['mode'], 'camera')
        self.assertEqual(self.soap.call_count, 3)

    def test_supported_spaces_without_a_default_and_bad_status(self):
        self.soap.side_effect = [profile(None), '<Envelope><Spaces><AbsolutePanTiltPositionSpace>'
                                 '<URI>/PositionGenericSpace</URI></AbsolutePanTiltPositionSpace>'
                                 '</Spaces></Envelope>', status(), status()]
        self.assertEqual(home(self.check()), [.2, -.4])
        for bad in (status('nan'), status('2'), status('.2', 'MOVING')):
            self.soap.side_effect = [profile('DefaultAbsolutePanTiltPositionSpace')] + [bad] * 9
            self.assertIsNone(home(setup_home(None, ('media', 'ptz'))))

    def test_upgrade_keeps_existing_camera_and_explicit_zero(self):
        fx = self.fx
        fx.db._run("DELETE FROM application_meta WHERE key='ptz-setup:1'")
        fx.db.migrate()
        self.assertEqual(self.check()['mode'], 'camera')
        for mode in ('camera', 'fixed', 'last', 'preset'):
            cfg = dict(fx.state['ptz'].load(fx.status(1)), mode=mode, fixed=[.8, .3], last=[.5, 0],
                       linked='p', presets={'p': dict(position=[0, 0], name='P')}, delay=0, reconnect=False)
            fx.state['ptz'].store(fx.status(1), cfg)
            fx.db.set_camera_status(1, enabled=0)
            self.assertEqual(self.check(), cfg)
        self.soap.assert_not_called()

    def test_stale_setup_cannot_save_against_replacement(self):
        db = self.fx.db
        old = self.fx.status(1)
        db.set_camera_status(1, onvif_port=2021)
        self.assertFalse(db.save_camera_check(old, None, 'stream', True, {}, activation_error='',
                                              ptz_setup=dict(mode='fixed', fixed=[.1, .2])))
        self.assertTrue(db.needs_ptz_setup(1))
        self.assertFalse(self.fx.status(1)['enabled'])


class HomeReturn(unittest.TestCase):
    def setUp(self):
        fx = self.fx = ptz.PTZControls()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.controls.store(fx.camera, dict(fx.config(), mode='fixed', fixed=[.2, -.4], delay=60, reconnect=True))
        fx.delegate('ptz', 'ptz_recall', 'ptz_patrol')

    def run_once(self):
        controls = self.fx.controls
        with patch.object(controls.quit, 'wait', side_effect=[False, True]):
            controls.run()

    def test_return_after_final_command_with_no_viewer(self):
        f = self.fx
        preset = f.save('Gate', [.6, -.2])
        f.send('move', client=f.viewer, direction='left')
        f.tick(59)
        def hold(*args, **kw):
            kw['on_dispatch']()
            f.now += 8
        f.move.side_effect = hold
        f.send('move', client=f.viewer, direction='up', hold='1')
        f.tick(59)
        f.device.go.assert_not_called()
        f.send('recall', client=f.viewer, preset=preset)
        self.assertEqual(f.device.go.call_args.args[0], [.6, -.2])
        for action in ('set_home', 'fixed', 'configure'):
            f.send(action, client=f.viewer, status=404)
        f.db.save_role('user', 'user', {'local.1': [], 'local.2': []})
        f.tick(59)
        f.device.go.assert_called_once()
        f.tick(1)
        self.assertEqual(f.device.go.call_args.args[0], [.2, -.4])
        self.assertEqual(home(f.config()), [.2, -.4])
        self.assertNotIn(1, f.controls.scheduled)

    def test_reconnect_only_from_offline_with_no_idle_polling(self):
        f = self.fx
        sup = object.__new__(Supervisor)
        sup.db, sup.clock, sup.integrity = f.db, lambda: f.now, None
        sup.camera_online = f.controls.became_online
        sup._on_status(1, 'online', 'renewed')
        with patch.object(f.db, 'camera_by_id') as read:
            self.run_once()
            read.assert_not_called()
        sup._on_status(1, 'offline', 'lost')
        sup._on_status(1, 'online', '')
        sup._on_status(1, 'online', 'renewed')
        with f.ch.lock:
            self.run_once()
        self.run_once()
        self.assertEqual(f.ch.deadline, f.now + 5)
        f.device.stable.side_effect = [Unconfirmed(), [.5, .4]]
        f.now += 5
        self.run_once()
        f.device.go.assert_not_called()
        f.now += 3
        self.run_once()
        f.device.go.assert_called_once()
        self.assertFalse(f.controls.scheduled or f.controls.online_events)

    def test_reactivation_resumes_schedule_without_requesting_home(self):
        f = self.fx
        key = f.save('Gate', [.1, .3])
        f.send('configure', patrol=key, schedule='10:30')
        f.db.set_camera_status(1, enabled=0)
        self.run_once()
        self.assertNotIn(1, f.controls.scheduled)
        f.db.set_camera_status(1, enabled=1, status='ready')
        sup = object.__new__(Supervisor)
        sup.db, sup.clock, sup.integrity = f.db, lambda: f.now, None
        sup.camera_online = f.controls.became_online
        sup._on_status(1, 'online', '')
        with patch('akealens.ptz_control.datetime') as clock:
            clock.now.return_value.strftime.return_value = '2026-12-30 10:29'
            self.run_once()
            self.assertIn(1, f.controls.scheduled)
            self.assertFalse(f.ch.deadline)
            clock.now.return_value.strftime.return_value = '2026-12-30 10:30'
            self.run_once()
        self.assertEqual(f.device.go.call_args.args[0], [.1, .3])

    def test_cancelled_preflight_preserves_due_home_if_operator_never_moves(self):
        f = self.fx
        f.send('move', direction='right', client=f.viewer)
        f.device.stable.side_effect = lambda: f.ch.automatic.set()
        f.tick(60)
        f.device.go.assert_not_called()
        self.assertGreater(f.ch.deadline, f.now)
        f.device.stable.side_effect = None
        f.tick(1)
        f.device.go.assert_called_once()

    def test_tracking_at_dispatch_defers_but_interrupted_transport_never_replays(self):
        f = self.fx
        f.send('move', direction='right', client=f.viewer)
        with patch.object(f.controls, 'tracking', side_effect=[False, True]):
            f.tick(60)
        self.assertGreater(f.ch.deadline, f.now)
        self.assertEqual(f.ch.status, 'ptz_tracking')
        f.device.go.side_effect = InterruptedError()
        with patch.object(f.controls, 'tracking', side_effect=[False, True]):
            with self.assertRaises(InterruptedError):
                f.tick(1)
        self.assertFalse(f.ch.deadline)

    def test_tracking_and_manual_activity_defer_return(self):
        f = self.fx
        f.controls.became_online(dict(f.camera, status='offline'))
        f.send('move', direction='left', client=f.viewer)
        self.run_once()
        self.assertEqual(f.ch.deadline, f.now + 60)
        with patch.object(f.controls, 'signals', return_value=[True, True, f.now, f.now]):
            f.tick(61)
            f.device.stable.assert_not_called()
        f.tick(1)
        f.device.go.assert_called_once()
        self.assertEqual(f.ch.feedback, [.2, -.4])

    def test_no_silent_home_from_later_move_or_retry_of_uncertain_move(self):
        f = self.fx
        f.controls.store(f.camera, dict(f.config(), fixed=None))
        f.send('move', direction='left', client=f.viewer)
        f.send('move', direction='up', status=429)
        f.tick(63)
        self.assertIsNone(home(f.config()))
        f.device.stable.assert_not_called()
        f.device.stable.return_value = [.2, -.4]
        f.send('set_home', mode='fixed')
        f.send('move', direction='left', client=f.viewer)
        f.device.go.side_effect = OSError()
        f.now += 60
        self.run_once()
        f.now += 90
        self.run_once()
        f.device.go.assert_called_once()
