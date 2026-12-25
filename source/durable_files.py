"""Durable publication helpers for recording files and their metadata."""
import json
import os
import tempfile


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ensure_dir(path):
    if path.is_dir():
        return
    ensure_dir(path.parent)
    path.mkdir(exist_ok=True)
    sync_dir(path.parent)


def sync_file(path):
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def publish(part, target):
    sync_file(part)
    part.replace(target)
    sync_dir(target.parent)


def write_json(target, data):
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, target)
        sync_dir(target.parent)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass
