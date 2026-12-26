"""Own one FFmpeg child, its live registration and its pipe readers."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager, ExitStack
import os
import subprocess
from threading import Thread
from typing import IO

from akealens.live_source import RecorderFeed
from camera_context import CameraContext
from .contracts import Evidence, VideoReport


def _reap(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class Readers:
    def __init__(self) -> None:
        self.threads: list[tuple[Thread, float]] = []

    def finish(self, *pipes: IO[str] | None) -> None:
        for thread, timeout in self.threads:
            thread.join(timeout=timeout)
        # Never block shutdown on the lock of a reader still draining a pipe.
        if not any(thread.is_alive() for thread, _ in self.threads):
            for pipe in pipes:
                if pipe is not None:
                    pipe.close()

    def start(self, target: Callable, *args, timeout: float) -> None:
        thread = Thread(target=target, args=args, daemon=True)
        thread.start()
        # A failed start must never be masked by joining an unstarted thread.
        self.threads.append((thread, timeout))


@contextmanager
def running(ctx: CameraContext, command: list[str], feed: RecorderFeed | None,
            video_report: VideoReport | None,
            emit: Evidence) -> Iterator[tuple[subprocess.Popen[str], Readers]]:
    with ExitStack() as cleanup:
        # Unwind in reverse order. Even a failed publish/retire must reap the
        # child before draining the pipes and clearing the video indicator.
        try:
            proc = subprocess.Popen(
                command, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if video_report else None,
                env={**os.environ, "TZ": "UTC", "no_proxy": "127.0.0.1"},
                stderr=subprocess.PIPE, text=True, errors="replace")
        except OSError as exc:
            if feed:
                feed.retire(ctx)
            emit("launch_failed", exc.errno)
            raise
        readers = Readers()
        if video_report:
            cleanup.callback(video_report, None)
        cleanup.callback(readers.finish, proc.stdout, proc.stderr)
        cleanup.callback(_reap, proc)
        if feed:
            cleanup.callback(feed.retire, ctx)
            feed.publish(ctx)
        yield proc, readers
