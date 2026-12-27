"""Carry metadata for remote-only video without trusting archive paths from a backup."""
from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from timeline_metadata import metadata_path, read_metadata, receipt, receipt_path
from .backup import _json, _require
from .media import NAME_RE


def _validate_job(settings, row, namespace):
    path = Path(row["path"])
    cid, uid, day = row["camera"], row["user_id"], row["day"]
    _require(type(cid) is int and type(uid) is int and cid > 0 and uid >= 0)
    _require(date.fromisoformat(day).isoformat() == day and NAME_RE.fullmatch(path.name))
    base = Path(settings.local_root)
    target = base / str(uid) / f"camera-{cid}" / f"Tapo {day}" / path.name
    _require(str(target) == row["path"], "backup_incompatible")
    _require(not any(p.is_symlink() for p in (target, *target.parents[:4])))
    prefix = f"akealens-{namespace}/camera-{cid}/{day}/"
    _require(re.fullmatch(re.escape(prefix) + r"[0-9a-f]{32}-" + re.escape(path.name), row["object"]))
    identity = json.loads(row["identity"])
    _require(len(identity) == 4 and all(type(n) is int for n in identity) and identity[2] == row["size"] > 0)
    _require(row["status"] in ("waiting", "copy", "expired", "remote", "delete"))
    return path


def _rows(settings, db):
    with closing(sqlite3.connect(db)) as c:
        c.row_factory = sqlite3.Row
        cfg = c.execute("SELECT value FROM application_meta WHERE key='nas'").fetchone()
        namespace = json.loads(cfg[0]).get("namespace") if cfg else None
        for row in c.execute("SELECT j.*, c.user_id FROM nas_jobs j LEFT JOIN cameras c ON j.camera=c.id "
                             "ORDER BY path"):
            _require(namespace)
            path = _validate_job(settings, row, namespace)
            if row["status"] in ("copy", "remote"):
                _require(re.fullmatch("[0-9a-f]{64}", row["checksum"]))
                yield row, path


def write_catalog(settings, db, dest):
    with dest.open("xb") as out:
        for row, path in _rows(settings, db):
            proof = receipt(path)
            _require(proof["identity"] == json.loads(row["identity"]), "backup_busy")
            out.write(_json([row["object"], proof, read_metadata(path)]) + b"\n")
            _require(out.tell() <= 512 * 1024**2, "backup_failed")


def _publish_if_missing(target, data):
    if target.exists() or target.is_symlink():
        return
    with tempfile.NamedTemporaryFile(dir=target.parent) as temp:
        temp.write(_json(data))
        temp.flush()
        os.fsync(temp.fileno())
        try:
            os.link(temp.name, target)
        except FileExistsError:
            pass


def check_catalog(settings, db, src, *, publish=False):
    # Validate strictly in lockstep with the DB. At approval the local database
    # may have newer authoritative jobs. Never resurrect a superseded receipt.
    with src.open("rb") as stream:
        for row, path in _rows(settings, db):
            obj, proof, metadata = json.loads(stream.readline(256 * 1024))
            _require(obj == row["object"] and proof["identity"] == json.loads(row["identity"]))
            _require(len(_json(proof)) <= 65536 and (metadata is None or len(_json(metadata)) <= 65536))
            if publish and not path.exists():
                if receipt_path(path).exists() and receipt(path)["identity"] != proof["identity"]:
                    continue
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if metadata is not None:
                    _publish_if_missing(metadata_path(path), metadata)
                _publish_if_missing(receipt_path(path), proof)
        _require(not stream.read(1))
