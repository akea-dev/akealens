"""Runs everything one camera needs, on its own threads: recording, ONVIF, event assembly and local archive.

`on_status(kind, detail)` is called with kind "online", "offline", "motion", "uploaded" or "error"; the
supervisor stores it for the personal page.
"""
from dataclasses import replace
import queue
import threading
import time

from camera_recovery import Recovery
import akealens_motion
import akealens_recorder as base
from recording_buffer import recover_transfers
from recording_stop import Drain, StopBudget
from recording_activity import RecordingActivity


class CameraWorker:
    def __init__(self, ctx, on_status):
        self.drain = Drain()
        self.started = time.monotonic()
        self.ctx = replace(ctx, recovery=Recovery(), drain=self.drain, recording_activity=RecordingActivity(ctx.data_dir.name),
                           motion_watchdog=akealens_motion.MotionWatchdog(ctx.motion_state_timeout),
                           motion_ingress=threading.Lock())
        self.on_status = on_status
        self.stop_event = threading.Event()
        self.motion_stop = threading.Event()
        self.threads = []
        self.motion_state = "unknown"
        self.recorder = ("waiting", None)
        self.video_at = None
        self.archive_state = "waiting"
        self.archive_at = None
        self.notification_at = None
        self.subscription = ("waiting", None)

    def _recording_status(self, state, modified=None):
        self.recorder = (state, modified if modified is not None else self.recorder[1])
        spool = self.ctx.segment_spool
        if spool and getattr(spool, 'on_resume', None) and spool.last_completed and self.drain.cutoff is None:
            try:
                spool.on_resume(spool.last_completed)
                spool.on_resume = None
            except Exception:
                base.log.exception("Could not record camera recovery")

    def _video_status(self, modified):
        if modified is not None:
            self.ctx.recovery.failures.pop("rtsp", None)
        self.video_at = modified

    def _report(self, kind, detail=""):
        if kind == "archive_state":
            self.archive_state = detail
            self.archive_at = time.time()
            return
        if kind == "online" and self.drain.cutoff is not None:
            return
        if kind in ("online", "onvif_notification"):
            self.ctx.recovery.failures.pop("onvif", None)
        if kind in ("online", "offline"):
            self.subscription = (kind, time.time())
        if kind == "onvif_notification":
            self.notification_at = detail
            return
        if kind == "motion_state":
            self.motion_state = detail
            return
        try:
            self.on_status(kind, detail if kind == "motion" else self.ctx.scrub(detail))
        except Exception:  # a broken status sink must never stop the recording
            base.log.exception("status callback failed")

    def prepare(self):
        if self.ctx.segment_spool:
            try:
                recover_transfers(self.ctx.buffer_dir)
            except OSError as err:
                self._report("error", "Could not reconcile interrupted recording writes: " + str(err))
        self.prepared = True

    def start(self, motion_events=None, archive_interval=60):
        ctx, stop, report = self.ctx, self.stop_event, self._report
        events = motion_events if motion_events is not None else queue.Queue()
        self.events = events
        if not getattr(self, 'prepared', False):
            self.prepare()
        if ctx.segment_spool:
            ctx.segment_spool.wake = lambda: events.put((0, None, None))
        # looked up at start time so a test can swap a loop for a stub
        targets = [
            (base.record_loop, (ctx, ctx.buffer_dir, ctx.segment, stop, self._recording_status, self._video_status)),
            (akealens_motion.controller, (ctx, events, self.motion_stop, report)),
            (akealens_motion.archive_loop, (ctx, stop, report, archive_interval)),
        ]
        if motion_events is None:
            targets.insert(1, (akealens_motion.onvif_loop, (ctx, events, stop, report)))
        self.threads = [threading.Thread(target=self._guard(target), args=args, daemon=True,
                                         name=f"{ctx.name}-{target.__name__}")
                        for target, args in targets]
        for thread in self.threads:
            thread.start()

    def _guard(self, target):
        def run(*args):
            delay = 5
            while not self.stop_event.is_set():
                try:
                    target(*args)
                    if self.stop_event.is_set():
                        return
                    raise RuntimeError("unexpected worker exit")
                except Exception as err:
                    if target is akealens_motion.archive_loop:
                        self.archive_state = "error"
                    if target is base.record_loop:
                        self._recording_status("waiting")
                        self._video_status(None)
                    base.log.exception(
                        "%s failed; retry in %ss",
                        target.__name__, delay
                    )
                    self._report(
                        "error", f"{target.__name__}: {err}"
                    )
                    if self.stop_event.wait(delay):
                        return
                    delay = min(delay * 2, 60)
        return run

    @property
    def alive(self):
        return any(thread.is_alive() for thread in self.threads)

    def stop(self, timeout=10):
        # Immediate stop for deletion and callers outside the supervisor.
        self.drain.request(StopBudget(natural=0, total=timeout), 'reconfigure', immediate=True)
        self.finish_stop()

    def finish_stop(self, on_cutoff=None):
        plan = self.drain
        budget = plan.budget
        if not self.threads:
            return
        # Ask the controller to consider idle only after processing earlier
        # notifications. A rotation never clears its logical episode.
        self.events.put((0, None, None))
        plan.idle.wait(budget.remaining(natural=True))
        with self.ctx.motion_ingress:
            plan.cutoff = time.time()
            plan.cutoff_mono = time.monotonic()
            plan.frame_fresh = self.video_at and -1 <= plan.cutoff-self.video_at <= 15
            self.stop_event.set()
        self.ctx.motion_watchdog.wake.set()
        self.ctx.recording_activity.wake.set()
        if on_cutoff:
            on_cutoff(plan.reason, plan.cutoff)
        recorder = self.threads[0]
        recorder.join(budget.remaining())
        if recorder.is_alive():
            # Keep the controller and receiver available for a late writer.
            recorder.join()
        if self.ctx.segment_spool:
            with self.ctx.segment_spool.writer:
                pass
        self.motion_stop.set()
        self.events.put((0, None, None))
        for thread in self.threads[1:]:
            thread.join(budget.remaining())
        if self.alive:
            base.log.error("Recording drain exceeded budget for %s", self.ctx.name)
            process = plan.assembly
            if process is not None and process.poll() is None:
                process.kill()
            # A late writer retains ownership. Only this daemon waits past the
            # budget, never the supervisor or a settings request.
            for thread in self.threads[1:]:
                thread.join()
