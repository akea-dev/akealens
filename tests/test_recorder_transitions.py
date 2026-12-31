"""Deterministic recorder decisions without a queue, filesystem or media worker."""
import json
import unittest
from dataclasses import replace

from event_receipt import Receipt
from recorder.journal import Event, event_id, restore, snapshot
from recorder.pending import PendingClips
from recorder.transitions import RecordingTransitions


def restart(active, pending, retries, now):
    payload = snapshot(active, pending, [], retries, observed_at=now)
    return restore(json.loads(json.dumps(payload)), now + 10)


class RecordingRules(unittest.TestCase):
    def setUp(self):
        self.flow = RecordingTransitions(30, 4, False)

    def feed(self, at, name, value, active=None, *, continuous=False, operation=''):
        receipt = Receipt(at, at)
        self.assertIsNone(self.flow.advance(receipt))
        observed = self.flow.policy.observe(receipt, name, value, operation=operation)
        return self.flow.episode(receipt, active, pre=3, continuous=continuous, observed=observed)

    def test_classification_neither_opens_nor_extends_footage(self):
        self.assertIsNone(self.feed(100, 'ispeople', True))
        episode = self.feed(105, 'ismotion', True)
        clip = self.flow.open(episode, continuous=False, pre=3, segment=2, duration=10)
        self.assertEqual(clip.recording_mode, 'motion')
        self.feed(106, 'ismotion', False, clip)
        self.feed(107, 'ispeople', False, clip)
        self.feed(109, 'ispeople', True, clip)
        with self.assertRaises(RuntimeError):
            self.flow.configure(60, 30, True)
        done = self.flow.advance(Receipt(111, 111))
        self.assertEqual(done.end, 110)
        clip.end = done.end
        self.flow.seal_people(clip)
        self.assertEqual(clip.people, [[102, 107, 'person'], [109, 110, 'person']])
        self.flow.configure(60, 30, True)
        self.assertIsNone(self.feed(112, 'ispeople', False))
        next_episode = self.feed(113, 'ismotion', True)
        self.assertFalse(next_episode.qualified)
        self.assertEqual(self.flow.people, [])

    def test_checkpoint_rotation_interruption_and_new_rule(self):
        self.assertIsNone(self.feed(100, 'ispeople', True, operation='initialized'))
        episode = self.feed(101, 'ismotion', True)
        first = self.flow.open(episode, continuous=False, pre=3, segment=2, duration=10)
        self.assertEqual(first.people, [])
        self.feed(102, 'ispeople', False, first)
        self.feed(109, 'ispeople', True, first)
        self.flow.committed(first, Receipt(109))
        self.assertFalse(self.flow.checkpoint_due(Receipt(113)))
        self.assertTrue(self.flow.checkpoint_due(Receipt(114)))
        tail = self.flow.rotate(first, 111, 10, 2)
        self.assertEqual((tail.episode_id, tail.part, tail.pre), (first.episode_id, 1, 0))
        self.assertEqual(first.people, [[109, 111, 'person']])
        clips, retries = restart(tail, [first], {}, 114)
        self.feed(116, 'ispeople', False, tail)
        self.assertEqual(first.people, [[109, 111, 'person']])
        new = RecordingTransitions(30, 4, True)
        self.assertEqual(new.people, [])
        again, _ = restart(None, clips, retries, 130)
        self.assertEqual([c.recording_mode for c in again], ['motion', 'motion'])
        self.assertTrue(again[1].interrupted and again[1].final)
        new.seal_people(again[1])
        self.assertEqual(again[1].people, [[111, 114, 'person']])

    def test_continuous_boundary_and_clock_change(self):
        episode = self.feed(100, 'ismotion', True, continuous=True)
        first = self.flow.open(episode, continuous=True, pre=3, segment=2, duration=10)
        first.triggers = [[109, 'before'], [110, 'after']]
        self.flow.markers.update(first.detections, self.flow.policy, Receipt(100))
        tail = self.flow.rotate(first, 110, 10, 2)
        self.assertTrue(first.final)
        self.assertNotEqual(tail.episode_id, first.episode_id)
        self.assertEqual(first.detections, [[100, 110, 'motion']])
        self.assertEqual(tail.triggers, [[110, 'after']])
        self.assertEqual(first.triggers, [[109, 'before']])
        self.assertEqual(self.flow.advance(Receipt(95, 111)).reason, 'clock')

    def test_clock_step_forgets_unassociated_pre_roll(self):
        self.feed(100, 'ispeople', True)
        self.assertIsNone(self.flow.advance(Receipt(10, 101)))
        self.assertEqual(self.flow.people, [])


