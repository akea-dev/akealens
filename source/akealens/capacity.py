"""On-demand capacity runs. Keep the test outside the web and recorder process."""
from contextlib import suppress
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

from flask import abort, jsonify, redirect, render_template, request, url_for

from durable_files import sync_dir, write_json
from recorder import finalization
from recording_buffer import RAM_PATH, is_tmpfs, memory_constraints

from .capacity_metrics import CPU_REASONS, cgroup, cpu_capacity
from .cameras import prefers_native_audio, recording_snapshot


log = logging.getLogger('akealens.benchmark')
PROFILES = {
    'quick': (16, 24, 4),
    'full': (30, 48, 24),
}
STREAMS = {
    '1080p': ('benchmark-fixture.mp4', 1920, 1080, 2.4),
    '2k': ('benchmark-fixture-2k.mp4', 2560, 1440, 4.0),
}
RUN_LIMIT = {'quick': 15 * 60, 'full': 35 * 60}
TELEMETRY_TIMEOUT = 14  # The worker publishes a checkpoint about every six seconds.
BUILD = 13  # increment when workload/threshold definitions change
WORK = '.akealens-capacity-work'
WORK_MARKER = '.akealens-capacity-test'
FIXTURE_DIR = Path(__file__).resolve().parent.parent
TERMINAL = {'completed', 'capacity_reached', 'failed', 'cancelled'}
CAPACITY_REASONS = set(CPU_REASONS) | {'memory', 'storage_io', 'temperature', 'web', 'archive_delay', 'archive_backlog'}


