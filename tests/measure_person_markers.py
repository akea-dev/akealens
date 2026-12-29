"""Measure only motion journal work with real fsync and accelerated local receipts.

From the source tree under test, use PYTHONPATH=source python /path/to/this/script.
No device, real camera stream or installation data is required.
"""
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

import akealens_motion as motion
from camera_context import CameraContext
from event_receipt import Receipt


def process_writes():
    stats = dict(line.split(': ') for line in Path('/proc/self/io').read_text().splitlines())
    return int(stats['write_bytes'])


def run(kind):
    with tempfile.TemporaryDirectory() as tmp:
        ctx = CameraContext('isolated', 'camera.invalid', data_dir=Path(tmp), pre=2, post=2,
                            motion_events=frozenset({'ismotion'}), motion_state_timeout=60,
                            segment=2, rotation_default=600)
        ctx.ensure_dirs()
        items, states = queue.Queue(), {}
        start = 1800000000
        for i in range(600):
            signals = [('ismotion', i < 598)] if kind != 'idle' else []
            if kind != 'motion':
                person = i % 2 == 0 if kind == 'storm' else i % 60 < 18
                signals.append(('ispeople', person))
            motion.deliver_detection(ctx, Receipt(start + i/2, 1000 + i/2),
                                     [(name, state, '', 'changed') for name, state in signals],
                                     items, states, lambda *_: None)
        stop = threading.Event()

        def get(timeout):
            try:
                return items.get_nowait()
            except queue.Empty:
                stop.set()
                raise

        sizes = []
        count = items.qsize()
        persist = motion.write_json

        def save(path, payload):
            persist(path, payload)
            sizes.append(path.stat().st_size)

        # Finish past post-roll but before assembly is eligible.
        with patch.object(motion, 'write_json', save), patch.object(
                Receipt, 'now', return_value=Receipt(start+302, 1302)):
            written = process_writes()
            begin = time.perf_counter()
            cpu = time.process_time()
            motion.controller(ctx, SimpleNamespace(get=get), stop)
            cpu = (time.process_time()-cpu)*1000
            elapsed = (time.perf_counter()-begin)*1000
            written = process_writes()-written
        data = json.loads((Path(tmp) / 'motion-journal.json').read_bytes())
        assert len(data['pending']) == (0 if kind == 'idle' else 1)
        markers = sum(len(entry.get('people', [])) for entry in data.get('recording_evidence', {}).values())
        return dict(receipts=count, markers=markers, ms=elapsed, cpu_ms=cpu,
                    rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    journal_writes=len(sizes), payload_bytes=sum(sizes), proc_write_bytes=written, peak=max(sizes))


if __name__ == '__main__':
    for kind in ('idle', 'motion', 'classified', 'storm'):
        samples = [run(kind) for _ in range(3)]
        print(kind, {key: round(statistics.median(row[key] for row in samples), 2) for key in samples[0]})
