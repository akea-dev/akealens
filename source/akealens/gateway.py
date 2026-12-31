"""Private go2rtc process and strictly scoped WebRTC signalling.
No browser access to its administrative API or RTSP listener.
"""
from .runtime_settings import env_default
from .live_source import PUBLISH_SLOTS, diagnostics, resolve
import ipaddress
import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError

from camera_context import bracketed

log = logging.getLogger('akealens.gateway')
BASE = 'http://127.0.0.1:1984'
OPENER = build_opener(ProxyHandler({}))


def api(path, method='GET', params=(), data=None, timeout=12):
    url = BASE + path + ('?' + urlencode(params) if params else '')
    req = Request(url, data=data, method=method,
                  headers={'Content-Type': 'application/sdp'} if data is not None else {})
    try:
        with OPENER.open(req, timeout=timeout) as response:
            result = response.read(262145)
            if len(result) > 262144:
                raise ValueError('gateway response too large')
            return result
    except HTTPError as err:
        # Never log raw upstream bodies, URLs or SDP: they may contain credentials.
        try:
            body = err.read(8192).decode('utf-8', errors='replace').lower()
        except Exception:
            body = ''
        finally:
            err.close()
        categories = (
            ('YAML configuration', ('yaml:', 'yaml ', 'did not find expected', 'mapping values', 'config file disabled')),
            ('authentication', ('unauthorized', 'authentication', '401', '403', 'invalid password')),
            ('network timeout', ('timeout', 'deadline exceeded')),
            ('connection refused', ('connection refused',)),
            ('codec/media negotiation', ('codec', 'no matching', 'no media', 'no tracks')),
            ('stream not found', ('stream not found', 'not found')),
            ('SDP negotiation', ('sdp', 'offer', 'signaling')),
            ('configuration permissions', ('permission denied', 'read-only file system')),
            ('RTSP connection', ('rtsp',)),
            ('Tapo connection', ('tapo',)),
        )
        category = next((label for label, terms in categories if any(t in body for t in terms)), 'unclassified upstream error')
        log.warning('go2rtc %s %s returned HTTP %s (%s)', method, path, err.code, category)
        raise


def wait_for_publisher(source):
    # ANNOUNCE can lag process creation, especially during AAC probing. An
    # early offer against an empty stream may negotiate audio without video.
    match = re.fullmatch(r'rtsp://127[.]0[.]0[.]1:8554/(recorder_[0-9]+)#backchannel=0', source)
    if not match:
        return
    deadline = time.monotonic() + 2.5
    while True:
        status = json.loads(api('/api/streams', params=[('src', match[1])], timeout=.5))
        if any(any(media.startswith('video,') for media in p.get('medias') or [])
               for p in status.get('producers') or []):
            return
        if time.monotonic() >= deadline:
            raise TimeoutError('recorder publisher not ready')
        time.sleep(.1)


class SiteCheck:
    """Keep rechecking authority until go2rtc confirms the entire source is idle."""

    def __init__(self, name, registration, allowed):
        self.name = name
        self.registration = registration
        self.allowed = allowed
        self.ready = float('inf')
        self.idle = False

    def __call__(self):
        return self.allowed()


