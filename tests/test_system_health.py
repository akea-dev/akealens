from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))

from akealens.capacity_metrics import OptionalSource
from akealens.db import Database
from akealens.health import SystemHealth, camera_health


class HealthTest(unittest.TestCase):
    def test_capability_caches_absence_and_backs_off_after_failure(self):
        denied = Mock(return_value=None)
        absent = OptionalSource([('sensor', denied)])
        self.assertIsNone(absent.read())
        denied.assert_called_once()
        clock = Mock(return_value=100)
        reader = Mock(side_effect=[0, 0, None, 7])
        observed = OptionalSource([('cgroup', reader)], clock)
        self.assertEqual(observed.read(), 0)
        self.assertIsNone(observed.read())
        self.assertIsNone(observed.read())
        self.assertEqual(reader.call_count, 3)
        clock.return_value += 31
        self.assertEqual(observed.read(), 7)

    def test_quiet_camera_remains_online_but_delivery_unverified(self):
        worker = SimpleNamespace(alive=True, ctx=SimpleNamespace(segment=5), video_at=990,
                                 subscription=('online', 750), archive_at=990, archive_state='ok')
        health = camera_health({'enabled': True}, worker, {'last_completed': 990}, 1000, False)
        self.assertEqual({key: value['state'] for key, value in health.items()},
                         dict(frame='healthy', segment='healthy', subscription='healthy',
                              notification='unverified', archive='healthy'))
        failed = camera_health({'enabled': True}, worker, {'last_completed': 998}, 1030, False)
        self.assertEqual(failed['frame']['state'], 'failed')
        self.assertEqual(camera_health({'enabled': False}, None, None, 1000, False)['camera']['state'], 'disabled')

    def test_transition_persistence_and_restart_safe_migration(self):
        db = Database(':memory:')
        self.addCleanup(db.close)
        db.migrate()
        changes = []
        failed = {'state':'failed'}
        SystemHealth.transition(changes, {'state':'healthy'}, 10, 'frame', 7, failed)
        SystemHealth.transition(changes, failed, 20, 'frame', 7, {'state':'failed'})
        SystemHealth.transition(changes, failed, 30, 'frame', 7, {'state':'healthy'})
        db.save_health_events(changes)
        db.migrate()
        self.assertEqual(db._all('SELECT at, state, duration FROM system_health_events ORDER BY at'),
                         [{'at':10, 'state':'failed', 'duration':None}, {'at':30, 'state':'healthy', 'duration':20}])


class ClockChanges(unittest.TestCase):
    def test_clock_jump_and_recovery(self):
        worker = SimpleNamespace(alive=True, ctx=SimpleNamespace(segment=10), video_at=4600,
                                 recorder=('recording',4600), subscription=('online',4600),
                                 archive_at=4600, archive_state='ok', notification_at=4600)
        def states(now):
            result = camera_health({'enabled': True}, worker, None, now, False)
            return {k: v['state'] for k,v in result.items()}
        for now in (1000, 8200):
            status = states(now)
            for key in ('frame','segment','subscription','archive'):
                self.assertEqual(status[key], 'failed')
        self.assertEqual(states(1000)['notification'], 'unverified')
        self.assertEqual(states(4615)['frame'], 'healthy')
        self.assertEqual(states(4616)['frame'], 'failed')
        self.assertEqual(states(4626)['segment'], 'healthy')
        self.assertEqual(states(4627)['segment'], 'failed')
        self.assertEqual(states(4750)['archive'], 'failed')
        worker.archive_state = 'error'
        worker.subscription = ('offline',4600)
        self.assertEqual(states(4600)['archive'], 'failed')
        self.assertEqual(states(4600)['subscription'], 'failed')
        worker.video_at = 999
        self.assertEqual(states(1000)['frame'], 'healthy')

    def test_service_heartbeats(self):
        from akealens.health import recent
        for limit in (90,180):
            self.assertFalse(recent(1000,4600,limit))
            self.assertFalse(recent(1000,None,limit))
            self.assertFalse(recent(1000,1000-limit,limit))
            self.assertTrue(recent(1000,1000-limit+1,limit))
