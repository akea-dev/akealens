import json
from contextlib import ExitStack
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(SOURCE))
from akealens import capacity_metrics, capacity_worker
from akealens.capacity_worker import PublicationProgress, VirtualCamera, WorkspaceBudget, coverage
from akealens_motion import controller
from camera_context import CameraContext
from recorder import finalization
from recording_activity import RecordingActivity


class AssemblyCapacity(unittest.TestCase):
    def test_quota_controls_metrics_admission_and_actual_launch_waits(self):
        from unittest.mock import Mock

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Read real files from a synthetic hierarchy. Only the kernel sources
        # are substituted, including the visible parent of this container.
        self.enterContext(patch.object(capacity_metrics, 'SYS', root))
        self.enterContext(patch.object(capacity_metrics, 'PROC', root))
        (root / 'self').mkdir()
        (root / 'self/cgroup').write_text('0::/group/task\n')
        group = root / 'fs/cgroup/group/task'
        group.mkdir(parents=True)
        (group / 'cpu.stat').write_text('usage_usec 0\n')
        (group / 'cpu.max').write_text('max 100000\n')
        (group.parent / 'cpu.max').write_text('200000 100000\n')
        self.enterContext(patch('os.sched_getaffinity', return_value=range(8)))
        result = root / 'result.json'
        result.write_text(json.dumps(dict(schema=1, real=0, profile='quick', stages=[])))
        config = dict(result=str(result), source=str(root), archive=str(root), ram=str(root),
                      ram_enabled=False, ram_mib=16, probe_web=False, parent=os.getpid(), rotation=120,
                      reference=dict(mode='IsMotion', pre=0, post=5, audio='aac'),
                      segment=5, reserve=1.75, deadline=time.monotonic() + 600)
        observed = []

        def stage(run, cfg, metrics, path, archive, budget, cameras, *args):
            observed.append(metrics.sample()['effective_cores'])
            return dict(real=0, simulated=len(cameras), complete=True, metrics={})

        with patch.object(capacity_worker, 'wait') as wait, \
                patch.object(capacity_worker, 'rtsp_server', return_value=(Mock(poll=lambda: None), 1234)), \
                patch.object(capacity_worker, 'SegmentReceiver'), patch.object(capacity_worker, 'VirtualCamera'), \
                patch.object(capacity_worker, 'run_stage', side_effect=stage), patch.object(capacity_worker, 'unload'):
            self.assertEqual(capacity_worker.execute(config)['status'], 'completed')
        self.assertEqual(observed, [2, 2])
        self.assertEqual([call.args[0] for call in wait.call_args_list if call.args[0]], [.5] * 4)
        with finalization.slot(root), self.assertRaises(finalization.Busy):
            with finalization.slot(root):
                self.fail('second assembly admitted under a two-CPU quota')

    def test_effective_fractional_affinity_unlimited_and_unknown_limits(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(capacity_metrics, 'SYS', root))
        self.enterContext(patch.object(capacity_metrics, 'PROC', root))
        group = root / 'fs/cgroup'
        group.mkdir(parents=True)
        maximum = group / 'cpu.max'
        for cpus, limit, expected, slots in [
            (8, '200000 100000', 2, 1), (8, '50000 100000', .5, 1),
            (8, '390000 100000', 3.9, 1), (8, '430000 100000', 4.3, 2),
            (4, 'max 100000', 4, 2), (4, None, 4, 2), (2, '600000 100000', 2, 1),
            (6, '100 0', 6, 3), (1, 'bad', 1, 1)
        ]:
            with self.subTest(cpus=cpus, limit=limit), patch('os.sched_getaffinity', return_value=range(cpus)), \
                    ExitStack() as stack:
                if limit is None:
                    maximum.unlink()
                else:
                    maximum.write_text(limit)
                self.assertEqual(capacity_metrics.cpu_capacity(capacity_metrics.cgroup()), expected)
                for _ in range(slots):
                    stack.enter_context(finalization.slot(root))
                with self.assertRaises(finalization.Busy):
                    stack.enter_context(finalization.slot(root))
        with patch('os.sched_getaffinity', side_effect=OSError), patch('os.cpu_count', return_value=None):
            self.assertEqual(capacity_metrics.cpu_capacity(group), 1)
            with finalization.slot(root):
                pass

    def test_disk_limit_tracks_free_space_without_double_charging_or_counting_tmpfs(self):
        mib = 1024**2
        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / 'archive'
            archive.mkdir()
            config = dict(source=root, archive=archive, ram='/unrelated', reserve=2)
            stats = SimpleNamespace(free=10 * 1024 * mib)
            with patch('akealens.capacity_worker.shutil.disk_usage', return_value=stats), \
                    patch('akealens.capacity_worker.footprint', return_value=2048 * mib) as usage:
                storage = WorkspaceBudget(config)
                stats.free -= 2048 * mib
                self.assertFalse(storage.exceeded())
                usage.assert_called_once_with([Path(root)])
                self.assertEqual(storage.report(), {'recorder': {'peak_mib': 2048, 'limit_mib': 4096}})
                stats.free = 3 * 1024 * mib
                self.assertTrue(storage.exceeded())
                self.assertEqual(storage.report()['recorder']['limit_mib'], 1536)

    def test_disk_volumes_have_independent_safety_limits(self):
        mib = 1024**2
        cfg = dict(source='/test/recorder', archive='/separate/videos', reserve=2)
        def device(path):
            return 1 if str(path) == cfg['source'] else 2
        with patch.object(Path, 'stat', lambda p: SimpleNamespace(st_dev=device(p))), \
                patch('akealens.capacity_worker.shutil.disk_usage',
                      side_effect=lambda p: SimpleNamespace(free=(10000 if device(p) == 1 else 2248) * mib)), \
                patch('akealens.capacity_worker.footprint', return_value=120 * mib):
            budget = WorkspaceBudget(cfg)
            self.assertTrue(budget.exceeded())
            self.assertEqual(budget.report()['archive']['limit_mib'], 100)
            self.assertEqual(budget.report()['recorder']['limit_mib'], 3976)

    def test_legacy_combined_controller_with_unlimited_child(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(capacity_metrics, 'SYS', root))
        self.enterContext(patch.object(capacity_metrics, 'PROC', root))
        self.enterContext(patch('os.sched_getaffinity', return_value=range(6)))
        (root / 'self').mkdir()
        (root / 'self/cgroup').write_text('5:cpu,cpuacct:/group/task\n')
        group = root / 'fs/cgroup/cpu,cpuacct/group/task'
        group.mkdir(parents=True)
        for folder, quota in [(group, -1), (group.parent, 150000)]:
            (folder / 'cpu.cfs_quota_us').write_text(str(quota))
            (folder / 'cpu.cfs_period_us').write_text('100000')
        self.assertEqual(capacity_metrics.cpu_capacity(capacity_metrics.cgroup()), 1.5)
        with finalization.slot(root), self.assertRaises(finalization.Busy):
            with finalization.slot(root):
                self.fail('second assembly admitted under a fractional quota')

    def test_capacity_child_competes_with_the_real_process_and_releases_on_exit(self):
        with tempfile.TemporaryDirectory() as root, patch('os.sched_getaffinity', return_value=range(4)), \
                patch.object(capacity_metrics, 'SYS', Path(root)):
            code = """
from recorder import finalization
import os, sys
from akealens import capacity_metrics
from pathlib import Path
capacity_metrics.SYS = Path(sys.argv[1])
os.sched_getaffinity = lambda _: range(4)
try:
    with finalization.slot(sys.argv[1]):
        os._exit(0)
except finalization.Busy:
    sys.exit(2)
"""
            def child():
                return subprocess.run([sys.executable, '-c', code, root], timeout=5,
                                      env=dict(os.environ, PYTHONPATH=str(SOURCE))).returncode
            with finalization.slot(root):
                self.assertEqual(child(), 0)
                with finalization.slot(root):
                    self.assertEqual(child(), 2)
                self.assertEqual(child(), 0)

    def test_saturated_controller_retains_journal_without_spending_retry(self):
        with tempfile.TemporaryDirectory() as root, patch('os.sched_getaffinity', return_value=range(2)):
            ctx = CameraContext('one', 'camera.invalid', data_dir=Path(root), finalization_dir=root)
            ctx.ensure_dirs()
            start = time.time() - 60
            journal = ctx.data_dir / 'motion-journal.json'
            journal.write_text(json.dumps(dict(pending=[dict(start=start, end=start+3)])))
            stop = threading.Event()

            class Tick:
                def get(self, timeout):
                    stop.set()
                    raise queue.Empty

            with patch('akealens_motion._save_clip', return_value=True) as saved:
                with finalization.slot(root):
                    controller(ctx, Tick(), stop)
                saved.assert_not_called()
                first = json.loads(journal.read_text())
                self.assertEqual(first['pending'][0]['start'], start)
                self.assertNotIn('retries', first)
                stop.clear()
                controller(ctx, Tick(), stop)
                saved.assert_called_once()
                self.assertEqual(json.loads(journal.read_text())['pending'], [])

    def test_open_tail_excluded_and_overdue_work_cannot_pass_by_draining_late(self):
        activity = RecordingActivity('one')
        camera = SimpleNamespace(worker=SimpleNamespace(ctx=SimpleNamespace(recording_activity=activity)))
        progress = PublicationProgress([camera], 10)
        activity.track('current', 100, 200, 'recording', 100)
        activity.track('closed', 0, 100, 'assembling', 110)
        progress.sample(112)
        self.assertEqual(progress.pending, 1)
        self.assertEqual(progress.limits(), ['archive_backlog'])
        activity.phase('closed', 'acknowledged', 122)
        progress.sample(136)
        activity.phase('closed', 'indexed', 137)
        progress.sample(138)
        self.assertEqual(progress.summary(), dict(peak=1, pending=0, max_seconds=36, limit=35))
        self.assertEqual(progress.limits(), ['archive_delay'])

    def test_repeated_motion_requires_every_window_including_roll_times(self):
        camera = SimpleNamespace(worker=SimpleNamespace(ctx=SimpleNamespace(continuous=False)),
                                 windows=[[4, 10], [22, 31]], profile=dict(pre=2))
        first = dict(motion=4, requested_end=10, segments=[[2, 8]])
        second = dict(motion=22, requested_end=31, segments=[[20, 11]])
        self.assertFalse(coverage(camera, [first], 0)['complete'])
        self.assertFalse(coverage(camera, [first, dict(second, requested_end=30)], 0)['complete'])
        short = coverage(camera, [first, dict(second, segments=[[22, 9]])], 0)
        self.assertFalse(short['complete'])
        self.assertEqual(short['missing_seconds'], 2)
        self.assertEqual(coverage(camera, [first, second], 0),
                         dict(events=2, requested_seconds=19, missing_seconds=0, max_gap_seconds=0, complete=True))
        # A resumed event can legitimately share one recording.
        camera.windows[1][0] = 9
        self.assertTrue(coverage(camera, [dict(first, requested_end=31, segments=[[2, 29]])], 0)['complete'])

    def test_measure_individual_gaps_without_combining_timestamp_residuals(self):
        camera = SimpleNamespace(worker=SimpleNamespace(ctx=SimpleNamespace(continuous=False)),
                                 windows=[[0, 200]], profile=dict(pre=0))
        clip = dict(motion=0, requested_end=200, segments=[[5*i, 4.95] for i in range(40)])
        evidence = coverage(camera, [clip], 0)
        self.assertTrue(evidence['complete'])
        self.assertEqual((evidence['missing_seconds'], evidence['max_gap_seconds']), (2, .05))
        clip['segments'][7][1] = 4
        self.assertFalse(coverage(camera, [clip], 0)['complete'])

    def test_continuous_requires_the_closed_tail(self):
        worker = SimpleNamespace(ctx=SimpleNamespace(continuous=True), drain=SimpleNamespace(cutoff=30))
        camera = SimpleNamespace(worker=worker, windows=[])
        clips = [dict(motion=i, requested_end=i+10, segments=[[i, 10]]) for i in (0, 10, 20)]
        self.assertFalse(coverage(camera, clips[:2], 5)['complete'])
        self.assertTrue(coverage(camera, clips, 5)['complete'])

    def test_saturated_shutdown_replays_real_controller_before_releasing_workspace(self):
        from datetime import datetime, timezone
        from recording_buffer import MemoryBudget
        from recording_fixture import recording_segments
        from recording_stop import StopBudget
        from unittest.mock import Mock

        def producer(ctx, folder, segment, stop, *_):
            stop.wait()

        def wait_for(check):
            deadline = time.monotonic() + 6
            while not check():
                if time.monotonic() > deadline:
                    self.fail('recording deadline exceeded')
                time.sleep(.02)

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        _, parts = recording_segments(root / 'fixture', duration=2, audio=True)
        memory = MemoryBudget(SimpleNamespace(ram_buffer_enabled=False), root/'ram', lambda _: False)
        config = dict(segment=2, disk_min_free_gb=1, finalization_dir=str(root),
                      profiles=[dict(mode='Continuous', rotation=60, audio='aac', pre=0, post=0)])
        self.enterContext(patch('akealens_recorder.record_loop', producer))
        self.enterContext(patch('os.sched_getaffinity', return_value=range(2)))
        receiver = Mock()
        camera = VirtualCamera(1, 1234, config, root/'source', root/'archive', receiver, memory)
        self.addCleanup(camera.worker.stop)
        name = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
        camera.spool.receive(name, [parts[0].read_bytes()])
        wait_for(lambda: name in camera.spool.durable)
        journal = camera.worker.ctx.data_dir / 'motion-journal.json'
        with finalization.slot(root):
            camera.start_drain(StopBudget(natural=0, total=25))
            wait_for(lambda: camera.replayed)
            self.assertFalse(camera.drained)
            self.assertEqual(json.loads(journal.read_text())['pending'][0]['stop_reason'], 'shutdown')
        camera.finisher.join(12)
        self.assertFalse(camera.finisher.is_alive())
        self.assertTrue(camera.drained)
        self.assertFalse(json.loads(journal.read_text())['pending'])
        self.assertEqual((len(camera.clips()), camera.uploads, camera.errors), (1, 1, 0))
        camera.discard()
        self.assertFalse(memory.owners)
        receiver.unregister.assert_called_once_with(camera.spool)