class Gateway:
    def __init__(self, settings=None, turn=None):
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.proc = None
        self.thread = None
        self.registered = {}
        # One expiry per session and camera, independent of profile switches.
        self.viewers: dict[tuple[int, int | str, str], float] = {}
        self.site_checks = {}
        self.next_site_poll = 0
        self.enabled = settings.go2rtc_enabled if settings is not None else env_default('go2rtc_enabled')
        self.lan_ip = settings.go2rtc_lan_ip if settings is not None else env_default('go2rtc_lan_ip')
        self.turn = turn
        self.config = Path('/run/akealens-go2rtc/private/go2rtc.yaml')

    def start(self):
        if not self.enabled:
            return
        try:
            candidates = [f"{ipaddress.IPv4Address(self.lan_ip)}:8555"] if self.lan_ip else []
            if self.turn:
                candidates.append(f"{self.turn.peer_ip}:8555")
            self.config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Runtime-only configuration: stream credentials never enter the image or persistent config.
            fd = os.open(self.config, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'w') as f:
                f.write(f'''api:\n  listen: "127.0.0.1:1984"\nrtsp:\n  listen: "127.0.0.1:8554"\nrtmp:\n  listen: ""\nwebrtc:\n  listen: ":8555"\n  candidates: {json.dumps(candidates)}\n  ice_servers: []\nlog:\n  level: error\nstreams:\n''')
                for slot in range(PUBLISH_SLOTS):
                    f.write(f'  recorder_{slot}: null\n')
            self.thread = threading.Thread(target=self._loop, daemon=True, name='go2rtc-supervisor')
            self.thread.start()
        except Exception as err:
            log.warning('go2rtc unavailable: %s; HLS remains available', type(err).__name__)

    def _loop(self):
        while not self.stop.is_set():
            try:
                with self.lock:
                    self.registered.clear()
                    self.viewers.clear()
                    self.site_checks.clear()
                    self.proc = subprocess.Popen(['/usr/local/bin/go2rtc', '-config', str(self.config)],
                                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL, start_new_session=True)
                log.info('go2rtc started (private API, WebRTC port 8555)')
                proc = self.proc
                while not self.stop.wait(1) and proc is not None and proc.poll() is None:
                    self.expire(time.time())
            except Exception as err:
                log.warning('go2rtc process unavailable: %s', type(err).__name__)
            finally:
                with self.lock:
                    self._terminate()
                    self.registered.clear()
            if not self.stop.is_set():
                log.warning('go2rtc stopped; restarting in 5 seconds')
                self.stop.wait(5)

    def _terminate(self):
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)
        if p is not None:
            # Also clean up any FFmpeg processes left in go2rtc's process group.
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def expire(self, now):
        with self.lock:
            try:
                revoked = any(not allowed() for allowed in self.site_checks.values())
            except Exception:
                revoked = True
            if revoked or any(deadline <= now for deadline in self.viewers.values()):
                self.revoke()
                return
            if not self.site_checks:
                return
        self._prune_sites(time.monotonic())

    def _prune_sites(self, now):
        # Per-viewer disconnection is ambiguous on a shared stream. Drop checks
        # only for sources which had no consumers on two successive polls.
        with self.lock:
            process = self.proc
            if process is None or now < self.next_site_poll:
                return
            candidates = [(key, check) for key, check in self.site_checks.items()
                          if isinstance(check, SiteCheck) and check.ready <= now]
            if not candidates:
                return
            self.next_site_poll = now + 10
        # One bounded request per gateway. Hold no process or access lock during I/O.
        try:
            streams = json.loads(api('/api/streams', timeout=.5))
        except (ValueError, OSError, HTTPException, RecursionError):
            streams = None
        with self.lock:
            if self.proc is not process:
                return
            for key, check in candidates:
                if self.site_checks.get(key) is not check:
                    continue
                entry = streams.get(check.name) if isinstance(streams, dict) else None
                if (self.registered.get(check.name) is not check.registration or
                        not isinstance(entry, dict) or entry.get('consumers', False) not in (None, [])):
                    check.idle = False
                elif check.idle:
                    self.site_checks.pop(key)
                    self.viewers.pop(key, None)
                else:
                    check.idle = True

    def revoke(self, user_id=None, camera_id=None, *, session_id=None, except_id=None):
        # Removing a stream name alone does not guarantee closure of HTTP SDP
        # peers. Stop the process group when one of its peers loses access.
        with self.lock:
            if any((user_id is None or uid == user_id) and (camera_id is None or cid == camera_id)
                   and (session_id is None or sid == session_id) and sid != except_id
                   for uid, cid, sid in self.viewers):
                self._terminate()
                self.registered.clear()
                self.viewers.clear()
                self.site_checks.clear()

    def close(self):
        self.stop.set()
        with self.lock:
            self._terminate()
        if self.thread:
            self.thread.join(timeout=5)

    def source(self, ctx, camera_id, quality='hd', password=None, *, recorder_only=False):
        if not self.enabled:
            raise RuntimeError('disabled')
        name = f'camera_{int(camera_id)}_{quality}'
        if quality == 'talk':
            if not password:
                raise ValueError('Tapo password missing')
            # A recv-only video m-line selects go2rtc's consumer path. This
            # audio-only source exposes no video and opens no extra RTSP session.
            sources = [f'tapo://{quote(password, safe="")}@{bracketed(ctx.host)}:8800#media=audio']
        else:
            # Prefer camera H264 without transcoding; convert AAC only when WebRTC needs Opus.
            source = resolve(ctx, quality.upper())
            # HA must never fall back to dialing a second camera stream,
            # even while a recorder restarts or the configured profile changes.
            if recorder_only and not re.fullmatch(r'rtsp://127[.]0[.]0[.]1:8554/recorder_[0-9]+#backchannel=0', source):
                raise RuntimeError('recorder feed unavailable')
            wait_for_publisher(source)
            sources = [source, f'ffmpeg:{name}#audio=opus']
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                raise RuntimeError('gateway unavailable')
            if self.registered.get(name) != sources:
                api('/api/streams', 'PUT', [('name', name), *[('src', s) for s in sources]], timeout=3)
                self.registered[name] = sources
        return name

    def forget(self, camera_id, quality='talk'):
        name = f'camera_{int(camera_id)}_{quality}'
        with self.lock:
            self.registered.pop(name, None)
            try:
                api('/api/streams', 'DELETE', [('src', name)], timeout=3)
            except Exception:
                pass


