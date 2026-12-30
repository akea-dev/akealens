"""On-demand, authenticated HLS. One shared producer per camera, route and profile."""
from .runtime_settings import FACTORY, env_default
import atexit
import dataclasses
from .live_source import camera_source, emergency_profile
import logging
import hmac
from functools import lru_cache
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import weakref
from pathlib import Path

from flask import abort, g, jsonify, redirect, request, session, url_for

from .cameras import safe_context
from .ptz import move_camera, UnknownDirection
from .ptz_control import Controls, ACTIONS, Denied, Busy, Unconfirmed

log = logging.getLogger('akealens.live')
IDLE = 35
STARTUP = 12
ROOT = Path('/run/akealens-live')
SEGMENT = re.compile(r'seg-\d{8,}\.ts\Z')


@lru_cache(maxsize=1)
def has_x264():
    try:
        result = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'],
                                capture_output=True, text=True, timeout=5, check=True)
        return bool(re.search(r'^\s*V\S*\s+libx264\s', result.stdout, re.M))
    except (OSError, subprocess.SubprocessError):
        return False


def ffmpeg_command(ctx, directory, restream=None):
    # Copy the HLS substream by default to reduce CPU load. Re-encode only
    # when requested and x264 is available, to enforce a one-second GOP.
    copy = (ctx.live_video_copy if ctx.live_video_copy is not None else env_default('live_video_copy')) or not has_x264()
    if copy:
        video = ['-c:v', 'copy']
    else:
        video = ['-vf', 'fps=15', '-c:v', 'libx264', '-preset', 'ultrafast',
                 '-tune', 'zerolatency', '-threads:v', '2', '-pix_fmt', 'yuv420p',
                 '-profile:v', 'baseline', '-g', '15', '-keyint_min', '15',
                 '-sc_threshold', '0', '-bf', '0', '-crf', '24',
                 '-maxrate', '1200k', '-bufsize', '600k']
    log.info('live video mode: %s', 'copy' if copy else 'low-latency x264')
    return ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-rtsp_transport', 'tcp', '-timeout', '10000000', '-i', restream or ctx.rtsp_url(),
            '-map', '0:v:0', '-map', '0:a:0?', *video,
            '-c:a', 'aac', '-b:a', '64k', '-ar', '16000', '-ac', '1',
            '-f', 'hls', '-hls_time', '1', '-hls_list_size', '6',
            '-hls_delete_threshold', '3', '-hls_flags', 'delete_segments+temp_file+omit_endlist',
            '-hls_segment_filename', str(directory / 'seg-%08d.ts'), str(directory / 'index.m3u8')]


@dataclasses.dataclass
class Stream:
    camera_id: int
    token: str
    directory: Path
    process: object
    started: float
    touched: float
    source_tag: bytes
    profile: str
    route: str
    generation: object

    @property
    def key(self):
        return self.camera_id, self.profile, self.route


