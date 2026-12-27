"""Measure integrity-only work with local, validated video fixtures."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import time
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))

from akealens.cameras import camera_data_dir
from akealens.db import Database
from akealens.integrity import RecordingIntegrity
from akealens_motion import Event, save_clip, save_pending
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from recording_fixture import recording_segments


def write_io():
    values = dict(line.split(': ') for line in Path('/proc/self/io').read_text().splitlines())
    return tuple(int(values[key]) for key in ('wchar', 'write_bytes'))


class MeteredIntegrity(RecordingIntegrity):
    def __init__(self, *args):
        super().__init__(*args)
        self.transactions = self.writes = self.checks = 0

    def trace(self, sql):
        if sql.split(None, 1)[0].upper() in ('INSERT', 'UPDATE', 'DELETE'):
            self.writes += 1

    @contextmanager
    def transaction(self):
        with super().transaction() as conn:
            self.transactions += 1
            conn.set_trace_callback(self.trace)
            yield conn

    def verify(self, *args):
        self.checks += 1
        return super().verify(*args)


def measure(monitor, exercise):
    changes = monitor.transactions, monitor.writes, monitor.checks
    io_start = write_io()
    tracemalloc.start()
    start, cpu = time.perf_counter(), time.process_time()
    latencies = exercise()
    wall_ms = 1000 * (time.perf_counter() - start)
    cpu_ms = 1000 * (time.process_time() - cpu)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    stats = dict(cpu_ms=round(cpu_ms, 3), wall_ms=round(wall_ms, 3), python_peak_kib=round(peak / 1024, 1))
    stats.update(zip(('write_syscall_bytes', 'writeback_bytes'),
                     (value-before for value, before in zip(write_io(), io_start))))
    stats.update(zip(('transactions', 'write_statements', 'media_checks'),
                     (value-before for value, before in zip(
                         (monitor.transactions, monitor.writes, monitor.checks), changes))))
    if latencies:
        stats['submit_p95_us'] = round(sorted(latencies)[int(.95*(len(latencies)-1))], 1)
    return stats


def run(root, sample, enabled):
    settings = SimpleNamespace(data_dir=root/'data', local_root=str(root/'recordings'))
    db = Database(root/'app.sqlite3')
    db.migrate()
    uid = db.add_user('local', 'admin', 'Admin', 'admin')
    clock = [1797148800.0]
    first = int(clock[0]+620)
    workload = []
    for label in ('A', 'B'):
        camera = db.add_camera(uid, label, '127.0.0.1', 554, 2020, 'stream1', 'user', 'password')
        data = camera_data_dir(settings, db.camera_by_id(camera))
        ctx = CameraContext(label, '127.0.0.1', data_dir=data, pre=2, post=2, segment=2,
                            storage=LocalStorage(Path(settings.local_root)/data.parent.name/data.name, 'Tapo'))
        ctx.ensure_dirs()
        for offset in range(0, 60, 10):
            actual = first + offset
            for at in (actual-2, actual, actual+2):
                name = datetime.fromtimestamp(at, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
                shutil.copyfile(sample, ctx.buffer_dir/name)
            assert save_clip(ctx, Event(actual, actual+4))
            for index in range(5):
                workload.append((camera, ctx, actual+index*.25, True))
            workload.append((camera, ctx, actual+2, False))
        assert save_pending(ctx)
    archived = sorted(Path(settings.local_root).glob('*/*/*/*.mp4'))
    before = [hashlib.sha256(path.read_bytes()).digest() for path in archived]
    assert len(before) == 12

    monitor = MeteredIntegrity({'db': db, 'settings': settings}, lambda: clock[0])
    db._conn.set_trace_callback(monitor.trace)
    monitor.set_enabled(enabled)
    monitor.start()
    assert monitor.enabled == monitor.ready == enabled
    assert (monitor.epoch is not None) == enabled
    assert not db._one('SELECT 1 FROM detection_events')

    def idle():
        for _ in range(10):
            clock[0] += 60
            monitor.tick()

    def load():
        overhead = []
        for index, (camera, ctx, at, value) in enumerate(sorted(workload, key=lambda item: item[2])):
            start = time.perf_counter_ns()
            monitor.submit(camera, ctx, at, (('ismotion', value, '', 'changed'),))
            overhead.append((time.perf_counter_ns()-start)/1000)
            if (index+1) % 12 == 0:
                monitor.drain()
        monitor.drain()
        clock[0] = first+360
        monitor.tick()
        return overhead

    stats = dict(idle=measure(monitor, idle), repeated_motion=measure(monitor, load))
    report = monitor.report(0, 1, 0, False)
    assert report['episodes']['covered'] == (12 if enabled else 0), report['episodes']
    assert report['points']['covered'] == (60 if enabled else 0), report['points']
    assert before == [hashlib.sha256(path.read_bytes()).digest() for path in archived]
    stats.update(archived_clips=len(archived), covered_episodes=report['episodes']['covered'],
                 stored_notifications=db._one('SELECT count(*) AS n FROM detection_events')['n'])
    stats['covered_points'] = report['points']['covered']
    assert stats['stored_notifications'] == (72 if enabled else 0)
    if not enabled:
        assert not any(stats[phase]['write_statements'] for phase in ('idle', 'repeated_motion'))
    db.close()
    return stats


if __name__ == '__main__':
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        _, samples = recording_segments(root/'fixture', duration=2)
        enabled = run(root/'enabled', samples[0], True)
        disabled = run(root/'disabled', samples[0], False)
        print(json.dumps(dict(enabled=enabled, disabled=disabled), indent=2))