def validate_offer(sdp, talk):
    # Live offers are receive-only. Talk offers contain send-only audio
    # and a receive-only video m-line to select go2rtc's consumer path.
    # No data channels, incoming video or arbitrary stream publishing.
    if not isinstance(sdp, str) or len(sdp) > 65536 or not sdp.startswith('v=0'):
        return False
    sections = re.split(r'(?m)^m=', sdp)
    media = sections[1:]
    if len(media) != 2:
        return False
    kinds = {}
    for section in media:
        kind = section.split(' ', 1)[0]
        dirs = re.findall(r'(?m)^a=(sendrecv|sendonly|recvonly|inactive)\r?$', section)
        if len(dirs) != 1 or kind in kinds:
            return False
        kinds[kind] = dirs[0]
    return kinds == ({'video': 'recvonly', 'audio': 'sendonly'} if talk else {'video': 'recvonly', 'audio': 'recvonly'})


def register(app):
    from flask import abort, jsonify, request, redirect, url_for, flash, session
    from .cameras import safe_context
    from .turn import relay_offer, relay_answer
    state = app.extensions['akealens']
    db, vault = state['db'], state['vault']
    preparing = set()

    metrics_lock = threading.Lock()
    metrics = dict(signals=0, busy=0, active=0, errors=0, lock_ms=None, upstream_ms=None, last_rejection=None)

    def diagnostics_enabled():
        from .i18n import request_preferences
        who = app.current_user()
        return who and who['role'] == 'admin' and request_preferences(who['id']).get('advanced_diagnostics')

    @app.get('/api/live/diagnostics/<int:camera_id>')
    @app.admin_required
    def live_diagnostics(camera_id):
        if not diagnostics_enabled():
            abort(403)
        owned(camera_id)
        with metrics_lock:
            snapshot = metrics.copy()
        # Count application slots, never present the revocation set as active peers.
        manager = state['live_manager']
        snapshot['hls_slots'] = len(manager.keys(camera_id))
        snapshot.update(diagnostics(f'camera-{camera_id}'))
        return reply(snapshot)

    def revoke(user_id, camera_id=None, **scope):
        gateway = state.get('gateway')
        if gateway:
            gateway.revoke(user_id, camera_id, **scope)
    state['revoke_webrtc'] = revoke

    def owned(cid, *, refresh=False, action='live'):
        user = app.current_user(refresh=refresh)
        if user is None:
            abort(401)
        camera = db.camera_for_user(user['id'], cid, action)
        if not camera or db.camera_deletion(cid):
            abort(404)
        return camera

    def reply(value, status=200):
        r = jsonify(value)
        r.status_code = status
        r.headers['Cache-Control'] = 'private, no-store'
        return r

    @app.get('/cameras/<int:camera_id>/talk-settings')
    @app.admin_required
    def talk_settings(camera_id):
        owned(camera_id)
        return redirect(url_for('camera_view',camera_id=camera_id)+'#talk')

    @app.post('/cameras/<int:camera_id>/talk-settings')
    @app.admin_required
    def talk_settings_save(camera_id):
        owned(camera_id)
        password = request.form.get('password', '')
        mode = request.form.get('tapo_mode', 'individual')
        if mode not in ('default', 'individual'):
            abort(400)
        if mode == 'default':
            try:
                db.set_talk_secret(camera_id, None, inherit=True)
            except ValueError:
                return reply({'error': 'credential_defaults_missing'}, 400)
        elif request.form.get('remove') == '1':
            db.set_talk_secret(camera_id, None)
        elif password and password != '••••••••' and len(password) <= 512:
            db.set_talk_secret(camera_id, vault.encrypt(password))
        else:
            return reply({'error': 'Bitte ein gültiges Passwort eingeben.'}, 400)
        active = state.get('gateway')
        if active:
            active.forget(camera_id)
        flash('Gegensprech-Einstellungen gespeichert.', 'success')
        return redirect(url_for('camera_view', camera_id=camera_id)+'#talk')

    @app.post('/cameras/<int:camera_id>/webrtc')
    def webrtc_offer(camera_id):
        def busy(reason):
            with metrics_lock:
                metrics['busy'] += 1
                metrics['last_rejection'] = reason
            response = reply({'error': 'Streaming-Dienst ist beschäftigt. Bitte erneut versuchen.'}, 429)
            response.headers['Retry-After'] = '3'
            return response

        with metrics_lock:
            reason = 'camera' if camera_id in preparing else 'slots' if len(preparing) >= 2 else None
            if not reason:
                preparing.add(camera_id)
        if reason:
            return busy(reason)
        began = time.monotonic()
        lock = state['camera_access_lock']
        try:
            if not lock.acquire(timeout=1):
                return busy('access_lock')
            try:
                with metrics_lock:
                    metrics['lock_ms'] = round((time.monotonic()-began)*1000)
                    metrics['signals'] += 1
                    metrics['active'] += 1
                acquired = time.monotonic()
                result = offer_locked(camera_id)
                if request.form.get('diagnostics') == '1' and diagnostics_enabled():
                    result.headers['X-Live-Wait-Ms'] = str(round((acquired-began)*1000))
                    result.headers['X-Live-Work-Ms'] = str(round((time.monotonic()-acquired)*1000))
                if result.status_code >= 400:
                    with metrics_lock:
                        metrics['errors'] += 1
                return result
            finally:
                with metrics_lock:
                    metrics['active'] -= 1
                lock.release()
        finally:
            with metrics_lock:
                preparing.remove(camera_id)

    def outside_access_lock(func, *args, **kwargs):
        lock = state['camera_access_lock']
        lock.release()
        try:
            return func(*args, **kwargs)
        finally:
            lock.acquire()

    def offer_locked(camera_id):
        quality = request.form.get('quality', 'hd')
        action = 'talk' if quality == 'talk' else 'live'
        camera = owned(camera_id, refresh=True, action=action)
        offer = request.form.get('sdp', '')
        remote = state['turn_remote']()
        if quality not in ('hd', 'sd', 'talk') or not validate_offer(offer, quality == 'talk'):
            if remote: log.warning('Remote WebRTC rejected: invalid SDP media or direction')
            return reply({'error': 'Ungültiges WebRTC-Angebot.'}, 400)
        if remote:
            if not state['settings'].turn_enabled:
                return reply({'error': 'turn_unavailable'}, 503)
            if not relay_offer(offer, state['turn']):
                log.warning('Remote WebRTC rejected: missing or disallowed relay candidate')
                return reply({'error': 'turn_invalid_offer'}, 400)
        if not camera['enabled']:
            return reply({'error': 'Kamera ist nicht aktiviert.'}, 409)
        active = state.get('gateway')
        if not active or not active.enabled:
            return reply({'error': 'go2rtc ist nicht verfügbar.'}, 503)
        secret = db.talk_secret(camera_id) if quality == 'talk' else None
        if quality == 'talk' and not secret:
            return reply({'error': 'Bitte zuerst das Tapo-Kontopasswort in den Gegensprech-Einstellungen hinterlegen.' if app.current_user()['role']=='admin' else 'normal_talk_unconfigured'}, 409)
        user = app.current_user()
        key = user['id'], camera_id, session['sid']
        # Live quality is selected independently of the recording profile.
        # A change of device or credentials still invalidates the old offer.
        identity = ('host', 'port', 'onvif_port', 'username_enc', 'password_enc')
        generation = diagnostics(f'camera-{camera_id}').get('copy_generation')
        pending = False

        def recheck():
            current = app.current_user(refresh=True)
            if not current or current['id'] != key[0]:
                return None, False
            now = db.camera_for_user(key[0], camera_id, action)
            if (not now or state.get('gateway') is not active
                    or any(now[field] != camera[field] for field in identity)
                    or (quality == 'talk' and db.talk_secret(camera_id) != secret)):
                return None, False
            expires = db.camera_session_expiry(*key, action)
            if not now['enabled']:
                return (expires if now['resume_after_check'] else None), True
            changed = quality != 'talk' and (
                now['stream'] != camera['stream']
                or diagnostics(f'camera-{camera_id}').get('copy_generation') != generation)
            return expires, changed

        def retry_source():
            return reply({'error': 'rtc_reconnecting', 'reason': 'stream_changed'}, 409)

        try:
            ctx = safe_context(camera, vault, state['settings'], resolver=state['resolver'])
            name = outside_access_lock(active.source, ctx, camera_id, quality, vault.decrypt(secret) if secret else None)
            expires, changed = recheck()
            if not expires:
                return reply({'error': 'unauthorized'}, 401)
            if changed:
                return retry_source()
            if isinstance(active, Gateway):
                with active.lock:
                    process, registration = active.proc, active.registered.get(name)
                    if process is not None and (process.poll() is not None or registration is None):
                        raise RuntimeError('gateway restarted')
                    # Make even an in-flight offer visible to logout and grant removal.
                    previous = active.viewers.get(key)
                    active.viewers[key] = expires
                    pending = True
            began = time.monotonic()
            try:
                answer = outside_access_lock(api, '/api/webrtc', 'POST', [('src', name)], offer.encode(), timeout=8).decode()
            except HTTPError:
                # A rejected POST did not establish a new peer. Keep previous grants.
                if pending:
                    with active.lock:
                        if active.proc is process and key in active.viewers:
                            if previous is None:
                                active.viewers.pop(key)
                            else:
                                active.viewers[key] = previous
                    pending = False
                raise
            finally:
                with metrics_lock:
                    metrics['upstream_ms'] = round((time.monotonic()-began)*1000)
            if not answer.startswith('v=0'):
                raise ValueError('invalid answer')
            if os.getenv('GO2RTC_DEBUG', '0') == '1':
                directions = re.findall(r'(?m)^a=(sendrecv|sendonly|recvonly|inactive)\r?$', answer)
                log.warning('go2rtc WebRTC camera %s (%s): answer directions=%s', camera_id, quality, directions)
            if remote:
                try:
                    answer = relay_answer(answer, state['turn'])
                except ValueError:
                    log.warning('Remote WebRTC rejected: private go2rtc UDP candidate missing')
                    return reply({'error': 'turn_peer_unavailable'}, 503)
            expires, changed = recheck()
            if not expires:
                return reply({'error': 'unauthorized'}, 401)
            if pending:
                with active.lock:
                    # Access is still valid. A superseded answer never reaches
                    # the browser. Keep the expiry marker for any upstream peer
                    # and avoid killing unrelated viewers in the shared gateway.
                    pending = False
                    if (active.proc is not process or key not in active.viewers
                            or active.registered.get(name) is not registration
                            or (process is not None and process.poll() is not None)):
                        return retry_source()
                    active.viewers[key] = expires
            if changed:
                return retry_source()
            if remote and quality != 'talk':
                state['turn_checks'].relay.observe(state, name, offer)
            return reply({'sdp': answer})
        except Exception as err:
            log.warning('WebRTC camera %s (%s) failed: %s', camera_id, quality, type(err).__name__)
            return reply({'error': 'WebRTC-Verbindung fehlgeschlagen. Kamera, Netzwerk und ggf. Tapo-Kontopasswort prüfen.' if user['role']=='admin' else ('normal_talk_error' if quality=='talk' else 'normal_live_error')}, 503)
        finally:
            if pending:
                active.revoke(key[0], camera_id, session_id=key[2])
