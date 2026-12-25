"""Two real workers sharing RAM and receiver with separate archive indexes. Run separately from discovery."""

import socket
from run import (
    CameraContext,
    CameraWorker,
    ExitStack,
    LocalStorage,
    MemoryBudget,
    Path,
    SegmentReceiver,
    SegmentSpool,
    SimpleNamespace,
    queue,
    read_metadata,
    replace,
    subprocess,
    tempfile,
    threading,
    time,
)
from akealens.integrity import RecordingIntegrity
from akealens.stream_diagnostics import Stream, collect
from akealens.db import Database
from akealens.timeline import Indexer, current_key
from akealens.cameras import camera_data_dir
from concurrent.futures import ThreadPoolExecutor
from vfr import encode, serve


def run():
    with ExitStack() as stack:
        pool = stack.enter_context(ThreadPoolExecutor(2))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        ram = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/dev/shm")))
        db = Database(root / "test.db")
        db.migrate()
        settings = SimpleNamespace(
            ram_buffer_enabled=True,
            ram_buffer_mib=8,
            data_dir=root / "data",
            local_root=str(root / "out"),
        )
        budget = MemoryBudget(settings, ram, lambda _: True)
        uid = db.add_user("local", "admin", "Admin", "admin")
        audit = RecordingIntegrity(dict(db=db, settings=settings))
        # Fresh installations leave integrity monitoring off. The lab needs
        # both the recorder start counter and the motion windows.
        audit.set_enabled(True)
        audit.start()
        rec = SegmentReceiver()
        stack.callback(rec.close)
        published = set()
        idx = Indexer(threading.RLock())
        workers = []
        for name in ("stable", "switch"):
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(15)
            sock.listen()
            port = sock.getsockname()[1]
            task = pool.submit(serve, sock, encode(name, 210), name, 0)
            cid = db.add_camera(uid, name, "127.0.0.1", port, 2020, "stream1", "", "")
            data = camera_data_dir(settings, db.camera_by_id(cid))
            store = LocalStorage(root / "out" / data.parent.name / data.name, "Tapo")
            ctx = CameraContext(
                name,
                "127.0.0.1",
                port=port,
                data_dir=data,
                segment=5,
                pre=5,
                post=25,
                rotation_default=120,
                storage=store,
            )
            ctx.ensure_dirs()
            sp = SegmentSpool(ctx, budget)
            stack.callback(sp.close)
            sp.diagnostics = audit.streams[cid] = Stream(audit, cid, 5)
            ctx = replace(ctx, segment_spool=sp, segment_url=rec.register(sp))
            w = CameraWorker(ctx, lambda *_: None)
            q = queue.Queue()
            w.start(q, archive_interval=1)
            stack.callback(lambda w=w: w.stop() if w.alive else None)
            workers.append((cid, ctx, q, w, task))

        def tick():
            audit.drain()
            collect(audit)
            for p in sorted((root / "out").rglob("*.mp4")):
                if p not in published and read_metadata(p):
                    ctx = next(
                        c
                        for _, c, _, _, _ in workers
                        if p.is_relative_to(c.storage.root)
                    )
                    idx.process(
                        ctx.data_dir / "timeline-index.sqlite3", p, current_key(p), None
                    )
                    # Already indexed hard links do not trigger on_validation.
                    published.add(p)
            time.sleep(0.2)

        end = time.monotonic() + 40
        while not all(ctx.segment_spool.completed >= 2 for _, ctx, _, _, _ in workers):
            assert time.monotonic() < end
            tick()

        def signal(active):
            for cid, ctx, q, w, task in workers:
                now = time.time()
                audit.submit(cid, ctx, now, (("ismotion", active, "", "changed"),))
                q.put((now, "IsMotion", active))

        signal(True)
        print("motion", flush=True)
        begin = time.monotonic()
        while time.monotonic() - begin < 122:
            tick()
        signal(False)
        end = time.monotonic() + 60
        while sum(bool(read_metadata(p).get("final")) for p in published) < 2:
            assert time.monotonic() < end
            tick()
        with ThreadPoolExecutor(2) as stops:
            list(stops.map(lambda w: w.stop(), [r[3] for r in workers]))
        # Let settlement deadlines elapse without waiting several more minutes.
        audit.clock = lambda: time.time() + 500
        audit.reconcile()
        for cid, ctx, q, w, task in workers:
            assert w.drain.durable and not w.alive
            clips = sorted(ctx.storage.root.rglob("*.mp4"))
            print(
                ctx.name,
                "sent",
                len(task.result()),
                "starts",
                ctx.segment_spool.diagnostics.starts,
                "clips",
                len(clips),
                "windows",
                db._all(
                    "SELECT status,reason FROM detection_windows WHERE camera=?", (cid,)
                ),
                "alerts",
                len(audit.report(cid, 1, 0, True, overview=True)["cards"]),
            )
            assert len(clips) >= 2
            assert db._one("SELECT id FROM detection_windows WHERE camera=?", (cid,)), ctx.name
            assert not audit.report(cid, 1, 0, True, overview=True)["cards"]
            assert not db._all(
                "SELECT id FROM detection_windows WHERE camera=? AND status='pending'",
                (cid,),
            )
            for p in clips:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-xerror",
                        "-i",
                        p,
                        "-fps_mode",
                        "passthrough",
                        "-enc_time_base",
                        "1:90000",
                        "-f",
                        "null",
                        "-",
                    ],
                    check=True,
                    timeout=20,
                )
                stamps = subprocess.check_output(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-select_streams",
                        "v",
                        "-show_entries",
                        "packet=pts",
                        "-of",
                        "csv=p=0",
                        p,
                    ]
                )
                pts = [int(x) for x in stamps.splitlines()]
                assert pts and all(a < b for a, b in zip(pts, pts[1:]))
                meta = read_metadata(p)
                print(
                    meta.get("part"),
                    meta.get("clock"),
                    len(meta.get("segments", [])),
                    meta.get("gaps"),
                )
            assert ctx.segment_spool.diagnostics.starts == 1


if __name__ == "__main__":
    run()
