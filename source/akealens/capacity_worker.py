"""Isolated real-time RTSP and recording workloads for the capacity sampler."""
from contextlib import suppress
import dataclasses
import json
import logging
import math
import os
from pathlib import Path
import queue
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from akealens_motion import controller, pending_recordings, save_pending
from akealens_storage.base import VIDEO_SUFFIXES
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from recorder.rotation import RotationSchedule
from camera_worker import CameraWorker
from coverage_map import TICK
from durable_files import write_json
from mp4_coverage import GAP_TOLERANCE
from recording_buffer import MemoryBudget, SegmentReceiver, SegmentSpool, MIB, is_tmpfs
from recording_stop import StopBudget
from timeline_metadata import read_metadata

from .capacity import CAPACITY_REASONS, PROFILES, finish, results
from .capacity_metrics import (CPU_REASONS, CPU_THRESHOLDS, SYNTHETIC_CPU_THRESHOLDS, Metrics, bottlenecks,
                               emergency, recovery_healthy, summarize, warnings)
from .export_core import ExportError, compatible_mp4, concat_files, conversion_slot
from .integrity import measure
from .stream_diagnostics import Stream, collect


log = logging.getLogger('akealens.benchmark.worker')
STOP = threading.Event()
SAMPLE_SECONDS = 2
MAX_SAMPLE_SECONDS = SAMPLE_SECONDS + 1
CPU_LIMIT_SECONDS = 3 * SAMPLE_SECONDS
DRAIN_SECONDS = 35


def wait(seconds, parent):
    if STOP.wait(max(0, seconds)) or os.getppid() != parent:
        raise InterruptedError('benchmark stopped')


def rtsp_server(config, source, parent):
    # go2rtc opens only an ephemeral loopback RTSP listener. No HTTP API or WebRTC listener.
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    # One shared producer per input type. A Tapo-like 8 kHz A-law source
    # exercises either AAC encoding or the recorder's real native path.
    command = ('exec:ffmpeg -nostdin -hide_banner -loglevel error -re -stream_loop -1 -i '
               + shlex.quote(config['fixture']) + ' -map 0:v:0 -c:v copy ')
    output = ' -rtsp_transport tcp -f rtsp {output}'
    streams = {'bench': command + '-map 0:a:0 -c:a pcm_alaw -ar 8000 -ac 1' + output,
               'silent': command + '-an' + output}
    server_config = source / 'rtsp.json'
    write_json(server_config, dict(api={'listen': ''}, webrtc={'listen': ''},
                                   rtsp={'listen': f'127.0.0.1:{port}'},
                                   streams=streams, log={'level': 'warn'}))
    proc = subprocess.Popen([config['go2rtc'], '-config', str(server_config)], cwd=source)
    try:
        for _ in range(30):
            if proc.poll() is not None:
                raise RuntimeError('virtual RTSP service exited')
            with suppress(OSError):
                with socket.create_connection(('127.0.0.1', port), timeout=.15):
                    return proc, port
            wait(.15, parent)
        raise RuntimeError('virtual RTSP service did not start')
    except BaseException:
        proc.terminate()
        raise


def scenarios(config, full):
    """Repeat a stable mix, interleaving modes and audio paths even at low loads."""
    profiles = config.get('cameras') or [config['reference']]
    # Preserve the configured rotation up to a practical test length.
    # Continuous streams must publish twice within a bounded stage.
    cap = config['segment'] * (10 if full else 5)
    rotation = config['rotation']
    groups = {}
    for item in profiles:
        key = (item['mode'], item['audio'])
        seconds = min(rotation, cap) if item['mode'] == 'Continuous' else rotation
        groups.setdefault(key, []).append(dict(item, rotation=seconds))
    ordered = sorted(groups.values(), key=len, reverse=True)
    return [group[i] for i in range(len(ordered[0])) for group in ordered if i < len(group)]


