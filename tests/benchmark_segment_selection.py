"""Isolated Linux recorder backlog comparison. Use PYTHONPATH=source.

Exercise the real controller, disk directory and persistence checks while
assemblies are waiting for retry. Fake time and placeholder files measure
coordination only. Run media and capacity tests separately.
"""
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import resource
import statistics
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from akealens_motion import controller
from camera_context import CameraContext
from recorder.journal import Event, event_id, snapshot
from recording_buffer import MemoryBudget, SegmentSpool


START = 1_700_000_000
TICKS = 100


def writes():
    return next(int(row.split()[1]) for row in Path('/proc/self/io').read_text().splitlines()
                if row.startswith('wchar:'))


def measure(root, count, span):
    ctx = CameraContext('benchmark', 'camera.invalid', data_dir=root / 'data', pre=0, segment=2)
    ctx.ensure_dirs()
    spool = SegmentSpool(ctx, MemoryBudget(SimpleNamespace(ram_buffer_enabled=False),
                                           path=root / 'ram', mounted=lambda _: False))
    ctx = replace(ctx, segment_spool=spool)
    for i in range(count * span):
        name = datetime.fromtimestamp(START + 2*i, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
        (ctx.buffer_dir / name).write_bytes(b'placeholder')
    now = START + 2*span*count + 120
    pending = []
    for index in range(count):
        start = START + 2*span*index
        pending.append(Event(start, start + 2*span, episode_id=f'{index:032x}',
                             episode_start=start, pre=0, nominal=2, final=True))
    journal = ctx.data_dir / 'motion-journal.json'
    journal.write_text(json.dumps(snapshot(None, pending, [],
                                           {event_id(c): (1, now + 25) for c in pending})))
    saved = json.loads(journal.read_text())

    def cycle():
        stop = threading.Event()
        ticks = 0

        def get(timeout):
            nonlocal ticks
            ticks += 1
            if ticks == TICKS:
                stop.set()
            raise queue.Empty

        written, wall, cpu = writes(), time.perf_counter(), time.process_time()
        controller(ctx, SimpleNamespace(get=get), stop)
        cpu, wall, written = time.process_time() - cpu, time.perf_counter() - wall, writes() - written
        assert json.loads(journal.read_text()) == saved
        assert spool.pending == spool.failures == 0
        assert spool.persisted == len(spool.durable) == count * span
        assert len(list(ctx.buffer_dir.glob('*.mp4'))) == count * span
        return cpu * 1000, wall * 1000, written

    try:
        with patch('time.time', lambda: now):
            cycle()  # include initial syncs and cache warmup only in this discarded run
            samples = [cycle() for _ in range(7)]
    finally:
        spool.directory.close()
    cpu, wall, written = map(statistics.median, zip(*samples))
    return dict(pending=count, segments=count * span, ticks=TICKS, cpu_ms=round(cpu, 3),
                wall_ms=round(wall, 3), logical_write_bytes=written,
                process_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == '__main__':
    for count, span in ((1, 6), (16, 15), (40, 30)):
        with tempfile.TemporaryDirectory() as directory:
            print(json.dumps(measure(Path(directory), count, span)), flush=True)
