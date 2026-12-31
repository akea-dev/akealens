"""Isolated paired RTSP recording, queue pressure and concurrent decoder exercise."""
from run import (CameraContext, CameraWorker, ExitStack, LocalStorage, MemoryBudget,
                 Path, SegmentReceiver, SegmentSpool, SimpleNamespace, camera,
                 decode, queue, read_metadata, replace, subprocess, sys,
                 tempfile, threading, time)
from akealens.integrity import RecordingIntegrity
from akealens.stream_diagnostics import Stream,collect
from akealens.db import Database
from akealens.timeline import Indexer,current_key
from akealens.cameras import camera_data_dir
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3


def run():
    with ExitStack() as stack:
        root=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        ram=Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/dev/shm')))
        db=Database(root/'test.db')
        db.migrate()
        settings=SimpleNamespace(ram_buffer_enabled=True,data_dir=root/'data',local_root=str(root/'out'))
        budget=MemoryBudget(settings, ram, lambda _: True, constraints=lambda: [('linux', 1000, 50)])
        uid=db.add_user('local','admin','Admin','admin')
        state=dict(db=db,settings=settings)
        audit=RecordingIntegrity(state)
        # New installations leave monitoring off. This lab must exercise
        # admission, a busy SQLite writer and recovery for both cameras.
        audit.set_enabled(True)
        audit.start()
        rec=SegmentReceiver()
        stack.callback(rec.close)
        indexed=set()
        idx=Indexer(threading.RLock(),on_validation=indexed.add)
        workers=[]
        for name in ('A','B'):
            cam,port=camera(stack,0)
            cid=db.add_camera(uid,name,'127.0.0.1',port,2020,'stream1','','')
            data=camera_data_dir(settings,db.camera_by_id(cid))
            store=LocalStorage(root/'out'/data.parent.name/data.name,'Tapo')
            ctx=CameraContext(name,'127.0.0.1',port=port,data_dir=data,segment=2,pre=3,post=2,rotation_default=10,storage=store)
            ctx.ensure_dirs()
            sp=SegmentSpool(ctx,budget)
            stack.callback(sp.close)
            sp.diagnostics=audit.streams[cid]=Stream(audit,cid,2)
            ctx=replace(ctx,segment_spool=sp,segment_url=rec.register(sp))
            w=CameraWorker(ctx,lambda *_:None)
            q=queue.Queue()
            w.start(q,archive_interval=1)
            stack.callback(lambda w=w:w.stop() if w.alive else None)
            workers.append((cid,ctx,q,w))
        def tick():
            collect(audit)
            for p in sorted((root/'out').rglob('*.mp4')):
                if p not in indexed:
                    idx.process(root/'index.db',p,current_key(p),None)
            time.sleep(.15)
        end=time.monotonic()+45
        while not all(ctx.segment_spool.completed>=4 for _,ctx,_,_ in workers):
            assert time.monotonic()<end
            tick()
        def signal(active):
            for cid,ctx,q,w in workers:
                now=time.time()
                audit.submit(cid,ctx,now,(('ismotion',active,'','changed'),))
                q.put((now,'IsMotion',active))
        signal(True)
        begin=time.monotonic()
        with closing(sqlite3.connect(db.path)) as lock:
            lock.execute('BEGIN IMMEDIATE')
            audit.drain()
            assert audit.retries and len(audit.pending)==len(workers)
            for cid,ctx,q,w in workers:
                for i in range(100):ctx.segment_spool.observe('segment',root/'absent.mp4')
            audit.next_stream_flush=0
            workers[0][1].segment_spool.observe('late')
            try:collect(audit)
            except sqlite3.OperationalError: print('deferred SQLite diagnostics')
            lock.rollback()
        browser=None
        while time.monotonic()-begin<30:
            if time.monotonic()-begin>11 and browser is None:
                browser=subprocess.Popen([sys.executable,str(Path(__file__).resolve().parents[1]/'episode_browser.py')],stdin=subprocess.DEVNULL)
                stack.callback(lambda: browser.kill() if browser.poll() is None else None)
            audit.drain()
            tick()
        signal(False)
        end=time.monotonic()+40
        while sum(bool(read_metadata(p).get('final')) for p in indexed)<2:
            assert time.monotonic()<end
            audit.drain()
            tick()
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda w:w.stop(),[w for *_,w in workers]))
        audit.drain()
        for cid,ctx,q,w in workers:
            assert w.drain.durable and not w.alive
            clips=list(ctx.storage.root.rglob('*.mp4'))
            assert len(clips) >= 2
            assert sum(bool(read_metadata(p).get('final')) for p in clips if p in indexed)==1
            for p in clips:
                decode(p)
                meta = read_metadata(p)
                assert meta.get('clock') == 'receive', meta
                print("segment coverage", cid, meta.get("part"), meta.get("segments"), meta.get("gaps"))
            print(cid,len(clips),[read_metadata(p).get('gaps',[]) for p in clips],ctx.segment_spool.diagnostics.summary())
        assert browser.wait(timeout=45)==0
        receipts=[(r['camera'],r['state']) for r in db._all(
            'SELECT camera,state FROM detection_events ORDER BY camera,id')]
        print('indexed',len(indexed),'receipts',receipts,'fallbacks',budget.snapshot()['fallbacks'])
        assert receipts==[(cid,active) for cid,*_ in workers for active in (1,0)]
        assert not audit.pending and not audit.failures
        assert budget.snapshot()['fallbacks']>0


if __name__ == '__main__':
    run()
