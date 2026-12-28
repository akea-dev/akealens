"""Exercise the real HTTP process, including both restore restarts, on loopback."""
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase, skipUnless

import requests


@skipUnless(os.name == "posix", "The single-container entry point runs under Linux")
class RestoreRuntime(TestCase):
    def test_web_restore_restarts_and_review_gate(self):
        data = Path(self.enterContext(TemporaryDirectory()))
        port_socket = socket.socket()
        with port_socket:
            port_socket.bind(("127.0.0.1", 0))
            port = port_socket.getsockname()[1]
        password = secrets.token_urlsafe(18)
        source = Path(__file__).resolve().parents[1] / "source"
        env = dict(PATH=os.environ["PATH"], PYTHONPATH=str(source), PYTHONDONTWRITEBYTECODE="1",
                   HOST="127.0.0.1", PORT=str(port), ADMIN_PASSWORD=password, DATA_DIR=str(data),
                   DISK_MIN_FREE_GB="0", GO2RTC_ENABLED="0", TZ="Etc/UTC")
        proc = subprocess.Popen([sys.executable, "-m", "akealens", "run"], cwd=data, env=env)

        def stop():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise

        self.addCleanup(stop)
        session = self.enterContext(requests.Session())
        session.trust_env = False
        base = f"http://127.0.0.1:{port}"
        backup_url = base + "/admin/backup"

        def wait(held):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                self.assertIsNone(proc.poll())
                try:
                    if ((data / ".restore-review").exists() == held
                            and session.get(base + "/healthz", timeout=1).ok):
                        return
                except requests.RequestException:
                    pass
                time.sleep(.25)
            self.fail("Timed out waiting for restore restart")

        def csrf(response):
            return re.search('name="csrf_token" value="([^"]+)"', response.text).group(1)

        def login():
            data = dict(username="admin", password=password, csrf_token=csrf(session.get(base + "/login", timeout=10)))
            response = session.post(base + "/login", data=data, allow_redirects=False, timeout=15)
            self.assertEqual(response.status_code, 302)
            page = session.get(backup_url, timeout=15)
            self.assertEqual(page.url, backup_url)
            return csrf(page)

        def post(route, **fields):
            return session.post(backup_url + "/" + route, data=dict(csrf_token=token, **fields), timeout=30)

        wait(False)
        token = login()
        archive = post("download", admin_confirm_password=password, backup_password="x", confirmation="x").content
        self.assertTrue(archive.startswith(b"AKEABK1\1"))
        headers = {"Content-Type": "application/octet-stream", "X-CSRF-Token": token,
                   "X-Upload-Size": str(len(archive)), "X-Upload-Offset": "0"}
        upload = session.post(backup_url + "/upload", data=archive, headers=headers, timeout=10)
        preview = post("validate", upload=upload.json()["id"], backup_password="x")
        stage = re.search('name="token" value="([^"]+)"', preview.text).group(1)
        old_cookies = session.cookies.copy()
        self.assertTrue(post("restore", token=stage, action="restore", confirm="1").ok)
        wait(True)
        session.cookies.clear()
        session.cookies.update(old_cookies)
        self.assertIn("/login", session.get(backup_url, timeout=10).url)
        token = login()
        self.assertEqual(session.get(base + "/", timeout=10).url, backup_url)
        for path in ["/settings", "/settings/storage", "/settings/users", "/cameras"]:
            response = session.get(base + path, timeout=10)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.url, base + path)
        self.assertTrue(post("restore", action="resume", confirm="1").ok)
        # The review marker disappears just before the second restart.
        time.sleep(1.5)
        wait(False)
        login()
        home = session.get(base + "/", timeout=10)
        self.assertTrue(home.ok)
        self.assertNotIn(home.url, (backup_url, base + "/login"))