class LiveManager:
    def __init__(self, root=ROOT, popen=subprocess.Popen, clock=time.monotonic, limit=lambda: FACTORY['hls_max_cameras']):
        self.root, self.popen, self.clock, self.limit = root, popen, clock, limit
        self.lock = threading.Lock()
        self._locks = weakref.WeakValueDictionary()
        self._streams = {}
        self._failed = {}
        self._key = secrets.token_bytes(32)
        self.closed = threading.Event()
        self.thread = None

    def camera_lock(self, camera_id):
        # Only serialize operations on the same camera. Registry operations
        # stay short even if another FFmpeg needs a forced shutdown.
        with self.lock:
            return self._locks.setdefault(camera_id, threading.RLock())

    def stream_for(self, camera_id, token=None):
        with self.lock:
            return next((s for s in self._streams.values() if s and s.camera_id == camera_id
                         and (token is None or s.token == token)), None)

    def keys(self, camera_id=None):
        with self.lock:
            return [k for k in self._streams if camera_id is None or k[0] == camera_id]

    def _remove(self, stream):
        # Caller owns the camera lock. Keep its slot until the process exits.
        proc = stream.process
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        shutil.rmtree(stream.directory, ignore_errors=True)
        with self.lock:
            self._streams.pop(stream.key, None)
        log.info('live camera %s stopped', stream.camera_id)

    def _current(self, key):
        with self.lock:
            s = self._streams.get(key)
        if s is None:
            return None
        now = self.clock()
        stale = s.process.poll() is not None or now - s.touched > IDLE
        if not stale:
            try:
                stale = time.time() - (s.directory / 'index.m3u8').stat().st_mtime > STARTUP
            except FileNotFoundError:
                stale = now - s.started > STARTUP
        if s.generation and s.generation.poll() is not None:
            stale = True
        if stale:
            if s.route == 'shared' and now-s.touched <= IDLE:
                with self.lock:
                    self._failed[key] = now + 30
            self._remove(s)
            return None
        return s

    def _reap(self):
        with self.lock:
            ids = list(self._streams)
            self._failed = {k:t for k,t in self._failed.items() if t > self.clock()}
        for key in ids:
            cid = key[0]
            try:
                with self.camera_lock(cid):
                    self._current(key)
            except Exception:
                log.warning('live cleanup failed for camera %s', cid)

    def _loop(self):
        while not self.closed.wait(3):
            self._reap()

    def invalidate(self, camera_ids):
        for cid in camera_ids:
            with self.camera_lock(cid):
                while (stream := self.stream_for(cid)):
                    self._remove(stream)
                with self.lock:
                    self._failed = {k:t for k,t in self._failed.items() if k[0] != cid}

    def _ready_shared(self, camera_id, profile, source_tag, gateway):
        # Called under the camera lock after a registration failure. A process
        # still in its startup grace period need not have a playable playlist.
        for selected in dict.fromkeys((profile, 'SD')):
            stream = self._current((camera_id, selected, 'shared'))
            if (not stream or stream.source_tag != source_tag or stream.generation is None
                    or stream.generation is not gateway.proc):
                continue
            try:
                with (stream.directory / 'index.m3u8').open('rb') as handle:
                    playlist = handle.read(8192)
            except OSError:
                continue
            if playlist.startswith(b'#EXTM3U') and playlist.count(b'#EXTINF:') >= 2:
                stream.touched = self.clock()
                return stream.token
        return None

    def start(self, camera_id, ctx, profile=FACTORY['hls_profile'], *, gateway=None, shared_only=False):
        with self.camera_lock(camera_id):
            with self.lock:
                cameras = {k[0] for k in self._streams}
                if camera_id not in cameras and len(cameras) >= self.limit():
                    return None
            # The key already includes the live profile. Changing only the
            # recorder preference leaves the camera and its credentials intact.
            endpoint = camera_source(ctx, 'SD').rtsp_url()
            source_tag = hmac.digest(self._key, endpoint.encode(), 'sha256')
            for key in self.keys(camera_id):
                old = self._current(key)
                if old and (old.source_tag != source_tag or
                            (old.route == 'emergency' and old.profile != emergency_profile(ctx))):
                    self._remove(old)
            with self.lock:
                if self.closed.is_set():
                    raise RuntimeError('HLS closed')
                for selected in (profile, 'SD'):
                    if self._failed.get((camera_id, selected, 'shared'), 0) <= self.clock():
                        profile = selected
                        break
                else:
                    gateway = None
            restream = generation = None
            if gateway and gateway.enabled:
                try:
                    with gateway.lock:
                        name = gateway.source(ctx, camera_id, profile.lower())
                        if name != f'camera_{camera_id}_{profile.lower()}':
                            raise ValueError('invalid restream')
                        generation = gateway.proc
                        restream = f'rtsp://127.0.0.1:8554/{name}'
                except Exception:
                    if token := self._ready_shared(camera_id, profile, source_tag, gateway):
                        return token
                    log.info('Shared live source unavailable, trying opposite recording profile')
            if not restream:
                if shared_only:
                    return None
                profile = emergency_profile(ctx)
            route = 'shared' if restream else 'emergency'
            key = camera_id, profile, route
            stream = self._current(key)
            if stream and stream.generation is not generation:
                self._remove(stream)
                stream = None
            with self.lock:
                if self.closed.is_set():
                    raise RuntimeError('HLS closed')
                if stream:
                    stream.touched = self.clock()
                    return stream.token
                # Count cameras separately from FFmpeg slots. Reserve one emergency
                # slot per admitted camera even when both shared profiles exist.
                cameras = {k[0] for k in self._streams}
                limit = self.limit()
                if camera_id not in cameras and len(cameras) >= limit:
                    return None
                if route == 'shared' and sum(k[2] == route for k in self._streams) >= 2*limit:
                    return None
                self._streams[key] = None
            directory = None
            try:
                self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
                if shutil.disk_usage(self.root).free < 8 * 1024 * 1024:
                    raise OSError('HLS storage low')
                directory = Path(tempfile.mkdtemp(prefix='stream-', dir=self.root))
                token = secrets.token_hex(16)
                source = camera_source(ctx, profile)
                if not restream:
                    source = dataclasses.replace(source, live_video_copy=True)
                proc = self.popen(ffmpeg_command(source, directory, restream), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                if directory:
                    shutil.rmtree(directory, ignore_errors=True)
                with self.lock:
                    del self._streams[key]
                raise
            now = self.clock()
            with self.lock:
                self._streams[key] = Stream(camera_id, token, directory, proc, now, now, source_tag, profile, route, generation)
                if self.thread is None:
                    self.thread = threading.Thread(target=self._loop, daemon=True, name='live-reaper')
                    self.thread.start()
            log.info('live camera %s started', camera_id)
            return token

    def get(self, camera_id, token, name):
        with self.camera_lock(camera_id):
            s = self.stream_for(camera_id, token)
            if s:
                s = self._current(s.key)
            if not s or s.token != token:
                return None, 410
            try:
                handle = (s.directory / name).open('rb')
            except FileNotFoundError:
                return None, 202 if name == 'index.m3u8' else 404
            if name == 'index.m3u8':
                s.touched = self.clock()
        # An open descriptor remains readable across FFmpeg rotation on Linux.
        with handle:
            data = handle.read(16 * 1024 * 1024 + 1)
        if self.stream_for(camera_id, token) is not s:
            return None, 410
        if len(data) > 16 * 1024 * 1024:
            return None, 503
        return data, 200

    def close(self):
        with self.lock:
            self.closed.set()
            ids = {k[0] for k in self._streams}
        self.invalidate(ids)


def register(app):
    state = app.extensions['akealens']
    manager = LiveManager(limit=lambda: state['settings'].hls_max_cameras)
    state['live_manager'] = manager
    atexit.register(manager.close)

    def owned(camera_id, action='live'):
        camera = state['db'].camera_for_user(app.current_user()['id'], camera_id, action)
        if camera is None or state['db'].camera_deletion(camera_id):
            abort(404)
        return camera

    def context(camera):
        return safe_context(camera, state['vault'], state['settings'], resolver=state['resolver'])

    def reply(data, status=200):
        response = jsonify(data)
        response.status_code = status
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.get('/cameras/<int:camera_id>/live')
    @app.login_required
    def live_page(camera_id):
        owned(camera_id)
        return redirect(url_for('home',camera=camera_id))

    @app.post('/cameras/<int:camera_id>/live/start')
    @app.login_required
    def live_start(camera_id):
        camera = owned(camera_id)
        if not camera['enabled']:
            return reply({'error': 'camera_offline'}, 503)
        try:
            ctx = context(camera)
            # Resolve outside the lock. Reject a stale snapshot if an edit
            # completed during DNS resolution, before starting the old source.
            with manager.camera_lock(camera_id):
                current = owned(camera_id)
                if any(camera[k] != current[k] for k in
                       ('host', 'port', 'username_enc', 'password_enc', 'stream')):
                    return reply({'ready': False}, 409)
                if not current['enabled']:
                    return reply({'error': 'camera_offline'}, 503)
                preferred = state['settings'].hls_profile
                selected = 'SD' if request.form.get('profile') == 'SD' else preferred
                token = manager.start(camera_id, ctx, selected, gateway=state.get('gateway'),
                                      shared_only=request.form.get('probe') == 'shared')
                active = manager.stream_for(camera_id, token) if token else None
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
            log.warning('live start failed for camera %s: %s', camera_id, type(err).__name__)
            return reply({'error': 'Live-Stream konnte nicht gestartet werden.'}, 503)
        lease = g.get('federation_media_lease')
        if lease is not None:
            if lease.camera_id != camera_id or not lease.allowed():
                abort(404)
        elif not state['db'].session_can_view_camera(app.current_user()['id'], camera_id, session.get('sid')):
            abort(404)
        if not token:
            return reply({'error': 'Eine andere Kamera wird bereits live angezeigt.'}, 409)
        return reply({'profile': active.profile, 'route': active.route, 'preferred': preferred, 'playlist': url_for('live_file', camera_id=camera_id, token=token, name='index.m3u8')})

    @app.get('/cameras/<int:camera_id>/live/<token>/<name>')
    @app.login_required
    def live_file(camera_id, token, name):
        grant = app.current_user()['id'], camera_id, session.get('sid')
        if not state['db'].hls_allowed(*grant):
            abort(404)
        if not re.fullmatch(r'[0-9a-f]{32}', token) or not (name == 'index.m3u8' or SEGMENT.fullmatch(name)):
            abort(404)
        data, status = manager.get(camera_id, token, name)
        if not state['db'].hls_allowed(*grant):
            abort(404)
        if status != 200:
            return reply({'ready': False}, status)
        content_type = 'application/vnd.apple.mpegurl' if name == 'index.m3u8' else 'video/mp2t'
        response = app.response_class(data, mimetype=content_type)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.post('/cameras/<int:camera_id>/live/ptz')
    @app.login_required
    def live_ptz(camera_id):
        data = request.form.to_dict()
        camera = owned(camera_id, ACTIONS.get(data.get('action', 'move'), 'live'))
        if not camera['enabled']:
            abort(404)
        uid, sid = app.current_user()['id'], session.get('sid')

        def permitted(right, source=None):
            # A source awaiting a new device check is absent from the editor's
            # list, even though its owner has not manually disabled live access.
            return bool(state['db'].camera_session_expiry(uid, source or camera_id, sid,
                        'live' if right == 'source' else right, require_enabled=right == 'source'))

        return control(camera, data, permitted)

    ptz = state['ptz'] = Controls(state, context, lambda *a, **kw: move_camera(*a, **kw))

    def control(camera, data, allowed, *, manual=True):
        try:
            result = ptz.execute(camera, data, allowed, manual=manual)
            if data.get('action') == 'state' and allowed('ptz_settings'):
                result['sources'] = {str(c['id']): c['name'] for c in state['db'].all_enabled_cameras()
                                     if c['id'] != camera['id'] and allowed('source', c['id'])}
                if data.get('editor') == '1':
                    from .timeline import archive_zone
                    from .camera_info import active_auth_method, CHECK_MAX_AGE
                    from .tapo_panel import tracking_status
                    result['timezone'] = archive_zone()
                    stale = {}
                    checks = state['db'].camera_checks(camera, state['db'].talk_secret(camera['id']), stale=stale)
                    setup = dict(checks=checks, mode=active_auth_method(checks), stale=stale)
                    result['tracking'] = tracking_status(setup, time.time() - CHECK_MAX_AGE)
            return reply(result)
        except Denied:
            return reply({'error': 'ptz_denied'}, 403)
        except Busy:
            return reply({'error': 'ptz_busy'}, 429)
        except (KeyError, TypeError, ValueError):
            return reply({'error': 'ptz_invalid'}, 400)
        except UnknownDirection:
            return reply({'error': 'ptz_identity_failed'}, 409)
        except (Unconfirmed, InterruptedError):
            return reply({'error': 'ptz_unconfirmed'}, 409)
        except Exception as err:
            log.warning('PTZ failed for camera %s: %s', camera['id'], type(err).__name__)
            return reply({'error': 'ptz_unconfirmed'}, 502)

    def perform_ptz(camera, direction, check=None):
        return control(camera, {'direction': direction}, check or (lambda key: key == 'ptz'), manual=False)

    state['control_ptz'] = control
    state['perform_ptz'] = perform_ptz
