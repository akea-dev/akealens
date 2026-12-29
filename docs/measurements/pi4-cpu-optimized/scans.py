"""Run in either image. Print files, case, calls, directory scans and ms CPU per call."""
import dataclasses
import datetime
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, '/app')
from akealens_motion import Event, event_segments, segments
from camera_context import CameraContext
from recording_buffer import MemoryBudget, SegmentSpool

counter = 0


def audit(event, args):
    global counter
    if event == 'os.scandir':
        counter += 1


sys.addaudithook(audit)
for n in [5, 32, 300]:
    with tempfile.TemporaryDirectory() as tmp:
        ctx = CameraContext(name='bench', host='localhost', data_dir=Path(tmp),
                            pre=10, post=45, segment=10)
        ctx.ensure_dirs()
        budget = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True), path=Path(tmp) / 'ram')
        spool = SegmentSpool(ctx, budget)
        ctx = dataclasses.replace(ctx, segment_spool=spool)
        for i in range(n):
            date = datetime.datetime.fromtimestamp(1700000000 + 10 * i, datetime.timezone.utc)
            (ctx.buffer_dir / date.strftime('%Y%m%d_%H%M%SZ.mp4')).write_bytes(b'closed')
        ev = Event(1700000010, 1700000000 + 10 * n)
        spool.persist([p for _, p in segments(ctx)])
        for case, repeats in [('quiet', 40), ('notifications', 120)]:
            counter = 0
            start = time.process_time()
            for i in range(repeats):
                if case == 'notifications':
                    ev.end += .1
                selected = event_segments(ctx, ev, available=segments(ctx))
                assert len(selected) == n
                spool.persist([p for _, p in selected])
            print(n, case, repeats, counter, round(1000 * (time.process_time()-start) / repeats, 5), flush=True)
        spool.close()
