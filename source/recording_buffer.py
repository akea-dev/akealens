"""Bounded tmpfs spool and receiver for completed FFmpeg MP4/MOV segments.

FFmpeg's chunked HTTP output provides a completion marker. Switching the spool's
backing file mid-segment needs no change to the encoder or RTSP connection.
"""
from datetime import datetime, timezone
from functools import lru_cache
import stat
import errno
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from akealens.stream_diagnostics import Stream

from recorder.changes import DIRECTORY, Watch
from recorder.audio import RecordingAudio
from durable_files import publish, sync_dir, sync_file, write_json


MIB = 1024 ** 2
CHUNK = 64 * 1024
RAM_PATH = Path("/run/akealens-recording")
FILE_RE = re.compile(r"^(\d{8})_(\d{6})Z\.(?:mp4|mov)$")
HTTP_NAME = re.compile(r"^/([a-f0-9]{48})/(\d{8}_\d{6}Z\.(?:mp4|mov))$")
PAGE = os.sysconf("SC_PAGE_SIZE")


def memory_constraints(proc=Path("/proc"), root=Path("/sys/fs/cgroup")):
    """Return (scope, total, available) for Linux and readable cgroup limits."""
    try:
        values = dict(line.split(":", 1) for line in (proc / "meminfo").read_text().splitlines())
        constraints = [("linux", int(values["MemTotal"].split()[0]) * 1024,
                        int(values["MemAvailable"].split()[0]) * 1024)]
        groups = [line.split(":", 2) for line in (proc / "self/cgroup").read_text().splitlines()]
        for _, controllers, location in groups:
            if not controllers:
                base, usage, limits = root, "memory.current", ("memory.max", "memory.high")
            elif "memory" in controllers.split(","):
                base, usage, limits = root / "memory", "memory.usage_in_bytes", ("memory.limit_in_bytes",)
            else:
                continue
            folder = base / location.lstrip("/")
            if not (folder / usage).exists():
                folder = base
            if not (folder / usage).exists():
                # A v2 hierarchy can have the memory controller disabled.
                if controllers or "memory" in (root / "cgroup.controllers").read_text().split():
                    return ()
                continue
            for parent in (folder, *folder.parents):
                if parent != base and base not in parent.parents:
                    break
                if not (parent / usage).exists():
                    continue
                used = int((parent / usage).read_text())
                for name in limits:
                    value = (parent / name).read_text().strip()
                    if value != "max" and int(value) < (1 << 60):
                        limit = int(value)
                        constraints.append(("cgroup", limit, max(0, limit - used)))
        return tuple(constraints)
    except (OSError, ValueError, KeyError):
        return ()


def available_memory():
    constraints = memory_constraints()
    if not constraints:
        return 0, 0
    host = constraints[0][2]
    return host, min((free for _, _, free in constraints[1:]), default=host)


