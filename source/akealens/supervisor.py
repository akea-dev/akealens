"""Runs one worker per enabled system camera, keeps their status in the database and cleans up.

`sync()` makes the running workers match the database (start, stop, restart after a change or a crash with a
growing delay). A camera's address is resolved and checked every time its worker is (re)started, and the
worker connects to that checked IP. `maintenance()` applies the retention rules.
"""
import dataclasses
import json
import logging
import socket
import threading
import time
from datetime import datetime

from akealens_storage.base import StorageError, VIDEO_SUFFIXES
from recording_stop import StopBudget
from recording_buffer import MemoryBudget, SegmentReceiver, SegmentSpool
from recorder.journal import saved_id
from recorder.rotation import RotationSchedule

from .application_log import history
from .cameras import camera_data_dir, prefers_native_audio, recording_snapshot, safe_context
from .credential_profiles import same_secret
from .crypto import VaultError
from .retention import run_local_retention
from .quarantine import prune_quarantine
from .security import UnsafeHost
from .storage import build, resolve

log = logging.getLogger("akealens.web")
SYNC_SECONDS = 30
MAINTENANCE_SECONDS = 3600
LOCAL_CHECK_SECONDS = 600
EVENT_DAYS = 30


def _signature(camera):
    return (camera["user_id"], camera["host"], camera["port"], camera["onvif_port"], camera["stream"],
            camera["username_enc"], camera["password_enc"])


def _same_source(entry, camera, vault):
    signature = _signature(camera)
    previous = entry["signature"]
    if signature == previous:
        return True
    # Switching to an equivalent assignment can change only the ciphertext.
    # Compare once at that boundary, never decrypt on normal supervisor ticks.
    if (previous and previous[:-2] == signature[:-2]
            and all(same_secret(vault, a, b) for a, b in zip(previous[-2:], signature[-2:]))):
        entry["signature"] = signature
        return True
    return False


def pending_at_stop(directory):
    """Include protected incomplete assemblies without double-counting a staged file."""
    events = directory / 'events'
    pending = {path.stem.partition('_')[2] or str(path)
               for day in events.glob('[0-9]' * 8) for path in day.glob('[0-9]*')
               if path.suffix in VIDEO_SUFFIXES}
    journal = directory / 'motion-journal.json'
    try:
        if not journal.is_symlink() and journal.stat().st_size <= 4 * 1024**2:
            data = json.loads(journal.read_bytes())
            unqualified = set(data.get('unqualified', []))
            for item in [*data['pending'], data.get('active')]:
                if item and (item.get('slot') or item['start'] not in unqualified):
                    pending.add(str(saved_id(item)))
    except (OSError, ValueError, OverflowError, TypeError, KeyError, AttributeError):
        pass
    return len(pending)


def count_pending_clips(events_dir):
    """Clips waiting for the local archive."""
    return sum(1 for day in events_dir.glob("[0-9]" * 8) for p in day.glob("[0-9]*")
               if p.suffix in VIDEO_SUFFIXES) if events_dir.exists() else 0


