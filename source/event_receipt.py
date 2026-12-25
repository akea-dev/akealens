"""Local receipt clocks shared at ingress by independent event consumers."""
import time
from typing import NamedTuple


class Receipt(NamedTuple):
    wall: float
    monotonic: float | None = None

    @classmethod
    def now(cls):
        return cls(time.time(), time.monotonic())

    def elapsed_since(self, earlier):
        if self.monotonic is not None and earlier.monotonic is not None:
            return self.monotonic - earlier.monotonic
        return self.wall - earlier.wall


def local_receipt(value):
    """The synthetic recorder and tests can supply a local wall time alone."""
    return value if isinstance(value, Receipt) else Receipt(value)
