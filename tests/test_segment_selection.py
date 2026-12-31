"""Journal and live clip ownership against one sorted buffer snapshot."""
from itertools import product
import math
from pathlib import Path
import sys
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens_motion import Event, event_segments
from recorder.journal import restore, snapshot


class Selection(unittest.TestCase):
    def test_unreadable_received_predecessor_reaches_assembly_before_and_after_restart(self):
        files = [(96, Path('19700101_000136Z.mp4')), (102, Path('19700101_000142Z.mp4'))]
        clocks = {path.name: (at + .830725, at + 6.830725, 'receive', 'a'*16, i)
                  for i, (at, path) in enumerate(files)}
        spool = SimpleNamespace(lock=Lock(), clocks=clocks, durable=set(clocks))
        ctx = SimpleNamespace(pre=10, segment=6, segment_spool=spool, buffer_dir=Path('.'))
        clip = Event(112.336274, 137.336274, episode_id='a'*32, episode_start=112.336274,
                     pre=10, nominal=6, recording_mode='motion')

        def remember(event, head):
            event.predecessor = head

        self.assertEqual(event_segments(ctx, clip, available=files, remember=remember), files)
        saved = snapshot(None, [clip], [], {})
        clip.predecessor = None  # Only live measurements are available for the first pass.
        for restart in (False, True):
            if restart:
                clocks.clear()
                (clip,), _ = restore(saved, 150)
            for intervals, expected in ((None, files), ([(0, 5)], files[1:])):
                with self.subTest(restart=restart, intervals=intervals), \
                        patch('akealens_motion.segment_intervals', return_value=intervals):
                    self.assertEqual(event_segments(ctx, clip, available=files, persistent_only=True), expected)
        # An unrelated or absent journal hint cannot pull an unverified file into a clip.
        clip.predecessor = ('19700101_000135Z.mp4', 95.9)
        with patch('akealens_motion.segment_intervals', return_value=None):
            self.assertEqual(event_segments(ctx, clip, available=files, persistent_only=True), files[1:])

    def test_received_pre_roll_is_shared_between_episodes_but_never_rotations(self):
        files = [(at, Path(f'{at}.mov')) for at in range(96, 145, 6)]
        clocks = {path.name: (at + .830725, at + 6.830725, 'receive', 'a'*16, i)
                  for i, (at, path) in enumerate(files)}
        spool = SimpleNamespace(lock=Lock(), clocks=clocks, durable=set(clocks))
        ctx = SimpleNamespace(pre=10, segment=6, segment_spool=spool, buffer_dir=Path('.'))

        def first(event, expected):
            for durable in (False, True):
                with self.subTest(event=event, durable=durable), \
                        patch('akealens_motion.segment_intervals', return_value=[(0, 6)]) as probe:
                    rows = event_segments(ctx, event, available=files, persistent_only=durable)
                    self.assertEqual(rows[0][0], expected)
                    self.assertLessEqual(probe.call_count, int(durable))

        for offset, expected in [(-.1, 96), (0, 96), (.336274, 96), (.830725, 102), (.9, 102)]:
            clip = Event(112 + offset, 137 + offset, episode_id='a'*32)
            first(clip, expected)
        shared = Event(112.336274, 137.336274, episode_id='b'*32)
        first(shared, 96)
        first(Event(102, 137, episode_id='a'*32, continuation=True, pre=0), 102)
        # A real gap, an estimated clock and contradictory observations
        # must not turn the earlier GOP into measured pre-roll.
        for clock in [(96, 102, 'receive'), (96.8, 102.8, 'rtp'), (103, 109, 'receive'), None]:
            clocks['96.mov'] = clock
            first(shared, 102)

    def test_window_matches_linear_ownership_at_boundaries(self):
        ctx = SimpleNamespace(pre=3, segment=2)
        base = 1_700_000_000
        # Gaps and two media formats starting at the same timestamp.
        files = [(base + i, Path(f'{i}.mp4')) for i in (0, 2, 4, 10, 12, 20)]
        files.insert(3, (base + 4, Path('4.mov')))
        times = (base - 1, base, base + 2, math.nextafter(base + 4, -math.inf),
                 base + 4, math.nextafter(base + 4, math.inf), base + 7, base + 23)
        for start, length, trigger, episode, continuation, pre, nominal in product(
                times, (0, 2, 10), (False, True), (None, 'a'*32), (False, True), (None, 0, 5), (None, 4)):
            end = start + length
            event = Event(start, end, continuation=continuation, episode_id=episode, pre=pre,
                          nominal=nominal, triggers=[(end, 'test')] if trigger else None)
            first = start - (ctx.pre if pre is None else pre)
            expected = [(at, path) for at, path in files if (at < end or (trigger and at == end))
                        and (at >= start if continuation else at + (nominal or ctx.segment) > first)]
            if episode and not continuation:
                older = [pair for pair in files if pair[0] < first]
                if older and older[-1] not in expected:
                    expected.insert(0, older[-1])
            if continuation and not episode and not expected:
                expected = [(at, path) for at, path in files if at < start < at + ctx.segment]
            self.assertEqual(event_segments(ctx, event, available=files), expected, event)

    def test_predecessor_only_measured_on_durable_copy_and_only_if_needed(self):
        files = [(at, Path(f'ram/{at}.mp4')) for at in (0, 4, 6)]
        ctx = SimpleNamespace(pre=0, segment=2, buffer_dir=Path('disk'),
                              segment_spool=SimpleNamespace(durable={'0.mp4', '6.mp4'}))
        clip = Event(6, 8, episode_id='a'*32)
        with patch('akealens_motion.segment_intervals', side_effect=[[(0, 6)], [(0, 7)]]) as probe:
            self.assertEqual(event_segments(ctx, clip, available=files), files[1:])
            probe.assert_not_called()
            tail = [(6, Path('disk/6.mp4'))]
            self.assertEqual(event_segments(ctx, clip, available=files, persistent_only=True), tail)
            probe.assert_called_once_with(Path('disk/0.mp4'))
            self.assertEqual(event_segments(ctx, clip, available=files, persistent_only=True),
                             [(0, Path('disk/0.mp4')), *tail])
            ctx.segment_spool.durable.add('4.mp4')
            clip.nominal = 4
            self.assertEqual(event_segments(ctx, clip, available=files, persistent_only=True),
                             [(4, Path('disk/4.mp4')), *tail])
            self.assertEqual(probe.call_count, 2)

    def test_late_upload_is_visible_on_the_next_snapshot(self):
        ctx = SimpleNamespace(pre=0, segment=2)
        clip = Event(10, 12, episode_id='a'*32, continuation=True)
        files = [(10, Path('late.mov'))]
        with patch('akealens_motion.segments', side_effect=[[], files]):
            self.assertEqual(event_segments(ctx, clip), [])
            self.assertEqual(event_segments(ctx, clip), files)

    def test_protection_of_one_pending_clip_skips_unrelated_segments(self):
        class Buffer:
            visits = 0

            def __len__(self):
                return 4096

            def __getitem__(self, key):
                indices = range(len(self))[key]
                if isinstance(key, slice):
                    return [self[i] for i in indices]
                self.visits += 1
                return (indices, Path(f'{indices}.mov'))

        available = Buffer()
        result = event_segments(SimpleNamespace(pre=0, segment=2),
                                Event(2050, 2052, episode_id='a'*32), available=available)
        self.assertEqual([at for at, _ in result], [2049, 2050, 2051])
        self.assertLess(available.visits, 64)
