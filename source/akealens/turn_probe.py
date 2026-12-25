"""Bounded, administrator-triggered *local* STUN/TURN diagnostics.

No camera traffic, DNS, WAN calls, packet dumps, or credentials in results.
One private UDP socket; request a short allocation and explicitly release it.
"""
import hashlib
import hmac
import ipaddress
import secrets
import socket
import struct

from .turn import MIN_PORT, MAX_PORT

COOKIE = 0x2112A442
MI, ERROR, REALM, NONCE = 0x0008, 0x0009, 0x0014, 0x0015
USERNAME, LIFETIME, PEER, RELAY, TRANSPORT = 0x0006, 0x000D, 0x0012, 0x0016, 0x0019


def attr(kind, data):
    return struct.pack('!HH', kind, len(data)) + data + b'\0' * (-len(data) % 4)


def header(kind, length, transaction):
    return struct.pack('!HHI12s', kind, length, COOKIE, transaction)


def message(kind, transaction, attrs=(), key=None):
    body = b''.join(attr(t, v) for t, v in attrs)
    if key is not None:
        digest = hmac.digest(key, header(kind, len(body) + 24, transaction) + body, 'sha1')
        body += attr(MI, digest)
    return header(kind, len(body), transaction) + body


def parse(packet, transaction, key=None):
    kind, length, cookie, txn = struct.unpack_from('!HHI12s', packet)
    if cookie != COOKIE or txn != transaction or length != len(packet) - 20 or length % 4:
        raise ValueError('invalid response')
    attrs, offset, verified = {}, 20, False
    while offset < len(packet):
        t, n = struct.unpack_from('!HH', packet, offset)
        end = offset + 4 + n
        if end > len(packet):
            raise ValueError('invalid attribute')
        value = packet[offset + 4:end]
        if t == MI and key is not None:
            prefix = header(kind, offset - 20 + 24, txn) + packet[20:offset]
            if not hmac.compare_digest(value, hmac.digest(key, prefix, 'sha1')):
                raise ValueError('invalid integrity')
            verified = True
            break  # attributes after MESSAGE-INTEGRITY are not authenticated
        attrs[t] = value
        offset = end + (-n % 4)
    # Successful authenticated responses MUST have integrity.
    if key is not None and kind & 0x0110 == 0x0100 and not verified:
        raise ValueError('missing integrity')
    return kind, attrs


def xor_address(ip, port):
    return struct.pack('!BBHI', 0, 1, port ^ (COOKIE >> 16), int(ipaddress.IPv4Address(ip)) ^ COOKIE)


def error_code(attrs):
    value = attrs.get(ERROR, b'')
    return (value[2] & 7) * 100 + value[3] if len(value) >= 4 else 0


def exchange(sock, kind, attrs=(), key=None):
    txn = secrets.token_bytes(12)
    sock.send(message(kind, txn, attrs, key))
    return parse(sock.recv(4096), txn, key)


def probe(config):
    """Return fixed localization keys; no exception text or user data escapes."""
    result = {'listener': 'untested', 'allocation': 'untested', 'permission': 'untested'}
    stage = 'listener'
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.5)
            sock.bind((config.peer_ip, 0))
            sock.connect((config.relay_ip, 3478))
            kind, _ = exchange(sock, 0x0001)
            if kind != 0x0101:
                raise ValueError('binding failed')
            result['listener'] = 'ok'
            stage = 'allocation'
            allocate = [(TRANSPORT, b'\x11\0\0\0'), (LIFETIME, struct.pack('!I', 60))]
            kind, challenge = exchange(sock, 0x0003, allocate)
            if kind != 0x0113 or error_code(challenge) != 401:
                raise ValueError('expected authentication challenge')
            realm, nonce = challenge[REALM], challenge[NONCE]
            if realm != config.turn_host.encode('ascii'):
                raise ValueError('unexpected realm')
            cred = config.credentials(0, 600)['iceServers'][0]
            user, password = cred['username'].encode(), cred['credential'].encode()
            key = hashlib.md5(user + b':' + realm + b':' + password).digest()
            auth = [(USERNAME, user), (REALM, realm), (NONCE, nonce)]
            # Even if the response is lost/malformed, attempt a zero-lifetime
            # refresh on this same socket. The requested lifetime is only 60s.
            try:
                kind, allocated = exchange(sock, 0x0003, allocate + auth, key)
                if kind != 0x0103:
                    raise ValueError('allocation rejected')
                if len(allocated[RELAY]) != 8:
                    raise ValueError('invalid relay address')
                _, family, port, ip = struct.unpack('!BBHI', allocated[RELAY])
                if family != 1 or str(ipaddress.IPv4Address(ip ^ COOKIE)) != config.relay_ip or not MIN_PORT <= port ^ (COOKIE >> 16) <= MAX_PORT:
                    raise ValueError('unexpected relay address')
                result['allocation'] = 'ok'
                stage = 'permission'
                kind, _ = exchange(sock, 0x0008, [(PEER, xor_address(config.peer_ip, 8555))] + auth, key)
                if kind != 0x0108:
                    raise ValueError('permission rejected')
                # Negative check of a documentation-only address. No data is sent
                # to this peer; the permission must be denied by coturn's ACL.
                kind, denied = exchange(sock, 0x0008, [(PEER, xor_address('192.0.2.1', 8555))] + auth, key)
                if kind != 0x0118 or error_code(denied) != 403:
                    raise ValueError('peer ACL not verified')
                result['permission'] = 'ok'
            finally:
                try:
                    kind, _ = exchange(sock, 0x0004, [(LIFETIME, b'\0'*4)] + auth, key)
                    if kind != 0x0104:
                        raise ValueError('release rejected')
                except (OSError, ValueError, struct.error, KeyError):
                    if result['allocation'] == 'ok':
                        result['allocation'] = 'failed'
    except (OSError, ValueError, struct.error, KeyError):
        result[stage] = 'failed'
    return result
