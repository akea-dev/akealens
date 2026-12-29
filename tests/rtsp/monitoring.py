"""Loopback monitoring comparison. Run in WSL with the paired RTSP dependencies."""
from run import (CameraContext, CameraWorker, ExitStack, LocalStorage, MemoryBudget,
                 Path, SegmentReceiver, SegmentSpool, SimpleNamespace, camera,
                 decode, queue, replace,
                 tempfile, threading, time)
from akealens.integrity import RecordingIntegrity
from akealens.stream_diagnostics import Stream,collect
from akealens.db import Database
from akealens.cameras import camera_data_dir
from akealens.recorder_incidents import Incidents
import os
import json
import sqlite3
from unittest.mock import patch


class ObservedStream(Stream):
    """Lab counters stay alive across toggles, independently of both consumers."""
    launches = frames = 0

    def observe(self, kind, *values):
        if kind == 'start':
            self.launches += 1
        elif kind == 'frame':
            self.frames = values[0]
        super().observe(kind, *values)



def sample():
    # Parent plus direct FFmpeg subprocesses, excluding synthetic sources.
    pids = {str(os.getpid())}
    for children in Path('/proc/self/task').glob('*/children'):
        try:
            for pid in children.read_text().split():
                if Path('/proc',pid,'comm').read_text().strip()=='ffmpeg':
                    pids.add(pid)
        except OSError:
            pass
    cpu = rss = writes = threads = reads = 0
    for pid in pids:
        root = Path('/proc',pid)
        try:
            fields = (root/'stat').read_text().split()
            io = dict(line.split(': ') for line in (root/'io').read_text().splitlines())
            cpu += int(fields[13])+int(fields[14])
            rss += int(fields[23])*os.sysconf('SC_PAGE_SIZE')
            threads += int(fields[19])
            writes += int(io['write_bytes'])
            reads += int(io['read_bytes'])
        except OSError:
            pass
    return cpu/os.sysconf('SC_CLK_TCK'),rss/1048576,writes,threads,reads


def console_load():
    # Use the existing admin fixture, its own disposable DB and the shared
    # application ring. Never use a real camera, session or deployment.
    import sys
    from concurrent.futures import ThreadPoolExecutor
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from test_admin_overview import AdminOverview
    from akealens.application_log import history
    fixture = AdminOverview()
    fixture.setUp()
    try:
        settings = fixture.state['settings']
        settings.save(dict(log_capacity=50000,log_mode=2,log_keep=False))
        history.configure(settings)
        for i in range(50000):
            history.add('recorder','launch' if i%20==0 else 'stop',1+i%2,10)
        with fixture.admin.session_transaction() as session:
            values = dict(session)
        def fetch(query):
            client = fixture.app.test_client()
            with client.session_transaction() as session:
                session.update(values)
            start = time.monotonic()
            response = client.get('/diagnostics/logs?'+query)
            assert response.status_code==200 and response.cache_control.no_store
            n = len(response.data.splitlines()) if 'txt' in query else len(response.json['rows'])
            assert n>0
            return query,n,round(1000*(time.monotonic()-start),1)
        with ThreadPoolExecutor(3) as pool:
            print('console',list(pool.map(fetch,['txt=1','txt=1&q=launch','q=launch'])),flush=True)
    finally:
        fixture.doCleanups()


def run():
    with ExitStack() as stack:
        statements = 0
        def count(_sql):
            nonlocal statements
            statements += 1
        connect = sqlite3.connect
        def traced(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(count)
            return conn
        stack.enter_context(patch.object(sqlite3, 'connect', traced))
        root=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        ram=Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/dev/shm')))
        db=Database(root/'test.db')
        db.migrate()
        settings=SimpleNamespace(ram_buffer_enabled=True,data_dir=root/'data',local_root=str(root/'out'))
        budget=MemoryBudget(settings, ram, lambda _: True, constraints=lambda: [('linux', 1000, 50)])
        uid=db.add_user('local','admin','Admin','admin')
        state=dict(db=db,settings=settings)
        settings.disk_min_free_gb = 1
        state.update(health=SimpleNamespace(current={}),ping_history=SimpleNamespace(enabled=False))
        incidents=state['incidents']=Incidents(state)
        audit=RecordingIntegrity(state)
        audit.start()
        rec=SegmentReceiver()
        stack.callback(rec.close)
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
            sp.diagnostics=audit.streams[cid]=ObservedStream(audit,cid,2)
            ctx=replace(ctx,segment_spool=sp,segment_url=rec.register(sp))
            w=CameraWorker(ctx,lambda *_:None)
            q=queue.Queue()
            w.start(q,archive_interval=1)
            stack.callback(lambda w=w:w.stop() if w.alive else None)
            workers.append((cid,ctx,q,w))

        supervisor = SimpleNamespace(_stop=threading.Event(), running={
            cid:dict(worker=w) for cid,ctx,q,w in workers})
        incidents.start(supervisor)
        stack.callback(supervisor._stop.set)
        time.sleep(7)
        baseline = not hasattr(incidents,'configure')
        modes = [(True,'standard')] if baseline else [
            (True,'standard'),(True,'off'),(False,'standard'),(False,'off'),(True,'extended')]
        load = os.getenv('MONITORING_EXPORT_TEST')=='1'
        if load:
            modes = [(True,'standard')]
        for motion in ((True,) if load else (False,True)):
            if motion:
                for cid,ctx,q,w in workers:
                    now=time.time()
                    audit.submit(cid,ctx,now,(('ismotion',True,'','changed'),))
                    q.put((now,'IsMotion',True))
            for enabled,mode in modes:
                audit.set_enabled(enabled)
                if not baseline:
                    incidents.configure(mode!='off')
                incidents.mode = (time.time()+600 if mode=='extended' else 0,())
                before = [ctx.segment_spool.completed for _,ctx,_,_ in workers]
                streams = list(audit.streams.values())
                frames = [s.frames for s in streams]
                sql = statements
                start=time.monotonic()
                stats=[]
                if load:
                    console_load()
                while time.monotonic()-start<8:
                    if enabled:
                        audit.drain()
                        collect(audit)
                    stats.append((*sample(),incidents.events.qsize()))
                    time.sleep(.25)
                cpu,ram,write,threads,read,backlog=zip(*stats)
                print(json.dumps(dict(baseline=baseline,motion=motion,integrity=enabled,mode=mode,
                    cpu=round(100*(cpu[-1]-cpu[0])/(time.monotonic()-start-.25),2),
                    rss=round(sum(ram)/len(ram),1),peak=round(max(ram),1),
                    written=write[-1]-write[0],read=read[-1]-read[0],threads=max(threads),
                    backlog=max(backlog),errors=incidents.errors,
                    statements=statements-sql, launches=[s.launches for s in streams],
                    output_frame_delta=[s.frames-f if s.frames else None for s,f in zip(streams,frames)],
                    segments=[ctx.segment_spool.completed-before[i] for i,(_,ctx,_,_) in enumerate(workers)])),flush=True)
                assert all(w.alive for _,_,_,w in workers)
        for _,ctx,q,w in workers:
            w.stop()
            for p in ctx.storage.root.rglob('*.mp4'):
                decode(p)


if __name__=='__main__':
    run()
