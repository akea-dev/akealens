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

    def test_motion_evidence_is_optional_bound_to_the_clip_and_ignored_by_legacy_readers(self):
        from akealens_motion import SplitRecording
        from timeline_metadata import read_metadata, write_metadata
        from tempfile import TemporaryDirectory

        clip = Event(100, 110, episode_id='a'*32, episode_start=100, nominal=2, pre=4,
                     recording_mode='motion', people=[[97, 104, 'person']])
        left, right = SplitRecording(clip, 96, 98).clips
        self.assertEqual((left.people, right.people), ([[97, 98, 'person']], [[98, 104, 'person']]))
        payload = json.loads(json.dumps(snapshot(None, [left, right], [], {})))
        self.assertEqual(restore(payload, 130), ([left, right], {}))
        for item in payload['pending']:
            self.assertFalse({'people', 'recording_mode'} & item.keys())
        evidence = payload['recording_evidence']
        evidence[str(event_id(left))]['episode'] = 'b'*32
        evidence[str(event_id(right))]['people'] = [[1, 10**400, 'person']]
        recovered, _ = restore(payload, 130)
        self.assertEqual([(c.recording_mode, c.people) for c in recovered], [(None, None), ('motion', None)])
        del payload['recording_evidence']
        self.assertTrue(all(c.recording_mode is None for c in restore(payload, 130)[0]))

        meta = dict(version=1, start=96, motion=100, requested_end=110, segments=[[96, 4]],
                    detections=clip.people)
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'old.mov'
            for mode in (None, 'invalid', 'person', 'motion'):
                for rows in (clip.people, [[97, 104, 'motion']], [[1, 10**400, 'person']]):
                    write_metadata(path, dict(meta, recording_mode=mode, detections=rows))
                    saved = read_metadata(path)
                    self.assertEqual(saved['segments'], meta['segments'])
                    self.assertEqual('recording_mode' in saved, mode in ('motion', 'person'))
                    self.assertEqual('detections' in saved, mode == 'motion' and rows == clip.people)

    def test_large_marker_backlog_keeps_all_qualified_jobs(self):
        base = 1700000000
        rows = [[base+i+.02, base+i+.26, 'person'] for i in range(1024)]
        clips = [Event(base+i, base+i+1200, episode_id=f'{i:032x}', episode_start=base+i,
                       nominal=2, pre=120, recording_mode='motion', people=rows)
                 for i in range(110)]
        payload = snapshot(None, clips, [], {})
        self.assertLess(len(json.dumps(payload, separators=(',', ':'))), 4 * 1024**2)
        pending, _ = restore(payload, base+1500)
        self.assertEqual([(c.start, c.recording_mode) for c in pending], [(c.start, 'motion') for c in clips])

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
