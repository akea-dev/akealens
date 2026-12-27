"""Rotation and source ownership with real fragmented H.264/AAC inputs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.runtime_settings import RuntimeSettings, rotation
from akealens_motion import Event, event_segments, join
from recording_fixture import recording_segments
from mp4_coverage import segment_intervals


class Rotation(unittest.TestCase):
    def test_pair(self):
        with tempfile.TemporaryDirectory() as folder:
            base = SimpleNamespace(data_dir=Path(folder))
            for segment in range(2, 31):
                default = rotation(segment)
                self.assertTrue(max(120,5*segment) <= default < max(120,5*segment) + segment)
                self.assertEqual(default % segment, 0)
            config = RuntimeSettings(base, {'BUFFER_SEGMENT_SECONDS':'7'})
            self.assertEqual(config.max_clip_seconds, 126)
            config.save(dict(buffer_segment_seconds=5, max_clip_seconds=60))
            config.save(dict(buffer_segment_seconds=10))
            before = config.snapshot()
            saved = config.path.read_bytes()
            for changes in (dict(buffer_segment_seconds=15), dict(buffer_segment_seconds=7),
                            dict(max_clip_seconds=59), dict(max_clip_seconds=1810),
                            dict(max_clip_seconds=40, motion_pre_seconds=10)):
                with self.assertRaises(ValueError):
                    config.save(changes)
                self.assertIs(before, config.snapshot())
                self.assertEqual(saved, config.path.read_bytes())
            config.reset(before.keys())
            self.assertEqual(config.max_clip_seconds, 126)
            self.assertTrue(RuntimeSettings(base, dict(MAX_CLIP_SECONDS='51')).load_error)
            config.path.write_text(json.dumps(dict(version=1, values=dict(max_clip_seconds=31))))
            self.assertTrue(RuntimeSettings(base, {}).load_error)

    def test_crash_during_fragmented_assembly_retries_from_sources(self):
        from akealens_motion import recover_part
        from timeline_metadata import write_metadata, read_metadata
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, files = recording_segments(root, duration=5)
            target = root / 'event.mp4'
            partial = target.with_suffix('.part')
            partial.write_bytes(files[0].read_bytes())
            meta = dict(version=1, start=0, motion=0, requested_end=5, episode_id='a'*32,
                        episode_version=1, episode_start=0, part=0, final=False)
            write_metadata(target, meta)
            self.assertFalse(recover_part(target))
            self.assertFalse(target.exists())
            self.assertTrue(list(root.glob('*.interrupted-*')))
            join(files,target)
            self.assertEqual(read_metadata(target),meta)
            self.assertEqual(round(sum(n for _,n in segment_intervals(target))),5)

    def test_real_rotation(self):
        def frames(path):
            result = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-an',
                                              '-fps_mode','passthrough','-f','framemd5','-'])
            return [line.split(b',')[-1] for line in result.splitlines() if not line.startswith(b'#')]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, parts = recording_segments(root, duration=23.4, audio=True, keyframes=1.5)
            available, at = [], 0
            for path in parts:
                available.append((at, path))
                at += segment_intervals(path)[0][1]
            split = next(t for t, _ in available if t >= 10)
            recorded, owned = [], []
            for i, clip in enumerate((Event(0, split), Event(split, at, True))):
                files = [p for _,p in event_segments(SimpleNamespace(pre=0,segment=2),
                                                     clip,available=available)]
                owned.extend(files)
                target = root / f'part{i}.mp4'
                from timeline_metadata import write_metadata
                from mp4_coverage import segment_coverage
                write_metadata(target,dict(version=1,start=clip.start, motion=clip.start,
                    requested_end=clip.end,segments=segment_coverage([(t,p) for t,p in available if p in files])))
                join(files, target)
                recorded.extend(frames(target))
                audio = subprocess.check_output(['ffprobe','-v','error','-select_streams','a',
                    '-show_entries','packet=pts_time','-of','csv=p=0',str(target)])
                pts = list(map(float,audio.splitlines()))
                self.assertTrue(all(a < b for a,b in zip(pts,pts[1:])))
            self.assertEqual(owned, parts)
            self.assertEqual(recorded, frames(source))

    def test_24h_no_notifications_and_recovery(self):
        import queue
        import threading
        from camera_context import CameraContext
        from akealens_motion import controller
        from akealens.integrity_rules import snapshot

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ctx = CameraContext('camera', 'localhost', segment=5, post=600, pre=120, data_dir=root,
                                motion_events=frozenset({'continuous'}), rotation_default=120)
            self.assertEqual((snapshot(ctx)['pre'], snapshot(ctx)['post']), (0, 0))
            start = 86400 - 60
            now = start - 5
            stop = threading.Event()
            clips = []
            reports = []
            journal = root / 'motion-journal.json'

            from event_receipt import Receipt

            class Quiet:
                def get(self, timeout):
                    nonlocal now
                    now += 5
                    if now == start + 86410:
                        stop.set()
                        return now, 'ispeople', True
                    raise queue.Empty

            with patch('akealens_motion.time.time', lambda: now), \
                 patch('akealens_motion.Receipt.now', lambda: Receipt(now, now-start)), \
                 patch('akealens_motion.prune_buffer'), \
                 patch('akealens_motion.save_clip', lambda c, e: clips.append(e)):
                with patch('akealens_motion.write_json') as writes:
                    controller(ctx, Quiet(), stop, lambda k, d: reports.append((k, d)))
                    saved = writes.call_args.args[1]
                self.assertEqual(len(clips), 720)
                self.assertEqual([(e.start, e.end) for e in clips],
                                 [(t, t+120) for t in range(start, start+86400, 120)])
                self.assertFalse(any(k=='motion' for k, _ in reports))
                self.assertTrue(all(e.pre==0 and e.final and e.detections==[] for e in clips))
                self.assertEqual(len({e.episode_id for e in clips}), len(clips))
                journal.write_text(json.dumps(saved))
                stop.clear()
                now += 5
                class Restart:
                    def get(self, timeout):
                        stop.set()
                        raise queue.Empty
                controller(ctx, Restart(), stop)
                self.assertTrue(clips[-1].interrupted)
                self.assertEqual(clips[-1].end, now)
                self.assertEqual(clips[-1].detections[0][2], 'person')
                self.assertEqual(json.loads(journal.read_text())['active']['start'], now)

    def test_accelerated_continuous_motion(self):
        import queue
        import threading
        from concurrent.futures import Future
        from camera_context import CameraContext
        from akealens_motion import controller

        class Worker:
            def submit(self, fn, *args):
                result = Future()
                result.set_result(fn(*args))
                return result

            def shutdown(self, **kwargs):
                pass

        for size, length in [(25,7200), (60,7200), (300,7200), (1800,7200), (25,90000)]:
            with self.subTest(size=size,length=length), tempfile.TemporaryDirectory() as d:
                now = [86400-5]
                end = 86400+length
                stop = threading.Event()
                published = []
                spool = SimpleNamespace(persist=lambda paths:None)
                config = dict(buffer_segment_seconds=5, max_clip_seconds=size)
                ctx = CameraContext('camera','localhost',segment=5,post=60,pre=5,data_dir=Path(d),
                                    rotation_settings=config.copy,segment_spool=spool)

                class Notifications:
                    def get(self, timeout):
                        now[0] += 5
                        if now[0] > end+100:
                            stop.set()
                        if now[0] > end:
                            raise queue.Empty
                        return now[0], 'ismotion', now[0] < end

                def available(ctx):
                    return [(at, Path(str(at))) for at in range(now[0]-size-10,now[0],5)]

                def save(ctx, clip):
                    published.append((clip.episode_id,clip.part,clip.start,clip.end,clip.final,now[0]))
                    return True

                with patch('akealens_motion.ThreadPoolExecutor',return_value=Worker()), \
                     patch('akealens_motion.time.time',lambda:now[0]), \
                     patch('akealens_motion.segments',available), \
                     patch('akealens_motion.save_clip',save), \
                     patch('akealens_motion.write_json',lambda *args:None), \
                     patch('akealens_motion.prune_buffer',lambda *args:None):
                    controller(ctx, Notifications(), stop)
                self.assertEqual(len({item[0] for item in published}),1)
                self.assertEqual([item[1] for item in published],list(range(len(published))))
                self.assertEqual(published[-1][3],end+60)
                self.assertEqual(sum(p[4] for p in published),1)
                self.assertLess(published[0][-1],end)
                for current, following in zip(published,published[1:]):
                    self.assertEqual(current[3],following[2])
                    self.assertEqual(current[3]-current[2],size)
                    self.assertLessEqual(current[-1]-current[3],10)
