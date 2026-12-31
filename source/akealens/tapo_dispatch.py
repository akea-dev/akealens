"""One private worker per request. The request thread owns all authorizations."""

import json
import os
import selectors
import subprocess
import time


def guarded_worker(args, payload, authorize, env, cwd, timeout=45):
    """The worker must ask again after each live preflight, just before dispatch."""
    limit = time.monotonic() + timeout
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, cwd=cwd) as child, selectors.DefaultSelector() as poll:
        try:
            child.stdin.write(json.dumps(payload).encode() + b'\n')
            child.stdin.flush()
            poll.register(child.stdout, selectors.EVENT_READ)
            buf = b''
            while poll.select(max(0, limit - time.monotonic())):
                part = os.read(child.stdout.fileno(), 8192)
                if not part:
                    break
                buf += part
                if len(buf) > 131072:
                    raise ValueError
                if buf == b'authorize\n':
                    if not authorize():
                        return {'error': 'tapo_denied'}
                    child.stdin.write(b'allow\n')
                    child.stdin.flush()
                    buf = b''
            else:
                raise subprocess.TimeoutExpired(args, timeout)
            if child.wait(timeout=max(0, limit - time.monotonic())):
                raise ValueError
            return json.loads(buf)
        finally:
            if child.poll() is None:
                child.kill()
