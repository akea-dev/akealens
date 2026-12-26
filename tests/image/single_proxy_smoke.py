#!/usr/bin/env python3
"""Exercise generated single-instance Traefik ingress on loopback with disposable certificates."""
import argparse
import copy
import http.client
import importlib.util
import json
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from waitress import create_server

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('prepare_turn', ROOT / 'prepare-turn.py')
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)

from akealens.app import create_app
from akealens.auth_local import hash_password
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.runtime_settings import RuntimeSettings
from akealens.turn import HEADER, LOCAL_HEADER, TurnConfig

HOST = 'shared.example.test'
OTHER = 'unrelated.example.test'
IMAGE = 'traefik:v3.8.3'


def certificates(work):
    def openssl(*args):
        subprocess.run(['openssl', *args], cwd=work, check=True, capture_output=True)

    for name in ('ca', 'wrong-ca'):
        openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-subj', f'/CN=Fixture {name}', '-addext', 'basicConstraints=critical,CA:TRUE',
                '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
                '-keyout', f'{name}.key', '-out', f'{name}.crt')
    for name, ca, extensions in (
        ('server', 'ca', f'subjectAltName=DNS:{HOST},DNS:{OTHER}\nextendedKeyUsage=serverAuth\n'),
        ('client', 'ca', 'extendedKeyUsage=clientAuth\n'),
        ('wrong', 'wrong-ca', 'extendedKeyUsage=clientAuth\n'),
    ):
        openssl('req', '-newkey', 'rsa:2048', '-nodes', '-subj', f'/CN=Fixture {name}',
                '-keyout', f'{name}.key', '-out', f'{name}.csr')
        (work / f'{name}.ext').write_text(extensions)
        openssl('x509', '-req', '-in', f'{name}.csr', '-CA', f'{ca}.crt', '-CAkey', f'{ca}.key',
                '-CAcreateserial', '-days', '1', '-extfile', f'{name}.ext', '-out', f'{name}.crt')


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def fetch(work, port, tls_version, sni=HOST, host=HOST, cert=None, insecure=False, path='/fixture-markers',
          session=None, csrf=None):
    context = ssl.create_default_context(cafile=work / 'ca.crt')
    context.minimum_version = context.maximum_version = tls_version
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if cert:
        context.load_cert_chain(work / f'{cert}.crt', work / f'{cert}.key')
    method = 'POST' if csrf else 'GET'
    request = (f'{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n'
               f'{HEADER}: spoofed-one\r\n{HEADER}: spoofed-two\r\n'
               f'{LOCAL_HEADER}: spoofed-three\r\n{LOCAL_HEADER}: spoofed-four\r\n')
    if session:
        request += f'Cookie: session={session}\r\n'
    if csrf:
        request += f'X-CSRF-Token: {csrf}\r\nContent-Length: 0\r\n'
    request += '\r\n'
    with socket.create_connection(('127.0.0.1', port), timeout=2) as sock:
        with context.wrap_socket(sock, server_hostname=sni) as tls:
            tls.sendall(request.encode('ascii'))
            response = http.client.HTTPResponse(tls)
            response.begin()
            return response.status, response.read()


@contextmanager
def run_proxy(work, static, dynamic, binary):
    (work / 'static.json').write_text(json.dumps(static))
    (work / 'dynamic.yaml').write_text(json.dumps(dynamic))
    if binary:
        command = [binary, f'--configFile={work}/static.json']
        cleanup = None
    else:
        name = 'akealens-traefik-test-' + secrets.token_hex(6)
        command = ['docker', 'run', '--rm', '--name', name, '--network', 'host',
                   '-v', f'{work}:/fixture:ro', IMAGE, '--configFile=/fixture/static.json']
        cleanup = ['docker', 'rm', '-f', name]
    with (work / 'proxy.log').open('w+') as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield process
        except BaseException:
            log.seek(0)
            print(log.read(), file=sys.stderr)
            raise
        finally:
            if cleanup:
                subprocess.run(cleanup, capture_output=True, timeout=15)
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def rejected(operation, *, handshake=False):
    try:
        status, _ = operation()
    except (ssl.SSLError, ConnectionResetError, http.client.RemoteDisconnected):
        return
    if handshake or status not in (403, 404, 421):
        raise AssertionError(f'Expected access rejection, got HTTP {status}')


