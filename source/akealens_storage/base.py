"""Local archive file naming and interface."""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

VIDEO_SUFFIXES = ('.mp4', '.mov')
# Publication and archive mutations must agree on the possible numeric offsets.
ARCHIVE_NAME_SLOTS = 128
PENDING_NAME = re.compile(r'(\d{6})(?:_(\d{1,18}))?\.(mp4|mov)')


def sidecar_stem(name):
    # Keep historic MP4 names. An MOV can share its timestamp with an MP4.
    return name[:-4] if name.endswith('.mp4') else name


CHUNK = 1024 * 1024
_MAX_NAME = 150


class StorageError(Exception):
    """A destination failed in a way worth showing to the user as is."""


@dataclass(frozen=True)
class StoredItem:
    name: str
    day: str
    size: Optional[int]
    modified: str
    url: Optional[str]


def safe_filename(title):
    """A remote file name that is safe on every destination: no separators, colons or control characters."""
    stem = title[:-4] if title.lower().endswith(".mp4") else title
    stem = stem.replace(":", "-")
    stem = "".join(c if (c.isalnum() or c in " ._-()") else "_" for c in stem)
    stem = stem.lstrip(". ")[:_MAX_NAME].rstrip(" ")
    return f"{stem or 'video'}.mp4"


def day_folder(prefix, day):
    return f"{prefix} {day}"


DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def sidecar_name(name):
    """The chapters file next to a video: 'x.mp4' -> 'x.chapters.txt'."""
    return f"{sidecar_stem(name)}.chapters.txt"


class Storage:
    kind = ""

    def check(self) -> None:
        raise NotImplementedError

    def put(self, path: Path, day: str, title: str, description: str = "") -> StoredItem:
        raise NotImplementedError

    def days(self, limit: int = 10) -> list:
        raise StorageError(f"{self.kind} cannot list recordings")

    def list_day(self, day: str) -> list:
        raise StorageError(f"{self.kind} cannot list recordings")

    def open(self, day: str, name: str, start: int = 0, end: Optional[int] = None) -> tuple:
        """(chunks, total size); `end` is inclusive, None means the end of the file."""
        raise StorageError(f"{self.kind} cannot play recordings")


