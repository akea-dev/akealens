"""Two-process, disposable Federation lab. See docs/FEDERATION.md.

Run in separate development containers with no existing data or settings mounted.
Transfer only the private one-use manifest between hosts, never an application key.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from flask import request
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request

from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from werkzeug.serving import generate_adhoc_ssl_pair, make_server, WSGIRequestHandler

from akealens.app import create_app
from akealens.auth_local import hash_password
from akealens.cameras import camera_data_dir
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.federation_transport import PATH
from akealens.turn import private_ip
from recording_validation import media_identity, validated_media
from timeline_index import store_duration
from timeline_metadata import file_key, metadata_path, write_metadata

DAY = "2026-01-09"


class Quiet(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


@contextmanager
def serve(app, host="127.0.0.1", port=0, tls=None):
    server = make_server(host, port, app, threaded=True, request_handler=Quiet, ssl_context=tls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


class Browser:
    def __init__(self, port, password):
        self.origin = f"http://127.0.0.1:{port}"
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        self.csrf = self.token(self.http("/login"))
        self.csrf = self.token(self.http("/login", dict(username="operator", password=password)))

    @staticmethod
    def token(page):
        return re.search(rb'data-csrf="([^"]+)"', page)[1].decode()

    def http(self, path, data=None, *, api=False, status=200):
        assert path.startswith("/") and not path.startswith("//")
        body, headers = None, {}
        if data is not None:
            headers["X-CSRF-Token"] = self.csrf
            if api:
                headers["Content-Type"] = "application/json"
                body = json.dumps(data).encode()
            else:
                body = urlencode(data, doseq=True).encode()
        try:
            response = self.opener.open(Request(self.origin + path, body, headers), timeout=40)
        except HTTPError as error:
            response = error
        with response:
            assert response.status == status, (response.status, status)
            return response.read()

    def api(self, path, data=None):
        return json.loads(self.http(path, data, api=True))

    def form(self, path, data):
        page = self.http(path)
        revision = re.search(rb'name="revision" value="([^"]+)"', page)[1].decode()
        return self.http(path, dict(data, revision=revision, csrf_token=self.csrf))


def publish(state, count):
    db, settings = state["db"], state["settings"]
    folder = Path(settings.local_root) / "0" / "camera-1" / ("Tapo " + DAY)
    folder.mkdir(parents=True)
    work = camera_data_dir(settings, db.camera_by_id(1))
    work.mkdir(parents=True, exist_ok=True)
    paths = []
    for index in range(count):
        path = folder / f"Tapo {DAY} event 10-0{index}-00.mp4"
        if paths:
            shutil.copyfile(paths[0], path)
        else:
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=320x240:rate=20", "-f", "lavfi", "-i", "sine=frequency=350",
                            "-t", "3", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast",
                            "-pix_fmt", "yuv420p", "-g", "20", "-c:a", "aac", "-movflags", "+faststart",
                            str(path)], check=True, timeout=60)
        start = datetime.fromisoformat(DAY + "T10:00").timestamp() + index * 60
        meta = dict(version=1, start=start, motion=start, requested_end=start + 3)
        write_metadata(path, meta)
        media = validated_media(path, meta)
        assert media.seconds and store_duration(work / "timeline-index.sqlite3", path, file_key(path), media,
                                                meta, media_identity(path.stat()))
        paths.append(path)
    return paths


def wait_for(check):
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.3)
    raise TimeoutError("lab check timed out")


def source(args, state, browser, paths, root):
    fed = state["federation"]
    # This lab exercises a pre-mode custom share with explicit removal rights.
    owner = next(u for u in fed.db.list_users() if u["role"] == "admin")
    fed.issue(fed.db.user_by_id(owner["id"]), fed.local_name, {"1": ["archive", "delete", "purge"]})
    cert, key = generate_adhoc_ssl_pair()
    leaf, private = root / "cert.pem", root / "key.pem"
    leaf.write_bytes(cert.public_bytes(Encoding.PEM))
    private.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))

    revoked, checked = state["lab_sync"]

    def endpoint(environ, start):
        if environ["PATH_INFO"] != PATH:
            start("404 Not Found", [])
            return []
        return state["lab_app"](environ, start)

    with serve(endpoint, args.bind, args.port, (str(leaf), str(private))) as port:
        manifest = dict(code=fed.pairing[0], pin=sha256(cert.public_bytes(Encoding.DER)).hexdigest(),
                        site=fed.config["site"], port=port)
        with args.manifest.open("x") as file:
            json.dump(manifest, file)
        print("Source ready. Transfer the private manifest and start the controller.", flush=True)
        wait_for(lambda: not paths[1].exists())
        events = browser.api("/api/timeline/1?day=" + DAY)["events"]
        hidden, = [e for e in events if e["deleted"]]
        assert paths[0].exists() and not metadata_path(paths[1]).exists()
        assert browser.api(hidden["action_url"], dict(action="restore", identity=hidden["identity"],
                                                     confirm=True))["ok"]
        wait_for(lambda: not paths[2].exists())
        assert not metadata_path(paths[2]).exists()
        assert [r["name"] for r in browser.api("/api/files", dict(op="open"))["rows"]] == [paths[0].name]
        joined, = fed.config["in"]
        browser.form("/settings/federation", dict(operation="share", site=joined,
                     **{"off-camera-1": ["delete", "purge"]}))
        assert fed.config["in"][joined]["grants"] == {"1": ["archive"]}
        revoked.set()
        assert checked.wait(90)
        time.sleep(.5)
        browser.form("/settings/federation", dict(operation="revoke", site=joined))
        assert paths[0].exists() and not state["db"]._all("SELECT * FROM recording_deletions")
        print("Source passed. Local recovery, unrelated clip, sidecars, index, revocation and markers verified.")


def controller(args, state, browser, paths, password):
    manifest = json.loads(args.manifest.read_bytes())
    site = manifest["site"]
    page = browser.http("/settings/federation", dict(operation="prepare", code=manifest["code"],
                         ip=private_ip(args.source_ip), port=manifest["port"], pin=manifest["pin"]))
    assert site.encode() in page
    ticket = re.search(rb'name="ticket" value="([^"]+)"', page)[1].decode()
    browser.http("/settings/federation", dict(ticket=ticket, operation="pair"))
    prefix = f"/federation/{site}"
    timeline = prefix + "/api/timeline/1?day=" + DAY
    events = browser.api(timeline)["events"]
    assert len(events) == 3 and all("action_url" not in row for row in events)
    browser.form("/settings/roles?role=admin", dict(role="admin", operation="save",
                 admin_confirm_password=password, **{"camera-" + site + ".1": ["delete", "purge"]}))
    first, second, third = sorted(browser.api(timeline)["events"], key=lambda e: e["start"])
    original = browser.http(first["url"])
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", "pipe:0", "-map", "0:v",
                    "-map", "0:a", "-f", "null", "-"], input=original, check=True, timeout=30)
    for item, method in [(first, "delete"), (second, "purge")]:
        url = item["action_url"]
        raw = dict(action="scope", identity=item["identity"])
        scope = browser.api(url, raw)
        assert scope["count"] == 1 and scope["actions"] == ["delete", "purge"]
        command = dict(raw, action=method, confirm=True, permanent=method == "purge", scope_token=scope["token"])
        assert browser.api(url, command)["ok"]
        assert browser.api(url, command)["ok"]
        if method == "delete":
            browser.http(item["url"], status=404)
    wait_for(lambda: len(browser.api(timeline)["events"]) == 2)
    assert browser.http(first["url"]) == original
    listing = browser.api("/api/files", dict(op="open", camera="all"))
    ids = [row["id"] for row in listing["rows"] if not row.get("site") or row["url"] == third["url"]]
    assert len(ids) == 2
    data = dict(key=listing["key"], version=0)
    result = browser.api("/api/files", dict(data, op="select", ids=ids, value=True))
    data.update(action="purge", version=result["version"])
    preview = browser.api("/api/files", dict(data, op="prepare"))
    assert len(preview["scope"]) == 2 and preview["count"] == 2
    ticket = preview["ticket"]
    while ticket:
        result = browser.api("/api/files", dict(data, op="execute", ticket=ticket, permanent=True, confirm=True))
        ticket = result["ticket"]
    assert result["done"] == 2 and not paths[0].exists()
    def denied():
        try:
            browser.http(first["action_url"], dict(action="scope", identity=first["identity"]), api=True, status=403)
        except AssertionError:
            return False
        return True
    wait_for(denied)
    assert browser.http(first["url"]) == original
    browser.http("/settings/federation", dict(operation="refresh", site=site))
    assert "action_url" not in browser.api(timeline)["events"][0]
    print("Controller passed. H.264 + AAC decoded, explicit admin opt-in, hide, purge, replay and mixed selection.")
    print("Source revocation confirmed.", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("source", "controller"))
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=28443)
    parser.add_argument("--source-ip")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    os.umask(0o077)
    os.environ.update(TZ="Etc/UTC", GO2RTC_ENABLED="0")
    time.tzset()
    with tempfile.TemporaryDirectory(prefix="federation-lab-") as tmp:
        settings = Settings(data_dir=Path(tmp), secret_key=secrets.token_hex(32), encryption_key=Vault.generate_key())
        app = create_app(settings)
        state = app.extensions["akealens"]
        state["lab_app"] = app
        revoked, checked = state["lab_sync"] = (threading.Event(), threading.Event())

        @app.after_request
        def confirm(response):
            if revoked.is_set() and request.path == PATH and request.json.get("action") == "inventory":
                checked.set()
            return response

        db = state["db"]
        password = secrets.token_urlsafe()
        db.add_user("local", "operator", "Operator", "admin", hash_password(password))
        vault = state["vault"]
        db.add_camera(0, "Fixture", "fixture.invalid", 554, 2020, "stream1", vault.encrypt("x"), vault.encrypt("x"))
        assert not db.camera_by_id(1)["enabled"]
        paths = publish(state, 3 if args.mode == "source" else 1)
        with serve(app) as port:
            browser = Browser(port, password)
            if args.mode == "source":
                source(args, state, browser, paths, Path(tmp))
            else:
                controller(args, state, browser, paths, password)
        state["timeline_indexer"].close()
        state["live_manager"].close()
        db.close()


if __name__ == "__main__":
    main()
