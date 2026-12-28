"""Isolated Linux HLS fan-out exercise. Uses only disposable sessions and loopback RTSP."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import logging
import os
from pathlib import Path
import resource
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import urljoin

import requests
from werkzeug.serving import make_server, make_ssl_devcert

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.app import create_app
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from camera_context import CameraContext
from rtsp.run import camera
from session_fixture import authenticate_fixture


def producer_stats(pid, port):
    # Linux only. Count established RTSP sockets even when the camera shares its encoder.
    rows = Path('/proc/net/tcp').read_text().splitlines()[1:]
    connections = sum(r[2] == f'0100007F:{port:04X}' and r[3] == '01'
                      for r in (line.split() for line in rows))
    proc = Path('/proc') / str(pid)
    stats = (proc/'stat').read_text().split()
    cpu = sum(map(int,stats[13:15])) / os.sysconf('SC_CLK_TCK')
    rss = int(stats[23]) * os.sysconf('SC_PAGE_SIZE') // 1024
    return dict(rtsp_connections=connections, ffmpeg_cpu_s=round(cpu,2), ffmpeg_rss_kib=rss)


def run(stack, count, seconds, profile, faults, cameras):
    folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    ports = [camera(stack,0)[1] for _ in range(cameras)]
    key = Vault.generate_key()
    vault = Vault(key)
    db = Database(folder / 'lab.db')
    db.migrate()
    uid = db.add_user('local', 'viewer', 'Viewer', 'user', 'disabled')
    ids = [db.add_camera(uid, str(name), '192.168.1.4', 554, 2020, 'stream1',
                         vault.encrypt('lab'), vault.encrypt('lab')) for name in range(cameras+1)]
    db._run('UPDATE cameras SET enabled=1')
    sources = {f'camera-{cid}':port for cid,port in zip(ids,ports)}
    app = create_app(Settings(data_dir=folder, encryption_key=key, secret_key=secrets.token_hex(),
                              allow_private_hosts=True), db)
    app.extensions['akealens']['settings'].save({'hls_profile':profile,'hls_max_cameras':cameras})
    if os.environ.get('GO2RTC'):
        from akealens.gateway import Gateway
        gateway = Gateway()
        gateway.enabled = True
        config = folder/'gateway.json'
        config.write_text(json.dumps(dict(
            api=dict(listen='127.0.0.1:1984'),rtsp=dict(listen='127.0.0.1:8554'),
            webrtc=dict(listen=''),rtmp=dict(listen=''))))
        gateway.proc = subprocess.Popen([os.environ['GO2RTC'], '-config', str(config)],start_new_session=True)
        stack.callback(gateway.close)
        time.sleep(.5)
        assert gateway.proc.poll() is None
        app.extensions['akealens']['gateway'] = gateway
    elif profile != 'SD':
        raise ValueError('Set GO2RTC to a local binary for shared HD')
    manager = app.extensions['akealens']['live_manager']
    manager.root = folder / 'segments'
    stack.callback(manager.close)
    stack.enter_context(patch.object(CameraContext, 'rtsp_url', lambda ctx: f'rtsp://127.0.0.1:{sources[ctx.name]}/{ctx.stream}'))
    logging.getLogger('werkzeug').disabled = True
    cert = make_ssl_devcert(str(folder/'tls'), host='localhost')
    server = make_server('127.0.0.1', 0, app, ssl_context=cert, threaded=True)
    stack.callback(server.server_close)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    origin = f'https://localhost:{server.server_port}'
    clients = []
    for _ in range(count*cameras):
        client = app.test_client()
        with client.session_transaction() as session:
            authenticate_fixture(db, session, uid)
        http = stack.enter_context(requests.Session())
        http.trust_env = False
        http.verify = cert[0]
        name = app.config['SESSION_COOKIE_NAME']
        http.cookies[name] = client.get_cookie(name).value
        http.headers['X-CSRF-Token'] = 'test'
        clients.append(http)

    barrier = threading.Barrier(len(clients), timeout=15)
    timings, sizes, pids, manifests = [], [], set(), {}
    queries = 0

    def trace(sql):
        nonlocal queries
        if sql.startswith('SELECT'):
            queries += 1

    def viewer(index):
        http = clients[index]
        cid = ids[index % cameras]
        barrier.wait()
        start = time.monotonic()
        response = http.post(origin+f'/cameras/{cid}/live/start', timeout=10)
        response.raise_for_status()
        assert response.json()['profile'] == profile,(response.json()['route'],response.json()['preferred'])
        assert response.json()['route'] == ('shared' if os.environ.get('GO2RTC') else 'emergency')
        url = origin + response.json()['playlist']
        assert manifests.setdefault(cid,url) == url
        last = -1
        received = 0
        while time.monotonic() < start + seconds:
            response = http.get(url, timeout=5)
            if response.status_code == 202:
                time.sleep(.25)
                continue
            assert response.status_code == 200 and response.text.startswith('#EXTM3U')
            pids.add(manager.stream_for(cid).process.pid)
            for name in response.text.splitlines():
                if name.endswith('.ts') and int(name[4:-3]) > last:
                    number = int(name[4:-3])
                    assert last == -1 or number == last+1, (last,number)
                    before = time.monotonic()
                    segment = http.get(urljoin(url, name), timeout=5)
                    assert segment.status_code == 200 and segment.content.startswith(b'G')
                    timings.append(time.monotonic()-before)
                    if faults and http is clients[0] and not received:
                        # Abandon a duplicate request while the other clients keep playing.
                        with http.get(urljoin(url,name),stream=True,timeout=5) as interrupted:
                            interrupted.raw.read(188)
                            time.sleep(1.5)
                    sizes.append(len(segment.content))
                    last = number
                    received += 1
            time.sleep(.85)
        assert received >= max(2, seconds*.65), received
        return received

    db._conn.set_trace_callback(trace)
    started = time.monotonic()
    cpu = time.process_time()
    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        delivered = list(pool.map(viewer, range(len(clients))))
    db._conn.set_trace_callback(None)
    assert len(pids) == len(set(manifests.values())) == cameras
    streams = [manager.stream_for(cid) for cid in ids[:cameras]]
    producers = [producer_stats(stream.process.pid,port) for stream,port in zip(streams,ports)]
    assert all(p['rtsp_connections'] == 1 for p in producers), producers
    elapsed = time.monotonic()-started
    print(json.dumps(dict(profile=profile, viewers_per_camera=count, seconds=round(elapsed,1), segments=delivered,
          segment_p95_ms=round(sorted(timings)[int(.95*len(timings))]*1000,1),
          selects=queries, bytes=sum(sizes), python_cpu_s=round(time.process_time()-cpu,2),
          peak_python_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
          window_bytes=sum(p.stat().st_size for stream in streams for p in stream.directory.glob('*.ts')),
          producers=producers)))
    assert clients[0].post(origin+f'/cameras/{ids[-1]}/live/start', timeout=5).status_code == 409
    for stream in streams:
        segment = sorted(stream.directory.glob('*.ts'))[-1]
        subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(segment),'-f','null','-'],check=True,timeout=10)
    if faults:
        old = manifests[ids[0]]
        http = clients[0]
        assert http.get(urljoin(old,'seg-99999999.ts'),timeout=5).status_code == 404
        proc = streams[0].process
        proc.terminate()
        proc.wait(timeout=8)
        assert http.get(old,timeout=5).status_code == 410
        response = http.post(origin+f'/cameras/{ids[0]}/live/start',timeout=5)
        new = origin+response.json()['playlist']
        assert new != old
        for _ in range(40):
            if http.get(new,timeout=5).status_code == 200:
                break
            time.sleep(.25)
        else:
            raise AssertionError('replacement producer did not publish')
        manifests[ids[0]] = new
        print('Interrupted read, missing segment, producer exit, stale token and fresh playlist OK')
    db.save_role('user', 'user', {f'local.{ids[0]}': []})
    assert all(c.get(manifests[ids[0]],timeout=5).status_code == 404 for c in clients)
    for cid in ids[1:cameras]:
        assert clients[0].get(manifests[cid],timeout=5).status_code == 200


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--viewers', type=int, default=10)
    parser.add_argument('--seconds', type=int, default=30)
    parser.add_argument('--profile', choices=['SD','HD'], default='SD')
    parser.add_argument('--faults', action='store_true')
    parser.add_argument('--cameras', type=int, choices=range(1,9), default=1)
    args = parser.parse_args()
    if args.viewers < 1 or args.seconds < 10:
        parser.error('Use at least one viewer and 10 seconds')
    with ExitStack() as stack:
        run(stack, args.viewers, args.seconds, args.profile, args.faults, args.cameras)
