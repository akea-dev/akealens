"""Optional browser TURN access: private relay, short-lived credentials and proxy gate.

The HTTPS proxy authenticates the client certificate. TURN authenticates a
separate time-limited HMAC credential; it does not authenticate that certificate.
The proxy marker is a secret shared only by Traefik and this application.
"""
import base64
import hashlib
import hmac
import ipaddress
import logging
import socket
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger('akealens.turn')
HEADER = 'X-Akealens-Remote-Authorization'
LOCAL_HEADER = 'X-Akealens-Local-Authorization'
MIN_PORT, MAX_PORT = 49160, 49223

LOCAL_PROBES = {'listener':'turn_check_listener', 'allocation':'turn_check_allocation',
                'permission':'turn_check_permission'}


def hostname(value):
    value = value.lower().rstrip('.')
    if len(value) > 253 or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', value):
        raise ValueError('invalid DNS name')
    if '.' not in value or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', p) for p in value.split('.')):
        raise ValueError('invalid DNS name')
    return value


def private_ip(value):
    ip = ipaddress.IPv4Address(value)
    if not any(ip in ipaddress.IPv4Network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
        raise ValueError('TURN requires a private IPv4 peer')
    return str(ip)


def read_secret(path):
    value = Path(path).read_text(encoding='ascii').strip()
    if not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('TURN secret must be 32 random bytes encoded as hex')
    return value


@dataclass(frozen=True)
class TurnConfig:
    external_host: str
    turn_host: str
    peer_ip: str
    relay_ip: str
    secret: str = field(repr=False)
    proxy_token: str = field(repr=False)
    port: int = 443
    local_token: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        if not env.get('AKEALENS_REMOTE_HOST'):
            if env.get('AKEALENS_LOCAL_TOKEN_FILE'):
                raise ValueError('Local ingress authorization requires remote configuration')
            return None
        cfg = cls(hostname(env['AKEALENS_REMOTE_HOST']), hostname(env['AKEALENS_TURN_HOST']),
                  private_ip(env['AKEALENS_TURN_PEER_IP']), private_ip(env['AKEALENS_TURN_RELAY_IP']),
                  read_secret(env['AKEALENS_TURN_SECRET_FILE']), read_secret(env['AKEALENS_REMOTE_TOKEN_FILE']),
                  int(env.get('AKEALENS_TURN_PORT', '443')),
                  read_secret(env['AKEALENS_LOCAL_TOKEN_FILE']) if env.get('AKEALENS_LOCAL_TOKEN_FILE') else None)
        if cfg.peer_ip == cfg.relay_ip or cfg.secret == cfg.proxy_token or not 1 <= cfg.port <= 65535:
            raise ValueError('invalid TURN configuration')
        if cfg.local_token and cfg.local_token in (cfg.secret, cfg.proxy_token):
            raise ValueError('Local ingress token must be independent')
        return cfg

    @property
    def shared_host(self):
        return self.local_token is not None

    def validate_deployment(self, public_url):
        from urllib.parse import urlsplit
        url = urlsplit(public_url)
        equal = (url.hostname or '').lower().rstrip('.') == self.external_host
        if equal != self.shared_host or (self.shared_host and
                (url.scheme != 'https' or url.port not in (None, 443) or url.username or url.password
                 or url.path not in ('', '/') or url.query or url.fragment)):
            raise ValueError('Shared hostname requires HTTPS PUBLIC_URL and an independent AKEALENS_LOCAL_TOKEN_FILE')

    def ingress(self, host, secure, remote_marker, local_marker):
        # In shared-host mode neither missing nor ambiguous markers can fall back
        # to LAN. Both TLS contexts must overwrite/strip both client headers.
        if not secure or not self.remote_host(host):
            return None
        if self.shared_host:
            if host.lower().rstrip('.') not in (self.external_host, self.external_host + ':443'):
                return None
            if isinstance(local_marker, str) and re.fullmatch(r'[0-9a-f]{64}', local_marker) and not remote_marker and hmac.compare_digest(local_marker, self.local_token):
                return 'local'
            if local_marker:
                return None
        if self.authorized(host, remote_marker):
            return 'remote'
        return None

    def remote_host(self, host):
        # Hostnames only; IPv6 literal and malformed Host values never match.
        return host.lower().split(':', 1)[0].rstrip('.') == self.external_host

    def authorized(self, host, marker):
        return self.remote_host(host) and isinstance(marker, str) and re.fullmatch(r'[0-9a-f]{64}', marker) is not None and hmac.compare_digest(marker, self.proxy_token)

    @property
    def separate_turn_host(self):
        return self.turn_host != self.external_host

    def credentials(self, user_id, ttl, now=None, *, tls=False):
        # coturn REST authentication: username expiry timestamp, HMAC-SHA1 password.
        # The HMAC algorithm is specified by coturn's REST mechanism, not a password hash.
        if not 600 <= int(ttl) <= 3600:
            raise ValueError('invalid TURN credential lifetime')
        expires = int(time.time() if now is None else now) + int(ttl)
        username = f'{expires}:{int(user_id)}'
        password = base64.b64encode(hmac.new(self.secret.encode('ascii'), username.encode('ascii'), hashlib.sha1).digest()).decode('ascii')
        urls = [f'turn:{self.turn_host}:{self.port}?transport=udp']
        if tls and self.separate_turn_host:
            urls.append(f'turns:{self.turn_host}:443?transport=tcp')
        return {'iceServers': [{'urls': urls,
                                'username': username, 'credential': password}],
                'iceTransportPolicy': 'relay', 'expires': expires}


class IssueLimiter:
    """Bound credential issuance even for authenticated accounts."""
    def __init__(self):
        self.lock = threading.Lock()
        self.hits = []

    def allow(self, uid, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            self.hits = [(t, u) for t, u in self.hits if now - t < 60]
            if len(self.hits) >= 120 or sum(u == uid for _, u in self.hits) >= 30:
                return False
            self.hits.append((now, uid))
            return True


def candidate(line):
    if not line.startswith('a=candidate:'):
        return None
    p = line.split()
    if len(p) < 8 or p[6] != 'typ' or p[1] not in ('1','2') or not p[3].isdigit():
        raise ValueError('invalid ICE candidate')
    return p[2].lower(), p[4], int(p[5]), p[7].lower()


def relay_offer(sdp, config):
    """Accept only browser relay candidates allocated on the private coturn IP.

    This prevents the remote signalling route from accepting arbitrary direct
    candidates (including addresses in the host LAN). No trickle endpoint exists.
    """
    seen = False
    try:
        for line in sdp.splitlines():
            c = candidate(line)
            if c is not None:
                transport, ip, port, kind = c
                if transport != 'udp' or kind != 'relay' or ip != config.relay_ip or not MIN_PORT <= port <= MAX_PORT:
                    return False
                seen = True
            elif line.startswith('c='):
                if line not in (f'c=IN IP4 {config.relay_ip}', 'c=IN IP4 0.0.0.0', 'c=IN IP6 ::'):
                    return False
            elif line.startswith('m='):
                port = int(line.split()[1])
                if port not in (0, 9) and not MIN_PORT <= port <= MAX_PORT:
                    return False
            elif line.startswith('a=rtcp:'):
                fields = line.split()
                port = int(fields[0].split(':',1)[1])
                if port not in (0, 9) and not MIN_PORT <= port <= MAX_PORT:
                    return False
                if len(fields) > 1 and ' '.join(fields[1:]) not in (f'IN IP4 {config.relay_ip}', 'IN IP4 0.0.0.0', 'IN IP6 ::'):
                    return False
            elif line.startswith('a=remote-candidates:'):
                return False
        return seen
    except (ValueError, IndexError):
        return False


def relay_answer(sdp, config):
    """Advertise only the internal go2rtc UDP endpoint to remote browsers."""
    result = []
    seen = False
    for line in sdp.splitlines():
        c = candidate(line)
        if c is not None:
            transport, ip, port, _ = c
            if (transport, ip, port) != ('udp', config.peer_ip, 8555):
                continue
            seen = True
        result.append(line)
    if not seen:
        raise ValueError('private go2rtc ICE candidate missing')
    return '\r\n'.join(result) + '\r\n'


def register(app):
    from flask import abort, jsonify, request
    state = app.extensions['akealens']
    cfg = state['turn']
    settings = state['settings']
    limiter = IssueLimiter()

    def ingress():
        return cfg.ingress(request.host, request.is_secure, request.headers.get(HEADER, ''),
                           request.headers.get(LOCAL_HEADER, '')) if cfg else None

    def remote_request():
        return ingress() == 'remote'

    app.jinja_env.globals['turn_remote'] = remote_request
    state['turn_remote'] = remote_request
    app.jinja_env.globals['turn_shared'] = lambda: bool(cfg and cfg.shared_host)

    @app.before_request
    def protect_remote_host():
        # A wrong/missing proxy marker must not silently fall back to ordinary HTTPS.
        if not cfg:
            return
        if cfg.shared_host:
            # The container health probe exposes only liveness, never the UI.
            if request.endpoint == 'healthz' and request.remote_addr in ('127.0.0.1', '::1') and not request.is_secure:
                return
            if ingress() in ('local', 'remote'):
                return
            log.warning('Shared HTTPS request rejected: invalid ingress authorization, host or scheme')
            abort(403)
        if cfg.remote_host(request.host) and not remote_request():
            log.warning('Remote HTTPS request rejected: missing/invalid proxy authorization or insecure scheme')
            abort(403)

    @app.get('/api/access-mode')
    @app.login_required
    def access_mode():
        return jsonify(remote=remote_request()), 200, {'Cache-Control': 'private, no-store'}

    @app.post('/api/turn/credentials')
    def turn_credentials():
        user = app.current_user()
        if not user:
            abort(401)
        if not remote_request():
            abort(403)
        if not settings.turn_enabled or not settings.go2rtc_enabled or not settings.startup['go2rtc_enabled']:
            log.info('TURN credential request denied: disabled in settings or awaiting restart')
            response = jsonify(error='turn_unavailable')
            response.status_code = 503
        elif not limiter.allow(user['id']):
            log.info('TURN credential request rate limited')
            response = jsonify(error='turn_busy')
            response.status_code = 429
        else:
            response = jsonify(cfg.credentials(user['id'], settings.turn_ttl_seconds, tls=settings.turn_tls_enabled))
        response.headers['Cache-Control'] = 'private, no-store'
        return response


def setup_rows(state):
    """Configuration and process snapshot, never a claim about public access."""
    cfg, settings = state['turn'], state['settings']
    gateway = state.get('gateway')
    rows = []

    def row(key, label, status, detail=None):
        rows.append(dict(key=key, label=label, state=status, detail=detail))

    row('config', 'turn_check_config', 'ok' if cfg else 'optional',
        'turn_configured' if cfg else 'turn_not_configured')
    row('enabled', 'turn_check_enabled', 'ok' if cfg and settings.turn_enabled else 'optional')
    if cfg:
        running = bool(gateway and gateway.enabled and gateway.proc is not None and gateway.proc.poll() is None)
        row('gateway', 'turn_check_gateway', 'ok' if running else ('failed' if settings.startup['go2rtc_enabled'] else 'optional'),
            'turn_check_restart' if settings.go2rtc_enabled != settings.startup['go2rtc_enabled'] else None)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind((cfg.peer_ip, 0))
            peer = 'ok'
        except OSError:
            peer = 'failed'
        row('peer', 'turn_check_peer', peer)
    else:
        row('gateway', 'turn_check_gateway', 'untested')
        row('peer', 'turn_check_peer', 'untested')
    for key, label in LOCAL_PROBES.items():
        row(key, label, 'untested')
    row('external', 'turn_check_external', 'untested', 'turn_check_external_note')
    return rows
