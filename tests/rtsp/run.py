"""Opt-in RTSP tests. Requires FFmpeg and system Python with GStreamer GI."""
import argparse
from unittest.mock import patch
from contextlib import ExitStack
from dataclasses import replace
import json
import os
import resource
import threading
from pathlib import Path
import queue
import select
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'source'))
import akealens_recorder
from camera_context import CameraContext
from camera_worker import CameraWorker
from recording_buffer import MemoryBudget, SegmentReceiver, SegmentSpool
from akealens_storage.local import LocalStorage
from akealens_motion import save_pending
from timeline_metadata import read_metadata


def stop_camera(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    proc.stdout.close()


def camera(stack, port):
    proc = subprocess.Popen(['/usr/bin/python3', Path(__file__).with_name('camera.py'), str(port)],
                            stdout=subprocess.PIPE, text=True)
    stack.callback(stop_camera, proc)
    if not select.select([proc.stdout], [], [], 10)[0]:
        raise TimeoutError('RTSP startup')
    bound = proc.stdout.readline().strip()
    if not bound.isdecimal() or not int(bound):
        raise RuntimeError('RTSP server unavailable')
    return proc, int(bound)


def wait_for(check, seconds, stage):
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            raise TimeoutError(stage)
        time.sleep(.2)


def check_video_dts(path):
    packets = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'packet=dts', '-of', 'json', path], timeout=20))['packets']
    stamps = [p.get('dts') for p in packets]
    if (not stamps or any(not isinstance(t, int) for t in stamps)
            or any(b <= a for a, b in zip(stamps, stamps[1:]))):
        raise ValueError('missing or non-increasing video DTS')
    return stamps


def decode(path, *, silent=False):
    streams = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-count_frames', '-show_entries',
        'stream=codec_name,nb_read_frames', '-of', 'json', path], timeout=20))['streams']
    audio = 'pcm_alaw' if path.suffix == '.mov' else 'aac'
    expected = {'h264'} if silent else {'h264', audio}
    if expected != {s['codec_name'] for s in streams if int(s['nb_read_frames']) > 0}:
        raise ValueError('missing video or audio')
    check_video_dts(path)
    # Preserve variable cadence instead of rounding the null output to whole frames.
    result = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', path,
                             '-fps_mode:v', 'passthrough', '-enc_time_base:v', '1:90000',
                             '-f', 'null', '-'], check=True, timeout=25, stderr=subprocess.PIPE)
    if result.stderr:
        raise ValueError(result.stderr.decode(errors='replace'))


def check_capture(scenario, starts, drain):
    expected = 2 if scenario in ('during', 'between') else 1
    if starts != expected:
        raise AssertionError(f'{starts} recorder launches, expected {expected}')
    if not drain.durable or drain.budget.remaining() <= 0:
        raise AssertionError('missing durable checkpoint or stop deadline exceeded')


def watch(stack, spool, root, enabled):
    from akealens.db import Database
    from akealens.integrity import RecordingIntegrity
    from akealens.stream_diagnostics import Stream, collect
    db = Database(root / 'lab.db')
    db.migrate()
    cid = db.add_camera(1, 'Lab', '127.0.0.1', 554, 2020, 'stream1', '', '')
    monitor = RecordingIntegrity({'db': db})
    monitor.enabled = enabled
    spool.diagnostics = monitor.streams[cid] = Stream(monitor, cid, 2)
    wake, stop = threading.Event(), threading.Event()
    monitor.wake = wake.set

    def observe():
        while not stop.is_set():
            wake.wait(1)
            wake.clear()
            if monitor.enabled:
                collect(monitor)

    thread = threading.Thread(target=observe, daemon=True)
    thread.start()
    stack.callback(thread.join, 3)
    stack.callback(wake.set)
    stack.callback(stop.set)
    return monitor


