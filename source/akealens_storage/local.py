"""A folder on the machine running the server."""
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from durable_files import ensure_dir, publish
from timeline_metadata import file_key, metadata_path, write_metadata

from .base import VIDEO_SUFFIXES, sidecar_stem, CHUNK, DAY_RE, Storage, StorageError, StoredItem, day_folder, safe_filename, sidecar_name


def _when(path):
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


class LocalStorage(Storage):
    kind = "local"

    def __init__(self, root: Path, prefix: str):
        self.root, self.prefix = Path(root), prefix
        self._day_re = re.compile(rf"^{re.escape(prefix)} ({DAY_RE.pattern})$")

    def _folder(self, day):
        return self.root / day_folder(self.prefix, day)

    def check(self):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.root, prefix=".akealens-probe-") as probe:
                probe.write(b"ok")
                probe.flush()
        except OSError as err:
            raise StorageError(f"cannot write to {self.root}: {err.strerror or err}") from err

    def put(self, path, day, title, description="", metadata=None):
        name = safe_filename(title)
        if Path(path).suffix == '.mov':
            name = name[:-4] + '.mov'
        folder = self._folder(day)
        part, final = folder / f"{name}.part", folder / name
        try:
            ensure_dir(folder)
            part.unlink(missing_ok=True)
            try:
                # Avoid duplicate data writes on the same filesystem.
                os.link(path, part)
            except OSError:
                # Fallback for a different filesystem.
                shutil.copyfile(path, part)

            # Publish metadata before video; the archive sees only complete recordings.
            if metadata is not None:
                write_metadata(final, metadata)
            else:
                metadata_path(final).unlink(missing_ok=True)
            publish(part, final)
            part.unlink(missing_ok=True)
            if description:
                (folder / sidecar_name(name)).write_text(description, encoding="utf-8")
        except OSError as err:
            part.unlink(missing_ok=True)
            raise StorageError(f"could not save {name}: {err.strerror or err}") from err
        return StoredItem(name, day, final.stat().st_size, _when(final), None)

    def inventory(self, *, include_keys=False, include_videos=True, unresolved=None, visit=None, sizes=None):
        """One directory pass for the quota, archive list and optional duration keys."""
        items, keys, used = [], [], 0
        if not self.root.is_dir():
            return items, keys, used
        initial = self.root.stat().st_mtime_ns if visit else None
        for folder in self.root.iterdir():
            if visit:
                visit()
            day = self._day_re.fullmatch(folder.name)
            if not day or folder.is_symlink() or not folder.is_dir():
                continue
            try:
                stamp = folder.stat().st_mtime_ns if visit else None
                # Keep only one day of names when quota accounting is requested.
                videos, extras = set(), {}
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if visit:
                            visit()
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        used += info.st_size
                        if sizes is not None:
                            sizes[day[1], entry.name] = info.st_size
                        if unresolved is not None:
                            if entry.name.endswith(VIDEO_SUFFIXES):
                                videos.add(sidecar_stem(entry.name))
                            elif entry.name.endswith(('.mp4.nas', '.mov.nas')):
                                videos.add(sidecar_stem(entry.name[:-4]))
                            else:
                                extras[entry.name] = info.st_size
                        if include_videos and entry.name.endswith(VIDEO_SUFFIXES):
                            modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M")
                            items.append(StoredItem(entry.name, day[1], info.st_size, modified, None))
                            if include_keys:
                                keys.append(file_key(entry.path, info))
                if visit and folder.stat().st_mtime_ns != stamp:
                    raise OSError("archive changed during preview")
                if unresolved is not None:
                    for name, size in extras.items():
                        if not any(name.endswith(ext) and name[:-len(ext)] in videos
                                   for ext in ('.chapters.txt', '.timeline.json')):
                            unresolved(size)
            except FileNotFoundError:
                if visit:
                    raise
                continue
        if visit and self.root.stat().st_mtime_ns != initial:
            raise OSError("archive changed during preview")
        return items, keys, used

    def videos(self):
        """Every video, the oldest first (by day, then name)."""
        items, _, _ = self.inventory()
        return sorted(items, key=lambda item: (item.day, item.name))

    def usage(self):
        """Include video and sidecar bytes in archive usage."""
        _, _, used = self.inventory(include_videos=False)
        return used

    def remove(self, day, name):
        """Delete one video with its chapter file (and the day's folder once empty). Returns the bytes freed."""
        if not DAY_RE.fullmatch(day) or name != Path(name).name or not name.endswith(VIDEO_SUFFIXES) or name in ("", ".", ".."):
            raise StorageError("no such recording")
        folder = self._folder(day)
        freed = 0
        for path in (folder / name, folder / sidecar_name(name), metadata_path(folder / name)):
            if path.is_file() and not path.is_symlink():
                freed += path.stat().st_size
                path.unlink()
        try:
            folder.rmdir()
        except OSError:
            pass                      # other videos are still in it
        return freed

    def days(self, limit=10):
        if not self.root.is_dir():
            return []
        found = [m.group(1) for entry in self.root.iterdir() if entry.is_dir() and (m := self._day_re.match(entry.name))]
        return sorted(found, reverse=True)[:limit]

    def list_day(self, day):
        folder = self._folder(day)
        if not folder.is_dir():
            return []
        return [StoredItem(p.name, day, p.stat().st_size, _when(p), None) for p in sorted(
            p for p in folder.iterdir() if p.suffix in VIDEO_SUFFIXES and not p.is_symlink() and p.is_file())]

    def open(self, day, name, start=0, end=None):
        path = self._folder(day) / name
        if name != Path(name).name or name in ("", ".", "..") or not path.is_file():
            raise StorageError("no such recording")
        total = path.stat().st_size
        last = total - 1 if end is None else min(end, total - 1)
        handle = open(path, "rb")

        def chunks():
            with handle:
                handle.seek(start)
                left = last - start + 1
                while left > 0:
                    data = handle.read(min(CHUNK, left))
                    if not data:
                        break
                    left -= len(data)
                    yield data

        return chunks(), total
