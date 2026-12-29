"""Per-write RAM admission shared by live streams and the capacity process."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import struct
import tempfile
import weakref
import threading
import time

MIB = 1024 ** 2
RAM_PATH = Path("/run/akealens-recording")
RECOVERY_SECONDS = 5
_STATE = struct.Struct("=dd")  # -1 for RAM, 0 for disk, positive for start of recovery
_REASONS = ("memory_pressure", "memory_unknown", "allocation_failed", "recovering")
_LIVE = struct.Struct("=" + "Q" * (3 + len(_REASONS)))


def memory_constraints(proc=Path("/proc"), root=Path("/sys/fs/cgroup")):
    """Read availability, including each visible ancestor. Never guess a missing limit."""
    try:
        with (proc / "meminfo").open("rb") as stream:
            fields = {}
            for line in stream:
                if line.startswith((b"MemTotal:", b"MemAvailable:")):
                    key, value, units = line.split()
                    if units != b"kB":
                        return ()
                    fields[key] = int(value) * 1024
                    if len(fields) == 2:
                        break
        total, free = fields[b"MemTotal:"], fields[b"MemAvailable:"]
        if not 0 <= free <= total or not total:
            return ()
        result = [("linux", total, free)]
        groups = (proc / "self/cgroup").read_text().splitlines()
        if not groups:
            return ()
        for line in groups:
            _, controllers, location = line.split(":", 2)
            if not controllers:
                base, usage, limits = root, "memory.current", ("memory.max", "memory.high")
            elif "memory" in controllers.split(","):
                base, usage, limits = root / "memory", "memory.usage_in_bytes", ("memory.limit_in_bytes",)
            else:
                continue
            folder = base / location.lstrip("/")
            if ".." in location.split("/"):
                return ()
            # A delegated leaf need not expose a memory controller. Its
            # parents can still constrain every process in the subtree.
            observed = False
            while True:
                try:
                    used = int((folder / usage).read_text())
                except FileNotFoundError:
                    used = None
                if used is not None and used < 0:
                    return ()
                values = []
                for limit_name in limits:
                    try:
                        values.append((folder / limit_name).read_text().strip())
                    except FileNotFoundError:
                        continue
                if values:
                    if used is None or len(values) != len(limits):
                        return ()  # an advertised limit cannot be evaluated
                    observed = True
                    for value in values:
                        if value == "max":
                            continue
                        limit = int(value)
                        if limit < 0:
                            return ()
                        if limit < 1 << 60:
                            result.append(("cgroup", limit, max(0, limit - used)))
                elif used is not None and (controllers or folder != base):
                    return ()
                if folder == base:
                    break
                folder = folder.parent
            if not observed and (controllers or "memory" in (root / "cgroup.controllers").read_text().split()):
                return ()
        return tuple(result)
    except (OSError, ValueError, IndexError, KeyError):
        return ()


def is_tmpfs(path):
    try:
        return any(line.split()[4] == str(path) and line.split(" - ", 1)[1].split()[0] == "tmpfs"
                   for line in Path("/proc/self/mountinfo").read_text().splitlines())
    except (OSError, IndexError):
        return False


class Admission:
    """Serialize the actual RAM write, not just an estimate made before the write.

    POSIX record locks are process-owned, including on a descriptor passed to
    a subprocess. The first byte is the live priority gate, the second protects
    the sample, hysteresis and one chunk. Never hold these locks for disk I/O.
    """
    def __init__(self, fd=None):
        self.fd = fd
        self.state = (-1., 0.)
        self.worker = fd is not None

    def share(self):
        if self.fd is None:
            # An anonymous Linux file stays local, with no named lock or
            # persistent write on the recording volume.
            try:
                fd = os.memfd_create("akealens-admission", os.MFD_CLOEXEC)
            except (AttributeError, OSError):
                with tempfile.TemporaryFile() as descriptor:
                    fd = os.dup(descriptor.fileno())
            weakref.finalize(self, os.close, fd)
            os.pwrite(fd, _STATE.pack(*self.state), 0)
            self.fd = fd
        return self.fd

    @contextmanager
    def exclusive(self):
        if self.fd is None:
            yield
            return
        fcntl.lockf(self.fd, fcntl.LOCK_EX, 1, 0)
        try:
            if self.worker:
                fcntl.lockf(self.fd, fcntl.LOCK_UN, 1, 0)
            fcntl.lockf(self.fd, fcntl.LOCK_EX, 1, 1)
            self.state = _STATE.unpack(os.pread(self.fd, _STATE.size, 0))
            yield
        finally:
            fcntl.lockf(self.fd, fcntl.LOCK_UN, 2, 0)

    def live_counts(self, values=None):
        # One producer publishes lifetime counters. The benchmark only reads
        # them at stage boundaries. A separate byte avoids blocking admission.
        fcntl.lockf(self.fd, fcntl.LOCK_EX, 1, 2)
        try:
            if values is None:
                return _LIVE.unpack(os.pread(self.fd, _LIVE.size, _STATE.size))
            if os.pwrite(self.fd, _LIVE.pack(*values), _STATE.size) != _LIVE.size:
                raise OSError("short live counter write")
        finally:
            fcntl.lockf(self.fd, fcntl.LOCK_UN, 1, 2)

    def store(self, since, now):
        self.state = since, now
        if self.fd is not None:
            os.pwrite(self.fd, _STATE.pack(since, now), 0)

    def decide(self, scopes, amount, now):
        if not scopes or any(total <= 0 or free < 0 or free > total for _, total, free in scopes):
            self.store(0., now)
            return "memory_unknown"
        if any(free * 20 <= total or (free - amount) * 20 < total for _, total, free in scopes):
            self.store(0., now)
            return "memory_pressure"
        since, previous = self.state
        if since >= 0:
            if any(free * 10 <= total for _, total, free in scopes):
                since = 0.
            elif not since or now - previous > 2:
                since = now
            elif now - since >= RECOVERY_SECONDS:
                since = -1.
            self.store(since, now)
            if since >= 0:
                return "recovering"
        return None


class MemoryBudget:
    """Usage counters are telemetry. Linux already includes all committed pages."""
    def __init__(self, settings, path=RAM_PATH, mounted=is_tmpfs, *, constraints=memory_constraints,
                 shared_fd=None, clock=time.monotonic):
        self.settings = settings
        self.path = path
        self.mounted = mounted
        self.constraints = constraints
        self.clock = clock
        self.admission = Admission(shared_fd)
        self.lock = threading.Lock()
        self.owners = {}
        self.anonymous = {}
        self.used = 0
        self.reason = None
        self.last_poll = float("-inf")
        self.memory = None
        self.reset_observation()

    def share(self):
        with self.lock:
            fd = self.admission.share()
            self._publish_live()
            return fd

    def _publish_live(self):
        if self.admission.fd is not None and not self.admission.worker:
            self.admission.live_counts((self.spill_bytes, self.fallbacks, self.transitions,
                                        *(self.fallback_reasons.get(r, 0) for r in _REASONS)))

    def register(self, token):
        with self.lock:
            self.owners.setdefault(token, 0)
            return self.anonymous.setdefault(token, {})

    def account_for(self, token, amount):
        with self.lock:
            self.used += amount - self.owners[token]
            self.owners[token] = amount
            self.peak = max(self.peak, self.used)

    def unregister(self, token):
        with self.lock:
            self.used -= self.owners.pop(token, 0)
            for segment, _ in self.anonymous.pop(token, {}).values():
                segment.unlink()

    def _sample(self, amount):
        now = self.last_poll = self.clock()
        scopes = self.constraints()
        reason = self.admission.decide(scopes, amount, now)
        self.memory = None
        if reason != "memory_unknown":
            scope, total, free = min(scopes, key=lambda s: s[2] / s[1])
            self.memory = dict(scope=scope, total=total, available=free, percent=100 * (total-free) / total)
            if not self.peak_memory or self.memory["percent"] > self.peak_memory["percent"]:
                self.peak_memory = self.memory
        self.reason = reason if self.settings.ram_buffer_enabled else "disabled"
        return self.reason

    def poll(self, *, force=False):
        # Observe recovery even when the current segment is already on disk.
        with self.lock:
            if force or self.clock() - self.last_poll >= .5:
                with self.admission.exclusive():
                    self._sample(0)
            return self.reason

    def write(self, token, amount, stream, data):
        with self.lock, self.admission.exclusive():
            reason = self._sample(amount)
            if reason:
                return reason
            if stream.write(data) != len(data):
                raise OSError("short RAM write")
            self.owners[token] += amount
            self.used += amount
            self.peak = max(self.peak, self.used)
        return None

    def release(self, token, amount):
        with self.lock:
            self.owners[token] -= amount
            self.used -= amount

    def spill(self, reason, size):
        with self.lock:
            if reason != "disabled":
                self.spill_bytes += size
                self._publish_live()

    def transition(self, previous, reason):
        with self.lock:
            if previous == reason:
                return
            if bool(previous) != bool(reason):
                self.transitions += 1
            if reason and reason != "disabled":
                if not previous or previous == "disabled":
                    self.fallbacks += 1
                self.fallback_reasons[reason] = self.fallback_reasons.get(reason, 0) + 1
            self._publish_live()

    def reset_observation(self):
        with self.lock:
            self.peak = self.used
            self.peak_memory = None
            self.fallbacks = self.spill_bytes = self.transitions = 0
            self.fallback_reasons = {}
            if self.admission.worker:
                self.live_start = self.admission.live_counts()

    def stage_snapshot(self):
        """Combine exactly this stage's live delta with its synthetic uploads."""
        result = self.snapshot()
        result["simulated_spill_bytes"] = result["spill_bytes"]
        result["live_spill_bytes"] = 0
        if self.admission.worker:
            current = self.admission.live_counts()
            spill, fallbacks, transitions, *reasons = (v - start for v, start in zip(current, self.live_start))
            result["live_spill_bytes"] = spill
            result["spill_bytes"] += spill
            result["fallbacks"] += fallbacks
            result["transitions"] += transitions
            counts = result["fallback_reasons"]
            for key, count in zip(_REASONS, reasons):
                if count:
                    counts[key] = counts.get(key, 0) + count
        return result

    def snapshot(self):
        self.poll(force=True)
        with self.lock:
            return dict(used=self.used, peak=self.peak, fallbacks=self.fallbacks,
                        fallback_reasons=dict(self.fallback_reasons), reason=self.reason,
                        mode="disk" if self.reason else "ram", spill_bytes=self.spill_bytes,
                        transitions=self.transitions, memory=self.memory, peak_memory=self.peak_memory)