class Supervisor:
    def __init__(self, db, vault, settings, worker_factory=None, clock=time.time, resolver=socket.getaddrinfo):
        self.segment_receiver = None
        self.rotations = RotationSchedule()
        self.buffer_budget = MemoryBudget(settings) if worker_factory is None else None
        if worker_factory is None:
            from camera_worker import CameraWorker
            worker_factory = CameraWorker
        self.db, self.vault, self.settings = db, vault, settings
        self.worker_factory, self.clock, self.resolver = worker_factory, clock, resolver
        self.running = {}   # camera id -> {"worker", "signature"}
        self.backoff = {}   # camera id -> {"failures", "not_before"}
        self.local_state = {"disk_low": False, "free_gb": None}   # for the warnings on the pages
        self.lock = threading.RLock()
        self.archive_lifecycle_lock = threading.RLock()
        self.index_recording = None
        self.recording_published = None
        self.camera_reconnected = None
        self.integrity = None
        self._stop = threading.Event()
        self.wake = threading.Event()
        self.stopping = {}
        self.failed_stops = set()
        self.pending_start = set()
        self.start_errors = set()
        self.preparing = {}
        self._thread = None
        self.heartbeat = 0

    # ----- workers -----

    def _recording_signature(self):
        return self.settings.recording_signature() if hasattr(self.settings, "recording_signature") else ()

    def _start(self, camera, resolved, signature=None):
        cid = camera["id"]
        try:
            ctx = safe_context(camera, self.vault, self.settings,
                               resolver=self.resolver)
        except UnsafeHost as err:
            self._problem(camera, "blocked", f"That address is not allowed: {err}.")
            return
        except VaultError:
            self._problem(camera, "error", "The stored camera credentials cannot be read.")
            return
        try:
            storage = build(resolved, self.settings, ctx, self.resolver)
        except StorageError as err:
            self._problem(camera, "error", f"The recordings destination cannot be used: {err}")
            return
        ctx = dataclasses.replace(ctx, storage=storage, archive_lock=self.archive_lifecycle_lock,
                                  rotation_schedule=self.rotations,
                                  index_recording=self.index_recording, recording_published=self.recording_published)
        if ctx.rotation_settings and hasattr(self.db, 'recording_options'):
            snapshot = recording_snapshot(self.settings, lambda: self.db.recording_options(cid))
            ctx = dataclasses.replace(ctx.with_motion_settings(snapshot()), rotation_settings=snapshot)
        ctx = dataclasses.replace(ctx, policy_slot=[ctx])
        if self.integrity is not None:
            policy_context = ctx
            def audit(at, items, values=None):
                current = policy_context.policy_slot[0]
                if values is not None and self.integrity.enabled:
                    current = policy_context.with_motion_settings(values)
                self.integrity.submit(cid, current, at, items, camera_enabled=camera['enabled'])
            ctx = dataclasses.replace(ctx, audit_detection=audit)
        def current():
            latest = self.db.camera_by_id(cid)
            return (not self._stop.is_set() and cid not in self.running and latest and latest['enabled']
                    and _signature(latest) == _signature(camera)
                    and prefers_native_audio(latest, self.settings) == ctx.native_audio
                    and signature == self._recording_signature())

        with self.lock:
            if cid in self.preparing or not current():
                return
            self.preparing[cid] = threading.Event()
        spool = None
        try:
            # Reserve ownership during slow disk work without blocking the
            # settings page, other camera drains or shutdown admission.
            ctx.ensure_dirs()
            if self.buffer_budget is not None:
                spool = SegmentSpool(ctx, self.buffer_budget)
                if isinstance(getattr(self.integrity, "streams", None), dict):
                    from .stream_diagnostics import Stream
                    spool.diagnostics = Stream(self.integrity, cid, ctx.segment, spool.clocks)

                if self.integrity and cid in self.integrity.interruptions:
                    spool.on_resume = lambda at: self.integrity.resume_camera(cid, at, media=True)
                with self.lock:
                    if self._stop.is_set():
                        return
                    if self.segment_receiver is None:
                        self.segment_receiver = SegmentReceiver()
                    ctx = dataclasses.replace(ctx, segment_spool=spool,
                                              segment_url=self.segment_receiver.register(spool))
            worker = self.worker_factory(ctx, lambda kind, detail="", cid=cid: self._on_status(cid, kind, detail))
            if spool:
                worker.prepare()
            with self.lock:
                if not current():
                    self.wake.set()
                    return
                worker.start()
                self.pending_start.discard(cid)
                self.start_errors.discard(cid)
                self.running[cid] = {"worker": worker, "signature": _signature(camera),
                                     "storage": resolved.signature(), "recording": signature,
                                     "native_audio": ctx.native_audio}
                if spool and spool.diagnostics:
                    self.integrity.streams[cid] = spool.diagnostics
                spool = None  # Ownership transferred to the running worker.
        except OSError as err:
            self._problem(camera, "error", ctx.scrub(str(err)))
            return
        finally:
            try:
                if spool:
                    if self.segment_receiver:
                        self.segment_receiver.unregister(spool)
                    spool.close()
            finally:
                with self.lock:
                    self.preparing.pop(cid).set()
        log.info("camera %s: worker started", cid)

    def _problem(self, camera, status, message):
        with self.lock:
            self.start_errors.add(camera["id"])
        fresh = camera["last_error"] != message
        self.db.set_camera_status(camera["id"], status=status, last_error=message)
        if fresh:
            self.db.add_event(camera["id"], "error", message, ts=self.clock())

    def _begin_stop(self, cid, budget, reason, immediate=False):
        """Caller holds lock. Slow operations run outside it and retain ownership."""
        worker = self.running[cid]['worker']
        plan = getattr(worker, 'drain', None)
        if plan:
            plan.request(budget, reason, immediate)
        if cid in self.stopping:
            return self.stopping[cid]

        log.info("camera %s: planned worker stop (%s)", cid, reason)
        def finish():
            period = None

            def cutoff(kind, when):
                nonlocal period
                if self.integrity:
                    try:
                        period = self.integrity.interrupt_camera(cid, kind, when, deadline=budget.deadline)
                    except Exception:
                        log.exception("Camera %s observation cutoff could not be saved", cid)

            try:
                if plan:
                    worker.finish_stop(cutoff)
                else:
                    worker.stop()
                if worker.alive:
                    raise RuntimeError("writer still active")
                if period is not None and plan.durable:
                    try:
                        self.integrity.checkpoint(period)
                    except Exception:
                        log.exception("Camera %s handoff could not be confirmed", cid)
                if plan and not plan.durable:
                    log.error("Camera %s durable recording handoff unconfirmed", cid)
                self._cleanup_spool(worker)
            except Exception:
                log.exception("Camera %s stop deferred", cid)
                with self.lock:
                    self.failed_stops.add(cid)
                    self.stopping.pop(cid, None)
                return
            with self.lock:
                self.pending_start.add(cid)
                self.running.pop(cid, None)
                self.stopping.pop(cid, None)
                self.failed_stops.discard(cid)
                self.backoff.pop(cid, None)
            self.wake.set()

        thread = threading.Thread(target=finish, name=f"drain-{cid}", daemon=True)
        self.stopping[cid] = thread
        thread.start()
        return thread

    def configuration_state(self):
        signature = self._recording_signature()
        with self.lock:
            if self.failed_stops or self.start_errors or any(
                (plan := getattr(self.running[cid]['worker'], 'drain', None)) and
                plan.budget.remaining() <= 0 for cid in self.stopping
            ):
                return 'recorder_deferred'
            if self.pending_start or self.preparing or self.stopping or any(entry['recording'] != signature for entry in self.running.values()):
                return 'recorder_pending'
        return None

    def sync(self):
        if self._stop.is_set():
            return
        signature = self._recording_signature()
        budget = StopBudget()
        wanted = {camera["id"]: camera for camera in self.db.all_enabled_cameras()}
        with self.lock:
            self.pending_start.intersection_update(wanted)
            self.start_errors.intersection_update(wanted)
            resolved = {cid: resolve(self.settings, self.db, self.vault, camera["user_id"]) for cid, camera in wanted.items()}
            for cid, entry in list(self.running.items()):
                camera = wanted.get(cid)
                urgent = camera is None or not _same_source(entry, camera, self.vault)
                audio_change = camera and prefers_native_audio(camera, self.settings) != entry.get('native_audio', False)
                if audio_change or urgent or cid in self.stopping or cid in self.failed_stops or (
                        resolved[cid].signature() != entry["storage"] or signature != entry["recording"]):
                    if cid not in self.stopping:
                        history.add('configuration', 'Camera connection' if urgent else
                                    'Recording audio' if audio_change else
                                    'Segment length' if signature != entry['recording'] else 'Storage', cid)
                    if camera is None and self._manually_disabled(cid):
                        self._manual_stop(cid)
                    else:
                        self._begin_stop(cid, budget, 'reconfigure', immediate=urgent)
                        if camera is None:
                            self._mark_stopped(cid)
                elif not entry["worker"].alive:
                    self._cleanup_spool(entry["worker"])
                    del self.running[cid]
                    failures = self.backoff.get(cid, {"failures": 0})["failures"] + 1
                    self.backoff[cid] = {"failures": failures,
                                         "not_before": self.clock() + min(300, 5 * 2 ** failures)}
            starts = [cid for cid in wanted if cid not in self.running
                      and self.clock() >= self.backoff.get(cid, {}).get("not_before", 0)]
        # Name resolution must not block shutdown, deletion or the settings page.
        for cid in starts:
            if self._stop.is_set():
                break
            self._start(wanted[cid], resolved[cid], signature)

    def _manually_disabled(self, cid):
        camera = self.db.camera_by_id(cid)
        return bool(camera and camera.get('manually_disabled') == 1)

    def _manual_stop(self, cid):
        # Stop accepting new camera data now, keeping the controlled stop's
        # assembly and publication budget. Wake a natural drain already in flight.
        self._begin_stop(cid, StopBudget(natural=0), 'reconfigure')
        if plan := getattr(self.running[cid]['worker'], 'drain', None):
            plan.idle.set()

    def deactivate(self, cid):
        with self.lock:
            if self._manually_disabled(cid):
                self.backoff.pop(cid, None)
                self.pending_start.discard(cid)
                self.start_errors.discard(cid)
                if cid in self.running:
                    self._manual_stop(cid)
        self.wake.set()

    def credentials_changed(self, camera_ids):
        # A long maintenance pass must not delay a credential revocation.
        budget = StopBudget()
        with self.lock:
            for cid in camera_ids:
                self.backoff.pop(cid, None)
                if cid in self.running:
                    latest = self.db.camera_by_id(cid)
                    if latest and latest.get('manually_disabled'):
                        self._manual_stop(cid)
                    elif not latest or not latest['enabled'] or not _same_source(self.running[cid], latest, self.vault):
                        self._begin_stop(cid, budget, 'reconfigure', immediate=True)
        self.wake.set()

    def stop_for_deletion(self, camera_id):
        with self.lock:
            self.backoff.pop(camera_id, None)
            if camera_id in self.preparing:
                raise OSError("camera recovery still in progress")
            if camera_id not in self.running:
                return
            thread = self._begin_stop(camera_id, StopBudget(), 'reconfigure', immediate=True)
        thread.join(10)
        with self.lock:
            if camera_id in self.running:
                raise OSError("camera worker still stopping")

    def forget_deleted_buffer(self, buffer_dir):
        if self.buffer_budget is not None:
            SegmentSpool.forget_deleted(self.buffer_budget, buffer_dir)

    def _cleanup_spool(self, worker):
        if self.segment_receiver and worker.ctx.segment_spool:
            self.segment_receiver.unregister(worker.ctx.segment_spool)
            worker.ctx.segment_spool.close()

    def buffer_status(self):
        if self.buffer_budget is None:
            return None
        with self.lock:
            cameras = {cid: dict(entry["worker"].ctx.segment_spool.snapshot(), name=entry["worker"].ctx.name)
                       for cid, entry in self.running.items()}
        status = self.buffer_budget.snapshot()
        # Recovery applies to the next segment. A current disk upload wins.
        for camera in cameras.values():
            if camera["mode"] == "disk":
                status["mode"] = "disk"
                status["reason"] = status["reason"] or camera["reason"]
                break
        return {**status, "cameras": cameras, "storage_low": self.local_state['disk_low']}

    def _mark_stopped(self, camera_id):
        camera = self.db.camera_by_id(camera_id)
        if camera and camera.get('status') not in ('changed', 'unreachable', 'disabled'):
            self.db.set_camera_status(camera_id, status="stopped")

    def stop_all(self, budget=None):
        budget = budget or StopBudget()
        self._stop.set()
        self.wake.set()
        if not self.lock.acquire(timeout=budget.remaining()):
            log.error("Supervisor shutdown timed out acquiring worker ownership")
            return False
        try:
            preparing = list(self.preparing.values())
            tasks = [self._begin_stop(cid, budget, 'shutdown') for cid in list(self.running)]
        finally:
            self.lock.release()
        for thread in tasks:
            thread.join(budget.remaining())
        for ready in preparing:
            ready.wait(budget.remaining())
        if self.running or self.preparing:
            log.error("Shutdown incomplete, retaining dependencies for active writers")
            return False
        if self.segment_receiver:
            self.segment_receiver.close()
            self.segment_receiver = None
        return True

    # ----- status -----

    def _last_problem_was_offline(self, camera_id, message):
        """True when the newest offline/error event is the camera being unreachable with this very message."""
        for event in self.db.events_for_camera(camera_id, limit=20):
            if event["kind"] in ("offline", "error"):
                return event["kind"] == "offline" and event["detail"] == message
        return False

    def _on_status(self, camera_id, kind, detail):
        camera = self.db.camera_by_id(camera_id)
        if camera is None:
            return
        if (camera.get('manually_disabled') or camera.get('resume_after_check')) and kind in ('online', 'offline'):
            return
        if kind == 'online':
            repeated = camera['status'] == 'online'
            routine = 'Subscription renewed' if detail == 'renewed' else 'Subscription confirmed'
            history.add('ONVIF',routine if repeated else 'online',camera_id,10 if repeated else 20)
        elif kind in ('offline','error'):
            history.add('ONVIF' if kind=='offline' else 'recorder',kind,camera_id,30)
        if kind == "motion":
            source, received = detail
            self.db.set_camera_status(camera_id, last_motion=received)
            self.db.add_event(camera_id, "motion", source, ts=received)
            return
        now, detail = self.clock(), (detail or "")[:300]
        if kind == "online":
            if self.integrity:
                try:
                    self.integrity.resume_camera(camera_id, now)
                except Exception:
                    log.exception("Observation resumption could not be recorded")
            fields = {"status": "online", "last_seen": now}
            if camera["last_error"] and self._last_problem_was_offline(camera_id, camera["last_error"]):
                fields["last_error"] = None     # the connection is back: its message is history (an archive problem stays)
            self.db.set_camera_status(camera_id, **fields)
            if camera["status"] == "offline" and self.camera_reconnected:
                self.camera_reconnected(camera)
        elif kind == "uploaded":
            if self.integrity is not None:
                self.integrity.request_check(camera_id)
            self.db.set_camera_status(camera_id, last_upload=now, last_error=None)
            self.db.add_event(camera_id, "uploaded", detail, ts=now)
        elif kind in ("offline", "error"):
            if camera["last_error"] != detail:  # the same problem every minute is not news
                self.db.add_event(camera_id, kind, detail, ts=now)
            fields = {"last_error": detail}
            if kind == "offline":
                fields["status"] = "offline"
            self.db.set_camera_status(camera_id, **fields)

    def offline(self, camera):
        entry = self.running.get(camera["id"])
        if not camera["enabled"] or not entry or entry["signature"] != _signature(camera):
            return False
        worker = entry["worker"]
        recovery = getattr(worker.ctx, "recovery", None)
        return bool(recovery and worker.alive and not worker.stop_event.is_set()
                    and worker.recorder[0] == "waiting" and worker.subscription[0] == "offline"
                    and recovery.offline())

    def recording_audio(self, camera_id):
        worker = self.running.get(camera_id, {}).get('worker')
        spool = getattr(worker.ctx, 'segment_spool', None) if worker and worker.alive else None
        if spool and worker.recorder[0] == 'recording':
            return spool.audio.snapshot()
        return {'format': 'pending', 'reason': ''}

    def recorder_status(self, camera_id):
        entry = self.running.get(camera_id)
        worker = entry["worker"] if entry else None
        state, modified = worker.recorder if worker and worker.alive else ("waiting", None)
        age = max(0, int(self.clock() - modified)) if modified is not None else None
        return {"state": state, "age": age}

    def rtsp_evidence(self, camera, ctx):
        """Only current, matching workers can attest to fresh video frames."""
        with self.lock:
            entry = self.running.get(camera['id'])
            if not camera['enabled'] or not entry or entry['signature'] != _signature(camera):
                return None
            worker = entry['worker']
            if not worker.alive or worker.stop_event.is_set():
                return None
            actual = worker.ctx
            if (actual.host, actual.port, actual.stream, actual.user, actual.password) != (
                ctx.host, ctx.port, ctx.stream, ctx.user, ctx.password
            ):
                return None
            video_at = getattr(worker, 'video_at', None)
            if video_at is not None and 0 <= self.clock() - video_at <= 15 and worker.recorder[0] == 'recording':
                return 'fresh'
            return 'active'

    def archive_status(self, camera_id):
        entry = self.running.get(camera_id)
        worker = entry['worker'] if entry else None
        return getattr(worker, 'archive_state', 'waiting') if worker and worker.alive else 'waiting'

    def motion_state(self, camera_id):
        entry = self.running.get(camera_id)
        return getattr(entry["worker"], "motion_state", "unknown") if entry and entry["worker"].alive else "unknown"

    def status(self, camera_id):
        camera = self.db.camera_by_id(camera_id)
        entry = self.running.get(camera_id)
        pending = 0
        if camera:
            directory = camera_data_dir(self.settings, camera)
            pending = pending_at_stop(directory) if camera.get('manually_disabled') else count_pending_clips(directory / "events")
        return {"running": bool(entry and entry["worker"].alive), "pending_clips": pending, "motion_state": getattr(entry["worker"], "motion_state", "unknown") if entry and entry["worker"].alive else "unknown"}

    # ----- retention -----

    def maintenance(self, now=None):
        now = now or datetime.fromtimestamp(self.clock())
        self.db.purge_events(EVENT_DAYS)
        keep = getattr(self.settings, 'quarantine_keep_days', 0)
        quota = getattr(self.settings, 'quarantine_quota_gb', 0)
        if keep or quota:
            with self.archive_lifecycle_lock:
                for camera in self.db.all_cameras():
                    if self.db.camera_deletion(camera['id']):
                        continue
                    try:
                        prune_quarantine(camera_data_dir(self.settings, camera), now.timestamp(),
                                         keep_days=keep, quota_gb=quota)
                    except OSError:
                        log.warning('quarantine cleanup unavailable for camera %s', camera['id'])
        with self.archive_lifecycle_lock:
            from .recordings import prune_markers
            from .retention import local_storages
            for storage in local_storages(self.settings, self.db, self.vault, self.resolver, {'id': 0}):
                prune_markers(self.db, int(storage.root.name.split('-')[-1]), storage, now.timestamp())

    def local_rotation(self, now=None, free_bytes=None):
        """Delete old videos kept on the server (age, a person's space limit, a nearly full disk); see retention.py."""
        now = now or datetime.fromtimestamp(self.clock())
        try:
            extra = {} if free_bytes is None else {"free_bytes": free_bytes}
            with self.archive_lifecycle_lock:
                self.local_state = run_local_retention(self.settings, self.db, self.vault, self.resolver, now,
                                                       integrity=self.integrity, **extra)

        except Exception:
            log.exception("rotation of the local videos failed")
        return self.local_state

    # ----- background loop -----

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="supervisor", daemon=True)
        self._thread.start()

    def _loop(self):
        last_maintenance = last_local = 0.0
        while not self._stop.is_set():
            try:
                self.wake.clear()
                self.sync()
                if self._stop.is_set():
                    break
                self.heartbeat = self.clock()
                if self.clock() - last_local >= LOCAL_CHECK_SECONDS:
                    self.local_rotation()
                    last_local = self.clock()
                if self.clock() - last_maintenance >= MAINTENANCE_SECONDS:
                    self.maintenance()
                    last_maintenance = self.clock()
            except Exception:
                log.exception("supervisor round failed")
            self.wake.wait(SYNC_SECONDS)