class VirtualCamera:
    def __init__(self, number, port, config, source, archive, receiver, budget):
        self.receiver = receiver
        self.motion = queue.Queue()
        self.windows = []
        self.finisher = None
        self.drained = False
        self.replayed = False
        self.uploads = 0
        self.errors = 0
        name = f'virtual-{number:02d}'
        profiles = config.get('profiles') or scenarios(config, full=True)
        self.profile = profile = profiles[(number - 1) % len(profiles)]
        stream = 'silent' if profile['audio'] == 'missing' else 'bench'
        ctx = CameraContext(name, '127.0.0.1', port=port, stream=stream, data_dir=source / name,
                            pre=profile['pre'], post=profile['post'], rotation_default=profile['rotation'],
                            finalization_dir=config.get("finalization_dir"),
                            rotation_schedule=config.setdefault("rotation_schedule", RotationSchedule()),
                            archive_lock=config.setdefault('archive_lock', threading.RLock()),
                            native_audio=profile['audio'] == 'native',
                            motion_events=frozenset([profile['mode'].lower()]),
                            segment=config['segment'], disk_min_free_gb=config['disk_min_free_gb'],
                            playlist_prefix='Capacity', storage=LocalStorage(archive / name, 'Capacity'))
        ctx.ensure_dirs()
        self.spool = SegmentSpool(ctx, budget)
        if config.get('integrity'):
            monitor = config['monitor']
            self.spool.diagnostics = Stream(monitor, number, ctx.segment, self.spool.clocks)
            monitor.streams[number] = self.spool.diagnostics
        ctx = dataclasses.replace(ctx, segment_spool=self.spool, segment_url=receiver.register(self.spool))
        self.worker = CameraWorker(ctx, self.report)
        self.worker.start(motion_events=self.motion)

    def report(self, kind, detail):
        if kind == 'uploaded':
            self.uploads += 1
        elif kind == 'error':
            self.errors += 1
            log.warning('synthetic recorder: %s', detail)

    def trigger(self, active):
        now = time.time()
        if active:
            self.windows.append([now, None])
        else:
            self.windows[-1][1] = now + self.profile['post']
        self.motion.put((now, 'IsMotion', active))
        if self.profile['mode'] in ('IsPeople', 'Continuous'):
            self.motion.put((now, 'IsPeople', active))

    def clips(self, since=None):
        paths = sorted(p for p in self.worker.ctx.storage.root.rglob('*') if p.suffix in VIDEO_SUFFIXES)
        if since is None:
            return paths
        return [path for path in paths
                if (metadata := read_metadata(path)) and
                (metadata['requested_end'] if metadata.get('continuous') else metadata['motion']) >= since]

    def start_drain(self, budget):
        self.worker.drain.request(budget, 'shutdown')
        self.finisher = threading.Thread(target=self._finish, args=(budget,), daemon=True)
        self.finisher.start()

    def _finish(self, budget):
        """Stop ingest, replay durable work and publish every tail before scoring."""
        try:
            self.worker.finish_stop()
            if self.worker.alive or not self.worker.drain.durable:
                return
            ctx = self.worker.ctx
            journal = ctx.data_dir / 'motion-journal.json'

            def outstanding():
                saved = json.loads(journal.read_text())
                return saved['active'] or saved['pending']

            if outstanding():
                # A simultaneous shutdown can leave more tails than assembly
                # slots. Use the recorder's own recovery and acknowledgement
                # path without starting a new continuous interval or producer.
                self.replayed = True
                ctx = dataclasses.replace(ctx, motion_events=frozenset({'ismotion'}), drain=None)
                done, inbox = threading.Event(), queue.Queue()
                replay = threading.Thread(target=controller, args=(ctx, inbox, done, self.report), daemon=True)
                replay.start()
                try:
                    while outstanding() and replay.is_alive() and budget.remaining() and not STOP.wait(.1):
                        if self.errors:
                            return
                finally:
                    done.set()
                    inbox.put((0, None, None))
                    # The outer sampler bounds the daemon and rejects a late
                    # drain. Retain file ownership until this thread exits.
                    replay.join()
                if outstanding():
                    return
            # The archive loop stopped with the producer. Retry lock contention
            # within the same deadline, never discard a queued item to pass.
            while budget.remaining() and not STOP.is_set():
                if save_pending(ctx, self.report):
                    self.drained = not any(pending_recordings(ctx)) and not outstanding()
                    return
                if self.errors or STOP.wait(.25):
                    return
        except Exception:
            self.errors += 1
            log.exception('Synthetic recording drain failed')

    def discard(self):
        self.receiver.unregister(self.spool)
        self.spool.close()
        with self.spool.writer:
            for path in (self.spool.ram_dir, self.spool.ctx.data_dir, self.spool.ctx.storage.root):
                if path.exists():
                    shutil.rmtree(path)
            self.spool.budget.unregister(self.spool.owner)


def coverage(camera, metadata, warm_end):
    # Merged motion episodes and split clips may have a many-to-many relation.
    # Prove every trigger window, plus the actual video coverage with pre-roll.
    if (not metadata or not all(row and row.get('segments') for row in metadata)
            or any(end is None for _, end in camera.windows)):
        return dict(events=len(camera.windows), complete=False)
    requested = [(row['motion'], row['requested_end']) for row in metadata]
    spans = [(at, at + length) for row in metadata for at, length in row['segments']]
    if camera.worker.ctx.continuous:
        windows = targets = [(warm_end, camera.worker.drain.cutoff)]
    else:
        windows = camera.windows
        targets = [(start - camera.profile['pre'], end) for start, end in windows]
    accepted = all(not measure(a, b, requested, TICK)[1] for a, b in windows)
    targets, _ = measure(-math.inf, math.inf, targets)
    seconds = sum(b - a for a, b in targets)
    # Report all residuals, but separate subsecond GOP timing offsets must
    # not combine into a single continuous loss in a longer stage.
    gaps = [b - a for start, end in targets for a, b in measure(start, end, spans, 0)[1]]
    largest = round(max(gaps, default=0), 6)
    return dict(events=len(camera.windows), requested_seconds=round(seconds, 3),
                missing_seconds=round(sum(gaps), 3), max_gap_seconds=round(largest, 3),
                complete=accepted and seconds > 0 and largest < GAP_TOLERANCE)


