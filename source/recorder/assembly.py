"""Local FFmpeg concat syntax and bounded, path-free assembly diagnostics."""
from selectors import DefaultSelector, EVENT_READ
import subprocess
import time

from .errors import classify_error


def concat_entry(path):
    # Inside a quoted ffconcat string all characters are literal. Leave
    # quotes, escape one apostrophe outside them, then resume quoting.
    name = path.resolve().as_posix()
    if '\r' in name or '\n' in name:
        raise ValueError('FFmpeg segment path contains a line break')
    return "file '" + name.replace("'", "'\\''") + "'\n"


def _failure(code, tail):
    if code < 0:
        return 'terminated'
    text = tail.decode('utf-8', errors='replace').lower()
    for phrase, reason in (('no space left', 'storage full'), ('permission denied', 'permission denied'),
                           ('invalid data', 'invalid media'), ('error opening output', 'output open'),
                           ('impossible to open', 'input open'), ('error opening input', 'input open'),
                           ('no such file', 'input open'), ('error writing', 'output write')):
        if phrase in text:
            return reason
    return classify_error(text)


def _wait(proc, timeout):
    # Only retain a small diagnostic tail. A partial line must not block the
    # deadline and a verbose process must not fill the pipe while we wait.
    deadline = time.monotonic() + timeout
    tail = b''
    with DefaultSelector() as selector:
        selector.register(proc.stderr, EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                raise subprocess.TimeoutExpired('FFmpeg clip assembly', timeout)
            chunk = proc.stderr.read1(8192)
            if not chunk:
                break
            tail = (tail + chunk)[-8192:]
    code = proc.wait(timeout=max(0, deadline - time.monotonic()))
    if code:
        reason = _failure(code, tail)
        raise subprocess.CalledProcessError(code, f'FFmpeg clip assembly ({reason})')


def run_assembly(command, drain, *, timeout=600):
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE) as proc:
        if drain is not None:
            drain.assembly = proc
        try:
            _wait(proc, timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            # Popen.wait includes the entire private command in its exception.
            raise subprocess.TimeoutExpired('FFmpeg clip assembly', timeout) from None
        except OSError:
            # A broken diagnostic pipe must not leave a blocked child behind.
            proc.kill()
            raise
        finally:
            if drain is not None:
                drain.assembly = None
