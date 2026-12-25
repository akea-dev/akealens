"""Local storage only; keep the established on-disk layout."""
import hashlib
from dataclasses import dataclass
from pathlib import Path
from akealens_storage.local import LocalStorage

@dataclass(frozen=True)
class Resolved:
    root: str
    kind: str = "local"
    notice = None

    def signature(self):
        return hashlib.sha256(self.root.encode()).hexdigest()[:16]


def resolve(settings, db, vault, user_id):
    return Resolved(settings.local_root)


def build(resolved, settings, ctx, resolver=None):
    return LocalStorage(Path(resolved.root) / ctx.data_dir.parent.name / ctx.data_dir.name, ctx.playlist_prefix)
