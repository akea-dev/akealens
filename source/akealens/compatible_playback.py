"""Private, short-lived MP4s for authenticated clients without native audio.

The cache stores no authorization. Callers resolve the original, including
deletion markers and the camera grant, on every request, including every seek.
"""

import os
import shutil
import stat
import threading
import time
import uuid
from contextlib import contextmanager

from flask import abort, request

from recording_validation import media_identity
from timeline_metadata import archive_stat

from .export_core import GB, ExportError, compatible_mp4, conversion_slot

MAX_BYTES = 2 * GB
MAX_FILES = 3
TTL = 300
TIMEOUT = 180


@contextmanager
def _input(manager, path, work, identity, reserve, check):
    """Pin the regular file for FFmpeg, even on a separate pending volume."""
    try:
        stream = open(
            path, 'rb', opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK))
    except FileNotFoundError:
        staged = work / 'source.mov'
        manager.nas.stage(path, staged, reserve, check=check)
        if staged.stat().st_size != identity[2]:
            abort(404)
        yield staged, ()
        staged.unlink()
    else:
        with stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or media_identity(info) != identity:
                abort(404)
            yield f'/proc/self/fd/{stream.fileno()}', (stream.fileno(),)


class Playback:
    """Use the export directory and its existing startup and periodic cleanup."""

    def __init__(self, manager):
        self.manager = manager
        self.entries = {}
        # Do not let slow conversions occupy all four HTTP workers.
        self.requests = threading.BoundedSemaphore(2)

    def drop(self, key):
        output, _, _ = self.entries.pop(key)
        shutil.rmtree(output.parent, ignore_errors=True)

    def prune(self, *, low_space=False, camera_id=None):
        # Called under the same lock as the export sweep and invalidation.
        now = time.monotonic()
        for key, (_, _, stamp) in list(self.entries.items()):
            if low_space or key[0] == camera_id or now - stamp >= TTL:
                self.drop(key)

    def serve(self, path, cid, identity, access, visible, send):
        key = cid, path, identity
        manager = self.manager
        deadline = time.monotonic() + TIMEOUT
        disconnected = request.environ.get('waitress.client_disconnected')

        def check():
            if not access.allowed() or (disconnected and disconnected()):
                abort(404)
            if time.monotonic() >= deadline:
                abort(503)

        def reserve():
            check()
            return manager.reserve_bytes()

        def open_cached(output=None):
            # Revalidate against the original under the archive lock. Open the
            # response before a competing request can evict its backing file.
            with manager.lifecycle_lock, manager.lock:
                check()
                if (path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink()
                        or media_identity(archive_stat(path)) != identity or not visible()):
                    abort(404)
                self.prune()
                if output is not None:
                    size = output.stat().st_size
                    while (len(self.entries) >= MAX_FILES
                           or sum(e[1] for e in self.entries.values()) + size > MAX_BYTES):
                        self.drop(next(iter(self.entries)))
                    self.entries[key] = output, size, time.monotonic()
                if key in self.entries:
                    file, size, _ = self.entries.pop(key)
                    self.entries[key] = file, size, time.monotonic()
                    return send(file)

        try:
            response = open_cached()
            if response is not None:
                return response
            if not self.requests.acquire(blocking=False):
                abort(429)
            work = None
            try:
                with conversion_slot(deadline, check):
                    response = open_cached()
                    if response is not None:
                        return response
                    if manager.root.is_symlink():
                        abort(503)
                    manager.root.mkdir(mode=0o700, parents=True, exist_ok=True)
                    size = identity[2]
                    if size <= 0 or size >= MAX_BYTES:
                        abort(503)
                    required = size + max(64 * 1024**2, size // 10)
                    if not path.is_file():
                        required += size
                    if shutil.disk_usage(manager.root).free < reserve() + required:
                        abort(503)
                    directory = manager.root / uuid.uuid4().hex
                    directory.mkdir(mode=0o700)
                    work = directory
                    output = work / 'compatible.mp4'
                    with _input(manager, path, work, identity, reserve, check) as (source, fds):
                        compatible_mp4(source, output, reserve, deadline, check,
                                       byte_limit=MAX_BYTES, pass_fds=fds)
                    try:
                        response = open_cached(output)
                    finally:
                        with manager.lock:
                            if key in self.entries:
                                work = None
                    return response
            finally:
                if work is not None:
                    shutil.rmtree(work, ignore_errors=True)
                self.requests.release()
        except FileNotFoundError:
            abort(404)
        except (OSError, ExportError):
            abort(503)
