"""Demand-driven RAM spool and receiver for completed FFmpeg MP4/MOV segments.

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
from recorder.memory import MIB, RAM_PATH, MemoryBudget, is_tmpfs, memory_constraints
from durable_files import publish, sync_dir, sync_file, write_json


CHUNK = 64 * 1024
FILE_RE = re.compile(r"^(\d{8})_(\d{6})Z\.(?:mp4|mov)$")
HTTP_NAME = re.compile(r"^/([a-f0-9]{48})/(\d{8}_\d{6}Z\.(?:mp4|mov))$")
PAGE = os.sysconf("SC_PAGE_SIZE")


class AnonymousSegment:
    """A closed upload in Linux shmem, independent of the tmpfs mount quota.

    Preserve the logical name for journal selection. Readers reopen under the
    descriptor lock so expiry can never redirect a stale reader to a reused fd.
    """
    def __init__(self, target, stream):
        self.name, self.parent, self.suffix = target.name, target.parent, target.suffix
        self.stream = stream
        self.lock = threading.Lock()

    def open(self, mode="rb", **options):
        with self.lock:
            if self.stream.closed:
                raise FileNotFoundError(self.name)
            return open(f"/proc/self/fd/{self.stream.fileno()}", mode, **options)

    def stat(self):
        with self.lock:
            if self.stream.closed:
                raise FileNotFoundError(self.name)
            return os.fstat(self.stream.fileno())

    def is_symlink(self):
        return False

    def unlink(self, missing_ok=True):
        with self.lock:
            self.stream.close()


def identical(source, target):
    with source.open("rb") as left, target.open("rb") as right:
        while True:
            chunk = left.read(CHUNK)
            if chunk != right.read(CHUNK):
                return False
            if not chunk:
                return True


def copy_complete(source, target):
    """Cross-filesystem handoff. Existing published copies must match."""
    if target.exists():
        if not identical(source, target):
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
    @staticmethod
    def owner_key(buffer_dir):
        return hashlib.sha256(os.fsencode(buffer_dir.resolve())).hexdigest()

    @classmethod
    def forget_deleted(cls, budget, buffer_dir):
        """Final removal only, after the worker stopped and DB deletion committed."""
        key = cls.owner_key(buffer_dir)
        budget.unregister(key)
        folder = budget.path / key
        if not budget.mounted(budget.path) or folder.is_symlink() or not folder.is_dir():
            return
        for path in folder.iterdir():
            if FILE_RE.fullmatch(path.name) or path.match(".incoming-*.part"):
                path.unlink(missing_ok=True)
        folder.rmdir()

    def __init__(self, ctx, budget):
        self.ctx = ctx
        self.diagnostics: Stream | None = None
        self.budget = budget
        self.token = secrets.token_hex(24)
        key = self.owner_key(ctx.buffer_dir)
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
        self.anonymous = self.budget.register(self.owner)
        self.ram_files.update(self.anonymous)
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

    @staticmethod
    def _anonymous():
        return os.fdopen(os.memfd_create("akealens-segment", os.MFD_CLOEXEC), "w+b", buffering=0)

    def _release_file(self, stream, reserved):
        stream.close()
        if not isinstance(stream.name, int):
            Path(stream.name).unlink(missing_ok=True)
        self.budget.release(self.owner, reserved)

    def _extend(self, stream, total, reserved):
        """Move a full mount's partial upload to shmem, accounting for both
        copies until the original can be closed. A failed copy leaves it intact.
        """
        try:
            other = self._anonymous()
        except (OSError, AttributeError):
            return "allocation_failed", stream, reserved
        copied = 0
        try:
            stream.seek(0)
            while copied < total:
                chunk = stream.read(min(CHUNK, total - copied))
                if not chunk:
                    raise OSError("short RAM prefix")
                amount = ((copied + len(chunk) + PAGE - 1) // PAGE - (copied + PAGE - 1) // PAGE) * PAGE
                if reason := self.budget.write(self.owner, amount, other, chunk):
                    self._release_file(other, (copied + PAGE - 1) // PAGE * PAGE)
                    return reason, stream, reserved
                copied += len(chunk)
            self._release_file(stream, reserved)
        except OSError:
            self._release_file(other, (copied + PAGE - 1) // PAGE * PAGE)
            return "allocation_failed", stream, reserved
        return None, other, reserved

    def _target(self, reason):
        # Report the open segment, including a prefix currently moving to disk.
        with self.lock:
            if reason and reason != "disabled" and self.mode != "disk":
                self.observe("fallback")
            self.budget.transition(self.reason, reason)
            self.mode = "disk" if reason else "ram"
            self.reason = reason

    def _receive(self, name, chunks):
        if not HTTP_NAME.fullmatch(f"/{self.token}/{name}"):
            raise ValueError("invalid segment name")
        reserved = total = 0
        stream = None
        reason = self.budget.poll(force=True)
        ram = False
        try:
            if reason is None:
                try:
                    if self.budget.mounted(self.budget.path):
                        self.ram_dir.mkdir(mode=0o700, exist_ok=True)
                        stream = self._file(self.ram_dir)
                except OSError:
                    pass
                if stream is None:
                    try:
                        stream = self._anonymous()
                    except (OSError, AttributeError):
                        reason = "allocation_failed"
                ram = stream is not None
            if not ram:
                if not self.reserve_available():
                    raise OSError(errno.ENOSPC, "persistent recording reserve reached")
                stream = self._file(self.ctx.buffer_dir)
            self._target(reason)
            peak_write = 0
            for data in chunks:
                write_start = time.monotonic()
                required = ((total + len(data) + PAGE - 1) // PAGE) * PAGE
                if ram:
                    try:
                        reason = self.budget.write(self.owner, required - reserved, stream, data)
                    except OSError:
                        reason = "allocation_failed"
                        if not isinstance(stream.name, int):
                            reason, stream, reserved = self._extend(stream, total, reserved)
                            if not reason:
                                try:
                                    reason = self.budget.write(self.owner, required - reserved, stream, data)
                                except OSError:
                                    reason = "allocation_failed"
                    if reason is None:
                        reserved = required
                    else:
                        if not self.reserve_available():
                            raise OSError(errno.ENOSPC, "persistent recording reserve reached")
                        disk = self._file(self.ctx.buffer_dir)
                        try:
                            self._target(reason)
                            stream.seek(0)
                            left = total
                            while left:
                                block = stream.read(min(left, CHUNK * 4))
                                if not block or disk.write(block) != len(block):
                                    raise OSError("incomplete disk spill")
                                self.budget.spill(reason, len(block))
                                left -= len(block)
                        except BaseException:
                            disk.close()
                            Path(disk.name).unlink(missing_ok=True)
                            raise
                        self._release_file(stream, reserved)
                        stream, reserved, ram = disk, 0, False
                if not ram:
                    self.budget.poll()
                    if stream.write(data) != len(data):
                        raise OSError("short disk write")
                    self.budget.spill(reason, len(data))
                total += len(data)
                self.last_write = time.time()
                peak_write = max(peak_write, time.monotonic()-write_start)
            if not total:
                raise ValueError("empty segment")
            with self.lock:
                target = (self.ram_dir if ram else self.ctx.buffer_dir) / name
                if name in self.ram_files or (self.ctx.buffer_dir / name).exists() or target.exists():
                    self.observe("collision")
                    raise OSError("segment timestamp collision")
                if isinstance(stream.name, int):
                    target = AnonymousSegment(target, stream)
                    self.anonymous[name] = (target, reserved)
                else:
                    stream.close()
                    Path(stream.name).replace(target)
                stream = None
                if ram:
                    self.ram_files[name] = (target, reserved)
                    reserved = 0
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
            if stream is not None:
                if ram:
                    self._release_file(stream, reserved)
                else:
                    stream.close()
                    path = Path(stream.name)
                    if not path.stat().st_size:
                        path.unlink()
                    else:
                        path.rename(path.with_suffix(".incomplete"))
                        sync_dir(path.parent)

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
                self.anonymous.pop(path.name, None)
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

    def service_actions(self):
        super().service_actions()
        # Continue observing recovery between sparse GOPs, even when there
        # are no new uploads. The server loop already wakes every 0.5 s.
        for budget in {spool.budget for spool in self.spools.copy().values()}:
            budget.poll()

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
