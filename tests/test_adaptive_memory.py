from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))

import os
import subprocess
from camera_context import CameraContext
from recording_buffer import MIB, MemoryBudget, SegmentSpool, memory_constraints
from akealens.capacity import finish
from akealens.capacity_metrics import emergency, recovery_healthy
from akealens.runtime_settings import RuntimeSettings
from akealens.backup import _check_settings
from recording_fixture import recording_segments


class AdaptiveMemoryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ram = self.root / 'ram'
        self.ram.mkdir()
        self.settings = SimpleNamespace(ram_buffer_enabled=True, ram_buffer_mib=400)
        self.now = 100.
        self.scopes = [('linux', 1000*MIB, 51*MIB)]
        self.budget = MemoryBudget(self.settings, self.ram, lambda _: True,
                                   constraints=lambda: self.scopes, clock=lambda: self.now)

    def camera(self, name='live'):
        ctx = CameraContext(name, 'localhost', data_dir=self.root / name)
        ctx.ensure_dirs()
        spool = SegmentSpool(ctx, self.budget)
        self.addCleanup(spool.close)
        return spool

    def test_crossing_preserves_real_upload_and_waits_for_stable_recovery(self):
        _, clips = recording_segments(self.root/'fixture', duration=4)
        payload = clips[0].read_bytes()
        self.assertGreater(len(payload), 4096)
        spool = self.camera()
        def upload():
            yield payload[:4096]
            self.assertEqual(self.budget.used, 4096)
            self.scopes.append(('cgroup', 1000*MIB, 50*MIB))
            yield payload[4096:]
        name = '20261212_110000Z.mp4'
        spool.receive(name, upload())
        self.assertEqual((spool.ctx.buffer_dir/name).read_bytes(), payload)
        self.assertEqual(self.budget.used, 0)
        self.assertEqual(self.budget.snapshot()['spill_bytes'], len(payload))
        self.assertEqual(self.budget.snapshot()['peak_memory']['scope'], 'cgroup')
        for elapsed, free in enumerate((49, 99, 101, 101, 100, 101, 101, 101, 101, 101, 101)):
            self.now += 1
            self.scopes[:] = [('linux', 1000*MIB, free*MIB)]
            spool.receive(f'20261212_1100{elapsed+1:02}Z.mp4', [payload])
            self.assertEqual(spool.mode, 'ram' if elapsed == 10 else 'disk')
        self.assertEqual(self.budget.snapshot()['spill_bytes'], 11*len(payload))
        spool.persist([p for p, _ in spool.ram_files.values()])
        self.assertEqual(self.budget.used, 0)
        self.assertEqual(self.budget.snapshot()['spill_bytes'], 11*len(payload))
        self.assertEqual(len(list(spool.ctx.buffer_dir.glob('*.mp4'))), 12)

    def test_projection_is_exact_and_does_not_recharge_held_data(self):
        spool = self.camera()
        name = '20261212_110000Z.mp4'
        spool.receive(name, [bytes(MIB)])
        self.assertEqual(spool.mode, 'ram')
        self.scopes[:] = [('linux', 1000*MIB, 51*MIB)]
        spool.receive('20261212_110001Z.mp4', [bytes(MIB)])
        self.assertEqual(self.budget.used, 2*MIB)
        spool.receive('20261212_110002Z.mp4', [bytes(MIB+1)])
        self.assertEqual(spool.reason, 'memory_pressure')
        self.assertEqual(self.budget.used, 2*MIB)

    def test_undersized_mount_anonymous_retry_and_fresh_readers(self):
        spool = self.camera()
        name = '20261212_110000Z.mp4'
        original = self.budget.write
        def full(token, amount, stream, data):
            if not isinstance(stream.name, int) and stream.tell():
                raise OSError('full mount')
            return original(token, amount, stream, data)
        with patch.object(self.budget, 'write', side_effect=full):
            spool.receive(name, [b'x'*5100, b'y'*900])
        self.assertEqual(self.budget.used, 8192)
        self.assertEqual(self.budget.snapshot()['spill_bytes'], 0)
        spool.close()
        replacement = self.camera()
        source, _ = replacement.ram_files[name]
        with source.open() as reader:
            replacement.persist([source])
            self.assertEqual(reader.read(), b'x'*5100 + b'y'*900)
        self.assertEqual((replacement.ctx.buffer_dir/name).read_bytes(), b'x'*5100 + b'y'*900)
        with self.assertRaises(FileNotFoundError):
            source.open()
        self.assertEqual(self.budget.used, 0)

    def test_worker_inherits_pressure_and_parent_observes_worker_latch(self):
        fd = self.budget.share()
        code = """from recorder.memory import MemoryBudget
from types import SimpleNamespace
import sys
b = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True), shared_fd=int(sys.argv[1]),
                 constraints=lambda: [('linux', 1000, 49)], clock=lambda: 100.)
assert b.snapshot()['reason'] == 'memory_pressure'
"""
        subprocess.run([sys.executable, '-c', code, str(fd)], check=True, pass_fds=(fd,),
                       env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]/'source')))
        self.assertEqual(self.budget.snapshot()['reason'], 'recovering')
        self.scopes.clear()
        self.assertEqual(self.budget.snapshot()['reason'], 'memory_unknown')

    def test_parallel_live_and_test_allocation_cannot_reuse_the_same_headroom(self):
        # Both processes read the same occupancy. The RAM operation deliberately
        # stalls between the decision and the kernel charge.
        fd = self.budget.share()
        charge = self.root/'charged'
        ready = self.root/'ready'
        script = """from pathlib import Path
import sys
from recorder.memory import MIB, MemoryBudget
from types import SimpleNamespace
fd, root = sys.argv[1:]
root = Path(root)
def memory():
    return [('linux', 1000*MIB, 50*MIB if (root/'charged').exists() else 51*MIB)]
b = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True), shared_fd=int(fd), constraints=memory)
b.register('synthetic')
(root/'ready').touch()
with (root/'virtual').open('wb') as f:
    assert b.write('synthetic', MIB, f, bytes(MIB)) == 'memory_pressure'
"""
        self.budget.register('live')
        child = []
        class Writer:
            def write(inner, data):
                import time
                child.append(subprocess.Popen([sys.executable, '-c', script, str(fd), str(self.root)],
                             pass_fds=(fd,), env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]/'source'))))
                deadline = time.monotonic()+5
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(ready.exists())
                time.sleep(.1)
                charge.touch()
                return len(data)
        self.assertIsNone(self.budget.write('live', MIB, Writer(), bytes(MIB)))
        self.assertEqual(child[0].wait(timeout=5), 0)
        self.assertEqual((self.root/'virtual').stat().st_size, 0)

    def test_only_actual_pressure_stops_a_healthy_disk_stage(self):
        sample = dict(cpu=10, container_cpu=10, cpu_throttle=0, io_wait=0, io_pressure=0,
                      memory_pressure=None, temperature=None, web_ms=4, disks={}, cores={},
                      free_memory_mib=1, free_memory_pct=.1, effective_cores=2, thermal_throttle=False)
        self.assertFalse(emergency(sample, 100))
        self.assertTrue(recovery_healthy(sample, {}, 100))
        self.assertEqual(emergency(dict(sample, memory_pressure=6), 100), ['memory'])
        self.assertEqual(emergency(dict(sample, io_wait=30), 100), ['storage_io'])
        self.assertEqual(emergency(dict(sample, disks={'live':dict(free_mib=99)}), 100), ['storage_space'])
        stages = [dict(real=2, simulated=n, complete=True, buffer=dict(spill_bytes=spill))
                  for n, spill in [(0, 0), (4, 0), (6, 10), (8, 20)]]
        result = finish(dict(stages=stages), 'completed')
        self.assertEqual((result['highest_without_fallback'], result['highest_with_fallback'],
                          result['recommended']), (6, 10, 9))

    def test_legacy_size_in_settings_env_and_restore_does_not_reset_other_fields(self):
        import json
        path = self.root / 'application-settings.json'
        fields = dict(ram_buffer_mib=400, ram_buffer_enabled=False, motion_pre_seconds=42)
        path.write_text(json.dumps(dict(version=1, values=fields)))
        settings = RuntimeSettings(SimpleNamespace(data_dir=self.root), {'RAM_BUFFER_MIB': 'invalid'})
        self.assertFalse(settings.load_error)
        self.assertFalse(settings.ram_buffer_enabled)
        self.assertEqual(settings.motion_pre_seconds, 42)
        self.assertNotIn('ram_buffer_mib', settings.snapshot())
        _check_settings(settings, self.root, None)
        del fields['ram_buffer_mib']
        self.assertEqual(json.loads(path.read_text())['values'], fields)

    def test_v2_unrounded_ancestor_limit_and_unreadable_controller(self):
        proc, groups = self.root/'proc', self.root/'cgroups'
        (proc/'self').mkdir(parents=True)
        (proc/'self/cgroup').write_text('0::/slice/service\n')
        (proc/'meminfo').write_text('MemTotal: 4096 kB\nMemAvailable: 2048 kB\n')
        child = groups/'slice/service'
        child.mkdir(parents=True)
        for folder in (child, child.parent):
            (folder/'memory.current').write_text('94999')
            (folder/'memory.high').write_text('max')
            (folder/'memory.max').write_text('1000000')
        (child.parent/'memory.high').write_text('100000')
        self.scopes = memory_constraints(proc, groups)
        self.assertIsNone(self.budget.poll(force=True))
        (child.parent/'memory.current').write_text('95000')
        self.scopes = memory_constraints(proc, groups)
        self.assertEqual(self.budget.poll(force=True), 'memory_pressure')
        (child/'memory.high').unlink()
        self.assertFalse(memory_constraints(proc, groups))

    def test_v1_uses_memory_controller_path_and_ancestor_headroom(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            proc = root / 'proc'
            (proc / 'self').mkdir(parents=True)
            (proc / 'self/cgroup').write_text('3:memory:/slice/service\n')
            (proc / 'meminfo').write_text('MemTotal: 4194304 kB\nMemAvailable: 2097152 kB\n')
            cgroups = root / 'cgroup'
            group = cgroups / 'memory/slice/service'
            group.mkdir(parents=True)
            for node, size, used in [(group, 1024, 128), (group.parent, 1536, 1450)]:
                (node / 'memory.limit_in_bytes').write_text(str(size*MIB))
                (node / 'memory.usage_in_bytes').write_text(str(used*MIB))
            constraints = memory_constraints(proc, cgroups)
            self.assertIn(('cgroup', 1536*MIB, 86*MIB), constraints)
            self.scopes = constraints
            self.assertIsNone(self.budget.poll(force=True))

    def test_counterless_leaf_still_checks_each_parent_and_fails_closed(self):
        proc, root = self.root/'proc', self.root/'cgroup'
        (proc/'self').mkdir(parents=True)
        (proc/'self/cgroup').write_text('0::/slice/service/leaf\n')
        (proc/'meminfo').write_text('MemTotal: 4096 kB\nMemAvailable: 2048 kB\n')
        (root/'slice/service/leaf').mkdir(parents=True)
        for directory, used in [(root, 400), (root/'slice', 951)]:
            (directory/'memory.current').write_text(str(used))
            (directory/'memory.high').write_text('max')
            (directory/'memory.max').write_text('1000')
        self.scopes = memory_constraints(proc, root)
        self.assertIn(('cgroup', 1000, 49), self.scopes)
        self.assertEqual(self.budget.poll(force=True), 'memory_pressure')
        (root/'slice/memory.current').unlink()
        self.scopes = memory_constraints(proc, root)
        self.assertEqual(self.budget.poll(force=True), 'memory_unknown')

    def test_open_disk_segment_keeps_actual_target_until_next_upload(self):
        import threading
        from akealens.supervisor import Supervisor
        spool = self.camera()
        worker = SimpleNamespace(ctx=SimpleNamespace(segment_spool=spool, name='live'))
        supervisor = SimpleNamespace(buffer_budget=self.budget, lock=threading.Lock(),
                                     running={1: dict(worker=worker)},
                                     local_state={'disk_low': False})
        def mode():
            return Supervisor.buffer_status(supervisor)['mode']
        def initial():
            self.assertEqual(spool.snapshot()['mode'], 'disk')
            yield b'first'
            self.scopes = [('linux', 1000*MIB, 150*MIB)]
            for _ in range(6):
                self.now += 1
                self.budget.poll(force=True)
            self.assertEqual(self.budget.snapshot()['mode'], 'ram')
            self.assertEqual(mode(), 'disk')
            yield b'last'
        self.scopes = [('linux', 1000*MIB, 49*MIB)]
        spool.receive('20261212_110000Z.mp4', initial())
        def crossing():
            self.assertEqual(mode(), 'ram')
            yield b'prefix'
            self.scopes = [('linux', 1000*MIB, 50*MIB)]
            yield b'spill'
            self.assertEqual(spool.snapshot()['mode'], 'disk')
            self.assertEqual(spool.snapshot()['reason'], 'memory_pressure')
            yield b'end'
        spool.receive('20261212_110010Z.mp4', crossing())
        self.assertEqual((spool.ctx.buffer_dir/'20261212_110010Z.mp4').read_bytes(), b'prefixspillend')
        self.assertEqual(self.budget.snapshot()['fallbacks'], 2)

    def test_real_only_and_mixed_stage_deltas_cross_process(self):
        live = self.camera()
        self.scopes = [('linux', 1000*MIB, 49*MIB)]
        live.receive('20261212_100000Z.mp4', [b'not part of stage'])
        fd = self.budget.share()
        code = '''import sys
from recorder.memory import MemoryBudget
from akealens.capacity import finish
from types import SimpleNamespace
b = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True), shared_fd=int(sys.argv[1]),
                 constraints=lambda: [('linux',1000,49)])
for amount, live in [(0,455988), (0,0), (57,61)]:
    b.reset_observation()
    print("ready", flush=True)
    assert input() == "written"
    if amount:
        b.spill("memory_pressure", amount)
    stage = b.stage_snapshot()
    assert stage["live_spill_bytes"] == live and stage["simulated_spill_bytes"] == amount
    assert stage["spill_bytes"] == amount+live
    result = finish(dict(stages=[dict(real=2, simulated=4, complete=True, buffer=stage)]), "completed")
    assert result["recommended"] == 5
    assert result["highest_with_fallback"] == (6 if live else None)
    assert result["highest_without_fallback"] == (None if live else 6)
'''
        with subprocess.Popen([sys.executable, '-c', code, str(fd)], text=True, pass_fds=(fd,),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]/'source'))) as child:
            for index, size in enumerate((455988, 0, 61)):
                self.assertEqual(child.stdout.readline().strip(), 'ready')
                if size:
                    live.receive(f'20261212_11000{index}Z.mp4', [bytes(size)])
                print('written', file=child.stdin, flush=True)
            self.assertEqual(child.wait(timeout=10), 0)