def results(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get('schema') == 1 and isinstance(data.get('stages'), list) else None


def finish(run, outcome, reasons=()):
    passed = [stage for stage in run['stages'] if stage['complete']]
    highest = max(passed, key=lambda s: s['real'] + s['simulated'], default=None)
    maximum = highest['real'] + highest['simulated'] if highest else None
    unsuccessful = min((stage['real'] + stage['simulated'] for stage in run['stages']
                        if stage['simulated'] and not stage['complete']), default=None)
    protected = [stage for stage in run['stages'] if stage.get('stop') == 'cpu_protection']
    recovered = [stage for stage in protected if stage.get('recovery') == 'passed' and stage['simulated']
                 and not stage['complete'] and stage['reasons'] and set(stage['reasons']) <= CPU_REASONS.keys()]
    safety_stop = ('production' in reasons or 'storage_space' in reasons or len(recovered) != len(protected)
                   or any(stage.get('hard_stop') or stage.get('stop') == 'unsafe' for stage in run['stages']))
    technical_stop = any(stage.get('stop') == 'technical' for stage in run['stages'])
    safe = (outcome in ('completed', 'capacity_reached') and not set(reasons) - CAPACITY_REASONS
            and not safety_stop and not technical_stop
            and (outcome == 'capacity_reached' or any(stage['simulated'] for stage in passed)))
    consistent = unsuccessful is None or maximum is None or maximum < unsuccessful
    recommendation = maximum * 9 // 10 if maximum is not None and safe and consistent else None
    if recommendation is None:
        bound = 'partial' if maximum is not None else None
    elif unsuccessful is None:
        bound = 'lower'
    else:
        bound = 'range' if unsuccessful > maximum + 1 else 'boundary'
    run = {key: value for key, value in run.items() if key not in ('recovering', 'sampled_at')}
    # A baseline contains no virtual stream writes. It cannot prove either mode.
    by_mode = {False: [], True: []}
    for stage in passed:
        if stage['simulated']:
            spilled = bool(stage.get('buffer', {}).get('spill_bytes'))
            by_mode[spilled].append(stage['real'] + stage['simulated'])
    run.update(highest_without_fallback=max(by_mode[False], default=None),
               highest_with_fallback=max(by_mode[True], default=None))
    return dict(run, status=outcome, ended=time.time(), reasons=list(dict.fromkeys(reasons)),
                highest=maximum, recommended=recommendation, first_unsuccessful=unsuccessful, bound=bound,
                safety_stop=safety_stop and outcome == 'failed', cpu_recovered=bool(recovered))


def assessment(run, enabled, active=False):
    recommended = run.get('recommended') if run and not active and not run.get('stale') and (
        run.get('status') in ('completed', 'capacity_reached')) else None
    if recommended is None:
        return dict(status='unavailable', additional=None, use=None)
    additional = max(0, recommended - enabled)
    status = 'available' if additional else 'above' if enabled > recommended else 'at'
    return dict(status=status, additional=additional,
                use=round(100 * enabled / recommended) if recommended else None)


def resource_signature(settings):
    def filesystem(path, fallback):
        try:
            return path.stat().st_dev, shutil.disk_usage(path).total
        except FileNotFoundError:
            return filesystem(fallback, None) if fallback is not None else None
        except OSError:
            return None

    data = settings.data_dir
    return (os.uname().machine, os.cpu_count(), cpu_capacity(cgroup()),
            tuple(sorted((scope, size) for scope, size, _ in memory_constraints())),
            filesystem(data, None), filesystem(Path(settings.local_root), data),
            filesystem(RAM_PATH, None) if settings.ram_buffer_enabled and is_tmpfs(RAM_PATH) else None)


def stop_process(proc, grace=3):
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    # A producer may have outlived its supervisor.
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


def clean_work(paths):
    for path in set(paths):
        if path.name != WORK or path.is_symlink():
            raise OSError('unsafe benchmark workspace')
        if path.exists():
            marker = path / WORK_MARKER
            if marker.is_symlink() or not marker.is_file():
                raise OSError('benchmark workspace is not marked as test data')
            shutil.rmtree(path)


def make_work(path):
    path.mkdir(mode=0o700, parents=True)
    try:
        (path / WORK_MARKER).touch(mode=0o600, exist_ok=False)
    except OSError:
        # Only roll back the empty directory that this call just created.
        # Never recursively remove an unmarked workspace.
        path.rmdir()
        raise


class Benchmark:
    def __init__(self, state):
        self.state = state
        self.settings = state['settings']
        self.path = self.settings.data_dir / 'capacity-active.json'
        self.lock = threading.RLock()
        self.thread = None
        self.stop = threading.Event()
        self.parent_run = None

    def camera_signature(self):
        signature, workload = self.workload()
        return signature, len(workload['cameras'])

    def workload(self, *, include_resources=True):
        # An opaque fingerprint detects camera and recorder changes without persisting credentials.
        cameras = self.state['db'].all_enabled_cameras()
        current = [(c['id'], c['host'], c['port'], c['stream']) for c in cameras]
        settings = self.settings
        defaults = settings.snapshot()
        recording_audio = getattr(self.state.get('supervisor'), 'recording_audio', None)

        def profile(camera):
            effective = recording_snapshot(settings, lambda: camera.get('recording'))()
            mode = effective['motion_events']
            preferred = 'native' if prefers_native_audio(camera, settings) else 'aac'
            audio = recording_audio(camera['id'])['format'] if camera and recording_audio else 'pending'
            return dict(id=camera.get('id'), mode=mode,
                        audio=audio if audio in ('native', 'aac', 'missing') else preferred,
                        preferred=preferred,
                        pre=0 if mode == 'Continuous' else effective['motion_pre_seconds'],
                        post=0 if mode == 'Continuous' else effective['motion_post_seconds'])

        profiles = [profile(camera) for camera in sorted(cameras, key=lambda c: c['id'])]
        nas = self.state.get('nas')
        cfg = nas.config if nas and nas.active else {}
        workload = dict(cameras=profiles, segment=defaults['buffer_segment_seconds'],
                        rotation=defaults['max_clip_seconds'], storage=cfg.get('mode', 'local'),
                        integrity=bool(getattr(self.state.get('integrity'), 'enabled', False)),
                        reference=None if profiles else profile({}))
        inputs = (BUILD, sorted(current), str(settings.local_root), str(settings.data_dir), workload,
                  tuple(cfg.get(k) for k in ('host', 'share', 'folder', 'overflow', 'require_encryption')),
                  settings.disk_min_free_gb, settings.ram_buffer_enabled,
                  settings.go2rtc_enabled, settings.local_quota_gb,
                  resource_signature(settings) if include_resources else None)
        return hashlib.sha256(repr(inputs).encode()).hexdigest(), workload

    def result_path(self, quality):
        return self.settings.data_dir / f'capacity-result-{quality}.json'

    def saved_result(self, quality):
        return results(self.result_path(quality))

    def status(self, quality=None):
        with self.lock:
            active = bool(self.parent_run and self.thread and self.thread.is_alive())
            if active:
                run = results(self.path)
                if run is None or run.get('started') != self.parent_run['started']:
                    run = dict(self.parent_run)
                quality = run['quality']
            else:
                if self.path.exists():
                    self.recover_interrupted()
                if quality not in STREAMS:
                    reports = [self.saved_result(key) for key in STREAMS]
                    latest = max((r for r in reports if r), key=lambda r: r.get('started', 0), default={})
                    quality = latest.get('quality') or '1080p'
                run = self.saved_result(quality)
            signature, current = self.workload()
            real = len(current['cameras'])
            if run:
                run['legacy'] = run.get('build') != BUILD
                run['stale'] = (run['legacy'] or run.get('signature') != signature or
                                time.time() - run.get('started', 0) > 30 * 86400)
            supervisor = self.state.get('supervisor')
            buffer = supervisor.buffer_status() if supervisor else None
            return dict(run=run, quality=quality, active=active, enabled=real, current=current,
                        configured=self.state['db'].camera_count(), buffer=buffer,
                        assessment=assessment(run, real, active),
                        cancelling=active and self.stop.is_set())

    def production(self):
        supervisor = self.state.get('supervisor')
        if supervisor is None:
            return {}
        readings = {}
        with supervisor.lock:
            entries = list(supervisor.running.items())
        for cid, entry in entries:
            worker = entry['worker']
            spool = worker.ctx.segment_spool
            snapshot = spool.snapshot() if spool else {}
            activity = worker.ctx.recording_activity
            _, age = activity.backlog(time.time()) if activity else (0, 0)
            archive = 'error' if age > 2 * worker.ctx.segment + 15 else worker.archive_state
            readings[cid] = (worker.alive, worker.video_at, worker.ctx.segment,
                             snapshot.get('last_completed'), snapshot.get('pending', 0),
                             snapshot.get('failures', 0), archive)
        return readings

    def start(self, profile, quality='1080p'):
        if profile not in PROFILES or quality not in STREAMS:
            raise ValueError('invalid profile')
        with self.lock:
            if self.thread and self.thread.is_alive():
                return False
            signature, workload = self.workload()
            # A missing memory reading must switch writes to disk, never cancel a stage.
            self.active_signature = self.workload(include_resources=False)[0]
            count = len(workload['cameras'])
            lock = self.acquire_lock()
            if lock is None:
                return False
            try:
                self.parent_run = dict(schema=1, build=BUILD, profile=profile, quality=quality,
                                       signature=signature, real=count, workload=workload,
                                       configured=self.state['db'].camera_count(), started=time.time(),
                                       status='running', stages=[], simulated=0, stage=0, phase='baseline')
                self.stop.clear()
                self.thread = threading.Thread(target=self._run, args=(lock,), name='capacity-benchmark',
                                               daemon=True)
                self.thread.start()
            except Exception:
                lock.close()
                self.parent_run = None
                raise
            return True

    def cancel(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                self.stop.set()
                return True
            return False

    def close(self):
        self.cancel()
        if self.thread:
            self.thread.join(8)

    def acquire_lock(self):
        lock = (self.settings.data_dir / 'capacity.lock').open('a')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return None
        except OSError:
            lock.close()
            raise
        return lock

    def persist_final(self, run):
        write_json(self.result_path(run['quality']), run)
        self.path.unlink(missing_ok=True)
        sync_dir(self.path.parent)

    def _recover_locked(self):
        run = results(self.path)
        if run is None:
            return
        try:
            clean_work((self.settings.data_dir / WORK, Path(self.settings.local_root) / WORK, RAM_PATH / WORK))
        except OSError:
            log.warning('Could not clean up an interrupted benchmark', exc_info=True)
            self.persist_final(finish(run, 'failed', ['interrupted', 'cleanup']))
            return
        saved = self.saved_result(run['quality'])
        if saved is None or saved.get('started') != run.get('started'):
            self.persist_final(finish(run, 'failed', ['interrupted']))
        else:
            self.path.unlink(missing_ok=True)

    def recover_interrupted(self):
        try:
            lock = self.acquire_lock()
            if lock is not None:
                with lock:
                    self._recover_locked()
        except OSError:
            log.warning('Could not recover interrupted benchmark results', exc_info=True)

    def _run(self, lock):
        settings = self.settings
        summary = self.parent_run
        reasons = []
        outcome = 'failed'
        proc = None
        cleaned = False
        try:
            self._recover_locked()
            write_json(self.path, summary)
            source = settings.data_dir / WORK
            ram = RAM_PATH / WORK
            reserve = max(1, settings.disk_min_free_gb) + .75
            archive = Path(settings.local_root) / WORK
            clean_work((source, archive, ram))
            cleaned = True
            for path in dict.fromkeys((source, archive)):
                make_work(path)
                if shutil.disk_usage(path).free < reserve * 1024**3:
                    reasons = ['storage_space']
                    return
            filename, width, height, bitrate = STREAMS[summary['quality']]
            fixture = FIXTURE_DIR / filename
            go2rtc = shutil.which('go2rtc')
            if not go2rtc or not fixture.is_file():
                reasons = ['fixture_unavailable']
                return
            initial = self.production()
            if len(initial) != summary['real'] or self.unhealthy(initial, initial):
                reasons = ['production']
                return
            if settings.ram_buffer_enabled and is_tmpfs(RAM_PATH):
                try:
                    make_work(ram)
                except OSError:
                    log.warning('Benchmark tmpfs workspace unavailable, trying anonymous RAM')
            descriptors = [lock.fileno()]
            budget = getattr(self.state.get('supervisor'), 'buffer_budget', None)
            admission = budget.share() if budget is not None else None
            if admission is not None:
                descriptors.append(admission)
            config = dict(finalization_dir=finalization.directory(), source=str(source), archive=str(archive), ram=str(ram),
                          ram_enabled=settings.ram_buffer_enabled, admission_fd=admission,
                          fixture=str(fixture), width=width, height=height, bitrate=bitrate,
                          go2rtc=go2rtc, result=str(self.path),
                          reserve=reserve, disk_min_free_gb=settings.disk_min_free_gb,
                          **summary['workload'], port=int(os.getenv('PORT', '8080')),
                          probe_web=os.getenv('HOST', '0.0.0.0') in ('0.0.0.0','127.0.0.1','localhost','::'),
                          parent=os.getpid(),
                          deadline=time.monotonic() + RUN_LIMIT[summary['profile']])
            config_path = source / 'run.json'
            write_json(config_path, config)
            if self.stop.is_set():
                outcome = 'cancelled'
                return
            proc = subprocess.Popen([sys.executable, '-m', 'akealens.capacity_worker', str(config_path)],
                                    start_new_session=True, stdin=subprocess.DEVNULL, pass_fds=tuple(descriptors))
            consecutive = 0
            recovery = ProductionRecovery(initial)
            while proc.poll() is None:
                if self.stop.wait(2):
                    outcome = 'cancelled'
                    break
                if self.workload(include_resources=False)[0] != self.active_signature:
                    reasons = ['configuration_changed']
                    break
                current = self.production()
                checkpoint = results(self.path)
                recovering = checkpoint and checkpoint.get('recovering')
                if self.unhealthy(initial, current):
                    consecutive += 1
                    if recovering or (checkpoint and checkpoint.get('phase') == 'unloading') or consecutive >= 2:
                        reasons, outcome = ['production'], 'failed'
                        # Release a waiting worker without granting a new load.
                        break
                else:
                    consecutive = 0
                    if recovering:
                        permit = source / 'recovered.json'
                        if recovery.ready(recovering, current):
                            if not permit.exists():
                                write_json(permit, {'stage': recovering})
                        else:
                            permit.unlink(missing_ok=True)
                sampled_at = checkpoint and checkpoint.get('sampled_at')
                if (sampled_at is not None and checkpoint['status'] == 'running' and checkpoint['phase'] != 'unloading'
                        and time.monotonic() - sampled_at > TELEMETRY_TIMEOUT):
                    reasons = ['production', 'metrics_unavailable'] if consecutive else ['metrics_unavailable']
                    break
                if time.monotonic() >= config['deadline']:
                    reasons = ['timeout']
                    break
            worker_ok = proc.poll() == 0
            if proc.poll() is None:
                stop_process(proc)
            else:
                # Also end any orphaned test processes in this group.
                stop_process(proc, grace=0)
            final = results(self.path)
            if final and final.get('started') == summary['started']:
                summary = final
            if self.stop.is_set():
                outcome = 'cancelled'
            elif not reasons and self.unhealthy(initial, self.production()):
                reasons, outcome = ['production'], 'failed'
            elif not reasons and not worker_ok:
                reasons, outcome = ['worker_error'], 'failed'
            if outcome != 'cancelled' and not reasons:
                outcome = summary['status'] if summary['status'] in TERMINAL else 'failed'
                reasons = summary.get('reasons') or ([] if outcome == 'completed' else ['worker_error'])
        except Exception:
            log.exception('capacity benchmark could not run')
            reasons = ['worker_error']
        finally:
            try:
                if proc and proc.poll() is None:
                    stop_process(proc)
                if cleaned:
                    clean_work((source, archive, ram))
            except OSError:
                log.exception('could not clean up benchmark work')
                outcome = 'failed'
                reasons.append('cleanup')
            try:
                self.persist_final(finish(summary, outcome, reasons))
            except OSError:
                log.exception('could not persist benchmark outcome')
            finally:
                lock.close()
                with self.lock:
                    self.parent_run = None

    @staticmethod
    def unhealthy(initial, current):
        if current.keys() != initial.keys():
            return True
        now = time.time()
        for cid, (alive, video_at, segment, completed, pending, errors, archive) in current.items():
            if (not alive or not video_at or now - video_at > 12 or
                    not completed or now - completed > max(15, segment * 2 + 5) or
                    pending > max(2, initial[cid][4] + 2) or errors > initial[cid][5]
                    or archive == 'error'):
                return True
        return False


class ProductionRecovery:
    """Confirm new segments and a drained production queue before reloading."""
    def __init__(self, baseline):
        self.baseline = baseline
        self.stage = None
        self.segment_at = {}
        self.healthy_samples = 0

    def ready(self, stage, current):
        if stage != self.stage:
            self.stage = stage
            self.segment_at = {cid: row[3] for cid, row in current.items()}
            self.healthy_samples = 0
        if any(row[4] > self.baseline[cid][4] for cid, row in current.items()):
            self.healthy_samples = 0
            return False
        self.healthy_samples += 1
        return self.healthy_samples >= 3 and all(row[3] > self.segment_at[cid] for cid, row in current.items())

def register(app):
    manager = Benchmark(app.extensions['akealens'])
    app.extensions['akealens']['benchmark'] = manager

    @app.get('/api/settings/capacity')
    @app.admin_required
    def capacity_status():
        return jsonify(manager.status(request.args.get('quality')))

    @app.get('/settings/checks/buffer')
    @app.admin_required
    def recording_buffer_status():
        supervisor = manager.state.get('supervisor')
        status = supervisor.buffer_status() if supervisor else None
        if not status:
            return jsonify(None)
        return jsonify(used=status['used'], mode=status['mode'], memory=status['memory'])

    @app.get('/settings/checks/capacity/fragment')
    @app.admin_required
    def capacity_fragment():
        return render_template('system_performance.html', capacity=manager.status(request.args.get('quality')))

    @app.post('/settings/checks/capacity')
    @app.admin_required
    def capacity_action():
        action = request.form.get('action')
        quality = request.form.get('quality')
        if action == 'cancel':
            accepted = manager.cancel()
        elif action in PROFILES:
            quality = quality or '1080p'
            if quality not in STREAMS:
                abort(400)
            accepted = manager.start(action, quality)
        else:
            abort(400)
        if request.accept_mimetypes.best == 'application/json':
            return jsonify(manager.status(quality)), 202 if accepted else 409
        return redirect(url_for('setup_checks', tab='performance', quality=quality, _anchor='system-performance'), code=303)
