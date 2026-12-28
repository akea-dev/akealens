"""Run on a local temporary filesystem. No camera, playback or network access."""

from datetime import datetime, timedelta
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
import threading
from time import perf_counter_ns, thread_time_ns
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens import integrity, retention
from akealens.cameras import camera_data_dir
from akealens.db import Database
from akealens_storage.local import LocalStorage
from camera_context import CameraContext
from recording_validation import Media, media_identity
from timeline_index import store_duration
from timeline_metadata import file_key, read_metadata, write_metadata


def repeat(exercise):
    rows = [exercise() for _ in range(7)]
    return {key: round(median(row[key] for row in rows), 2) for key in rows[0]}


def retention_cases(root, db):
    now = datetime(2026, 12, 25, 12)
    settings = SimpleNamespace(local_root=root, data_dir=root, local_keep_days=30, disk_min_free_gb=0)
    stores = [LocalStorage(root / "1" / f"camera-{i}", "Tapo") for i in (1, 2)]
    count = 6314
    for i in range(count):
        at = now - timedelta(days=24) + timedelta(seconds=i*300)
        folder = stores[i%2]._folder(at.date().isoformat())
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"Tapo {at:%Y-%m-%d} event {at:%H-%M-%S}_{int(at.timestamp()*1e6)}.mp4").write_bytes(b"x")

    def inspect(trim):
        settings.local_quota_gb = (count-trim)/retention.GB if trim else 0
        removed = []

        def remove(storage, item):
            removed.append(storage._folder(item.day) / item.name)
            return storage.remove(item.day, item.name)

        with patch.object(retention, 'local_storages', return_value=stores), patch.object(retention, '_remove', remove):
            start = thread_time_ns()
            state = retention.run_local_retention(settings, db, None, None, now)
            cpu = thread_time_ns() - start
        assert state["shared"]["trimmed"] == len(removed) == trim
        assert state["shared"]["used"] == count-trim
        for path in removed:
            path.write_bytes(b"x")
        return dict(cpu_ms=cpu/1e6, removed=trim)

    return {name: repeat(lambda: inspect(trim)) for name, trim in (("quiet", 0), ("trim", 12))}


def integrity_cases(root, db):
    settings = SimpleNamespace(local_root=root/"videos", data_dir=root)
    user = db.add_user("local", "admin", "Admin", "admin")
    cid = db.add_camera(user, "camera", "127.0.0.1", 554, 2020, "stream1", "x", "y")
    camera = db.camera_by_id(cid)
    data = camera_data_dir(settings, camera)
    ctx = CameraContext("camera", "127.0.0.1", data_dir=data, pre=2, post=2, segment=2)
    ctx.ensure_dirs()
    monitor = integrity.RecordingIntegrity({"db": db, "settings": settings}, lambda: 1797148800.)
    monitor.set_enabled(True)
    monitor.start()
    starts = [1797149000 + i*140 for i in range(80)]
    for at in starts:
        day = datetime.fromtimestamp(at).date()
        folder = settings.local_root / data.parent.name / data.name / f"Tapo {day}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Tapo {day} event 00-00-00_{at*1000000}.mp4"
        path.write_bytes(b"x")
        write_metadata(path, dict(version=1, start=at, motion=at, requested_end=at+128,
                                  clock="receive", segments=[[at+j, 2] for j in range(0, 128, 2)]))
        assert store_duration(data/"timeline-index.sqlite3", path, file_key(path), Media(128, ()),
                              read_metadata(path), media_identity(path.stat()))

    def check(distinct):
        inventory, opened, latencies = {}, [], []
        ready = threading.Event()

        def counted(path):
            opened.append(path)
            ready.set()
            return read_metadata(path)

        def capture():
            if ready.wait(5):
                for i in range(80):
                    start = perf_counter_ns()
                    monitor.submit(cid, ctx, starts[0]+i, (("ismotion", True, "", "changed"),))
                    latencies.append((perf_counter_ns()-start)/1000)

        thread = threading.Thread(target=capture)
        thread.start()
        with patch.object(integrity, "read_metadata", counted):
            start = thread_time_ns()
            for i, at in enumerate(starts):
                t = at if distinct else starts[0]+i
                window = dict(camera=cid, start=t, end=t+2, status="covered", end_reason="closed", segment=2)
                assert monitor.verify(window, camera, starts[-1]+1000, inventory)[0] == "covered"
            cpu = thread_time_ns()-start
        thread.join()
        assert len(latencies) == monitor.ingress.qsize() == 80
        for _ in range(3):
            monitor.drain()
        assert monitor.ingress.empty() and not monitor.pending
        return dict(cpu_ms=cpu/1e6, opens=len(opened), repeats=len(opened)-len(set(opened)),
                    submit_p95_us=sorted(latencies)[75])

    return {"same": repeat(lambda: check(False)), "distinct": repeat(lambda: check(True))}


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = Database(root / "app.sqlite3")
        try:
            db.migrate()
            print(json.dumps(dict(integrity=integrity_cases(root, db),
                                  retention=retention_cases(root / "archive", db)), indent=2))
        finally:
            db.close()
