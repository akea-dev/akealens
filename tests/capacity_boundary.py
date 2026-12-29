"""Reproduce one Pi capacity comparison inside a disposable, offline test image.

This is an integration test entry point. It changes process-local test scheduling
and collects timings. Never run inside the application process or mount data.
See docs/PI4-CAPACITY.md for the container and interpretation.
"""
import argparse
import contextlib
import functools
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from unittest.mock import patch

import akealens_motion as motion
from akealens import capacity_worker as worker
from akealens.capacity import BUILD
from akealens_storage.local import LocalStorage
from durable_files import write_json
from recorder import finalization


def sustained(plan):
    """Keep a single window per source open through three 20 s rotations."""
    def windows(count, config, full):
        warm, live, _, _ = plan(count, config, full)
        end = warm + 68
        events = [(warm + .25 * i, i, True) for i in range(count)]
        events.extend((end, i, False) for i in range(count))
        return warm, live, end + config['segment'] + config['reference']['post'] + 10, sorted(events)
    return windows


def timed(original, events, start):
    @functools.wraps(original)
    def record(*args, **kwargs):
        at = time.monotonic()
        state = 'ok'
        try:
            return original(*args, **kwargs)
        except Exception as exc:
            state = type(exc).__name__
            raise
        finally:
            now = time.monotonic()
            events.append((original.__name__, round(now - start, 4), round(now - at, 5), state))
    return record


def observe(original, events):
    def stage(*args):
        result = original(*args)
        print(json.dumps(dict(stage=result, timings=events)), flush=True)
        events.clear()
        if result['simulated']:
            # Worker measurements have ended. Decode every closed archive
            # before execute() removes the temporary cameras and their media.
            decoded = 0
            for camera in args[6]:
                for clip in camera.clips():
                    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(clip),
                                    '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'],
                                   stdout=subprocess.DEVNULL, timeout=90, check=True)
                    decoded += 1
            expected = sum(row['archives'] for row in result['recording'])
            print(json.dumps(dict(decoded=decoded, expected=expected)), flush=True)
            if decoded != expected:
                raise RuntimeError('unexpected media count')
        if not result['complete']:
            # Stop at the original safety or quality decision. A subsequent
            # refinement would have a different background and thermal state.
            raise InterruptedError
        return result
    return stage


def run(mode, count, variant):
    if set(os.listdir('/sys/class/net')) != {'lo'} or not os.path.ismount('/ram'):
        raise SystemExit('Requires an isolated network and the disposable /ram mount')
    triggered = mode == 'motion'
    if (variant == 'sustained' and not triggered) or (variant == 'offset' and triggered):
        raise SystemExit('sustained requires motion, offset requires continuous')
    with contextlib.ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for child in ('source', 'archive'):
            (root / child).mkdir()
        ram = stack.enter_context(tempfile.TemporaryDirectory(dir='/ram'))
        result = root / 'result.json'
        write_json(result, dict(schema=1, build=BUILD, status='running', started=time.time(),
                                profile='full', quality='2k', stages=[], real=0))
        cfg = dict(result=str(result), source=str(root / 'source'), archive=str(root / 'archive'),
                   ram=ram, ram_enabled=True, ram_mib=250, probe_web=False, parent=os.getppid(),
                   rotation=20 if triggered else 300, segment=4 if triggered else 10,
                   reference=dict(mode='IsMotion' if triggered else 'Continuous',
                                  pre=3 if triggered else 0, post=4 if triggered else 0, audio='native'),
                   reserve=1.75, disk_min_free_gb=1, deadline=time.monotonic() + 550,
                   fixture='/app/benchmark-fixture-2k.mp4', go2rtc='/usr/local/bin/go2rtc',
                   width=2560, height=1440, bitrate=4.0, integrity=True,
                   finalization_dir=finalization.directory())
        stack.enter_context(patch.dict(worker.PROFILES, full=(*worker.PROFILES['full'][:2], count)))
        if variant == 'sustained':
            stack.enter_context(patch.object(worker, 'motion_plan', sustained(worker.motion_plan)))
        elif variant == 'offset':
            stack.enter_context(patch.object(worker, 'launch_interval', lambda target, cores: 2.5))
        elif variant == 'serial':
            # Only change admission to finalization.slot(), never the metrics
            # module or the available CPU quota. One slot on a four-core Pi.
            stack.enter_context(patch.object(finalization, 'cpu_capacity', lambda _: 2))
        events = []
        start = time.monotonic()
        for obj, name in ((motion, 'save_clip'), (motion, '_save_clip'), (motion, 'validate_and_publish'),
                          (motion, 'write_json'), (LocalStorage, 'put')):
            if hasattr(obj, name):
                stack.enter_context(patch.object(obj, name, timed(getattr(obj, name), events, start)))
        stack.enter_context(patch.object(worker, 'run_stage', observe(worker.run_stage, events)))
        return worker.execute(cfg)['status'] == 'completed'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['motion', 'continuous'])
    parser.add_argument('count', type=int, choices=range(1, 5))
    parser.add_argument('--variant', choices=['normal', 'sustained', 'offset', 'serial'], default='normal')
    args = parser.parse_args()
    raise SystemExit(0 if run(args.mode, args.count, args.variant) else 1)