def curl_http2(work, port, cert, tls, mode):
    curl = next((path for path in ('/usr/bin/curl', shutil.which('curl')) if path and Path(path).is_file()
                 and 'HTTP2' in subprocess.check_output([path, '--version'], text=True)), None)
    if not curl:
        raise RuntimeError('An HTTP/2-capable curl is required')
    args = ['--cert', str(work / 'client.crt'), '--key', str(work / 'client.key')] if cert else []
    done = subprocess.run([curl, '--silent', '--show-error', '--http2', f'--tlsv{tls}', '--tls-max', tls,
                           '--noproxy', '*', '--max-time', '4', '--cacert', str(work / 'ca.crt'),
                           '--resolve', f'{HOST}:{port}:127.0.0.1', '-H', f'Host: {HOST}',
                           '-H', f'{HEADER}: spoofed', '-H', f'{LOCAL_HEADER}: spoofed',
                           '-w', '\n%{http_version} %{http_code}', *args,
                           f'https://{HOST}:{port}/fixture-markers'], text=True, check=True, capture_output=True)
    assert done.stdout == f'{mode}\n2 200', done.stdout


def run(work, binary):
    certificates(work)
    secret, remote_token, local_token = (secrets.token_hex(32) for _ in range(3))
    cfg = TurnConfig(HOST, HOST, '172.30.85.2', '172.30.85.3', secret, remote_token, local_token=local_token)
    settings = RuntimeSettings(Settings(data_dir=work, secret_key='fixture-only', encryption_key=Vault.generate_key(),
                                        public_url=f'https://{HOST}', trusted_proxy_hops=1), {})
    settings.save({'turn_enabled': True})
    with patch.object(TurnConfig, 'from_env', return_value=cfg):
        app = create_app(settings)
    app.testing = True
    @app.get('/fixture-markers')
    def markers():
        from flask import abort, request
        if request.headers.get(HEADER) == remote_token and not request.headers.get(LOCAL_HEADER):
            return 'remote'
        if request.headers.get(LOCAL_HEADER) == local_token and not request.headers.get(HEADER):
            return 'local'
        abort(403)

    password = secrets.token_urlsafe(32)
    app.extensions['akealens']['db'].add_user('local', 'fixture', 'Fixture', 'user', hash_password(password))
    with app.test_client() as client:
        site = {'base_url': f'https://{HOST}', 'headers': {LOCAL_HEADER: local_token}}
        login = client.get('/login', **site).get_data(as_text=True)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', login)[1]
        signed_in = client.post('/login', data={'username':'fixture', 'password':password, 'csrf_token':csrf}, **site)
        assert signed_in.status_code == 302
        session = client.get_cookie('session', domain=HOST).value
        profile = client.get('/profile', **site).get_data(as_text=True)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', profile)[1]

    backend = create_server(app, host='127.0.0.1', port=0, trusted_proxy='127.0.0.1',
                            trusted_proxy_headers={'x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto'})
    worker = threading.Thread(target=backend.run, daemon=True)
    worker.start()
    lan, wan = free_port(), free_port()
    fixture = work if binary else Path('/fixture')
    url = f'http://127.0.0.1:{backend.effective_port}'
    try:
        _, _, remote = generator.make_files(HOST, HOST, '192.168.1.100', '172.30.85.0/29', secret,
                                             remote_token, url, str(fixture / 'ca.crt'), '', local_token)
        local = generator.local_proxy_config(HOST, url, local_token)
        static, dynamic = generator.single_proxy_configs(HOST, '127.0.0.1', wan, remote, local)
        static['entryPoints']['websecure']['address'] = f'127.0.0.1:{lan}/tcp'
        static['providers'] = {'file': {'filename': str(fixture / 'dynamic.yaml')}}
        dynamic['tls']['certificates'] = [{'certFile': str(fixture / 'server.crt'), 'keyFile': str(fixture / 'server.key')}]
        routers = dynamic['http']['routers']
        routers['unrelated'] = {'rule': f'Host(`{OTHER}`)', 'entryPoints': ['websecure'],
                                'service': 'noop@internal', 'tls': {}}

        variants = [('normal', dynamic)]
        for name in ('conflict', 'missing-reference', 'missing-definition'):
            changed = copy.deepcopy(dynamic)
            primary = changed['http']['routers']['akealens-remote']
            if name == 'conflict':
                changed['http']['routers']['conflict'] = dict(primary, tls={'options': 'akealens-local-tls@file'})
            elif name == 'missing-reference':
                primary['tls'].pop('options')
            else:
                changed['tls']['options'].pop('akealens-remote-mtls')
            variants.append((name, changed))

        for name, active in variants:
            with run_proxy(work, static, active, binary) as process:
                deadline = time.monotonic() + 30
                while True:
                    try:
                        assert fetch(work, lan, ssl.TLSVersion.TLSv1_2) == (200, b'local')
                        break
                    except (OSError, AssertionError):
                        if time.monotonic() >= deadline or process.poll() is not None:
                            raise
                        time.sleep(.15)

                for version, curl_version in ((ssl.TLSVersion.TLSv1_2, '1.2'), (ssl.TLSVersion.TLSv1_3, '1.3')):
                    assert fetch(work, lan, version) == (200, b'local')
                    assert fetch(work, lan, version, sni=OTHER, host=OTHER)[0] == 418
                    if name != 'normal':
                        rejected(lambda: fetch(work, wan, version))
                        rejected(lambda: fetch(work, wan, version, cert='client'))
                        continue
                    assert fetch(work, wan, version, cert='client') == (200, b'remote')
                    access = '/api/access-mode'
                    credentials = '/api/turn/credentials'
                    assert fetch(work, wan, version, cert='client', path=access)[0] == 302
                    for port, cert, remote in ((lan, None, False), (wan, 'client', True)):
                        status, body = fetch(work, port, version, cert=cert, path=access, session=session)
                        assert status == 200 and json.loads(body) == {'remote': remote}
                        status, body = fetch(work, port, version, cert=cert, path=credentials, session=session, csrf=csrf)
                        if remote:
                            assert status == 200 and json.loads(body)['iceServers'][0]['urls'] == [f'turn:{HOST}:443?transport=udp']
                        else:
                            assert status == 403
                    rejected(lambda: fetch(work, wan, version), handshake=True)
                    rejected(lambda: fetch(work, wan, version, cert='wrong'), handshake=True)
                    rejected(lambda: fetch(work, wan, version, sni=OTHER, host=HOST))
                    rejected(lambda: fetch(work, wan, version, host=OTHER, cert='client'))
                    rejected(lambda: fetch(work, lan, version, sni=OTHER, host=HOST))
                    rejected(lambda: fetch(work, lan, version, host=OTHER))
                    for unknown in (None, 'unknown.example.test'):
                        rejected(lambda: fetch(work, wan, version, sni=unknown, insecure=True))
                        rejected(lambda: fetch(work, lan, version, sni=unknown, insecure=True))
                    curl_http2(work, lan, False, curl_version, 'local')
                    curl_http2(work, wan, True, curl_version, 'remote')
                print(f'{name}: Traefik TLS isolation and marker checks passed')
        # HTTPS can share the address/port number with TURN when it takes TCP
        # only. HTTP/3 on an endpoint tries to claim that endpoint's UDP port.
        static_with_quic = copy.deepcopy(static)
        static_with_quic['entryPoints']['websecure-external']['http3'] = {}
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as turn_listener:
            turn_listener.bind(('127.0.0.1', wan))
            with run_proxy(work, static_with_quic, dynamic, binary) as process:
                assert process.wait(timeout=30) != 0, 'HTTP/3 must not share the reserved UDP port'
                log = (work / 'proxy.log').read_text()
                assert 'address already in use' in log and f':{wan}' in log, log
            with run_proxy(work, static, dynamic, binary) as process:
                deadline = time.monotonic() + 30
                while True:
                    try:
                        assert fetch(work, wan, ssl.TLSVersion.TLSv1_3, cert='client') == (200, b'remote')
                        break
                    except OSError:
                        if time.monotonic() >= deadline or process.poll() is not None:
                            raise
                        time.sleep(.15)
        print('HTTPS TCP shares the port number with UDP; HTTP/3 conflicts')
        raw = http.client.HTTPConnection('127.0.0.1', backend.effective_port, timeout=2)
        try:
            raw.request('GET', '/fixture-markers', headers={'Host': HOST, HEADER: remote_token})
            assert raw.getresponse().status == 403
        finally:
            raw.close()
    finally:
        backend.close()
        worker.join(timeout=2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--traefik-binary', help=f'Use a native {IMAGE} binary instead of Docker on Linux')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='akealens-single-proxy-') as tmp:
        run(Path(tmp), args.traefik_binary)
