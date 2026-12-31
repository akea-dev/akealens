"""PTZ commands against SQLite and synthetic ONVIF feedback. No camera connections."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

import test_home_assistant as fixture
from session_fixture import authenticate_fixture
from akealens.ptz import move_camera, oriented_direction, velocity_axis, VelocityIdentity, UnknownDirection
from akealens.ptz_control import Controls, home
from akealens.ptz_position import Positioning, Unconfirmed, point
from akealens.roles import PTZ_ACTIONS


def identity_xml(model, maker="tp-link"):
    return ('<Envelope><GetDeviceInformationResponse>'
            f'<Manufacturer>{maker}</Manufacturer><Model>{model}</Model>'
            '</GetDeviceInformationResponse></Envelope>')


class PTZControls(unittest.TestCase):
    def setUp(self):
        fixture.HomeAssistantTest.setUp(self)
        self.viewer = self.app.test_client()
        with self.viewer.session_transaction() as session:
            authenticate_fixture(self.db, session, self.regular)
        self.controls = self.state["ptz"]
        self.camera = self.db.camera_by_id(1)
        self.ch = self.controls.channel(1)
        self.now = 1_000
        clock = self.enterContext(patch("akealens.ptz_control.time"))
        clock.monotonic.side_effect = clock.time.side_effect = lambda: self.now
        self.context = self.enterContext(patch("akealens.live.safe_context", side_effect=lambda cam, *a, **kw: cam["id"]))
        self.move = self.enterContext(patch("akealens.live.move_camera"))
        self.move.side_effect = self.dispatched
        self.device = self.enterContext(patch("akealens.ptz_control.Positioning")).return_value

        def go(target, current):
            if not current():
                raise InterruptedError
            return target

        self.device.go.side_effect = go

    @staticmethod
    def dispatched(*args, **kw):
        kw["on_dispatch"]()

    def config(self):
        return self.controls.load(self.camera)

    def send(self, action, *, client=None, status=200, cid=1, **data):
        data.setdefault("revision", str(self.config()["revision"]))
        result = (client or self.client).post(f"/cameras/{cid}/live/ptz",
                                             data=dict(data, action=action, csrf_token="test"))
        self.assertEqual(result.status_code, status, (action, result.get_json(silent=True)))
        return result.get_json(silent=True)

    def delegate(self, *rights):
        self.db.save_role("user", "user", {"local.1": ["live", *rights], "local.2": []})

    def tick(self, seconds=0):
        self.now += seconds
        self.controls.tick(self.db.camera_by_id(1), self.config(), self.ch)

    def save(self, name, position):
        self.device.stable.return_value = position
        saved = self.send("save", name=name)
        return next(k for k, v in saved["presets"].items() if v["name"] == name)

    def test_camera_managed_default_and_existing_viewer_rights(self):
        self.assertEqual(self.send("state")["mode"], "camera")
        self.assertEqual(set(PTZ_ACTIONS).intersection(self.db.rights("user", 1)), {"ptz_recall", "ptz_patrol"})
        self.delegate("ptz")
        self.assertFalse(set(PTZ_ACTIONS).intersection(self.db.rights("user", 1)))
        self.assertTrue(set(PTZ_ACTIONS).issubset(self.db.rights("admin", 1)))
        self.send("move", client=self.viewer, direction="up", fine="1")
        self.assertTrue(self.move.call_args.kwargs["fine"])
        for action in ("fixed", "save", "recall", "remove", "configure", "patrol"):
            self.send(action, client=self.viewer, status=404)
        self.assertIsNone(home(self.config()))
        self.assertFalse(self.ch.deadline)
        self.device.stable.assert_not_called()
        self.device.go.assert_not_called()

    def test_fixed_home_persists_but_never_follows_a_device_replacement(self):
        target = [.4, -.12]
        self.device.stable.return_value = target
        self.send("fixed")
        self.send("configure", mode="fixed", delay="30", reconnect="1")
        self.send("move", direction="left")
        restarted = Controls(self.state, self.controls.context, self.controls.move)
        self.assertEqual(home(restarted.load(self.camera)), target)
        self.tick(10)
        self.db.set_camera_status(1, status="offline")
        self.tick(10)
        self.db.set_camera_status(1, status="online")
        self.tick(15)
        self.device.go.assert_not_called()
        self.tick(31)
        self.assertEqual(self.device.go.call_args.args[0], target)
        self.assertEqual(restarted.load(dict(self.camera, host="replacement.invalid"))["mode"], "camera")

    def test_linked_preset_protects_indirect_home_updates_and_stale_edits(self):
        target = [.1, .25]
        key = self.save("Garden", target)
        revision = self.config()["revision"]
        self.send("configure", mode="preset", linked=key, delay="30")
        self.send("remove", preset=key, revision=str(revision), status=429)
        self.delegate("ptz_manage", "ptz_settings")
        self.device.stable.return_value = [.9, .84]
        self.send("save", client=self.viewer, preset=key, name="Different", status=403)
        self.send("remove", client=self.viewer, preset=key, status=403)
        self.send("configure", client=self.viewer, mode="camera", status=403)
        self.send("save", client=self.viewer, name="GARDEN", status=400)
        self.send("configure", mode="preset", linked="missing", status=409)
        self.assertEqual(home(self.config()), target)
        self.delegate("ptz_recall")
        self.send("recall", client=self.viewer, preset=key)
        self.assertEqual(self.device.go.call_args.args[0], target)
        self.send("save", client=self.viewer, preset=key, name="Replacement", status=404)
        self.assertEqual(home(self.config()), target)

    def test_first_manual_home_arms_return_for_other_operators(self):
        self.device.stable.side_effect = Unconfirmed()
        self.send("set_home", mode="camera", status=409)
        self.assertEqual(self.config()["revision"], 0)
        self.device.stable.side_effect = None
        target = [.1, -.1]
        self.device.stable.return_value = target
        saved = self.send("set_home", mode="camera", delay="5", reconnect="0")
        self.assertEqual((saved["mode"], saved["delay"], saved["reconnect"]), ("fixed", 60, True))
        self.assertNotIn("return_unset", saved)
        self.assertFalse(self.ch.deadline)
        self.delegate("ptz")
        self.send("move", direction="up", client=self.viewer)
        self.assertEqual(self.ch.deadline, self.now + 60)
        self.send("set_home", mode="fixed", client=self.viewer, status=404)
        self.tick(59)
        self.device.go.assert_not_called()
        self.tick(1)
        self.device.go.assert_called_once()
        self.assertEqual(self.device.go.call_args.args[0], target)
        self.assertEqual(home(self.config()), target)

    def test_home_only_grant_cannot_enable_automatic_return(self):
        self.delegate("ptz_home")
        self.device.stable.return_value = [.1, -.1]
        self.send("set_home", mode="camera", client=self.viewer, delay="60", reconnect="1")
        cfg = self.config()
        self.assertEqual((cfg["mode"], cfg["delay"], cfg["reconnect"]), ("fixed", 0, False))

    def test_set_home_preserves_explicit_return_choices(self):
        self.device.stable.return_value = [.1, -.1]
        for delay in (0, 30):
            self.send("configure", mode="camera", delay=str(delay), reconnect="0")
            self.send("set_home", mode="camera")
            cfg = self.config()
            self.assertEqual((cfg["delay"], cfg["reconnect"]), (delay, False))

    def test_set_home_keeps_legacy_zero_and_does_not_reapply_defaults(self):
        self.device.stable.return_value = [.1, -.1]
        legacy = self.config()
        legacy.pop("return_unset", None)
        self.controls.store(self.camera, legacy)
        self.send("set_home", mode="camera")
        self.send("set_home", mode="fixed")
        cfg = self.config()
        self.assertEqual((cfg["delay"], cfg["reconnect"]), (0, False))

    def test_set_home_is_atomic_and_does_not_require_configuration_rights(self):
        self.send("configure", mode="last", delay="60", reconnect="1")
        self.send("set_home", mode="last", client=self.viewer, status=404)
        self.delegate("ptz_home")
        self.send("set_home", mode="camera", client=self.viewer, status=429)
        self.device.stable.assert_not_called()
        self.device.stable.return_value = [.1, -.1]
        self.ch.deadline = self.now + 8
        self.send("set_home", mode="last", client=self.viewer, delay="5", patrol="x")
        cfg = self.config()
        self.assertEqual((cfg["mode"], home(cfg), cfg["delay"], cfg["reconnect"], cfg["patrol"]),
                         ("fixed", [.1, -.1], 60, True, []))
        self.assertFalse(self.ch.deadline)
        self.device.stable.side_effect = Unconfirmed()
        self.send("set_home", mode="fixed", client=self.viewer, status=409)
        self.assertEqual(self.config(), cfg)
        self.send("configure", mode="camera", client=self.viewer, status=404)

    def test_rename_changes_only_label_and_route_runs_in_selection_order(self):
        keys = {name: self.save(name, [i / 10, 0]) for i, name in enumerate("ABC")}
        a, b, c = keys.values()
        self.send("configure", mode="preset", linked=a, patrol=','.join((c, a, b)),
                  interval="10", target=a, event="person", trigger="2")
        row = 'ptz_preview:1:' + a
        self.db._run('INSERT INTO application_meta VALUES (?,?)', (row, 'jpeg'))
        self.delegate("ptz_manage")
        self.send("remove", client=self.viewer, status=403, preset=a)
        self.send("remove", client=self.viewer, status=400, preset=b)
        self.send("rename", client=self.viewer, status=400, preset=a, name='c')
        self.send("rename", client=self.viewer, status=400, preset=a, name=' ')
        before = self.config()
        expected = self.config()
        expected["revision"] += 1
        expected["presets"][a]["name"] = "Alpha"
        reply = self.send("rename", client=self.viewer, preset=a, name="Alpha")
        self.assertEqual(reply["presets"][a]["uses"], ["home", "patrol", "trigger"])
        self.assertEqual(reply["presets"][c]["uses"], ["patrol"])
        self.assertNotIn("trigger", reply)
        self.assertEqual(self.config(), expected)
        self.assertEqual(self.send("state", previews="1")["presets"][a]["preview"], "jpeg")
        self.send("rename", preset=a, name="A", revision=str(before["revision"]), status=429)
        self.delegate("ptz_recall")
        self.send("rename", client=self.viewer, preset=a, name="X", status=404)
        self.assertNotIn("uses", self.send("state", client=self.viewer)["presets"][a])
        self.db.set_camera_status(1, status="online")
        for order in ((c, a, b), (c, b, a)):
            self.send("configure", patrol=','.join(order))
            self.send("configure", delay="12")
            saved = self.send("state")
            self.assertEqual(saved["patrol"], list(order))
            self.assertEqual(list(self.config()["presets"]), [a, b, c])
            self.assertEqual(saved["preset_order"], [a, b, c])
            self.send("patrol", start="1")
            for key in (*order, c):
                self.tick(11)
                self.assertEqual(self.device.go.call_args.args[0], saved["presets"][key]["position"])
            self.send("patrol", start="0")
        self.assertEqual(self.device.go.call_count, 8)

    def test_authorized_position_restarts_delay_and_supersedes_old_return(self):
        garden, driveway = [.1, -.1], [.4, .3]
        self.send("configure", mode="last", delay="30")
        self.device.stable.side_effect = [[0, 0], garden, [.8, .5], driveway]
        self.send("move", direction="up")
        self.assertEqual(home(self.config()), garden)
        self.now += 5
        self.send("move", direction="down", temporary="1")
        self.now += 10
        self.send("move", direction="left", client=self.viewer)
        self.tick(20)
        self.device.go.assert_not_called()
        self.assertEqual(home(self.config()), garden)
        self.delegate("ptz", "ptz_home")
        self.send("move", direction="right", client=self.viewer)
        self.assertEqual(home(self.config()), driveway)
        self.device.stable.side_effect = None
        self.device.stable.return_value = [.8, .9]
        self.tick(16)
        self.device.go.assert_not_called()
        self.tick(15)
        self.assertEqual(self.device.go.call_args.args[0], driveway)
        self.tick(60)
        self.device.go.assert_called_once()

    def test_tracking_missing_feedback_and_revocation_preserve_last_home(self):
        saved = [.2, .3]
        self.send("configure", mode="last", delay="30")
        self.device.stable.side_effect = [[0, 0], saved, saved, Unconfirmed()]
        self.send("move", direction="left")
        self.now += 1
        self.send("move", direction="right", status=409)
        self.assertEqual(home(self.config()), saved)
        with patch.object(self.controls, "signals", return_value=(True, True, self.now, self.now)):
            self.tick(31)
            self.send("move", direction="up", status=409)
            self.device.go.assert_not_called()
        self.device.stable.side_effect = None
        self.device.stable.return_value = [.5, .7]
        self.tick(6)
        self.assertEqual(self.device.go.call_args.args[0], saved)
        self.delegate("ptz", "ptz_home")

        self.device.stable.side_effect = [saved, [.7, .4]]
        self.move.side_effect = lambda *a, **kw: self.delegate("ptz")
        self.send("move", client=self.viewer, direction="right", status=403)
        self.assertEqual(home(self.config()), saved)

    def test_tracking_uses_current_camera_check_and_off_allows_person_events(self):
        active = (True, False, self.now, 0)
        with patch.object(self.controls, "signals", return_value=active) as signals:
            self.assertFalse(self.controls.tracking(1))
            self.db.save_camera_check(self.camera, None, "camera", True, {"tracking": "on"})
            self.assertTrue(self.controls.tracking(1))
            signals.return_value = (False, True, 0, self.now)
            self.db.save_camera_check(self.camera, None, "camera", True, {"tracking": "off"})
            self.assertFalse(self.controls.tracking(1))
            self.db.save_camera_check(self.camera, None, "camera", False, {})
            self.assertTrue(self.controls.tracking(1))

    def test_authorised_owner_can_remove_inactive_home_after_mode_change(self):
        key = self.save("Gate", [.1, -.7])
        self.send("configure", mode="preset", linked=key)
        self.send("remove", preset=key, status=400)
        self.send("configure", mode="camera")
        self.assertEqual(self.config()["linked"], key)
        self.delegate("ptz_manage")
        self.send("remove", client=self.viewer, preset=key, status=403)
        self.send("remove", preset=key)
        self.assertFalse(self.config()["linked"])

    def test_home_after_step_waits_but_early_release_does_not_arm_a_return(self):
        from akealens.ptz import Released
        self.device.stable.return_value = [.2, -.4]
        self.send("fixed")
        self.send("configure", mode="fixed", delay="5")
        self.move.side_effect = Released
        self.assertTrue(self.send("move", direction="left", hold="1")["released"])
        self.assertFalse(self.ch.deadline)
        self.assertFalse(self.ch.history)
        self.move.side_effect = self.dispatched
        self.send("move", direction="left")
        self.send("move", direction="right", status=429)
        self.send("home")
        self.assertEqual(self.device.go.call_args.args[0], [.2, -.4])

    def test_short_delay_is_not_extended_by_the_manual_override(self):
        self.device.stable.return_value = [.1, .2]
        self.send("fixed")
        self.send("configure", mode="fixed", delay="5")
        self.send("move", client=self.viewer, direction="left")
        self.tick(4)
        self.device.go.assert_not_called()
        self.tick(1)
        self.device.go.assert_called_once()
        self.assertEqual(self.device.go.call_args.args[0], [.1, .2])

    def test_idle_presets_routes_and_finished_returns_do_not_poll_the_database(self):
        key = self.save("Gate", [.2, -.1])
        self.assertNotIn(1, self.controls.scheduled)
        self.send("configure", mode="preset", linked=key, delay="5", patrol=key)
        self.assertNotIn(1, self.controls.scheduled)
        restarted = Controls(self.state, self.controls.context, self.controls.move)
        with patch("akealens.ptz_control.threading.Thread"):
            restarted.start()
        self.assertNotIn(1, restarted.scheduled)
        self.send("move", direction="left")
        self.assertIn(1, self.controls.scheduled)
        self.tick(5)
        self.assertNotIn(1, self.controls.scheduled)
        self.send("patrol", start="1")
        self.assertIn(1, self.controls.scheduled)

    def test_patrol_authority_does_not_outlive_role_or_login(self):
        key = self.save("Gate", [.2, -.1])
        self.send("configure", patrol=key)
        self.delegate("ptz_patrol")
        self.send("patrol", client=self.viewer, start="1")
        self.delegate("ptz")
        self.tick()
        self.assertFalse(self.ch.next_stop)
        self.delegate("ptz_patrol")
        self.send("patrol", client=self.viewer, start="1")
        self.db.revoke_login_sessions(self.regular)
        self.tick()
        self.assertFalse(self.ch.next_stop)
        self.device.go.assert_not_called()

    def test_event_configuration_rejects_cycles_and_replaced_sources(self):
        gate = self.save("Gate", [.2, -.1])
        yard = self.send("save", cid=2, revision="0", name="Yard")
        self.send("configure", trigger="2", target=gate)
        self.send("configure", cid=2, revision="1", trigger="1",
                  target=next(iter(yard["presets"])), status=400)
        self.delegate("ptz_settings", "ptz_recall")
        self.send("configure", client=self.viewer, trigger="0", status=403)
        self.db._run("UPDATE cameras SET host=? WHERE id=2", ("replacement.invalid",))
        with patch.object(self.controls, "signals", side_effect={2: (True, True, 0, self.now + 1)}.get):
            self.tick(2)
        self.device.go.assert_not_called()

    def test_hidden_local_event_is_preserved_across_unrelated_edits(self):
        key = self.save('Gate', [.2, -.1])
        self.send('configure', trigger='2', target=key, event='motion')
        self.delegate('ptz', *PTZ_ACTIONS)
        state = self.send('state', client=self.viewer, editor='1')
        self.assertTrue(state['editor'] and state['hidden_rule'])
        self.assertFalse(set(state).intersection(('event', 'trigger', 'target')))
        self.assertTrue(state['presets'][key]['protected'])
        before = self.config()
        self.db._run('UPDATE cameras SET host=? WHERE id=2', ('changed.invalid',))
        self.send('configure', client=self.viewer, editor='1', delay='53', reconnect='1')
        for field in ('event', 'trigger', 'target', 'source_device'):
            self.assertEqual(before[field], self.config()[field])
        self.assertFalse(self.controls.valid_source(self.config()))
        for keys in ({'trigger': '0'}, {'event': 'person'}, {'target': key}):
            self.send('configure', client=self.viewer, editor='1', status=403, **keys)
        self.send('save', client=self.viewer, editor='1', preset=key, name='Gate', status=403)
        self.delegate('ptz', 'ptz_settings')
        self.send('configure', client=self.viewer, editor='1', status=403, interval='30')
        self.assertFalse(self.send('state', client=self.viewer)['editor'])

    def test_manual_override_discards_events_and_does_not_restart_schedule(self):
        key = self.save("Gate", [.2, -.1])
        self.send("configure", patrol=key, schedule="10:30", trigger="2", target=key)
        with patch("akealens.ptz_control.datetime") as clock:
            clock.now.return_value = datetime(2026, 1, 8, 10, 30)
            self.send("move", direction="left")
            self.tick(14)
            with patch.object(self.controls, "signals", side_effect={2: (True, True, 0, self.now)}.get):
                self.tick(2)
            self.device.go.assert_not_called()
            self.assertFalse(self.ch.next_stop)

    def test_manual_takeover_aborts_an_automatic_move_during_discovery(self):
        key = self.save("Gate", [.2, -.1])
        self.send("configure", patrol=key)
        self.send("patrol", start="1")
        probing = Event()

        def probe():
            probing.set()
            self.assertTrue(self.ch.automatic.wait(3))

        def automatic():
            with self.ch.lock:
                self.tick()

        self.device.stable.side_effect = probe
        with ThreadPoolExecutor(max_workers=1) as executor:
            active = executor.submit(automatic)
            self.assertTrue(probing.wait(2))
            self.send("move", direction="left")
            active.result(3)
        self.device.go.assert_not_called()
        self.move.assert_called_once()
        self.assertFalse(self.ch.next_stop)

    def test_scheduled_patrol_supersedes_older_return(self):
        key = self.save("Gate", [.2, -.1])
        self.send("configure", mode="preset", linked=key, delay="30", patrol=key, schedule="10:30")
        with patch("akealens.ptz_control.datetime") as clock:
            clock.now.return_value = datetime(2026, 1, 8, 10, 29)
            self.send("move", direction="left")
            clock.now.return_value = datetime(2026, 1, 8, 10, 30)
            self.tick(20)
            self.tick(11)
            self.device.go.assert_called_once()
            self.assertTrue(self.ch.next_stop)
            self.assertFalse(self.ch.deadline)

    def test_invalid_move_or_unauthorized_edit_cannot_cancel_a_patrol(self):
        key = self.save("Gate", [.2, -.1])
        self.send("configure", patrol=key, schedule="08:30")
        self.send("patrol", start="1")
        self.delegate("ptz", "ptz_settings")
        self.send("move", direction="invalid", status=400, client=self.viewer)
        self.assertTrue(self.send("state")["touring"])
        self.send("configure", patrol="", schedule="", status=403, client=self.viewer)
        self.tick()
        self.assertEqual(self.device.go.call_args.args[0], [.2, -.1])

    def test_schedule_patrol_and_event_prioritize_manual_control(self):
        garden = [.1, .2]
        gate = [.5, -.3]
        a, b = self.save("Garden", garden), self.save("Gate", gate)
        self.send("configure", mode="preset", linked=a, delay="30", interval="10",
                  patrol=f"{a},{b}", schedule="10:30", trigger="2", event="person", target=b)
        with patch("akealens.ptz_control.datetime") as clock:
            clock.now.return_value = datetime(2026, 1, 8, 10, 30)
            self.tick()
            self.tick(10)
            self.assertEqual([call.args[0] for call in self.device.go.call_args_list], [garden, gate])
            self.send("move", direction="left", client=self.viewer)
            self.tick(20)
            self.assertEqual(self.device.go.call_count, 2)
        self.delegate("ptz_settings", "ptz_recall", "ptz_patrol")
        self.send("configure", client=self.viewer, trigger="2", target=b, status=403)
        self.delegate("ptz_patrol")
        self.send("patrol", client=self.viewer, start="1")
        self.tick()
        self.assertEqual(self.device.go.call_args.args[0], garden)
        self.send("patrol", client=self.viewer, start="0")
        signals = {1: (False, False, 0, 0), 2: (True, False, self.now, 0)}
        with patch.object(self.controls, "signals", side_effect=signals.get):
            self.tick(1)
            self.assertEqual(self.device.go.call_count, 3)
            signals[2] = (True, True, self.now, self.now)
            self.tick(1)
            self.assertEqual(self.device.go.call_args.args[0], gate)
            self.tick(1)
            self.assertEqual(self.device.go.call_count, 4)
            self.tick(31)
            self.assertEqual(self.device.go.call_args.args[0], garden)
        self.assertEqual(home(self.config()), garden)

    def finish_hold(self):
        self.assertTrue(self.ch.lock.acquire(timeout=2))
        self.ch.lock.release()

    def test_direction_correction_uses_only_the_selected_verified_device(self):
        for model, flip, expected in [('Tapo C200', 'center', 'y'), ('C210', 'off', 'x'), ('Other', 'off', None)]:
            self.db.save_camera_check(self.camera, None, "camera", True, dict(info=dict(model=model), flip=flip))
            self.send("move", direction="left")
            self.assertEqual(self.move.call_args.kwargs["reverse_velocity"], expected)
            self.assertEqual(bool(self.move.call_args.kwargs["resolve_velocity"]), expected is None)
            self.now += 1
        self.db.save_camera_check(self.camera, None, "camera", False, dict(info=dict(model='C200'), flip='off'))
        self.send("move", direction="left")
        self.assertIsNone(self.move.call_args.kwargs["reverse_velocity"])

    def test_failed_alternate_check_supersedes_native_rotation_and_tracking(self):
        api = dict(info=dict(model='C210'), flip='center', tracking='off')
        self.db.save_camera_check(self.camera, None, 'camera', True, api)
        self.db._run("UPDATE camera_checks SET tested_at=990 WHERE kind='camera'")
        self.db.save_camera_check(self.camera, self.db.talk_secret(1), 'tapo', False, {})
        with patch.object(self.controls, 'signals', return_value=(False, True, 0, self.now)):
            self.assertTrue(self.controls.tracking(1))
        self.assertEqual(self.send('state', editor='1')['tracking']['status'], 'stale')
        self.send('move', direction='up')
        self.assertIsNone(self.move.call_args.kwargs['reverse_velocity'])
        self.assertTrue(callable(self.move.call_args.kwargs['resolve_velocity']))

    def test_stream_only_owner_uses_mount_after_invalidated_or_stale_rotation(self):
        self.context.side_effect = None
        self.context.return_value = SimpleNamespace(onvif_netloc='camera.test:2020')
        self.assertEqual(self.send('state')['status'], 'ptz_mount_hint')
        self.move.side_effect = lambda *a, **kw: move_camera(*a, call=wire, **kw)
        moves, probes = [], []

        def wire(ctx, service, body, timeout):
            if 'GetDeviceInformation' in body:
                probes.append(service)
                return identity_xml('Tapo C210')
            moves.append(ET.fromstring(body))
            self.ch.active[1].set()

        with patch("akealens.ptz.discover", return_value=("service", "profile", "")):
            def right(sign):
                self.now += 1
                self.send('move', direction='right')
                self.assertEqual(float(moves[-2].find('.//{*}PanTilt').get('x')), sign * .5)
                self.assertTrue(moves[-1].tag.endswith('Stop'))

            right(1)
            # A fresh native flip wins even if mounting differs.
            self.db.save_camera_check(self.camera, None, 'camera', True, dict(info=dict(model='C210'), flip='center'))
            right(-1)
            self.db._run('UPDATE camera_checks SET tested_at=-3000000')
            right(1)
            self.db.save_camera_check(self.camera, None, 'camera', False, dict(info=dict(model='C210'), flip='center'))
            right(1)
            self.assertEqual(probes, ['http://camera.test:2020/onvif/device_service'])
            self.db.set_camera_status(1, onvif_port=2030)
            right(1)
            self.assertEqual(len(probes), 2)

    def test_mounting_change_while_identifying_camera_cancels_move(self):
        self.context.side_effect = None
        self.context.return_value = SimpleNamespace(onvif_netloc='owner.test:2020')

        def change_mount(ctx, service, body, timeout):
            self.assertIn('GetDeviceInformation', body)
            self.db.set_camera_status(1, ptz_inverted=int(not self.camera['ptz_inverted']))
            return identity_xml('Tapo C210')

        wire = Mock(side_effect=change_mount)
        self.move.side_effect = lambda *a, **kw: move_camera(*a, call=wire, **kw)
        with patch("akealens.ptz.discover", return_value=("service", "profile", "")):
            self.send('move', direction='left', status=409)
        wire.assert_called_once()
        self.assertFalse(self.ch.history)

    def test_no_unidentified_velocity_and_no_movement_after_probe_revocation(self):
        self.context.side_effect = None
        self.context.return_value = SimpleNamespace(onvif_netloc='camera.test:2020')
        wire = Mock(side_effect=TimeoutError)
        self.move.side_effect = lambda *a, **kw: move_camera(*a, call=wire, **kw)
        with patch("akealens.ptz.discover", return_value=("service", "profile", "")):
            for _ in range(2):
                result = self.send('move', direction='up', status=409)
                self.assertIn('ONVIF', result['error'])
            self.assertEqual(self.send('state')['status'], 'ptz_identity_failed')
            wire.assert_called_once()
            self.assertIn('GetDeviceInformation', wire.call_args.args[2])
            self.ch.identity.expires = 0

            def revoke(*args, **kw):
                self.delegate()
                return identity_xml('Tapo C200')

            wire.side_effect = revoke
            self.delegate('ptz')
            self.send('move', client=self.viewer, direction='up', status=409)
            self.assertEqual(wire.call_count, 2)
            self.assertFalse(self.ch.history)

    def test_rejected_discovery_preserves_patrol_and_cannot_arm_home(self):
        key = self.save("Gate", [.2, -.1])
        self.send("configure", mode="preset", linked=key, delay="5", patrol=key)
        self.send("patrol", start="1")
        original = self.ch.next_stop
        self.assertTrue(original)
        wire = Mock()
        self.move.side_effect = lambda *a, **kw: move_camera(*a, call=wire, **kw)

        def revoke(ctx, call):
            self.delegate()
            return "service", "profile", "/TranslationGenericSpace"

        for index, discovery in enumerate([revoke, TimeoutError]):
            self.delegate("ptz")
            with patch("akealens.ptz.discover", side_effect=discovery) as discover:
                self.send("begin", client=self.viewer, token=str(index)*32, direction="left")
                self.finish_hold()
                discover.assert_called_once()
            self.assertEqual(self.ch.next_stop, original)
            self.assertEqual((self.ch.deadline, self.ch.manual_until), (0, 0))
            wire.assert_not_called()
        # Once sent, a lost response cannot prove the camera stayed still.
        self.delegate("ptz")
        self.db.save_camera_check(self.camera, None, 'camera', True, dict(info=dict(model='C210'), flip='off'))
        wire.side_effect = [TimeoutError, "ok"]
        with patch("akealens.ptz.discover", return_value=("service", "profile", "")):
            self.send("begin", client=self.viewer, token="a"*32, direction="left")
            self.finish_hold()
        self.assertEqual(wire.call_count, 2)
        self.assertFalse(self.ch.next_stop)
        self.assertTrue(self.ch.deadline)

    def test_cancelled_legacy_hold_cannot_teach_last_home(self):
        self.send("configure", mode="last")
        self.device.stable.side_effect = [[.2, .3], [.4, .5]]
        token = "b"*32

        def legacy(*args, **kw):
            kw["on_dispatch"]()
            self.ch.cancel(token)
            self.assertTrue(kw["cancelled"].is_set())

        self.move.side_effect = legacy
        self.send("move", hold="1", direction="up", token=token)
        self.assertIsNone(home(self.config()))
        self.device.stable.assert_called_once()

    def test_hold_has_one_owner_and_release_is_final(self):
        token = "1" * 32
        other = "2" * 32
        entered = Event()
        self.send("begin", direction="up", token="", status=400)
        self.send("begin", direction="sideways", token=token, status=400)
        self.send("stop", token=other)
        self.send("begin", direction="up", token=other, status=429)
        self.move.assert_not_called()

        def hold(*args, **kw):
            kw["on_dispatch"]()
            entered.set()
            kw["cancelled"].wait(3)

        self.move.side_effect = hold
        self.send("configure", mode="last", delay="8")
        self.device.stable.side_effect = [[0, 0], [.35, .2]]
        self.assertTrue(self.send("begin", direction="up", token=token, fine="1")["running"])
        self.assertTrue(entered.wait(2))
        try:
            self.send("begin", direction="down", token=token, status=429)
            self.send("keep", token=other, status=429)
            self.send("stop", token=other)
            for _ in range(4):
                self.now += .6
                self.assertTrue(self.send("keep", token=token)["running"])
            self.assertFalse(home(self.config()))
        finally:
            self.send("stop", token=token)
            self.finish_hold()
        self.move.assert_called_once()
        self.assertTrue(self.move.call_args.kwargs["fine"])
        self.assertEqual(home(self.config()), [.35, .2])
        self.assertEqual(len(self.ch.history), 1)
        self.assertTrue(self.ch.deadline)
        self.now += 1
        self.send("keep", token=token, status=429)
        self.send("begin", direction="left", token=token, status=429)
        self.move.assert_called_once()

    def test_hold_cancellation_expiry_and_revocation_do_not_teach_home(self):
        self.send("configure", mode="last")
        self.device.stable.return_value = [0, 0]
        for i, cause in enumerate(("cancel", "lost", "revoked")):
            entered, proceed = Event(), Event()
            self.delegate("ptz", "ptz_home")
            token = str(i) * 32

            def hold(*args, **kw):
                entered.set()
                proceed.wait(2)
                if not kw["allowed"]() or not kw["sustain"]():
                    return
                raise AssertionError("A cancelled hold is still running")

            self.move.side_effect = hold
            self.send("begin", direction="up", token=token, client=self.viewer)
            self.assertTrue(entered.wait(2))
            try:
                if cause == "cancel":
                    self.send("stop", token=token, cancel="1", client=self.viewer)
                elif cause == "lost":
                    self.now += 1
                    self.send("keep", token=token, status=429, client=self.viewer)
                else:
                    self.delegate("ptz_home")
                    self.send("keep", token=token, status=404, client=self.viewer)
            finally:
                proceed.set()
                self.finish_hold()
            self.assertIsNone(home(self.config()))
            self.now += 2
        self.assertEqual(self.device.stable.call_count, 3)

    def test_competing_users_and_early_or_late_stop_are_scoped_to_the_move(self):
        started = Event()
        stopped = Event()
        token = "a" * 32

        def hold(cid, direction, **kw):
            if cid == 1:
                started.set()
                if kw["cancelled"].wait(3):
                    stopped.set()

        self.move.side_effect = hold
        self.send("stop", token="b" * 32)
        released = self.send("move", token="b" * 32, direction="left", hold="1")
        self.assertTrue(released["released"])
        self.move.assert_not_called()
        with ThreadPoolExecutor(max_workers=1) as executor:
            active = executor.submit(self.send, "move", token=token, direction="up", hold="1")
            self.assertTrue(started.wait(2))
            try:
                self.send("move", client=self.viewer, direction="right", status=429)
                self.send("move", client=self.viewer, cid=2, direction="right")
                self.send("stop", client=self.viewer, token="b" * 32)
                self.assertFalse(stopped.is_set())
            finally:
                self.send("stop", client=self.viewer, token=token)
            active.result(3)
            self.assertTrue(stopped.is_set())


class ONVIFPosition(unittest.TestCase):
    def test_discovery_rechecks_permission_and_cancellation_before_motion(self):
        cancel = Event()
        call = Mock()
        with patch("akealens.ptz.discover", return_value=("service", "token", "/TranslationGenericSpace")):
            with self.assertRaises(InterruptedError):
                move_camera(None, "left", call=call, allowed=lambda: False)
            cancel.set()
            with self.assertRaises(InterruptedError):
                move_camera(None, "up", hold=True, call=call, cancelled=cancel)
        call.assert_not_called()

    def test_status_rejects_missing_and_non_generic_coordinates(self):
        with patch("akealens.ptz_position.discover", return_value=("service", "token", "")):
            device = Positioning(None)
        with patch("akealens.ptz_position.soap") as soap:
            for body in ("", '<Position><PanTilt x="0" y="0" space="arbitrary"/></Position>'):
                soap.return_value = f'<Envelope><GetStatusResponse>{body}</GetStatusResponse></Envelope>'
                with self.assertRaises(Unconfirmed):
                    device.sample()
            soap.return_value = ('<Envelope><GetStatusResponse><Position><PanTilt x="0" y="-.25"/>'
                                 '</Position></GetStatusResponse></Envelope>')
            self.assertEqual(device.sample(), ([0, -.25], "UNKNOWN"))

    def test_held_motion_has_a_device_timeout_and_stop_even_after_lost_response(self):
        replies = Mock(side_effect=[TimeoutError, "ok"])
        with patch("akealens.ptz.discover", return_value=("service", "token", "/TranslationGenericSpace")):
            with self.assertRaises(TimeoutError):
                move_camera(None, "up", hold=True, call=replies)
        move, stop = [ET.fromstring(call.args[2]) for call in replies.call_args_list]
        self.assertTrue(move.tag.endswith("ContinuousMove"))
        self.assertEqual(move.findtext("{*}Timeout"), "PT1S")
        self.assertTrue(stop.tag.endswith("Stop"))
        self.assertEqual(stop.findtext("{*}PanTilt"), "true")

    def test_tapo_relative_and_continuous_axis_conventions(self):
        # Measured position signs for positive velocity. Verify the physical
        # direction after applying the firmware's interpretation of the wire.
        for model, rotation, inverted, response in (
                ("C200", "center", True, (1, -1)), ("C210", "off", False, (-1, 1))):
            identity = VelocityIdentity()
            info = Mock(return_value=identity_xml('Tapo ' + model))
            correction = identity.axis(SimpleNamespace(onvif_netloc='owner.test'), info, 'fp', inverted)
            self.assertEqual(correction, velocity_axis(dict(info=dict(model=model), flip=rotation)))
            for arrow, expected in [('left', (1, 0)), ('right', (-1, 0)), ('up', (0, 1)), ('down', (0, -1))]:
                direction = oriented_direction(arrow, inverted)
                for fine in (True, False):
                    for held, relative in [(False, True), (False, False), (True, True), (True, False)]:
                        service = ("ptz", "p", "/TranslationGenericSpace" if relative else "")
                        calls = []
                        cancelled = Event()

                        def send(ctx, service, body, timeout):
                            calls.append(ET.fromstring(body))
                            cancelled.set()

                        with patch("akealens.ptz.discover", return_value=service):
                            move_camera(None, direction, call=send, fine=fine, hold=held, cancelled=cancelled,
                                        sustain=(lambda: .85) if held else None, reverse_velocity=correction)
                        step = not held and relative
                        self.assertEqual(len(calls), 1 if step else 2)
                        self.assertTrue(calls[0].tag.endswith("RelativeMove" if step else "ContinuousMove"))
                        axis = calls[0].find(".//{*}PanTilt")
                        xy = [float(axis.get(a)) for a in ("x", "y")]
                        physical = [v * sign for v, sign in zip(xy, (1, 1) if step else response)]
                        self.assertEqual(tuple((v > 0) - (v < 0) for v in physical),
                                         tuple(-a if inverted else a for a in expected))
                        if step:
                            self.assertEqual(max(map(abs, xy)), .025 if fine else .12)
                        else:
                            self.assertTrue(calls[1].tag.endswith("Stop"))
                            self.assertEqual(calls[0].findtext("{*}Timeout"), "PT1S")
                            if held:
                                self.assertEqual(max(map(abs, xy)), .3 if fine else .5)
        for info in ({}, {"info": {"model": "C200"}}, {"info": {"model": "Other"}, "flip": "off"}):
            self.assertIsNone(velocity_axis(info))

    def test_identity_cache_follows_resolved_onvif_address(self):
        cache = VelocityIdentity()
        ctx = SimpleNamespace(onvif_netloc='192.0.2.1:2020')
        query = Mock(side_effect=[identity_xml('C210'), identity_xml('Other')])
        self.assertEqual(cache.axis(ctx, query, 'unchanged', False), 'x')
        ctx.onvif_netloc = '192.0.2.2:2020'
        self.assertIsNone(cache.axis(ctx, query, 'unchanged', False))
        self.assertEqual(query.call_count, 2)
        self.assertIn(ctx.onvif_netloc, query.call_args.args[1])

    def test_identity_scope_retry_and_unknown_models(self):
        ctx = SimpleNamespace(onvif_netloc='owner.test')
        for response in ('<Envelope/>', 'invalid', identity_xml(''), identity_xml('C210', '')):
            with self.assertRaises(UnknownDirection):
                VelocityIdentity().axis(ctx, Mock(return_value=response), 'a', True)
        for response in (identity_xml('C210', 'Other'), identity_xml('Tapo C220')):
            self.assertIsNone(VelocityIdentity().axis(ctx, Mock(return_value=response), 'a', False))
        cache = VelocityIdentity()
        query = Mock(side_effect=[TimeoutError, identity_xml('C200'), identity_xml('Other')])
        with patch('akealens.ptz.time.monotonic', side_effect=[10, 20, 41, 45, 1000]):
            for _ in range(2):
                with self.assertRaises(UnknownDirection):
                    cache.axis(ctx, query, 'a', False)
            self.assertEqual(cache.axis(ctx, query, 'a', False), 'x')
            self.assertEqual(cache.axis(ctx, query, 'a', True), 'y')
            self.assertIsNone(cache.axis(ctx, query, 'a', True))
        self.assertEqual(query.call_count, 3)

    def test_one_stop_for_a_sustained_ride_and_no_late_restarts(self):
        self.enterContext(patch("akealens.ptz.discover", return_value=("ptz", "t", "")))
        clock = self.enterContext(patch("akealens.ptz.time.monotonic"))
        for reason in ("release", "timeout", "lost", "revoked"):
            now = [0.]
            calls = []
            clock.side_effect = lambda: now[0]
            cancel = Event()

            def wait(delay):
                now[0] += delay
                if reason == "release" and now[0] > 1:
                    cancel.set()
                return cancel.is_set()

            def send(ctx, service, body, timeout):
                calls.append(ET.fromstring(body))

                if reason == "timeout":
                    now[0] += 1.1

            cancel.wait = wait
            def allowed():
                return reason != "revoked" or len(calls) < 2

            def run():
                move_camera(None, "up", hold=True, cancelled=cancel, call=send, allowed=allowed,
                            sustain=lambda: max(0, 1.15-now[0]))
            if reason in ("timeout", "revoked"):
                self.assertRaises(InterruptedError, run)
            else:
                run()
            self.assertTrue(calls[-1].tag.endswith("Stop"))
            moves = calls[:-1]
            self.assertEqual(len(moves), {"release": 3, "lost": 3, "timeout": 1, "revoked": 2}[reason])
            for move in moves:
                self.assertTrue(move.tag.endswith("ContinuousMove"))
                self.assertEqual(move.findtext("{*}Timeout"), "PT1S")

    def test_unknown_requires_repeated_readback_and_failed_return_stops(self):
        with patch("akealens.ptz_position.discover", return_value=("service", "token", "")):
            device = Positioning(None)
        self.enterContext(patch("akealens.ptz_position.time"))
        with patch.object(device, "sample") as sample, patch.object(device, "command") as command:
            sample.side_effect = [([.1, .2], "UNKNOWN"), ([.2, .2], "UNKNOWN"), ([.2, .2], "UNKNOWN")]
            self.assertEqual(device.stable(), [.2, .2])
            self.assertEqual(sample.call_count, 3)
            sample.side_effect = None
            sample.return_value = ([.4, -.3], "MOVING")
            with self.assertRaises(Unconfirmed):
                device.go([.4, -.3], lambda: True)
            self.assertEqual([c.args[0] for c in command.call_args_list], ["AbsoluteMove", "Stop"])
        for invalid in ([0, float("nan")], [True, 0], [1.1, 0], [0], None):
            with self.assertRaises(Unconfirmed):
                point(invalid)
