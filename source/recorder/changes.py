"""Optional Linux change detection. A missing or failed watch is never proof."""
import ctypes
import os
import struct

# linux/inotify.h
MODIFY, ATTRIB, CLOSE_WRITE = 0x02, 0x04, 0x08
MOVED_FROM, MOVED_TO, CREATE, DELETE = 0x40, 0x80, 0x100, 0x200
DELETE_SELF, MOVE_SELF, DONT_FOLLOW = 0x400, 0x800, 0x02000000
CONTENT = MODIFY | ATTRIB | CLOSE_WRITE | DELETE_SELF | MOVE_SELF
DIRECTORY = CONTENT | MOVED_FROM | MOVED_TO | CREATE | DELETE
_EVENT = struct.Struct('iIII')


class Watch:
    """A single nonblocking watch. Callers accept only an exact expected batch."""

    def __init__(self, path, mask):
        self.fd = None
        try:
            libc = ctypes.CDLL(None)
            fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if fd >= 0:
                self.fd = fd
                self.key = libc.inotify_add_watch(fd, os.fsencode(path), mask | DONT_FOLLOW)
                if self.key < 0:
                    self.close()
        except (AttributeError, OSError):
            self.close()

    def matches(self, expected=None):
        if self.fd is None:
            return False
        try:
            batch = os.read(self.fd, 4096)
        except BlockingIOError:
            return expected is None
        except OSError:
            self.close()
            return False
        return expected is not None and batch == _EVENT.pack(self.key, expected, 0, 0)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