LIVE_SECONDS = 6
PLAYBACK_SECONDS = 6
EXPORT_SECONDS = 30
MOTION_SECONDS = 4
SETTLE_SAMPLES = 3


def motion_plan(count, config, full):
    """Quiet warm-up, then overlapping activity and aligned clip completions."""
    profiles = config.get('profiles') or scenarios(config, full)
    active = [profiles[i % len(profiles)] for i in range(count)]
    segment = config['segment']
    pre = max(p['pre'] for p in active)
    post = max(p['post'] for p in active)
    warm = max(pre + segment, 2 * segment) + 4
    cohort = min(count, max(2, (count + 2) // 4))
    gap = min(16 if full else 12, post + MOTION_SECONDS + 4)
    events = []
    archive_at = 0
    latest = warm
    for index in range(count):
        wave, offset = divmod(index, cohort)
        latest = warm + wave * gap + offset * .5
        # Each cohort ends together. Equal post-roll values then place
        # pressure on the same segment close and archive cycle.
        stop = warm + wave * gap + MOTION_SECONDS + (cohort - 1) * .5
        events.extend(((latest, index, True), (stop, index, False)))
        item = active[index]
        archive_at = max(archive_at, stop + item['post'] + segment + 10)
        if item['mode'] == 'Continuous':
            archive_at = max(archive_at, 2 * item['rotation'] + 2 * segment + 10)
    if full and count > cohort:
        for index in range(min(cohort, count - cohort)):
            events.extend(((latest, index, True), (stop, index, False)))
            archive_at = max(archive_at, stop + active[index]['post'] + segment + 10)
    # Keep the steady-state evaluation separate from the planned live/burst interval.
    live_at = latest if full else warm
    return warm, live_at, archive_at, sorted(events)


class UserLoad:
    """One short live session, then archive playback and a bounded export."""
    def __init__(self, port, archive, reserve, stream):
        self.port = port
        self.stream = stream
        self.work = archive / 'export'
        self.reserve = reserve
        self.live = self.viewer = self.merger = None
        self.stop = threading.Event()
        self.playback_bytes = 0
        self.export_bytes = 0
        self.error = None

    def start_live(self):
        self.live = subprocess.Popen(['ffmpeg', '-nostdin', '-v', 'error', '-rtsp_transport', 'tcp',
                                      '-timeout', '3000000', '-i', f'rtsp://127.0.0.1:{self.port}/{self.stream}',
                                      '-t', str(LIVE_SECONDS), '-c', 'copy', '-f', 'null', '-'],
                                     stdout=subprocess.DEVNULL)

    def advance(self, clip):
        if self.live is None or self.live.poll() is None:
            return
        if self.live.returncode:
            self.error = 'live'
        elif self.viewer is None and clip is not None:
            self.viewer = threading.Thread(target=self.play, args=(clip,), daemon=True)
            self.viewer.start()
        elif self.viewer is not None and not self.viewer.is_alive() and self.merger is None:
            self.merger = threading.Thread(target=self.export, args=(clip,), daemon=True)
            self.merger.start()

    def cancel(self):
        if STOP.is_set() or self.stop.is_set():
            raise ExportError('benchmark cancelled')

    def play(self, clip):
        preview = self.work / 'preview.mp4'
        try:
            if clip.suffix == '.mov':
                self.work.mkdir(exist_ok=True)
                deadline = time.monotonic() + EXPORT_SECONDS
                with conversion_slot(deadline, self.cancel):
                    compatible_mp4(clip, preview, round(self.reserve * 1024**3), deadline, self.cancel)
                clip = preview
            ending = time.monotonic() + PLAYBACK_SECONDS
            with clip.open('rb') as stream:
                while time.monotonic() < ending and not self.stop.is_set():
                    data = stream.read(64 * 1024)
                    if not data:
                        break
                    self.playback_bytes += len(data)
                    self.stop.wait(len(data) / (320 * 1024))
        except Exception as err:
            self.error = type(err).__name__
        finally:
            preview.unlink(missing_ok=True)

    def export(self, clip):
        try:
            self.work.mkdir(exist_ok=True)
            copies = min(6, max(1, (96 * MIB) // clip.stat().st_size))
            concat_files([clip] * copies, self.work, round(self.reserve * 1024**3), timeout=EXPORT_SECONDS,
                         check_cancelled=self.cancel)
            self.export_bytes = (self.work / 'day.mp4').stat().st_size
        except Exception as err:
            log.exception('synthetic export failed')
            self.error = type(err).__name__
        finally:
            (self.work / 'day.mp4').unlink(missing_ok=True)

    @property
    def done(self):
        return self.merger is not None and not self.merger.is_alive() and self.export_bytes > 0

    def close(self):
        self.stop.set()
        if self.live is not None and self.live.poll() is None:
            self.live.terminate()
            try:
                self.live.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.live.kill()
                self.live.wait()
        for thread in (self.viewer, self.merger):
            if thread is not None:
                thread.join(2)
        return not any(thread is not None and thread.is_alive() for thread in (self.viewer, self.merger))


def footprint(paths):
    seen = set()
    size = 0
    for path in paths:
        for item in path.rglob('*'):
            with suppress(FileNotFoundError):
                info = item.stat()
                key = (info.st_dev, info.st_ino)
                if key not in seen:
                    size += info.st_blocks * 512
                    seen.add(key)
    return size


class WorkspaceBudget:
    """Bound temporary disk use separately on each recorder/archive volume."""
    def __init__(self, config):
        self.reserve = int(config['reserve'] * 1024**3)
        self.volumes = {}
        self.peak = {}
        self.limit = {}
        for name, key in (('recorder', 'source'), ('archive', 'archive')):
            path = Path(config[key])
            label, roots = self.volumes.setdefault(path.stat().st_dev, (name, []))
            if not any(path == root or root in path.parents for root in roots):
                roots.append(path)
            self.peak[label] = 0
            self.limit[label] = self.allowance(shutil.disk_usage(path).free, 0)

    def allowance(self, free, used):
        # Keep half the initial surplus for live growth and unrelated writes.
        # Reassess when another writer consumes that surplus. Adding back our
        # own blocks prevents the same allocation being charged twice.
        return max(0, free + used - self.reserve) // 2

    def exceeded(self):
        for label, roots in self.volumes.values():
            used = footprint(roots)
            self.peak[label] = max(self.peak[label], used)
            free = shutil.disk_usage(roots[0]).free
            self.limit[label] = min(self.limit[label], self.allowance(free, used))
            if used > self.limit[label]:
                return True
        return False

    def report(self):
        return {key: dict(peak_mib=round(self.peak[key] / MIB, 1), limit_mib=round(limit / MIB, 1))
                for key, limit in self.limit.items()}


def stop_recorders(cameras):
    for camera in cameras:
        camera.worker.stop_event.set()
        camera.worker.motion_stop.set()


class SafetyChecks:
    def __init__(self, config, synthetic=False):
        self.reserve = config['reserve'] * 1024
        self.storage = WorkspaceBudget(config)
        self.synthetic = synthetic
        self.thresholds = SYNTHETIC_CPU_THRESHOLDS if synthetic else CPU_THRESHOLDS
        self.streak = {}
        self.channels = set()
        self.cpu_windows = {}
        self.tripped = []

    def check(self, sample):
        self.tripped = []
        observed = emergency(sample, self.reserve, self.thresholds)
        critical = [reason for reason in observed if reason not in CPU_REASONS]
        if self.storage.exceeded() and 'storage_space' not in critical:
            critical.append('test_budget')
        self.streak = {key: self.streak.get(key, 0) + 1 for key in critical}
        reasons = [key for key, count in self.streak.items()
                   if count >= (1 if key in ('storage_space', 'memory', 'temperature', 'test_budget') else 3)]
        interval = sample.get('interval', 0)
        channels = {key for key in self.thresholds if sample[key] is not None
                    and math.isfinite(sample[key]) and sample[key] >= 0}
        if (not 0 < interval <= MAX_SAMPLE_SECONDS or not channels.intersection({'cpu', 'container_cpu'})
                or self.channels - channels):
            return [*critical, 'metrics_unavailable']
        self.channels |= channels
        # Host and container each get their own interval streak. The container
        # guard also counts measured quota pressure, as before.
        for group in (('cpu',), ('container_limits', 'cpu_throttle')):
            hot = [key for key in group if key in observed]
            if not hot:
                self.cpu_windows.pop(group, None)
                continue
            window = self.cpu_windows.setdefault(group, dict(seconds=0., samples=0, thresholds={}, peaks={}))
            window['seconds'] += interval
            window['samples'] += 1
            for key in hot:
                field = CPU_REASONS[key]
                window['thresholds'][key] = self.thresholds[field]
                window['peaks'][key] = max(window['peaks'].get(key, 0), sample[field])
            sustained = (window['samples'] >= 2 and window['seconds'] >= CPU_LIMIT_SECONDS
                         if self.synthetic else window['samples'] >= 3)
            if sustained:
                self.tripped.append({**window, 'seconds': round(window['seconds'], 2)})
        if self.tripped:
            # Even a single competing critical signal makes a CPU protection
            # stop ineligible for a retry. Its own guard keeps the same timing.
            return [*critical, *dict.fromkeys(key for window in self.tripped for key in window['peaks'])]
        return reasons


class PublicationProgress:
    """Account for closed clips through validation and actual local publication."""
    def __init__(self, cameras, segment):
        self.cameras = cameras
        self.seen = set()
        self.peak = self.pending = 0
        self.delay = 0
        # Two segment closes for GOP alignment and 15 s for local finalization.
        self.limit = 2 * segment + 15

    def sample(self, now):
        self.pending = 0
        for camera in self.cameras:
            count, age = camera.worker.ctx.recording_activity.backlog(now)
            self.pending += count
            self.delay = max(self.delay, age)
        self.peak = max(self.peak, self.pending)

    def uploaded(self, paths, now):
        for path in paths:
            if path not in self.seen:
                metadata = read_metadata(path)
                if metadata:
                    self.seen.add(path)
                    self.delay = max(self.delay, now - metadata['requested_end'])

    def limits(self):
        if self.pending:
            return ['archive_backlog']
        if self.delay > self.limit:
            return ['archive_delay']
        return []

    def summary(self):
        return dict(peak=self.peak, pending=self.pending, max_seconds=round(self.delay, 2), limit=self.limit)


def run_stage(run, config, metrics, result_path, archive, budget, cameras, port, duration, plan):
    state = time.monotonic()
    started_at = time.time()
    metrics.reset()
    samples, steady = [], []
    safety = SafetyChecks(config, synthetic=bool(plan))
    reasons = []
    protection, stage = False, None
    phase = 'baseline' if not plan else 'warming'
    segment = config['segment']
    counts = [(cam.spool.completed, cam.errors, cam.spool.failures) for cam in cameras]
    checked_uploads = [cam.uploads for cam in cameras]
    archived = [[] for _ in cameras]
    publication = PublicationProgress(cameras, segment)
    initial_bytes = sum(cam.spool.accepted_bytes for cam in cameras)
    initial_sync = sum(cam.spool.sync_seconds for cam in cameras)
    initial_synced = sum(cam.spool.persisted for cam in cameras)
    workload = UserLoad(port, archive, config['reserve'], cameras[0].worker.ctx.stream) if cameras else None
    required_clips = [2 if cam.worker.ctx.continuous else 1 for cam in cameras]
    monitor = config.get('monitor')
    clip = None
    settled = 0
    drain = None
    intake_samples = 0
    intake_issues = []
    last_live_active = False
    required = (8 if run['profile'] == 'quick' else 16) if plan else 6
    if plan:
        warm, live_at, archive_at, events = plan
        # The stage can finish sooner once the real pipeline has published
        # every clip and there has been a quiet observation period.
        end = archive_at + PLAYBACK_SECONDS + EXPORT_SECONDS + 12
        events = iter(events)
        event = next(events, None)
    else:
        warm = live_at = archive_at = 0
        end = duration
        event = None
        events = iter(())
    try:
        elapsed = 0
        next_sample = SAMPLE_SECONDS
        last_checkpoint = -6
        while True:
            next_event = event[0] if event else end
            wait(min(next_sample, next_event, end) - elapsed, config['parent'])
            elapsed = time.monotonic() - state
            sampled = elapsed >= next_sample
            if sampled:
                stopped = drain and all(not cam.finisher.is_alive() for cam in cameras)
                sample = metrics.sample()
                if monitor:
                    collect(monitor)
                samples.append(sample)
                next_sample = elapsed + SAMPLE_SECONDS
                live_active = bool(workload and workload.live and workload.live.poll() is None)
                if not plan or (not drain and elapsed - SAMPLE_SECONDS >= warm and not (live_active or last_live_active)
                                and (workload.merger is None or workload.done and settled)):
                    steady.append(sample)
                last_live_active = live_active
                phase = ('baseline' if not plan else 'warming' if elapsed < warm
                         else 'validating' if settled else 'recording')
                run.update(phase=phase, phase_elapsed=int(elapsed))
                if plan:
                    run['sampled_at'] = state + elapsed
                reasons = safety.check(sample)
                if plan:
                    publication.sample(time.time())
                for camera, (_, errors, failures) in zip(cameras, counts):
                    spool = camera.spool
                    missed = (not drain and elapsed > max(20, 2 * segment + 6) and
                              (not spool.last_completed or time.time() - spool.last_completed > 2*segment+6))
                    if camera.errors > errors or spool.failures > failures or missed or spool.pending > 3:
                        reasons.append('recording')
                        break
                if reasons:
                    stop_recorders(cameras)
                    if workload and workload.error:
                        reasons.append('user_workload')
                    protection = True
                    break
                if not drain:
                    if (plan and workload.done and event is None and not publication.pending
                            and all(cam.spool.pending == 0 for cam in cameras)):
                        settled += 1
                    else:
                        settled = 0
                if elapsed >= last_checkpoint + 6:
                    write_json(result_path, run)
                    last_checkpoint = elapsed
            if plan:
                while event and elapsed >= event[0]:
                    _, index, active = event
                    cameras[index].trigger(active)
                    event = next(events, None)
                if elapsed >= live_at and workload.live is None:
                    workload.start_live()
                for index, camera in enumerate(cameras):
                    uploads = camera.uploads
                    if uploads != checked_uploads[index]:
                        archived[index] = camera.clips(since=started_at)
                        publication.uploaded(archived[index], time.time())
                        checked_uploads[index] = uploads
                if clip is None and archived[0]:
                    clip = archived[0][-1]
                if drain:
                    # Take at least one complete guarded interval through final
                    # publication. A deadline or a stalled worker cannot pass.
                    if sampled and stopped:
                        if not all(cam.drained for cam in cameras):
                            reasons.append('archive_backlog')
                        break
                    if elapsed >= end:
                        reasons.append('archive_backlog')
                        break
                    continue
                workload.advance(clip)
                if workload.error:
                    reasons = ['user_workload']
                    break
                if (elapsed >= warm + duration and elapsed >= archive_at - 5 and settled >= SETTLE_SAMPLES
                        and len(steady) >= required
                        and all(len(paths) >= n for paths, n in zip(archived, required_clips))):
                    intake_samples = len(samples)
                    intake_issues = bottlenecks(summarize(samples), steady)
                    drain = StopBudget(natural=0, total=DRAIN_SECONDS)
                    end = drain.deadline - state
                    for camera in cameras:
                        camera.start_drain(drain)
                    continue
            if elapsed >= end:
                if plan:
                    reasons.append('archive_backlog' if publication.pending else 'recording')
                break
        info = summarize(samples)
        normal = summarize(steady)
        health = [dict(segments=cam.spool.completed - count, archives=len(clips),
                       errors=cam.errors - errors + cam.spool.failures - failures, backlog=cam.spool.pending)
                  for cam, (count, errors, failures), clips in zip(cameras, counts, archived)]
        if plan and not reasons:
            for row, camera, clips, minimum in zip(health, cameras, archived, required_clips):
                profile = camera.profile
                audio = camera.spool.audio.snapshot()
                row.update(mode=profile['mode'], rotation=profile['rotation'],
                           audio=audio['format'], expected_audio=profile['audio'],
                           audio_reason=audio.get('reason', ''), required_archives=minimum)
                native = profile['audio'] == 'native'
                row['replayed'] = camera.replayed
                row['coverage'] = coverage(camera, [read_metadata(p) for p in clips], started_at + warm)
                row['audio_mismatch'] = (row['audio'] != profile['audio']
                                         or any((p.suffix == '.mov') != native for p in clips))
                if not row['coverage']['complete'] or len(clips) < minimum:
                    row['errors'] += 1
        if not reasons:
            # Cooling after stop must not dilute an intake bottleneck, nor
            # can deferred CPU work disappear when the recorder stops.
            reasons = intake_issues + bottlenecks(info, steady + samples[intake_samples:] if drain else steady)
            reasons.extend(publication.limits())
            # A fallback changes the workload. Reject the result without
            # reporting lost footage or inferring a smaller camera capacity.
            if any(row.get('audio_mismatch') for row in health):
                reasons.append('audio_profile')
            cpu_samples = max(sum(sample[key] is not None for sample in steady) for key in ('cpu', 'container_cpu'))
            if cpu_samples < required or info.get('free_memory_mib') is None:
                reasons.append('metrics_unavailable')
            if cameras and not all(cam['segments'] >= 2 and cam['archives'] >= 1 and
                                   cam['errors'] == 0 and cam['backlog'] == 0 for cam in health):
                reasons.append('recording')
            if workload and (not workload.done or not workload.playback_bytes or
                             (settled < SETTLE_SAMPLES and not publication.pending)):
                reasons.append('user_workload')
        synced = sum(cam.spool.persisted for cam in cameras) - initial_synced
        sync_ms = ((sum(cam.spool.sync_seconds for cam in cameras) - initial_sync) * 1000 / synced
                   if synced else None)
        seconds = max(time.monotonic() - state, 1)
        intake = drain.started - state if drain else seconds
        if protection:
            if plan and set(reasons) <= CPU_REASONS.keys():
                stop = 'cpu_protection'
            else:
                stop = 'technical' if set(reasons) == {'metrics_unavailable'} else 'unsafe'
        else:
            stop = ('capacity' if set(reasons) <= CAPACITY_REASONS else 'technical') if reasons else None
        stage = dict(real=run['real'], simulated=len(cameras), seconds=round(seconds),
                    complete=not reasons, stop=stop, phase=phase, reasons=list(dict.fromkeys(reasons)),
                    cpu_protection=safety.tripped,
                    warnings=warnings(info), metrics=info, steady_cpu={key: normal.get(key) for key in
                        ('cpu', 'container_cpu')}, steady_samples=len(steady),
                    recording=health, buffer=budget.snapshot(), publication=publication.summary(),
                    storage=safety.storage.report(),
                    drain_seconds=round(seconds - intake, 2),
                    seconds_over_95=round(sum(s['interval'] for s in samples if (s['cpu'] or 0) > 95), 2),
                    persistence_mean_ms=round(sync_ms, 1) if sync_ms is not None else None,
                    observed_ingress_mbit_s=round((sum(cam.spool.accepted_bytes for cam in cameras) -
                                                  initial_bytes) * 8 / max(1, intake) / 1e6, 2),
                    user_load=dict(playback_bytes=workload.playback_bytes if workload else 0,
                                   export_bytes=workload.export_bytes if workload else 0,
                                   live_exit=workload.live.poll() if workload and workload.live else None))
    finally:
        if workload and not workload.close() and stage is not None:
            stage.update(complete=False, stop='technical')
            stage['reasons'].append('cleanup')
    return stage


def unload(cameras, receiver, server, discard=False):
    stop_recorders(cameras)
    if server and server.poll() is None:
        server.terminate()
    if not discard:
        if receiver:
            receiver.close()
        return
    deadline = time.monotonic() + 12
    for camera in cameras:
        if camera.finisher:
            camera.finisher.join(max(0, deadline - time.monotonic()))
        for thread in camera.worker.threads:
            thread.join(max(0, deadline - time.monotonic()))
        if camera.worker.alive or (camera.finisher and camera.finisher.is_alive()):
            raise RuntimeError('synthetic recording workers did not stop')
        camera.discard()
    receiver.close()
    if server is not None:
        server.wait(timeout=3)


def recover(run, config, metrics, result_path, baseline):
    """Require three quiet samples and explicit production clearance after unloading."""
    gate = Path(config['source']) / 'recovered.json'
    gate.unlink(missing_ok=True)
    token = str(run['stage'])
    run.update(recovering=token, simulated=0, phase_elapsed=0)
    write_json(result_path, run)
    deadline = min(config['deadline'], time.monotonic() + max(24, 2 * config['segment'] + 15))
    metrics.reset()
    streak = 0
    safety = SafetyChecks(config)
    while time.monotonic() + SAMPLE_SECONDS < deadline:
        wait(SAMPLE_SECONDS, config['parent'])
        sample = metrics.sample()
        if reasons := safety.check(sample):
            return reasons
        streak = streak + 1 if recovery_healthy(sample, baseline, safety.reserve) else 0
        if streak >= SETTLE_SAMPLES:
            with suppress(FileNotFoundError):
                if json.loads(gate.read_text()).get('stage') == token:
                    return []
    return ['recovery']


def launch_interval(target, cores):
    # Extra simultaneous RTSP probes can consume their own timeout before
    # the first sample. Leave room for telemetry and keep event waves intact.
    if target <= cores:
        return .15
    return min(.5, 6 / target)


def growth_step(stage, reserve_mib):
    """Use the least available headroom. These bands only select the next load."""
    stats = stage['metrics']
    cpu = [row['p95'] for row in stage.get('steady_cpu', {}).values() if row]
    peak = max(cpu, default=80)
    step = 1 if peak >= 80 else 2 if peak >= 60 else 4 if peak >= 40 else max(4, stage['simulated'])
    memory = stats.get('free_memory_pct')
    if memory is None or memory < 30:
        step = min(step, 1)
    elif memory < 45:
        step = min(step, 2)

    def p95(key):
        return (stats.get(key) or {}).get('p95') or 0

    disks = stats.get('disks', {})
    buffer = stage.get('buffer', {})
    close_to_ram_limit = buffer.get('effective', 0) > 0 and buffer['peak'] >= .8 * buffer['effective']
    warming_up = p95('temperature') >= 70 and (stats.get('temperature_change') or 0) >= 3
    if (p95('temperature') >= 75 or warming_up or p95('memory_pressure') >= 1 or p95('io_wait') >= 7 or
            p95('io_pressure') >= 5 or p95('web_ms') >= 250 or p95('cpu_throttle') >= 2 or
            any(d['free_mib'] < reserve_mib + 256 or (d.get('latency_ms') or 0) >= 18
                for d in disks.values())):
        step = 1
    elif (p95('temperature') >= 70 or p95('io_wait') >= 4 or p95('web_ms') >= 125 or
          buffer.get('fallbacks') or close_to_ram_limit):
        step = min(step, 2)
    elif not disks or not (stats.get('io_wait') or any(d.get('latency_ms') is not None for d in disks.values())):
        step = min(step, 4)
    return step


def execute(config):
    result_path = Path(config['result'])
    run = results(result_path)
    profile = run['profile']
    baseline_time, duration, ceiling = PROFILES[profile]
    source, archive = Path(config['source']), Path(config['archive'])
    ram_settings = SimpleNamespace(ram_buffer_enabled=config['ram_enabled'], ram_buffer_mib=config['ram_mib'],
                                   size_ram=config.get('size_ram', False))
    budget = MemoryBudget(ram_settings, Path(config['ram']), mounted=lambda p: is_tmpfs(p.parent) and p.is_dir(),
                          benchmark=True)
    metrics = Metrics({'recorder': source, 'archive': archive}, config['port'] if config['probe_web'] else None,
                      config['parent'])
    profiles = config['profiles'] = scenarios(config, profile == 'full')
    if config.get('integrity'):
        # Run the recorder's bounded media inspections. Never flush synthetic
        # observations to the application's database.
        config['monitor'] = SimpleNamespace(enabled=True, clock=time.time, wake=lambda: None,
                                            streams={}, next_stream_flush=math.inf)
    run['assumptions'] = dict(width=config.get('width', 1920), height=config.get('height', 1080),
                              fps=20, video='H.264', nominal_mbit_s=config.get('bitrate', 2.4),
                              profiles=profiles, segment_seconds=config['segment'])
    cameras = []
    receiver = server = None
    baseline = None
    low, high = 0, None
    last_limit = []
    target, reason = 0, 'baseline'
    refinements = 1 if profile == 'quick' else (ceiling - 1).bit_length()
    try:
        while True:
            plan = motion_plan(target, config, full=profile == 'full') if target else None
            needed = plan[2] + PLAYBACK_SECONDS + EXPORT_SECONDS + DRAIN_SECONDS + 16 if plan else baseline_time + 4
            wait(0, config['parent'])
            now = time.monotonic()
            if now + needed >= config['deadline']:
                if high is not None and now < config['deadline']:
                    return finish(run, 'capacity_reached', last_limit)
                return finish(run, 'failed', [*last_limit, 'timeout'])
            run.update(stage=len(run['stages']), simulated=target, recovering=None, phase_elapsed=0,
                       phase='warming' if target else 'baseline', stage_reason=reason, sampled_at=now if target else None)
            write_json(result_path, run)
            budget.reset_observation()
            if target and receiver is None:
                server, port = rtsp_server(config, source, config['parent'])
                receiver = SegmentReceiver()
            interval = launch_interval(target, metrics.cores)
            for number in range(len(cameras), target):
                wait(interval, config['parent'])
                cameras.append(VirtualCamera(number+1, port, config, source, archive, receiver, budget))
            stage = run_stage(run, config, metrics, result_path, archive, budget, cameras,
                              port if target else None, duration if target else baseline_time, plan)
            if server is not None and server.poll() is not None:
                stage.update(complete=False, stop='technical')
                stage['reasons'].append('worker_error')
            run['stages'].append(stage)
            if stage['complete']:
                low = target
                run['highest'] = run['real'] + low
                if not target:
                    baseline = stage['metrics']
                # Reuse the RTSP server and receiver, not stopped workers or
                # their journals, diagnostics, RAM allocations or archive proof.
                for camera in cameras:
                    camera.discard()
                cameras.clear()
            write_json(result_path, run)
            if not stage['complete']:
                reasons = stage['reasons']
                if (not target or stage['stop'] not in ('capacity', 'cpu_protection') or not reasons
                        or set(reasons) - (CPU_REASONS.keys() if stage['stop'] == 'cpu_protection' else CAPACITY_REASONS)):
                    return finish(run, 'failed', reasons)
                high, last_limit = target, reasons
            if high is not None:
                refine = high - low > 1 and refinements > 0
                if not stage['complete'] and (refine or stage['stop'] == 'cpu_protection'):
                    stage['recovery'] = 'checking'
                    run.update(phase='unloading', phase_elapsed=0)
                    write_json(result_path, run)
                    try:
                        unload(cameras, receiver, server, discard=True)
                    except (OSError, RuntimeError, subprocess.SubprocessError):
                        log.exception('could not unload benchmark work before refinement')
                        stage['recovery'] = 'failed'
                        return finish(run, 'failed', [*last_limit, 'cleanup'])
                    cameras, receiver, server = [], None, None
                    if config.get('monitor'):
                        config['monitor'].streams.clear()
                    if reasons := recover(run, config, metrics, result_path, baseline):
                        stage['recovery'] = 'failed'
                        return finish(run, 'failed', [*last_limit, *reasons])
                    stage['recovery'] = 'passed'
                wait(0, config['parent'])
                if not refine:
                    return finish(run, 'capacity_reached', last_limit)
                target, reason = (low + high) // 2, 'refine'
                refinements -= 1
            elif not target:
                target, reason = min(4, ceiling), 'first'
            elif target < ceiling:
                target, reason = min(ceiling, low + growth_step(stage, config['reserve'] * 1024)), 'increase'
            else:
                return finish(run, 'completed')
    except InterruptedError:
        return finish(run, 'cancelled')
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        log.exception('isolated benchmark failed')
        return finish(run, 'failed', ['worker_error'])
    finally:
        unload(cameras, receiver, server)


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    config = json.loads(Path(sys.argv[1]).read_text())
    result_path = Path(config['result'])
    exit_code = 1
    try:
        os.nice(10)
        result = execute(config)
        write_json(result_path, result)
        exit_code = 0
    except Exception:
        log.exception('benchmark worker exited unexpectedly')
    finally:
        # If the parent disappeared, no supervisor is left to reap the group.
        if os.getppid() != config['parent'] and os.getpid() == os.getpgrp():
            os.killpg(os.getpgrp(), signal.SIGKILL)
        # Normal completion and cancellation are reaped by the web supervisor.
        os._exit(exit_code)
