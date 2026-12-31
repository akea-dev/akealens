"""Admission for the shared camera callback listener."""
from http.server import ThreadingHTTPServer
import logging
import socket
import threading
import time

log = logging.getLogger("akealens")

# One simultaneous request for each stream in the largest benchmark stage.
# Leave room for unrelated cameras when one route has a slow callback.
MAX_CALLBACKS = 24
PER_CAMERA = 4


class CallbackRoute:
    def __init__(self, ctx, events, report):
        self.ctx, self.events, self.report = ctx, events, report
        self.states = {}
        self.guard = ctx.motion_ingress or threading.Lock()
        self.slots = threading.BoundedSemaphore(PER_CAMERA)


class CallbackServer(ThreadingHTTPServer):
    # Let the kernel accept a burst of four transitions per camera while
    # handlers drain. TCP retries can otherwise reorder successive changes.
    request_queue_size = MAX_CALLBACKS * PER_CAMERA
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self.slots = threading.BoundedSemaphore(MAX_CALLBACKS)
        self._lock = threading.Lock()
        self.rejected = 0
        self._next_warning = 0
        super().__init__(*args, **kwargs)

    def busy(self, request):
        # Never echo a path, body, or peer address.
        with self._lock:
            self.rejected += 1
            now = time.monotonic()
            if now >= self._next_warning:
                self._next_warning = now + 30
                log.warning("ONVIF callback capacity reached (%d rejected since startup)", self.rejected)
        try:
            deadline = time.monotonic() + .05
            request.settimeout(.05)
            request.sendall(b'HTTP/1.1 503 Service Unavailable\r\nRetry-After: 1\r\n'
                            b'Connection: close\r\nContent-Length: 0\r\n\r\n')
            # Closing with an unread POST can reset TCP before the camera
            # sees the refusal. Half-close and discard in-flight bytes only
            # within a short budget, including any client still writing.
            request.shutdown(socket.SHUT_WR)
            remaining = 262144 + 65536  # Event and header allowance.
            while remaining and (left := deadline - time.monotonic()) > 0:
                request.settimeout(left)
                chunk = request.recv(min(remaining, 16384))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass

    def process_request(self, request, client_address):
        # Give short bursts a chance to drain. Only the accept loop can
        # wait here. There is no executor queue or idle worker pool.
        if self.slots.acquire(timeout=.1):
            try:
                super().process_request(request, client_address)
                return
            except (RuntimeError, OSError):  # Could not start the worker.
                self.slots.release()
        self.busy(request)
        self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        log.warning("ONVIF callback failed before completion")