def run(stack, scenario, port, diagnostics=False, extended=False, recorder_copy=False,
        full_rotation=False, native_audio=False):
    root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    cam, port = camera(stack, port)
    ram = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/dev/shm')))
    budget = MemoryBudget(SimpleNamespace(ram_buffer_enabled=True, ram_buffer_mib=32), ram, lambda _: True)
    storage = LocalStorage(root / 'archive' / 'camera-1', 'Tapo')
    ctx = CameraContext('Lab', '127.0.0.1', port=port, data_dir=root, segment=2,
                        pre=3, post=2, rotation_default=(120 if full_rotation else 10) if scenario == 'rotate' else None,
                        storage=storage, recorder_copy=recorder_copy, native_audio=native_audio)
    if scenario == 'hot':
        from akealens.runtime_settings import RuntimeSettings
        # Exercise a real change and reset even when the factory reserve is 2 GiB.
        live = RuntimeSettings(SimpleNamespace(data_dir=root), {"DISK_MIN_FREE_GB": "1"})
        live.save(dict(buffer_segment_seconds=2,motion_pre_seconds=3,motion_post_seconds=2))
        ctx = replace(ctx, rotation_settings=live.snapshot, policy_slot=[ctx])
        assert ctx.reserve_bytes() == 1024**3
    ctx.ensure_dirs()
    spool = SegmentSpool(ctx, budget)
    stack.callback(spool.close)
    receiver = SegmentReceiver()
    stack.callback(receiver.close)
    ctx = replace(ctx, segment_spool=spool, segment_url=receiver.register(spool))
    events = queue.Queue()
    from akealens.timeline import Indexer, current_key
    indexed = set()
    indexer = Indexer(threading.RLock(), on_validation=indexed.add)
    monitor = watch(stack, spool, root, diagnostics)
    usage = resource.getrusage(resource.RUSAGE_SELF)
    worker = CameraWorker(ctx, lambda *_: None)
    if diagnostics:
        from akealens.recorder_incidents import Incidents
        evidence = Incidents(dict(settings=SimpleNamespace(data_dir=root, disk_min_free_gb=1, rec_enabled=True),
                                  ping_history=SimpleNamespace(enabled=False),
                                  health=SimpleNamespace(current={})))
        spool.diagnostics.incidents = evidence
        if extended:
            evidence.mode = time.time()+3600, ()
        supervisor = SimpleNamespace(running={1: {'worker': worker}}, _stop=threading.Event())
        evidence.start(supervisor)
        stack.callback(supervisor._stop.set)
    launches = stack.enter_context(patch.object(
        akealens_recorder, 'ffmpeg_cmd', wraps=akealens_recorder.ffmpeg_cmd))
    worker.start(events, archive_interval=1)
    stack.callback(lambda: worker.stop() if worker.alive else None)

    def clips():
        return sorted(path for path in storage.root.rglob('*.m??') if path.suffix in ('.mov', '.mp4'))

    def interrupt():
        stop_camera(cam)
        time.sleep(5)
        count = spool.completed
        if switch_audio:
            with patch.dict(os.environ, RTSP_TEST_AAC='1'):
                camera(stack, port)
        else:
            camera(stack, port)
        wait_for(lambda: spool.completed >= count + 5, 70, 'reconnect')
        wait_for(lambda: spool.audio.snapshot()['format'] == ('aac' if switch_audio else expected_audio),
                 8, 'audio after reconnect')

    wait_for(lambda: spool.completed >= 4, 35, 'initial segments')
    silent = os.getenv('RTSP_TEST_SILENT') == '1'
    switch_audio = scenario == 'between' and native_audio and os.getenv('RTSP_TEST_RECONNECT_AAC') == '1'
    expected_audio = 'missing' if silent else 'native' if native_audio and os.getenv('RTSP_TEST_AAC') != '1' else 'aac'
    wait_for(lambda: spool.audio.snapshot()['format'] == expected_audio, 8, 'verified audio packets')
    wait_for(lambda: worker.video_at is not None, 8, 'video-specific progress')
    if full_rotation and diagnostics:
        # The startup events age out of the 120 s prehistory before shutdown.
        evidence.emit(1, 'snapshot', 'startup')
    expected = 2 if scenario == 'between' else 1
    for number in range(expected):
        if number:
            interrupt()
        events.put((time.time(), 'IsMotion', True))
        if scenario == 'hot':
            wait_for(lambda: worker.motion_state=='active', 5, 'active motion')
            seq = spool.completed
            live.save(dict(motion_post_seconds=60, motion_pre_seconds=0, motion_events='IsPeople',
                           motion_state_timeout=45, motion_sync_enabled=False, disk_min_free_gb=2))
            assert ctx.reserve_bytes()==2*1024**3 and ctx.policy_slot[0].post==2
            wait_for(lambda: spool.completed >= seq+2, 15, 'hot continuity')
            assert launches.call_count == 1 and worker.alive
            live.reset(['disk_min_free_gb'])
        until = time.monotonic() + ((132 if full_rotation else 24) if scenario == 'rotate' else 5)
        while time.monotonic() < until:
            for path in set(clips()) - indexed:
                indexer.process(root / 'index.db', path, current_key(path), None)
            time.sleep(.2)
        if scenario == 'during':
            interrupt()
        ended = time.monotonic()
        events.put((time.time(), 'IsMotion', False))
        wait_for(lambda: sum(bool((read_metadata(p) or {}).get('final')) for p in clips()) > number,
                 50, 'publication')
    if scenario=='hot':
        wait_for(lambda: ctx.policy_slot[0].post==60, 4, 'new idle policy')
        assert ctx.reserve_bytes()==1024**3
    latency = time.monotonic()-ended
    worker.stop()
    check_capture(scenario, launches.call_count, worker.drain)
    before = clips()
    suffixes = {'.mov'} if expected_audio == 'native' else {'.mp4'}
    if switch_audio:
        suffixes.add('.mp4')
    if {p.suffix for p in before} != suffixes:
        raise AssertionError(f'expected {suffixes} output')
    save_pending(ctx)
    if worker.alive or clips() != before:
        raise AssertionError('incomplete stop or duplicate publication')
    parts = sorted((read_metadata(p) for p in before), key=lambda item: item['part'])
    if any(part.get('clock') not in ('receive', 'rtp') for part in parts):
        raise AssertionError('missing FFmpeg segment clock')
    if len({part['episode_id'] for part in parts}) != expected:
        raise AssertionError('unexpected episode count')
    if scenario == 'rotate':
        if full_rotation:
            durations = [sum(length for _,length in part['segments']) for part in parts]
            print(json.dumps(dict(part_seconds=durations)))
            assert len(parts)==2 and 120 <= durations[0] < 132 and not any(p.get('gaps') for p in parts)
        if (len(parts) < 2 or [p['part'] for p in parts] != list(range(len(parts)))
                or [p['final'] for p in parts] != [False] * (len(parts)-1) + [True]):
            raise AssertionError('invalid rotation')
    elif len(parts) != expected:
        raise AssertionError('unexpected clip count')
    gaps = [round(b-a, 3) for part in parts for a, b in part.get('gaps', [])]
    if scenario == 'hot':
        assert not gaps and launches.call_count==1
    if scenario == 'during' and not gaps:
        raise AssertionError('missing gap evidence')
    for path in before:
        if path not in indexed:
            indexer.process(root / 'index.db', path, current_key(path), None)
        if path not in indexed:
            raise AssertionError('indexing failed')
        decode(path, silent=silent)
    stats = resource.getrusage(resource.RUSAGE_SELF)
    print(json.dumps(dict(cpu=round(stats.ru_utime+stats.ru_stime-usage.ru_utime-usage.ru_stime, 3), rss_kib=stats.ru_maxrss,
                          blocks=stats.ru_oublock-usage.ru_oublock, latency=round(latency, 3))))
    if diagnostics:
        evidence.emit(1, 'snapshot', 'shutdown')
        wait_for(lambda: any(any(event[3] == 'snapshot' and 'shutdown' in event[4] for event in item['events'])
                             for item in evidence.reports(True)), 15, 'incident checkpoint')
        observed = {event[3] for item in evidence.reports(True) for event in item['events']}
        assert {'sample', 'launch', 'first_frame', 'first_segment'} <= observed, observed
        if extended:
            assert {'write_latency', 'video'} <= observed, observed
        if scenario in ('during', 'between'):
            assert {'exit', 'backoff', 'waited'} <= observed, observed
        assert not evidence.errors, evidence.errors
        stream = spool.diagnostics
        wait_for(lambda: not stream.queue, 5, 'diagnostic queue')
        stages = {r['stage'] for r in monitor.db._all('SELECT stage FROM stream_observations')}
        stages.update(r[1] for r in stream.events)
        print(json.dumps(dict(stream.summary(), stages=sorted(stages))))
        if not stream.samples or not stream.output or stream.output != stream.selected:
            raise AssertionError('source and clip sample counts unverified')
        if scenario in ('during', 'between') and 'restart' not in stages:
            raise AssertionError('missing recorder restart')
    print(json.dumps(dict(scenario=scenario, clips=len(parts), segments=spool.completed,
                          launches=launches.call_count, gaps=gaps)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenario', choices=['normal', 'between', 'during', 'rotate', 'hot'])
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--diagnostics', action='store_true')
    parser.add_argument('--recorder-copy', action='store_true')
    parser.add_argument('--native-audio', action='store_true', help='Expect PCMA in MOV or AAC fallback for RTSP_TEST_AAC=1')
    parser.add_argument('--extended', action='store_true')
    parser.add_argument('--full-rotation', action='store_true', help='Hold motion for 132 s across a 120 s rotation')
    args = parser.parse_args()
    if args.full_rotation and args.scenario != 'rotate':
        parser.error('--full-rotation requires rotate')
    with ExitStack() as stack:
        run(stack, args.scenario, args.port, args.diagnostics or args.extended, args.extended,
            args.recorder_copy, args.full_rotation, args.native_audio)
