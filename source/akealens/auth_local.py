"""Local accounts: password hashing and a small in-memory limiter for login attempts."""
import re
import threading
import time

from werkzeug.security import check_password_hash, generate_password_hash

MIN_PASSWORD_LENGTH = 8
# checked when the user does not exist, so an unknown name takes as long as a wrong password
_DUMMY_HASH = generate_password_hash("not-a-real-password", method="scrypt")
# Only accept work factors emitted by Akealens. A backup must never select
# arbitrary password-check costs. Keep Beta 15 readable if Werkzeug updates.
_METHODS = {"scrypt:32768:8:1", _DUMMY_HASH.partition("$")[0]}


def hash_password(plain):
    if len(plain) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"the password must have at least {MIN_PASSWORD_LENGTH} characters")
    return generate_password_hash(plain, method="scrypt")


def valid_password_hash(hashed):
    if not isinstance(hashed, str):
        return False
    method, _, payload = hashed.partition("$")
    return method in _METHODS and re.fullmatch(r"[A-Za-z0-9]{16}\$[0-9a-f]{128}", payload) is not None


def verify_password(plain, hashed):
    if not valid_password_hash(hashed):
        # Spend the same work on missing and malformed records. The dummy
        # check is never proof of an account password.
        check_password_hash(_DUMMY_HASH, plain)
        return False
    return check_password_hash(hashed, plain)


class LoginLimiter:
    """Too many failures for the same (address, username) in a window block further attempts, even with the
    right password. Kept in memory: a restart clears it, which is acceptable for a small trusted group."""

    def __init__(self, max_failures=5, window=60.0, clock=time.time):
        self.max_failures = max_failures
        self.window = window
        self.clock = clock
        self._failures = {}
        self._lock = threading.Lock()
        self._next_cleanup = 0.0

    def _recent(self, key):
        now = self.clock()
        cutoff = now - self.window
        if now >= self._next_cleanup:
            self._failures = {k: [t for t in stamps if t > cutoff]
                              for k, stamps in self._failures.items() if stamps and stamps[-1] > cutoff}
            self._next_cleanup = now + self.window
        recent = [stamp for stamp in self._failures.get(key, []) if stamp > cutoff]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def blocked(self, key):
        with self._lock:
            return len(self._recent(key)) >= self.max_failures

    def fail(self, key):
        with self._lock:
            recent = self._recent(key)
            if len(recent) < self.max_failures:
                recent.append(self.clock())
            self._failures[key] = recent

    def reset(self, key):
        with self._lock:
            self._failures.pop(key, None)
