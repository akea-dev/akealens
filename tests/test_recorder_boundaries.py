"""Exercise pure boundaries and their live controller entry points."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens_motion import motion_states
from camera_context import CameraContext
from recorder.journal import Event, event_id, restore, saved_id, snapshot
from recorder.notifications import notification_items


class RecorderBoundaries(unittest.TestCase):
    def test_rotation_retry_and_unqualified_staging_round_trip(self):
        episode = dict(episode_id='a' * 32, episode_start=100, nominal=10, pre=0)
        first = Event(100, 110, detections=[[101, 103, 'person']], **episode)
        active = Event(110, 120, continuation=True, part=1, detections=[], **episode)
        staged = Event(20, 50, qualified=False)
        payload = snapshot(active, [first], [staged], {event_id(first): (2, 500)})
        pending, retries = restore(json.loads(json.dumps(payload)), 115)
        self.assertEqual(retries, {event_id(first): (2, 145)})
        self.assertEqual(len(pending), 2)
        self.assertEqual(pending[0], first)
        tail = pending[1]
        self.assertEqual((tail.start, tail.end, tail.part, tail.detections), (110, 115, 1, []))
        self.assertTrue(tail.continuation and tail.final and tail.interrupted)
        again, _ = restore(snapshot(None, pending, [], retries), 130)
        self.assertEqual(again, pending)

    def test_legacy_and_bad_timestamps(self):
        clips, _ = restore({'pending': [{'start': 3, 'end': 8}]}, 20)
        self.assertEqual(clips, [Event(3, 8)])
        with self.assertRaises(ValueError):
            restore({'active': {'start': 5, 'end': 4}}, 20)

    def test_shared_boundary_has_independent_retry_and_interruption_state(self):
        first = Event(100, 102, episode_id='a'*32, episode_start=100, nominal=2, pre=0,
                      continuation=True)
        other = Event(100, 104, episode_id='b'*32, episode_start=100, nominal=2, pre=0,
                      interrupted=True, slot=1, final=True)
        retries = {event_id(first): (2, 120), event_id(other): (1, 125)}
        data = json.loads(json.dumps(snapshot(None, [first, other], [], retries)))
        self.assertEqual([saved_id(item) for item in data['pending']], [100000000, 100000001])
        self.assertEqual(restore(data, 110), ([first, other], retries))
        data['pending'][1]['slot'] = -1
        with self.assertRaises(ValueError):
            restore(data, 110)

    def test_wire_input_and_policy_are_separate(self):
        xml = ('<NotificationMessage><Topic>CellMotionDetector/Motion</Topic><Message PropertyOperation="Changed">'
               '<Data><SimpleItem Name="IsMotion" Value="true"/></Data></Message></NotificationMessage>')
        for payload in (xml, xml.replace('SimpleItem', 'tt:SimpleItem')):
            self.assertEqual(list(notification_items(payload)), [('ismotion', True, 'CellMotionDetector/Motion', 'changed')])
            self.assertEqual(list(motion_states(CameraContext('lab', 'camera.invalid'), payload)),
                             [('ismotion', True)])
        with self.assertRaises(ValueError):
            list(notification_items('<!DOCTYPE xml>' + xml))
