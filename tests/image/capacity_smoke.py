"""Exercise one Full Benchmark stage through the native image's real pipeline."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

from akealens.capacity_worker import SAMPLE_SECONDS, VirtualCamera, motion_plan, rtsp_server, run_stage, unload
from akealens.export_core import stream_signature
from recording_buffer import MemoryBudget, RAM_PATH, SegmentReceiver, is_tmpfs

assert is_tmpfs(RAM_PATH)
with tempfile.TemporaryDirectory(prefix='smoke-recorder-', dir='/data') as source_name, \
        tempfile.TemporaryDirectory(prefix='smoke-recorder-', dir=RAM_PATH) as ram_name:
    source, ram = Path(source_name), Path(ram_name)
    archive = source / 'archive'
    archive.mkdir()
    config = dict(fixture='/app/benchmark-fixture-2k.mp4', go2rtc='/usr/local/bin/go2rtc',
                  cameras=[dict(mode='Continuous', pre=0, post=0, audio='native'),
                           dict(mode='IsPeople', pre=5, post=7, audio='aac'),
                           dict(mode='IsMotion', pre=4, post=2, audio='missing')],
                  rotation=20, segment=4, disk_min_free_gb=1, reserve=1.75,
                  source=str(source), archive=str(archive), ram=str(ram), parent=os.getppid())
    settings = SimpleNamespace(ram_buffer_enabled=True, ram_buffer_mib=32)
    budget = MemoryBudget(settings, ram, mounted=lambda _: True)
    go2rtc, port = rtsp_server(config, source, config['parent'])
    receiver = SegmentReceiver()
    cameras = []
    try:
        for index in (1, 2, 3):
            cameras.append(VirtualCamera(index, port, config, source, archive, receiver, budget))
        # Exercise real media and actual time on shared CI runners where unrelated
        # jobs can skew resource measurements. Capacity thresholds are unit tested.
        sample = dict(interval=SAMPLE_SECONDS, cpu=15, container_cpu=12, cpu_throttle=0, io_wait=1, io_pressure=0,
                      memory_pressure=0, temperature=None, web_ms=1, disks={}, cores={'cpu0': 30},
                      free_memory_mib=400, free_memory_pct=60, effective_cores=2, thermal_throttle=None)
        metrics = Mock()
        metrics.sample.return_value = sample
        run = dict(real=0, profile='full', stage=1)
        plan = motion_plan(len(cameras), config, full=True)
        stage = run_stage(run, config, metrics, source / 'result.json', archive, budget, cameras, port, 48, plan)
        assert stage['complete'], stage
        assert stage['drain_seconds'] > 0 and not stage['publication']['pending']
        assert all(cam.drained and not cam.worker.alive for cam in cameras)
        assert all(cam.worker.ctx.archive_lock is config['archive_lock'] for cam in cameras)
        assert all(row['coverage']['complete'] for row in stage['recording'])
        assert stage['user_load']['live_exit'] == 0
        assert stage['user_load']['playback_bytes'] > 0 and stage['user_load']['export_bytes'] > 0
        assert budget.peak > 0
        assert cameras[0].uploads >= 2
        for camera, expected in zip(cameras, [['pcm_alaw'], ['aac'], []]):
            assert camera.uploads >= 1 and camera.errors == 0
            assert camera.clips() and all(clip.stat().st_size > 0 for clip in camera.clips())
            assert [s[1] for s in stream_signature(camera.clips()[0]) if s[0] == 'audio'] == expected
            assert (camera.worker.ctx.data_dir / 'timeline-index.sqlite3').exists()
    finally:
        unload(cameras, receiver, go2rtc, discard=True)
