"""Volatile contact times for the admin UI, never a source of permissions."""
import json
import threading
import time

from .turn import candidate, MIN_PORT, MAX_PORT


def contact(at, *, now=None):
    if not at:
        return None
    age = (time.time() if now is None else now) - at
    return dict(time=time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(at)),
                recent=0 <= age <= 300)


def relay_video(stream, endpoints):
    """Use go2rtc's selected peer and media counter, not advertised ICE alone."""
    for client in stream.get("consumers") or ():
        if not isinstance(client, dict) or client.get("format_name") != "webrtc/whep":
            continue
        remote = client.get("remote_addr")
        if not isinstance(remote, str):
            continue
        fields = remote.split()
        sent = client.get("bytes_send")
        if (len(fields) >= 2 and fields[1] == "relay" and fields[0] in endpoints
                and type(sent) is int and sent > 0):
            return True
    return False


class RelayObservation:
    """One bounded local lookup after a remote answer, never on a page view."""
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            self.at = None
            self.generation = object()
            self.next_sample = 0

    def observe(self, state, name, offer):
        # Called only after an authorized remote *video* answer. Never retain
        # the SDP, identity, ICE credentials or any browser diagnostic report.
        try:
            gateway = state["gateway"]
            relay = state["turn"].relay_ip
            endpoints = frozenset(f"{relay}:{c[2]}" for line in offer.splitlines()
                                  if (c := candidate(line)) and c[0] == "udp" and c[1] == relay
                                  and MIN_PORT <= c[2] <= MAX_PORT and c[3] == "relay")
            if not endpoints:
                return
            with self.lock:
                now = time.monotonic()
                if now < self.next_sample:
                    return
                self.next_sample = now + 5
                generation = self.generation
            task = threading.Timer(3, self._sample, args=(state, gateway.proc, name, endpoints, generation))
            task.daemon = True
            task.start()
        except (KeyError, AttributeError, RuntimeError, ValueError, TypeError, OSError):
            # Observation is optional. Never turn an accepted offer into an error.
            return

    def _sample(self, state, process, name, endpoints, generation):
        from .gateway import api
        try:
            if process is None or process is not state["gateway"].proc or process.poll() is not None:
                return
            streams = json.loads(api("/api/streams", timeout=.5))
            if not relay_video(streams.get(name) or {}, endpoints):
                return
            with self.lock:
                if (generation is self.generation and process is state["gateway"].proc
                        and process.poll() is None and state["settings"].turn_enabled):
                    self.at = time.time()
                    self.next_sample = time.monotonic() + 30
        except (OSError, RuntimeError, ValueError, AttributeError, KeyError, TypeError, RecursionError):
            # An unavailable or changed stats format cannot establish success.
            return
