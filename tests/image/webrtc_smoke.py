"""Exercise a single authenticated timeline across simulated ingress changes."""
from contextlib import ExitStack
import logging
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / 'source'), str(root / 'tests')]
from akealens.app import create_app
from akealens.auth_local import hash_password
from akealens.gateway import Gateway
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.turn import HEADER, LOCAL_HEADER, TurnConfig
from camera_context import CameraContext
from rtsp.run import camera
from session_fixture import authenticate_fixture


def fixture(stack, config):
    folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    _, port = camera(stack, 0)
    key = Vault.generate_key()
    vault = Vault(key)
    db = Database(folder / 'test.db')
    db.migrate()
    password = secrets.token_urlsafe()
    owner = db.add_user('local', 'owner', 'Owner', 'admin', hash_password(password))
    uid = db.add_user('local', 'viewer', 'Viewer', 'user', 'disabled')
    for n in (2, 1):
        cid = db.add_camera(owner, f'Camera {n}', f'172.29.253.{n}', 554, 2020,
                            'stream1', vault.encrypt('fixture'), vault.encrypt('fixture'))
    db._run('UPDATE cameras SET enabled=1 WHERE id=?', (cid,))
    db.save_preferences(uid, language='en')
    with patch.object(TurnConfig, 'from_env', return_value=config):
        app = create_app(Settings(data_dir=folder, encryption_key=key, secret_key=secrets.token_hex(),
                                  allow_private_hosts=True, public_url='https://' + config.external_host), db)
    state = app.extensions['akealens']
    state['settings'].save({'turn_enabled': True, 'turn_tls_enabled': True})
    state['live_manager'].root = folder / 'live'
    stack.callback(state['live_manager'].close)
    stack.enter_context(patch.object(CameraContext, 'rtsp_url', lambda ctx: f'rtsp://127.0.0.1:{port}/stream2'))
    stack.enter_context(patch('akealens.gateway.BASE', 'http://172.29.253.2:1984'))
    gateway = state['gateway'] = Gateway(state['settings'], config)
    gateway.source = lambda *_: 'bench'

    def stop_lab_gateway():
        # The lab runs the gateway in a disposable Compose service instead of a local process.
        compose = Path(sys.argv[1]).with_name('compose.json')
        subprocess.run(['docker', 'compose', '-p', sys.argv[2], '-f', compose, 'stop',
                        '--timeout', '3', 'akealens'], check=True, timeout=15)

    gateway._terminate = stop_lab_gateway
    access = SimpleNamespace(remote=False)

    def proxy(env, respond):
        env.update({'wsgi.url_scheme': 'https', 'HTTP_HOST': config.external_host})
        for name, token in [(HEADER, config.proxy_token if access.remote else ''),
                            (LOCAL_HEADER, '' if access.remote else config.local_token)]:
            env['HTTP_' + name.upper().replace('-', '_')] = token
        return app(env, respond)

    # Do not log token-bearing playlist URLs.
    logging.getLogger('werkzeug').disabled = True
    server = make_server('127.0.0.1', 0, proxy, threaded=True)
    stack.callback(server.server_close)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    url = f'http://127.0.0.1:{server.server_port}'
    client = app.test_client()
    with client.session_transaction() as session:
        authenticate_fixture(db, session, uid)
    cookie = dict(name=app.config['SESSION_COOKIE_NAME'], url=url,
                  value=client.get_cookie(app.config['SESSION_COOKIE_NAME']).value)
    def revoke():
        admin = app.test_client()
        with admin.session_transaction(base_url="https://" + config.external_host) as session:
            authenticate_fixture(db, session, owner)
        options = dict(base_url='https://' + config.external_host, headers={LOCAL_HEADER: config.local_token})
        page = admin.get('/settings/roles?role=user', **options)
        assert page.status_code == 200
        revision = re.search('name="revision" value="([a-f0-9]+)"', page.text).group(1)
        form = dict(role='user', operation='save', revision=revision,
                    csrf_token='test', admin_confirm_password=password)
        for camera_row in db.cameras_for_user(uid):
            if camera_row['id'] != cid:
                form[f"camera-local.{camera_row['id']}"] = camera_row['grants']
        response = admin.post('/settings/roles', data=form, **options)
        assert response.status_code == 302 and not gateway.viewers
        assert not db.camera_for_user(uid, cid)

    return url, cid, cookie, access, revoke


