"""One monotonic budget per stop operation. Only draining workers need a helper thread."""
from dataclasses import dataclass, field
import threading
import time


@dataclass(frozen=True)
class StopBudget:
    started: float = field(default_factory=time.monotonic)
    natural: float = 30
    total: float = 55

    @property
    def deadline(self):
        return self.started + self.total

    def remaining(self, *, natural=False):
        limit = min(self.total, self.natural) if natural else self.total
        return max(0, self.started + limit - time.monotonic())


class Drain:
    def __init__(self):
        self.budget = None
        self.reason = None
        self.idle = threading.Event()
        self.cutoff = self.cutoff_mono = None
        self.immediate = False
        self.durable = False
        self.assembly = None

    def request(self, budget, reason, immediate=False):
        if self.budget is None:
            self.budget = budget
            self.reason = reason
        elif reason == 'shutdown' and self.cutoff is None:
            self.reason = reason
        if immediate:
            self.immediate = True
            self.idle.set()
