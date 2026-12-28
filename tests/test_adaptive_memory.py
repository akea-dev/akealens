from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))

from recording_buffer import MIB, MemoryBudget, benchmark_headroom, memory_constraints


class AdaptiveMemoryTest(unittest.TestCase):
    def test_sizing_is_explicit_and_preserves_production_and_cgroup_reserves(self):
        settings = SimpleNamespace(ram_buffer_enabled=True, ram_buffer_mib=250, size_ram=True)
        stats = SimpleNamespace(f_flag=0, f_blocks=2048, f_bavail=2000, f_bfree=2000, f_frsize=MIB)
        with TemporaryDirectory() as folder, patch("recording_buffer.os.statvfs", return_value=stats):
            budget = MemoryBudget(settings, Path(folder), mounted=lambda _: True, benchmark=True,
                                  constraints=lambda: [('linux', 4096*MIB, 3072*MIB),
                                                       ('cgroup', 1024*MIB, 800*MIB)])
            budget.register('simulated')
            self.assertEqual(budget.snapshot()['effective'], (800-160-250-32)*MIB)
            self.assertIsNone(budget.allocate('simulated', 300*MIB))
            self.assertEqual(budget.allocate('simulated', 60*MIB), 'memory_pressure')
            self.assertEqual(settings.ram_buffer_mib, 250)
            settings.ram_buffer_enabled = False
            self.assertEqual(budget.allocate('simulated', MIB), 'disabled')

    def test_host_and_cgroup_reserves_are_applied_separately(self):
        room, evidence = benchmark_headroom([("linux", 8192*MIB, 800*MIB),
                                              ("cgroup", 1024*MIB, 700*MIB)])
        self.assertLess(room, 0)
        self.assertEqual(evidence["scope"], "linux")
        room, evidence = benchmark_headroom([("linux", 4096*MIB, 2048*MIB),
                                              ("cgroup", 256*MIB, 176*MIB)])
        self.assertEqual(room, 16*MIB)
        self.assertEqual(evidence["reserve"], 160*MIB)

    def test_dynamic_growth_production_reserve_and_mount_fallback(self):
        settings = SimpleNamespace(ram_buffer_enabled=True, ram_buffer_mib=100)
        sources = [("linux", 4096*MIB, 2048*MIB)]
        with TemporaryDirectory() as folder:
            budget = MemoryBudget(settings, Path(folder), mounted=lambda _: True,
                                  benchmark=True, constraints=lambda: sources)
            stats = SimpleNamespace(f_flag=0, f_blocks=230, f_bavail=210, f_bfree=210, f_frsize=MIB)
            budget.register("test")
            with patch("recording_buffer.os.statvfs", return_value=stats):
                self.assertIsNone(budget.allocate("test", 64*MIB))
                self.assertEqual(budget.allocate("test", 50*MIB), "budget")
                self.assertEqual(budget.snapshot()["mount_capacity"], 230*MIB)
                self.assertEqual(budget.snapshot()["effective"], 80*MIB)
                budget.fallback("budget")
                budget.release("test", 48*MIB)
                budget.reset_observation()
                fresh = budget.snapshot()
                self.assertEqual((fresh["used"], fresh["peak"], fresh["fallbacks"]), (16*MIB, 16*MIB, 0))
                self.assertEqual(budget.owners["test"], 16*MIB)
                stats.f_bavail = 110
                budget.last_sample = float("-inf")
                self.assertEqual(budget.allocate("test", 12*MIB), "mount_full")
                sources.clear()
                budget.last_sample = float("-inf")
                self.assertEqual(budget.allocate("test", MIB), "memory_unknown")
            missing = MemoryBudget(settings, Path(folder), mounted=lambda _: False,
                                   benchmark=True, constraints=lambda: sources)
            missing.register("test")
            self.assertEqual(missing.allocate("test", MIB), "mount_unavailable")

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
            self.assertLess(benchmark_headroom(constraints)[0], 0)
