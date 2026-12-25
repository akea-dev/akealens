"""Endpoint hints only while an existing protocol loop is backing off."""
import random
import socket
import threading
import time

_slots = threading.BoundedSemaphore(4)


def probe(address):
    if not _slots.acquire(False):
        return None
    try:
        with socket.create_connection(address, timeout=.65):
            return True
    except OSError:
        return False
    finally:
        _slots.release()


class Recovery:
    def __init__(self):
        self.failures = {}

    def wait(self, service, address, stop, delay, observe=None):
        started = time.monotonic()
        deadline = started + delay
        while not stop.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or stop.wait(min(random.uniform(3, 4), remaining)):
                return
            ready = probe(address)
            if observe:
                observe('port_probe', ready)
            if ready is None:
                continue
            now = time.monotonic()
            count, last = self.failures.get(service, (0, 0))
            if ready:
                self.failures.pop(service, None)
                # An open port can still reject credentials. Keep retries spaced.
                if count or now - started >= 5:
                    return
            else:
                self.failures[service] = (count + 1 if now - last < 12 else 1, now)

    def offline(self):
        now = time.monotonic()
        return all(count >= 2 and 0 <= now - last < 12
                   for count, last in (self.failures.get(key, (0, 0)) for key in ('rtsp', 'onvif')))
