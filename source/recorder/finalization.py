"""Share a small number of clip assembly slots across the app and its lab worker."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
import tempfile
import threading

from akealens.capacity_metrics import cgroup, cpu_capacity


class Busy(Exception):
    """Leave the clip in its camera's journal and try again on the next tick."""


_lock = threading.Lock()
_directory = None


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
            yield
            return
    raise Busy
