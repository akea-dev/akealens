"""Rotation timing without changing which frames are archived."""
import queue
import tempfile
import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from akealens_motion import controller
from camera_context import CameraContext
from event_receipt import Receipt
from recorder.rotation import RotationSchedule


class RotationTests(unittest.TestCase):
    def test_simultaneous_open_and_full_cadence(self):
        schedule = RotationSchedule()
        barrier = threading.Barrier(4)

        def open_camera(owner):
            barrier.wait()
            return schedule.plan(owner, 0, 100, 10, first=True)

        owners = [object() for _ in range(4)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            ends = list(pool.map(open_camera, owners))
        self.assertEqual(sorted(ends), [60, 80, 90, 100])
        for _ in range(10):
            for i, owner in enumerate(owners):
                seconds = schedule.plan(owner, ends[i], 100, 10, first=False)
                self.assertEqual(seconds, 100)
                ends[i] += seconds
            self.assertEqual(len(set(ends)), 4)

    def test_wraparound_floor_and_independent_periods(self):
        schedule = RotationSchedule()
        camera = object()
        self.assertEqual(schedule.plan(camera, 0, 100, 10, first=True), 100)
        self.assertEqual(schedule.plan(object(), 301, 100, 10, first=True), 80)
        self.assertEqual(schedule.plan(object(), 340, 100, 10, first=True), 100)
        self.assertEqual(schedule.plan(object(), 0, 50, 10, first=True), 50)
        self.assertEqual(schedule.plan(object(), 0, 50, 10, first=True), 50)
        # A new period replaces the previous reservation at a real boundary.
        self.assertEqual(schedule.plan(camera, 113, 120, 10, first=False), 120)
        self.assertEqual(schedule.plan(object(), 113, 120, 10, first=True), 100)
        schedule.release(camera)
        self.assertEqual(schedule.plan(object(), 113, 120, 10, first=True), 120)

    def test_controller_uses_real_boundaries_and_releases_reservation(self):
        schedule = RotationSchedule()
        peer = object()
        start = 86400 - 65
        schedule.plan(peer, start, 100, 10, first=True)
        with tempfile.TemporaryDirectory() as directory:
            ctx = CameraContext('camera', 'localhost', data_dir=Path(directory), segment=10,
                                rotation_schedule=schedule, rotation_default=100,
                                segment_spool=SimpleNamespace(persist=lambda paths: None),
                                motion_events=frozenset({'continuous'}))
            stop = threading.Event()
            now = start - 5
            clips = []

            class ImmediateWorker:
                def submit(self, fn, *args):
                    completed = Future()
                    completed.set_result(fn(*args))
                    return completed

                def shutdown(self, **kwargs):
                    pass

            def closed(_):
                # The first usable split is three seconds after the target.
                return [(at, Path(str(at))) for at in range(start + 3, now - 9, 10)]

            class Quiet:
                def get(self, timeout):
                    nonlocal now
                    now += 5
                    if now >= start + 1100:
                        stop.set()
                    raise queue.Empty

            with patch('akealens_motion.ThreadPoolExecutor', return_value=ImmediateWorker()), \
                 patch('akealens_motion.segments', closed), \
                 patch('akealens_motion.time.time', lambda: now), \
                 patch('akealens_motion.Receipt.now', lambda: Receipt(now, now - start)), \
                 patch('akealens_motion.prune_buffer'), patch('akealens_motion.write_json'), \
                 patch('akealens_motion.save_clip', lambda _, clip: clips.append(clip) or True):
                controller(ctx, Quiet(), stop)

            self.assertEqual([c.end - start for c in clips], list(range(83, 1100, 100)))
            self.assertEqual(clips[0].start, start)
            self.assertTrue(all(a.end == b.start for a, b in zip(clips, clips[1:])))
            schedule.release(peer)
            self.assertEqual(schedule.plan(object(), start + 80, 100, 10, first=True), 100)
