"""Exercise the shipped commands with container-side environment expansion."""
import os
import shutil
import socket
import subprocess
import textwrap
import threading
import unittest
from pathlib import Path


def command(path):
    block = path.read_text().split('    healthcheck:\n      test:\n')[1].split('      interval:')[0]
    args, script = block.split('        - |\n')
    return [line.strip()[2:].strip('"') for line in args.splitlines()] + [
        textwrap.dedent(script).replace('$$', '$')]


@unittest.skipUnless(shutil.which('timeout') and shutil.which('bash'), 'Linux image tools required')
class ComposeHealth(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        self.cmd = command(root / 'compose.yaml')
        for name in ('compose.lan.yaml', 'compose.traefik.yaml', 'compose.ghcr.yaml'):
            self.assertEqual(command(root / name), self.cmd)
        self.assertEqual(self.cmd[:-1], ['CMD', 'timeout', '3', 'bash', '-ec'])
        self.assertIn('$' + '{PORT-8080}', self.cmd[-1])

    def run_check(self, port):
        return subprocess.run(self.cmd[1:], env=dict(os.environ, PORT=str(port)),
                              capture_output=True, timeout=5).returncode

    def response(self, reply):
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen()
            server.settimeout(5)
            port = server.getsockname()[1]
            request = []
            def serve():
                with server.accept()[0] as client:
                    client.settimeout(5)
                    stream = client.makefile('rb')
                    with stream:
                        request.append(stream.readline())
                        while stream.readline() not in (b'\r\n', b''):
                            pass
                        if reply is None:
                            stream.read(1)  # wait for the client deadline
                        else:
                            client.sendall(reply)
            thread = threading.Thread(target=serve)
            thread.start()
            code = self.run_check(port)
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(request, [b'GET /healthz HTTP/1.0\r\n'])
            return code

    def test_http(self):
        self.assertEqual(self.response(b'HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nok\n'), 0)
        for reply in (b'HTTP/1.0 503 Unavailable\r\n\r\n', b'HTTP/1.1 200 OK\r\n', b'bad 200 OK\r\n\r\n'):
            self.assertNotEqual(self.response(reply), 0)

    def test_timeout_unreachable_and_invalid_port(self):
        self.assertEqual(self.response(None), 124)
        with socket.socket() as unused:
            unused.bind(('127.0.0.1', 0))
            self.assertNotEqual(self.run_check(unused.getsockname()[1]), 0)
        for port in ('', '0', '65536', 'http'):
            self.assertNotEqual(self.run_check(port), 0)