def playback(page, mode):
    result = page.evaluate("""async mode => {
      const deadline = performance.now()+80000;
      const video = document.querySelector('video');
      let source, baseline;
      while(performance.now()<deadline){
        await new Promise(r=>setTimeout(r,mode==='hls'?40:250));
        if(video.paused || video.readyState<2) continue;
        if(mode==='hls'){
          if(video.srcObject || !video.currentSrc.startsWith('blob:')) continue;
          // A fast WebRTC recovery resets the video counters. Measure only
          // advancing frames from the same HLS source before the switch.
          const q=video.getVideoPlaybackQuality();
          const presented=q.totalVideoFrames-q.droppedVideoFrames;
          if(source!==video.currentSrc){source=video.currentSrc;baseline=presented;}
          if(presented-baseline>=15) return ['hls',presented-baseline];
          continue;
        }
        const pc=window.lastPeer;
        if(!pc || !video.srcObject || pc.connectionState!=='connected') continue;
        const stats=await pc.getStats();
        let frames=0, path;
        for(const stat of stats.values()){
          if(stat.type==='transport' && stat.selectedCandidatePairId)
            path=stats.get(stats.get(stat.selectedCandidatePairId).localCandidateId).candidateType;
          if(stat.type==='inbound-rtp' && stat.kind==='video') frames=stat.framesDecoded;
        }
        if(frames>=15 && (mode==='relay'?path==='relay':['host','prflx','srflx'].includes(path)))
          return [path,frames];
      }
    }""", mode)
    if not result:
        raise AssertionError(f'No playback on {mode}')
    print(f'{mode}: {result[0]}, {result[1]} frames')


def run(stack):
    config = TurnConfig('camera-remote.example.com', '172.29.253.3', '172.29.253.2',
                        '172.29.253.3', sys.stdin.read().strip(), secrets.token_hex(32),
                        port=3478, local_token=secrets.token_hex(32))
    url, cid, cookie, access, revoke = fixture(stack, config)
    browser = stack.enter_context(sync_playwright()).chromium.launch()
    stack.callback(browser.close)
    page = browser.new_page()
    page.context.add_cookies([cookie])
    page.route('**/vendor/hls/hls.min.js*', lambda r: r.fulfill(path=sys.argv[1]))
    page.add_init_script("""window.RTCPeerConnection=class extends RTCPeerConnection{
      constructor(options){super(options); window.lastPeer=this}
    }""")
    media = {}

    def observed(response):
        path = urlsplit(response.url).path
        if path.endswith(('.ts', '.m3u8')) and response.ok:
            media[path.split('.')[-1]] = path
        elif path.endswith(('/webrtc', '/credentials', '/live/start')):
            print('response', path.split('/')[-1][:20], response.status)

    page.on('response', observed)
    page.goto(f'{url}/?camera={cid}')
    page.wait_for_selector('#nvr-live')
    playback(page, 'direct')
    access.remote = True
    page.evaluate("window.dispatchEvent(new Event('online'))")
    playback(page, 'relay')
    page.wait_for_function("document.querySelector('#nvr-transport').textContent.includes('TURN/UDP')",timeout=6000)
    # Reject the next offer to force the normal fallback and retry path.
    page.route('**/webrtc', lambda r: r.fulfill(status=503, json={}), times=1)
    access.remote = False
    page.evaluate("window.dispatchEvent(new Event('online'))")
    playback(page, 'hls')
    playback(page, 'direct')
    assert set(media) == {'ts', 'm3u8'}
    page.evaluate("window.revokedPeer=window.lastPeer")
    revoke()
    assert page.evaluate("""async () => {
      for(let n=0;n<120;n++){
        if(revokedPeer.connectionState!=='connected') return true;
        await new Promise(r=>setTimeout(r,250));
      }
      return false;
    }"""), 'Peer remained connected after revocation'
    paths = [*media.values(), f'/cameras/{cid}/live/start', f'/cameras/{cid}/webrtc']
    results = page.evaluate("""paths=>Promise.all(paths.map(async (url,i)=>
      (await fetch(url,{method:i<2?'GET':'POST',cache:'no-store',redirect:'manual',
                         headers:{'X-CSRF-Token':'test'}})).status))""", paths)
    assert results == [404]*4, results
    print('Revoked viewer: playlist, segment, HLS start and WebRTC denied')


if __name__ == '__main__':
    with ExitStack() as stack:
        run(stack)
