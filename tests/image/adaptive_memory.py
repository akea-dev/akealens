"""Opt-in, isolated Linux image checks. See docs/VALIDATION.md."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

from akealens import capacity_worker as worker
from akealens.capacity import BUILD
from camera_context import CameraContext
from durable_files import write_json
from recording_buffer import MIB, RAM_PATH, MemoryBudget, SegmentSpool, is_tmpfs

FIXTURE = Path('/app/benchmark-fixture-2k.mp4')


def growth(root, ram):
    assert os.statvfs(RAM_PATH).f_blocks * os.statvfs(RAM_PATH).f_frsize == 512*MIB
    settings = SimpleNamespace(ram_buffer_enabled=True, ram_buffer_mib=400)
    budget = MemoryBudget(settings)
    simulated = MemoryBudget(settings, ram, mounted=lambda _: True, shared_fd=budget.share())

    def camera(name, pool):
        ctx = CameraContext(name, 'localhost', data_dir=root/name)
        ctx.ensure_dirs()
        return SegmentSpool(ctx, pool)

    live = camera('live', budget)
    test = camera('synthetic', simulated)
    block = FIXTURE.read_bytes()[:65536]
    assert len(block) == 65536
    live.receive('20261212_100000Z.mp4', [block]*160)
    for i in range(66):
        test.receive(f'20261212_11{i//60:02}{i%60:02}Z.mp4', [block]*128)
    held = sum(p.stat().st_size for p, _ in test.ram_files.values())
    assert held == simulated.used == 528*MIB and budget.used == 10*MIB
    assert not list(test.ctx.buffer_dir.iterdir())
    for p, _ in test.ram_files.values():
        with p.open('rb') as f:
            assert all(f.read(len(block)) == block for _ in range(128))
    live.receive('20261212_100010Z.mp4', [block])
    assert live.completed == 2 and live.mode == 'ram'
    print('Live 10 MiB, simulated bytes verified', held, 'anonymous segments', len(test.anonymous))
    for spool in (test, live):
        assert spool.budget.snapshot()['spill_bytes'] == 0
        for path, _ in list(spool.ram_files.values()):
            spool.discard(path)
        spool.close()
        assert spool.budget.used == 0 and not spool.budget.owners
    print('Released both buffers, zero spill')


def pressure(root, ram, profile):
    result = root/'result.json'
    source, archive = root/'source', root/'archive'
    source.mkdir()
    archive.mkdir()
    write_json(result, dict(schema=1, build=BUILD, profile=profile, quality='2k', real=0,
                            status='running', started=time.time(), stages=[]))
    config = dict(source=str(source), archive=str(archive), result=str(result), ram=str(ram),
                  ram_enabled=True, probe_web=False, parent=os.getppid(), rotation=20, segment=4,
                  reserve=1.75, disk_min_free_gb=1, deadline=time.monotonic()+500, integrity=True,
                  fixture=str(FIXTURE), go2rtc='/usr/local/bin/go2rtc', width=2560, height=1440,
                  bitrate=4., cameras=[dict(mode='Continuous', pre=0, post=0, audio='native'),
                                       dict(mode='IsMotion', pre=3, post=4, audio='native')])
    seen = set()
    started = None
    original = worker.run_stage
    original_observe = SegmentSpool.observe
    on_disk = []

    def observe(spool, kind, *values):
        if kind == 'write_latency' and not values[2]:
            on_disk.append(values[1])
        original_observe(spool, kind, *values)

    def readings():
        # Stage 1 stays above 95% through drain. Stage 2 starts there, then
        # recovers, crosses mid-stream, oscillates and finally stays healthy.
        elapsed = time.monotonic()-started if started else 0
        free = 49 if elapsed < 6 else 150 if elapsed < 15 else 51 if elapsed < 19 else (
            50 if elapsed < 21 else 49 if elapsed < 22 else 80 if elapsed < 24 else 150)
        seen.add(free)
        return [('linux', 1000*MIB, free*MIB), ('cgroup', 2000*MIB, 1000*MIB)]

    def measured(*args):
        nonlocal started
        count = len(args[6])
        if count == 5:
            started = time.monotonic()
        print('Starting', profile, count, readings()[0], flush=True)
        stage = original(*args)
        print('Stage', count, json.dumps({k:stage[k] for k in
              ('complete', 'reasons', 'buffer', 'publication', 'user_load', 'persistence_mean_ms')}), flush=True)
        assert stage['complete'], stage['reasons']
        if count:
            assert all(row['archives'] and not row['errors'] and row['coverage']['complete']
                       for row in stage['recording'])
            assert stage['user_load']['playback_bytes'] and stage['user_load']['export_bytes']
            b = stage['buffer']
            assert b['spill_bytes'] == sum(on_disk) > 0 and b['fallbacks'] and not stage['publication']['pending']
            on_disk.clear()
            if count == 4:
                assert not b['peak'] and b['memory']['percent'] > 95
            else:
                assert b['peak'] and b['mode'] == 'ram' and b['transitions'] >= count * 3
        return stage

    def controlled(*args, **kwargs):
        return MemoryBudget(*args, constraints=readings, **kwargs)

    # Only extend Quick's normal four-stream ceiling to expose the next stage.
    # Exercise the same step selection, stream workers and scoring as the app.
    with patch.object(SegmentSpool, 'observe', observe), patch.object(worker, 'MemoryBudget', controlled), patch.object(worker, 'run_stage', measured), \
            patch('akealens.capacity_metrics.memory_constraints', readings), \
            patch.dict(worker.PROFILES, {profile: (*worker.PROFILES[profile][:2], 5)}):
        outcome = worker.execute(config)
    assert outcome['status'] == 'completed' and outcome['recommended'] == 4
    assert outcome['highest_with_fallback'] == 5 and outcome['highest_without_fallback'] is None
    assert {49, 50, 51, 80, 150} <= seen and not list(ram.iterdir())
    print(profile, 'passed and advanced, returned to RAM, cleaned up')


if __name__ == '__main__':
    assert is_tmpfs(RAM_PATH)
    with tempfile.TemporaryDirectory(dir='/data') as data, tempfile.TemporaryDirectory(dir=RAM_PATH) as tmp:
        if sys.argv[1] == 'growth':
            growth(Path(data), Path(tmp))
        else:
            pressure(Path(data), Path(tmp), sys.argv[1])