def benchmark_headroom(constraints):
    """Apply each reserve independently, keeping extra room for worker growth."""
    if not constraints:
        return 0, None
    scope, total, available = min(constraints, key=lambda item: item[2] - max(
        160 * MIB, (item[1] + 9) // 10))
    reserve = max(160 * MIB, (total + 9) // 10)
    return available - reserve, dict(scope=scope, total=total, available=available, reserve=reserve)

def is_tmpfs(path):
    try:
        return any(line.split()[4] == str(path) and line.split(" - ", 1)[1].split()[0] == "tmpfs"
                   for line in Path("/proc/self/mountinfo").read_text().splitlines())
    except (OSError, IndexError):
        return False


class MemoryBudget:
    """All camera and in-flight files in this process share this budget."""
    def __init__(self, settings, path=RAM_PATH, mounted=is_tmpfs, memory=available_memory, *, benchmark=False, constraints=memory_constraints):
        self.settings = settings
        self.path = path
        self.mounted = mounted
        self.memory = memory
        self.benchmark = benchmark
        self.constraints = constraints
        self.lock = threading.Lock()
        self.owners = {}
        self.used = self.peak = 0
        self.fallbacks = 0
        self.last_sample = float("-inf")
        self.headroom = 0
        self.memory_limited = False
        self.mount_capacity = 0
        self.mount_free = None
        self.memory_details = None
        self.safe_headroom = None
        self.other_mount_peak = 0
        self.fallback_reasons = {}
        self.min_available = None

    def register(self, token):
        with self.lock:
            self.owners.setdefault(token, 0)

    def account_for(self, token, amount):
        with self.lock:
            self.used += amount - self.owners[token]
            self.owners[token] = amount
            self.peak = max(self.peak, self.used)

    def unregister(self, token):
        with self.lock:
            self.used -= self.owners.pop(token, 0)

    def _effective(self):
        if not self.settings.ram_buffer_enabled:
            return 0, "disabled"
        now = time.monotonic()
        if now - self.last_sample >= 0.25:
            self.last_sample = now
            self.mount_capacity = self.headroom = 0
            self.mount_free = None
            if self.benchmark:
                self.safe_headroom, self.memory_details = benchmark_headroom(self.constraints())
                if self.memory_details:
                    available = self.memory_details["available"]
                    self.min_available = min(self.min_available, available) if self.min_available is not None else available
            if self.mounted(self.path):
                try:
                    stats = os.statvfs(self.path)
                    if stats.f_flag & os.ST_RDONLY or not os.access(self.path, os.W_OK | os.X_OK):
                        return 0, "mount_unavailable"
                    self.mount_capacity = stats.f_blocks * stats.f_frsize
                    self.mount_free = stats.f_bavail * stats.f_frsize
                    occupied = max(0, (stats.f_blocks - stats.f_bfree) * stats.f_frsize - self.used)
                    self.other_mount_peak = max(self.other_mount_peak, occupied)
                    mount_headroom = self.mount_free - 2 * MIB
                    if self.benchmark:
                        # Preserve an envelope for production growth in both resource pools.
                        # Measured usage already includes all committed tmpfs pages.
                        production_room = self.settings.ram_buffer_mib * MIB
                        mount_headroom -= production_room
                        memory_room = self.safe_headroom - production_room - 32 * MIB
                    else:
                        host, cgroup = self.memory()
                        memory_room = min(host - 96 * MIB, cgroup - 64 * MIB) // 2
                    self.memory_limited = memory_room < mount_headroom
                    self.headroom = max(0, min(mount_headroom, memory_room))
                except OSError:
                    pass
        if not self.mount_capacity:
            return 0, "mount_unavailable"
        if self.benchmark and not self.memory_details:
            return 0, "memory_unknown"
        ceiling = self.used + self.headroom
        # The normal benchmark shares the configured limit with real cameras.
        # An explicit sizing run may try a larger configurable total. Both
        # modes keep the full production growth reserve above and share one
        # pool across simulated streams. Never change the running recorder.
        limit = self.settings.ram_buffer_mib * MIB
        if self.benchmark:
            if getattr(self.settings, 'size_ram', False):
                limit = 4096 * MIB
            limit = max(0, limit - self.other_mount_peak)
        if ceiling >= limit:
            return limit, "budget"
        reason = "memory_pressure" if self.memory_limited else "mount_full"
        return ceiling, reason

    def allocate(self, token, amount, *, fresh=False):
        with self.lock:
            cap, reason = self._effective()
            # Leave enough breathing room before re-admitting a new RAM segment.
            if amount > self.headroom or self.used + max(amount, MIB if fresh else amount) > cap:
                return reason
            # Under pressure, a busy stream yields RAM to cameras using less.
            if (len(self.owners) > 1 and self.used + amount > cap * 0.8 and
                    self.owners[token] > cap / len(self.owners)):
                return "budget"
            self.owners[token] += amount
            self.used += amount
            self.peak = max(self.peak, self.used)
            self.headroom -= amount
            return None

    def release(self, token, amount):
        with self.lock:
            self.used -= amount
            self.owners[token] -= amount

    def fallback(self, reason):
        with self.lock:
            self.fallbacks += 1
            self.fallback_reasons[reason] = self.fallback_reasons.get(reason, 0) + 1

    def reset_observation(self):
        """Start a new benchmark measurement without changing allocations."""
        with self.lock:
            self.peak = self.used
            self.other_mount_peak = 0
            self.fallbacks = 0
            self.fallback_reasons.clear()
            self.min_available = None
            self.last_sample = -float('inf')

    def snapshot(self):
        with self.lock:
            effective, reason = self._effective()
            return dict(configured=self.settings.ram_buffer_mib * MIB, effective=effective,
                        used=self.used, peak=self.peak, fallbacks=self.fallbacks,
                        fallback_reasons=dict(self.fallback_reasons), reason=reason,
                        mount_capacity=self.mount_capacity or None, mount_free=self.mount_free,
                        memory=self.memory_details, safe_headroom=self.safe_headroom,
                        min_available=self.min_available, other_mount_peak=self.other_mount_peak)


def copy_complete(source, target):
    """Cross-filesystem handoff. Existing published copies must match."""
    if target.exists():
        import filecmp
        if not filecmp.cmp(source, target, shallow=False):
            raise OSError("persistent segment differs from the RAM copy")
        sync_file(target)
        sync_dir(target.parent)
        return
    part = target.with_suffix(".mov.transfer" if target.suffix == ".mov" else ".transfer")
    marker = part.with_suffix(".transfer.json")
    expected = source.stat().st_size
    write_json(marker, {"size": expected})
    with source.open("rb") as origin, part.open("wb") as destination:
        shutil.copyfileobj(origin, destination, CHUNK * 4)
        if destination.tell() != expected:
            raise OSError("incomplete segment transfer")
    publish(part, target)
    marker.unlink(missing_ok=True)


def recover_transfers(folder):
    for incomplete in folder.glob(".incoming-*.part"):
        incomplete.rename(incomplete.with_suffix(".incomplete"))
        sync_dir(folder)
    for marker in folder.glob("*.transfer.json"):
        part = marker.with_suffix("")
        target = part.with_suffix("") if part.name.endswith(".mov.transfer") else part.with_suffix(".mp4")
        if not FILE_RE.fullmatch(target.name):
            continue
        if target.exists():
            sync_file(target)
            sync_dir(folder)
            marker.unlink(missing_ok=True)
        elif part.is_file():
            try:
                expected = json.loads(marker.read_text())["size"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if type(expected) is int and expected > 0 and part.stat().st_size == expected:
                publish(part, target)
                marker.unlink(missing_ok=True)


@lru_cache(maxsize=4096)
def segment_start(name):
    match = FILE_RE.fullmatch(name)
    if match:
        stamp = datetime.strptime(match[1] + match[2], "%Y%m%d%H%M%S")
        return stamp.replace(tzinfo=timezone.utc).timestamp()


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def disk_segments(folder):
    found = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            start = segment_start(entry.name)
            if start is None:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                found[entry.name] = (start, folder / entry.name, _identity(info))
    return found


class SegmentDirectory:
    """Cache closed disk names between publications, never segment contents."""

    def __init__(self, folder):
        self.folder = folder
        self.lock = threading.Lock()
        self.watch = self.snapshot = None
        self.closed = False

    def read(self):
        # Serialize controller and assembly scans without taking the writer lock.
        with self.lock:
            now = time.monotonic()
            key = _identity(self.folder.lstat())
            if self.watch is not None:
                if (key == self.key and 0 <= now - self.scanned < 10
                        and self.watch.matches()):
                    return self.snapshot
                self.watch.close()
                self.watch = self.snapshot = None
            if self.closed or self.folder.is_symlink():
                return disk_segments(self.folder)
            watch = Watch(self.folder, DIRECTORY)
            try:
                result = disk_segments(self.folder)
                # Watch before enumeration. A racing change, queue overflow or
                # missing watch must leave the next call on the full scan path.
                if len(result) <= 4096 and watch.matches() and key == _identity(self.folder.lstat()):
                    self.key, self.scanned = key, now
                    self.watch, self.snapshot = watch, result
                return result
            finally:
                if self.watch is None:
                    watch.close()

    def close(self):
        with self.lock:
            self.closed = True
            if self.watch is not None:
                self.watch.close()
                self.watch = self.snapshot = None


class SegmentSpool:
    def __init__(self, ctx, budget):
        self.ctx = ctx
        self.diagnostics: Stream | None = None
        self.budget = budget
        self.token = secrets.token_hex(24)
        key = hashlib.sha256(os.fsencode(ctx.buffer_dir.resolve())).hexdigest()
        self.ram_dir = budget.path / key
        self.owner = key
        self.lock = threading.RLock()
        self.writer = threading.Lock()
        self.ram_files = {}
        self.directory = SegmentDirectory(ctx.buffer_dir)
        self.durable = set()
        self.persisted_keys = {}
        self.reason = None
        self.mode = "waiting"
        self.completed = self.failures = self.accepted_bytes = 0
        self.persisted = self.sync_seconds = 0
        self.pending = 0
        self.last_write: float | None = None
        self.last_completed = None
        self.clocks = {}
        self.latest_segment: tuple[Path, float, float] | None = None
        self.audio = RecordingAudio()
        self.wake = lambda: None
        self.budget.register(self.owner)
        if budget.mounted(budget.path):
            for path in self.ram_dir.glob("*.m??"):
                if FILE_RE.fullmatch(path.name):
                    size = ((path.stat().st_size + PAGE - 1) // PAGE) * PAGE
                    self.ram_files[path.name] = (path, size)
            for path in self.ram_dir.glob(".incoming-*.part"):
                path.unlink(missing_ok=True)  # never reached the completion marker
        self.budget.account_for(self.owner, sum(size for _, size in self.ram_files.values()))


    def observe(self, kind, *values):
        if self.diagnostics is not None:
            try:
                self.diagnostics.observe(kind, *values)
            except Exception:
                self.diagnostics.skipped += 1

    def fail(self):
        with self.lock:
            self.failures += 1

    def snapshot(self):
        with self.lock:
            return dict(mode=self.mode, reason=self.reason, pending=self.pending, failures=self.failures,
                        completed=self.completed, last_completed=self.last_completed,
                        bytes=self.accepted_bytes, persisted=self.persisted, sync_seconds=self.sync_seconds)

    def reserve_available(self):
        reserve = self.ctx.reserve_bytes()
        return shutil.disk_usage(self.ctx.buffer_dir).free > reserve

    def _file(self, folder):
        return tempfile.NamedTemporaryFile(mode="w+b", buffering=0, dir=folder,
                                           prefix=".incoming-", suffix=".part", delete=False)

    def receive(self, name, chunks):
        """Keep open files separate and publish only after the terminating chunk."""
        with self.writer:
            return self._receive(name, chunks)

    def _receive(self, name, chunks):
        if not HTTP_NAME.fullmatch(f"/{self.token}/{name}"):
            raise ValueError("invalid segment name")
        reserved = 0
        total = 0
        ram = False
        stream = source = None
        reason = self.budget.allocate(self.owner, 0, fresh=True)
        try:
            if reason is None:
                try:
                    self.ram_dir.mkdir(mode=0o700, exist_ok=True)
                    stream = self._file(self.ram_dir)
                    ram = True
                except OSError:
                    reason = "mount_unavailable"
            if stream is None:
                if not self.reserve_available():
                    raise OSError(errno.ENOSPC, "persistent recording reserve reached")
                stream = self._file(self.ctx.buffer_dir)
            peak_write = 0
            for data in chunks:
                write_start = time.monotonic()
                required = ((total + len(data) + PAGE - 1) // PAGE) * PAGE
                if ram:
                    reason = self.budget.allocate(self.owner, required - reserved)
                    if reason is None:
                        reserved = required
                        try:
                            if stream.write(data) != len(data):
                                raise OSError(errno.ENOSPC, "short tmpfs write")
                        except OSError:
                            reason = "mount_full"
                    if reason is not None:
                        if not self.reserve_available():
                            raise OSError(errno.ENOSPC, "persistent recording reserve reached")
                        source = stream
                        stream = self._file(self.ctx.buffer_dir)
                        source.seek(0)
                        left = total
                        while left:
                            block = source.read(min(left, CHUNK * 4))
                            if not block or stream.write(block) != len(block):
                                raise OSError("incomplete disk spill")
                            left -= len(block)
                        source.close()
                        Path(source.name).unlink()
                        source = None
                        self.budget.release(self.owner, reserved)
                        reserved = 0
                        ram = False
                if not ram and stream.write(data) != len(data):
                    raise OSError("short disk write")
                total += len(data)
                self.last_write = time.time()
                peak_write = max(peak_write, time.monotonic()-write_start)
            if not total:
                raise ValueError("empty segment")
            stream.close()
            with self.lock:
                target = (self.ram_dir if ram else self.ctx.buffer_dir) / name
                if name in self.ram_files or (self.ctx.buffer_dir / name).exists() or target.exists():
                    self.observe("collision")
                    raise OSError("segment timestamp collision")
                Path(stream.name).replace(target)
                if ram:
                    self.ram_files[name] = (target, reserved)
                    reserved = 0
                if reason and reason != "disabled" and reason != self.reason:
                    self.budget.fallback(reason)
                    self.observe("fallback")
                self.mode = "ram" if ram else "disk"
                self.reason = reason
                self.completed += 1
                self.accepted_bytes += total
                self.last_completed = time.time()
                self.latest_segment = (target, self.last_completed, time.monotonic())
            self.wake()
            self.observe("segment", target)
            self.observe("write_latency", peak_write, total, ram)
        except (OSError, ValueError):
            self.observe("receipt")
            self.fail()
            raise
        finally:
            for handle in (stream, source):
                if handle is not None:
                    handle.close()
                    path = Path(handle.name)
                    if path.exists():
                        if path.parent == self.ram_dir or not path.stat().st_size:
                            path.unlink()
                        else:
                            path.rename(path.with_suffix(".incomplete"))
                            sync_dir(path.parent)
            if reserved:
                self.budget.release(self.owner, reserved)

    def persist(self, candidates):
        """Operate only on closed segments selected by a durable event journal."""
        # Replaced or rewritten segments need a fresh sync, even at the same name.
        disk = self.directory.read() if self.persisted_keys else {}
        for path in candidates:
            key = self.persisted_keys.get(path.name)
            if key is not None and (path.name not in disk or disk[path.name][2] != key):
                self.durable.discard(path.name)
                self.persisted_keys.pop(path.name)
        self.pending = sum(path.name not in self.durable for path in candidates)
        for path in candidates:
            if path.name in self.durable:
                continue
            started = time.monotonic()
            try:
                target = self.ctx.buffer_dir / path.name
                if path.parent == self.ram_dir:
                    if not self.reserve_available():
                        raise OSError(errno.ENOSPC, "persistent recording reserve reached")
                    copy_complete(path, target)
                    self.discard(path, transferred=True)
                else:
                    sync_file(path)
                    sync_dir(path.parent)
                self.persisted_keys[path.name] = _identity(target.lstat())
                self.durable.add(path.name)
                self.pending -= 1
                self.persisted += 1
                self.observe("saved", path.name)
                self.sync_seconds += time.monotonic() - started
            except OSError:
                self.observe("persistence")
                self.fail()
                raise

    def discard(self, path, *, transferred=False):
        with self.lock:
            path.unlink(missing_ok=True)
            if not transferred:
                self.clocks.pop(path.name, None)
            if path.parent == self.ram_dir:
                _, reserved = self.ram_files.pop(path.name)
                self.budget.release(self.owner, reserved)
            else:
                self.durable.discard(path.name)
                self.persisted_keys.pop(path.name, None)

    def close(self):
        self.directory.close()
        with self.writer, self.lock:
            if self.diagnostics is not None:
                monitor = self.diagnostics.monitor
                if monitor.streams.get(self.diagnostics.camera) is self.diagnostics:
                    monitor.streams.pop(self.diagnostics.camera, None)
            # Do not delete closed RAM files after a failed persistent handoff.
            # A replacement worker can retry from the same mounted directory.
            if not self.ram_files and self.ram_dir.is_dir():
                self.ram_dir.rmdir()
            if not self.ram_files:
                self.budget.unregister(self.owner)


def read_chunks(stream):
    while True:
        line = stream.readline(32)
        if not re.fullmatch(rb"[0-9a-fA-F]{1,16}\r\n", line):
            raise ValueError("incomplete segment upload")
        size = int(line, 16)
        if not size:
            if stream.read(2) != b"\r\n":
                raise ValueError("incomplete segment terminator")
            return
        while size:
            data = stream.read(min(size, CHUNK))
            if not data:
                raise ValueError("incomplete segment body")
            size -= len(data)
            yield data
        if stream.read(2) != b"\r\n":
            raise ValueError("invalid segment framing")


class SegmentReceiver(ThreadingHTTPServer):
    """Only registered local FFmpeg writers may submit video; no read endpoints."""
    daemon_threads = True
    request_queue_size = 64

    def __init__(self):
        super().__init__(("127.0.0.1", 0), SegmentRequest)
        self.spools = {}
        threading.Thread(target=self.serve_forever, name="recording-segments", daemon=True).start()

    def register(self, spool):
        self.spools[spool.token] = spool
        return f"http://127.0.0.1:{self.server_port}/{spool.token}/%Y%m%d_%H%M%SZ.mp4"

    def unregister(self, spool):
        self.spools.pop(spool.token, None)

    def close(self):
        self.shutdown()
        self.server_close()


class SegmentRequest(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(90)
        super().setup()

    def log_message(self, *args):
        pass  # URLs contain writer tokens.

    def do_POST(self):
        match = HTTP_NAME.fullmatch(self.path)
        spool = self.server.spools.get(match[1]) if match else None
        if spool is None or self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            self.send_error(404)
            return
        try:
            spool.receive(match[2], read_chunks(self.rfile))
        except (OSError, ValueError):
            self.send_error(503)
        else:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
