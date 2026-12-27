"""Run once per checkout, sharing an empty fixture directory across the two runs."""
import dataclasses
import hashlib
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from akealens_motion import Event, save_clip, save_pending, segments
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from recording_buffer import MemoryBudget, SegmentSpool
from recording_fixture import recording_segments
from timeline_metadata import read_metadata


def compare(parts, continuous, ram):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        ctx = CameraContext('test', 'localhost', data_dir=root, segment=2, pre=4, post=3,
                            storage=LocalStorage(root / 'archive', 'Tapo'))
        ctx.ensure_dirs()
        budget = MemoryBudget(SimpleNamespace(ram_buffer_enabled=ram, ram_buffer_mib=2),
                              root / 'ram', lambda _: ram, memory=lambda: (2**30, 2**30))
        spool = SegmentSpool(ctx, budget)
        ctx = dataclasses.replace(ctx, segment_spool=spool)
        start = 1700000000
        for i in (0, 1, 2, 4, 5, 6, 3):
            name = datetime.fromtimestamp(start + 2 * i, timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            spool.receive(name, [parts[i].read_bytes()])
            for _ in range(3):
                spool.persist([path for _, path in segments(ctx)])
        trigger = start if continuous else start + 6
        markers = [[start + 6, start + 9, 'motion']] if continuous else None
        event = Event(trigger, start + 12, episode_id='1'*32, episode_start=trigger,
                      final=True, pre=0 if continuous else 4, nominal=2, detections=markers)
        assert save_clip(ctx, event) and save_pending(ctx)
        clip, = (root / 'archive').rglob('*.mp4')
        metadata = read_metadata(clip)
        assert metadata['segments'] and not metadata.get('gaps')
        print(json.dumps([continuous, ram, hashlib.sha256(clip.read_bytes()).hexdigest(),
                          metadata], sort_keys=True))
        spool.close()


if __name__ == '__main__':
    folder = Path(sys.argv[1])
    files = sorted(folder.glob('segment-*.mp4'))
    if not files:
        _, files = recording_segments(folder, duration=14, audio=True)
    for mode in (False, True):
        for use_ram in (False, True):
            compare(files, mode, use_ram)