class PendingRules(unittest.TestCase):
    def setUp(self):
        self.first = Event(100, 110, episode_id='a' * 32, episode_start=100, pre=2, nominal=2)
        self.tail = replace(self.first, start=110, end=120, part=1, continuation=True, pre=0, final=True)
        self.other = Event(102, 109, final=True, episode_id='b' * 32, episode_start=102, pre=2, nominal=2)
        self.work = PendingClips([self.first, self.tail, self.other], {}, Receipt(100, 0))

    def ready(self, now, closed=True):
        return self.work.ready(Receipt(now, now-100), 2, True, lambda _: closed)

    def test_held_slot_retry_and_other_episode(self):
        # A busy worker never consumes a retry or moves the part behind its successor.
        self.assertEqual(self.ready(111), (self.first, 0))
        self.assertEqual(self.ready(112), (self.first, 0))
        self.work.retry(self.first, Receipt(112, 12))
        self.assertEqual(self.ready(124), (self.other, 0))
        self.assertIsNone(self.ready(135, False))
        saved = self.work.journal_retries()
        clips, retries = restart(None, self.work.clips, saved, 125)
        self.work = PendingClips(clips, retries, Receipt(125, 25))
        self.assertEqual(self.ready(141), (self.other, 0))
        self.assertEqual(self.ready(142), (self.first, 1))

    def test_live_retry_is_independent_of_wall_time_but_still_checks_for_missing_media(self):
        work = PendingClips([self.tail], {}, Receipt(125, 1))
        work.retry(self.tail, Receipt(125, 1))
        self.assertIsNone(work.ready(Receipt(455, 30), 2, True, lambda _: True))
        self.assertIsNone(work.ready(Receipt(55, 31), 2, True, lambda _: False))
        self.assertEqual(work.ready(Receipt(55, 31), 2, True, lambda _: True), (self.tail, 1))
        self.assertEqual(work.journal_retries(), {event_id(self.tail): (1, 155)})

    def test_restart_rebases_remaining_retry_once_on_the_new_worker_clock(self):
        self.first.interrupted = True
        for epoch, delay in ((90, 0), (112, 12), (1000, 30)):
            with self.subTest(epoch=epoch):
                saved = {event_id(self.first): (1, epoch)}
                clips, retries = restart(None, [self.first], saved, 90)
                work = PendingClips(clips, retries, Receipt(100, 5))
                self.assertEqual(work.journal_retries(), {event_id(self.first): (1, min(epoch, 130))})
                self.assertIsNone(work.shutdown_tail(None, 60))
                if delay:
                    self.assertIsNone(work.ready(Receipt(500, 4+delay), 2, True, lambda _: False))
                self.assertEqual(work.ready(Receipt(50, 5+delay), 2, True, lambda _: False), (clips[0], 1))

    def test_handoff_waits_for_durable_snapshot(self):
        before = snapshot(None, self.work.clips, [], {})
        self.work.handoff(self.first, 'assembled')
        self.assertNotIn(self.first, self.work.clips)
        self.assertIn(self.first, self.work.protected())
        self.assertIsNone(self.ready(170))
        self.assertIsNone(self.work.shutdown_tail(None, 20))
        # Failed write leaves the old journal recoverable, the next successful one retires it.
        self.assertEqual(len(restore(before, 170)[0]), 3)
        self.assertEqual(len(restart(None, self.work.clips, {}, 170)[0]), 2)
        self.assertEqual(self.work.committed(), [(str(event_id(self.first)), 'assembled')])
        self.assertEqual(self.work.committed(), [])
        self.assertNotIn(self.first, self.work.protected())
        self.assertEqual(self.ready(170), (self.tail, 0))

    def test_tail_wait_and_shutdown_budget(self):
        self.work = PendingClips([self.tail], {}, Receipt(100, 0))
        self.assertIsNone(self.ready(124))
        self.assertIsNone(self.ready(154, False))
        self.assertEqual(self.ready(155, False), (self.tail, 0))
        self.assertIsNone(self.work.shutdown_tail(object(), 20))
        self.assertIsNone(self.work.shutdown_tail(None, 10))
        self.assertIs(self.work.shutdown_tail(None, 11), self.tail)
        self.tail.interrupted = True
        self.assertEqual(self.ready(121, False), (self.tail, 0))

    def test_split_before_next_part_and_quarantine(self):
        left = replace(self.first, end=102)
        right = replace(self.first, start=102, part=1, pre=0, continuation=True)
        active = replace(self.tail, start=120, part=2)
        self.work.split(self.first, [left, right], [active])
        self.assertEqual((self.tail.part, active.part), (2, 3))
        self.assertNotEqual(event_id(right), event_id(self.other))
        self.assertEqual(self.ready(150), (left, 0))
        self.work.retry(left, Receipt(150, 50))
        original = self.work.rename(left)
        self.assertNotEqual(str(event_id(left)), original)
        self.assertIn(event_id(left), self.work.retries)
        for now in (180, 210):
            self.work.retry(left, Receipt(now, now-100))
        self.assertIsNone(self.work.shutdown_tail(None, 60))
        self.work.handoff(left, 'quarantined')
        self.assertEqual(self.work.committed(), [(str(event_id(left)), None)])
        self.assertEqual(self.ready(255), (right, 0))
