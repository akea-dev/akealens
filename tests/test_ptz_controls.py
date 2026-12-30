"""PTZ commands against SQLite and synthetic ONVIF feedback. No camera connections."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

import test_home_assistant as fixture
from session_fixture import authenticate_fixture
from akealens.ptz import move_camera
from akealens.ptz_control import Controls, home
from akealens.ptz_position import Positioning, Unconfirmed, point
from akealens.roles import PTZ_ACTIONS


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
        self.enterContext(patch("akealens.live.safe_context", side_effect=lambda cam, *a, **kw: cam["id"]))
        self.move = self.enterContext(patch("akealens.live.move_camera"))
        self.device = self.enterContext(patch("akealens.ptz_control.Positioning")).return_value

        def go(target, current):
            if not current():
                raise InterruptedError
            return target

        self.device.go.side_effect = go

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
        self.move.side_effect = None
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
