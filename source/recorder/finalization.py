"""Share a small number of clip assembly slots across the app and its lab worker."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
import tempfile
import threading
from time import monotonic

from akealens.capacity_metrics import cgroup, cpu_capacity


class Busy(Exception):
    """Leave the clip in its camera's journal and try again on the next tick."""


_lock = threading.Lock()
_directory = None

# Each process has its own recorder threads and export worker. Never take
# a file slot to test availability: even a brief reservation can deny capture.
_activity = threading.Condition()
_active = 0
EXPORT_WAIT_SECONDS = 10


def yield_to_recorders(deadline, check_cancelled):
    """Defer optional work once, within the export's own time budget."""
    until = min(deadline, monotonic() + EXPORT_WAIT_SECONDS)
    with _activity:
        if not _active:
            return
    while True:
        # The callback can acquire an export lock. Keep it outside the
        # condition used by the recorder to announce entry and completion.
        check_cancelled()
        with _activity:
            remaining = until - monotonic()
            if not _active or remaining <= 0:
                return
            _activity.wait(min(.2, remaining))


def directory():
    # A private directory per installation process, passed to its capacity
    # child. No persistent files in the archive and no stale locks after exit.
    global _directory
    with _lock:
        if _directory is None:
            _directory = tempfile.TemporaryDirectory(prefix='akealens-assembly-')
        return _directory.name


@contextmanager
def slot(shared=None):
    global _active
    # One concurrent remux + verification per two CPUs. Keep headroom for
    # ingest, callbacks and playback. Each open owns an independent flock.
    root = Path(shared or directory())
    # Recheck visible limits at admission. A changed quota can reduce future
    # parallelism without interrupting an assembly that already owns a lock.
    for number in range(max(1, int(cpu_capacity(cgroup())) // 2)):
        with (root / str(number)).open('a') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            with _activity:
                _active += 1
            try:
                yield
            finally:
                with _activity:
                    _active -= 1
                    if not _active:
                        _activity.notify_all()
            return
    raise Busy
