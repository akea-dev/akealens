"""Run against the real pinned coturn service on an isolated CI Docker bridge.

No physical camera, proxy, internet forwarding or browser is involved.
"""
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import os
import socket
import struct
from pathlib import Path
import time

from akealens.turn import TurnConfig
from akealens.turn_probe import (probe, exchange, TRANSPORT, LIFETIME, NONCE, REALM, USERNAME, error_code)


config = TurnConfig('camera-remote.example.com','turn.example.com',
                    '172.29.253.2','172.29.253.3',
                    Path('/fixture/secret').read_text().strip(),'b'*64)
# Allow the actual UDP listener a bounded startup window.
for _ in range(10):
    result = probe(config)
    if result['listener'] == 'ok':
        break
    time.sleep(1)
assert result == {'listener':'ok','allocation':'ok','permission':'ok'}, result

# A wrong secret must not allocate.
wrong = probe(replace(config, secret='0'*64))
assert wrong == {'listener':'ok','allocation':'failed','permission':'untested'}, wrong


class ExpiredConfig(TurnConfig):
    def credentials(self, user_id, ttl, now=None):
        return super().credentials(user_id, ttl, now=time.time()-7200)


expired = probe(ExpiredConfig(**vars(config)))
assert expired == {'listener':'ok','allocation':'failed','permission':'untested'}, expired
print('Pinned coturn: STUN Binding, authenticated UDP allocation/release, private permission, denied peer, bad and expired credentials OK')


# Hold 64 allocations across two accounts. Rotate the expiry prefix
# between sockets to test real REST user accounting, then test the global cap.
quota_test = os.getenv("QUOTA_TEST") == "1"
time.sleep(1)  # Let the previous diagnostic release settle.
attrs = [(TRANSPORT,b'\x11\0\0\0'),(LIFETIME,struct.pack('!I',60))]
with ExitStack() as stack:
    active = []
    try:
        for index in range(65 if quota_test else 16):
            uid = 42 if index < 40 else 43 if index < 64 else 44
            cred = config.credentials(uid, 600+index)['iceServers'][0]
            user, password = cred['username'].encode(), cred['credential'].encode()
            if index == 0 and os.getenv('TLS_TEST'):
                import ssl
                context = ssl.create_default_context(cafile='/fixture/ca.pem')
                # Exact SNI must pass through to the real coturn certificate.
                endpoint = ('172.29.253.4',443)
                for attempt in range(20):
                    try:
                        raw = stack.enter_context(socket.create_connection(endpoint,timeout=3))
                        break
                    except OSError:
                        if attempt == 19:
                            raise
                        time.sleep(.25)
                sock = stack.enter_context(context.wrap_socket(raw, server_hostname=config.turn_host))
                print('Verified coturn TLS via Traefik SNI',sock.version())
                with socket.create_connection(endpoint,timeout=3) as wrong_sni:
                    try:
                        with context.wrap_socket(wrong_sni,server_hostname='wrong.example.com'):
                            raise AssertionError('Invalid SNI accepted')
                    except (ssl.SSLError,ConnectionResetError):
                        pass
            else:
                sock = stack.enter_context(socket.socket(socket.AF_INET,socket.SOCK_DGRAM))
                sock.settimeout(2)
                sock.bind((config.peer_ip,0))
                sock.connect((config.relay_ip,3478))
            kind, response = exchange(sock,0x0003,attrs)
            assert kind == 0x0113 and error_code(response) == 401
            realm, nonce = response[REALM], response[NONCE]
            key = hashlib.md5(user+b':'+realm+b':'+password).digest()
            auth = [(USERNAME,user),(REALM,realm),(NONCE,nonce)]
            kind, response = exchange(sock,0x0003,attrs+auth,key)
            if kind == 0x0103:
                active.append((sock,auth,key))
            if index < 64:
                assert kind == 0x0103, (index,kind,error_code(response))
            else:
                assert kind == 0x0113 and error_code(response) == 486, (kind,error_code(response))
    finally:
        for sock,auth,key in active:
            kind, _ = exchange(sock,0x0004,[(LIFETIME,b'\0'*4)]+auth,key)
            assert kind == 0x0104
if quota_test:
    print('Pinned coturn: 40 allocations on one account, 64 total, excess rejected with 486')
