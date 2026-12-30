"""Single-origin, authenticated transport for the v1 Federation API."""

import hashlib
import hmac
import http.client
import json
import re
import secrets
import socket
import ssl
import time

from .turn import hostname, private_ip

PATH = "/api/federation/v1"
MAX_REQUEST = 120_000
MAX_RESPONSE = 16 * 1024 * 1024


class FederationError(Exception):
    def __init__(self, status=503):
        super().__init__("Federation request failed")
        self.status = status if status in (400, 403, 404, 409, 416, 429, 502, 503) else 503


def destination(ip, host="", pin="", port=443):
    """Validate an admin-specified target. No redirects, DNS lookups or environment proxies."""
    ip = private_ip(ip.strip())
    host = host.strip() or ip
    pin = pin.replace(":", "").strip().lower()
    port = int(port)
    if port != 443 and not 1024 <= port <= 65535:
        raise ValueError("invalid port")
    if pin and not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("invalid certificate fingerprint")
    return {"ip": ip, "host": ip if host == ip else hostname(host), "pin": pin, "port": port}


def connection(peer):
    endpoint = destination(peer["ip"], peer["host"], peer["pin"], peer["port"])
    pin = endpoint["pin"]
    if pin:
        # An independently supplied leaf certificate fingerprint is the trust
        # anchor for this one connection. Verify it before sending any headers.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    else:
        context = ssl.create_default_context()
    host = endpoint["host"]
    conn = http.client.HTTPSConnection(host, endpoint["port"], context=context, timeout=5)
    conn.auto_open = False
    with socket.create_connection((endpoint["ip"], endpoint["port"]), timeout=3) as raw:
        conn.sock = context.wrap_socket(raw, server_hostname=host)
    if pin and not hmac.compare_digest(hashlib.sha256(conn.sock.getpeercert(True)).hexdigest(), pin):
        conn.close()
        raise FederationError(403)
    return conn


def encode(data):
    return json.dumps(data, allow_nan=False, separators=(",", ":")).encode()


def send(peer, body, secret=None, *, before_send=None):
    managing = body.get("action") == "manage"
    converting = body.get("action") == "archive" and body.get("data", {}).get("compatible") is True
    body = encode({**body, "api": 1, "time": int(time.time()), "nonce": secrets.token_hex(16)})
    if len(body) > MAX_REQUEST:
        raise FederationError(400)
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if secret:
        headers["Authorization"] = "Akealens " + hmac.digest(secret.encode(), body, "sha256").hex()
    try:
        conn = connection(peer)
        try:
            if before_send:
                before_send()
            conn.request("POST", PATH, body=body, headers=headers)
            conn.sock.settimeout(190 if converting else 75 if managing else 15)
            response = conn.getresponse()
            if converting and conn.sock:
                conn.sock.settimeout(15)
            if not 200 <= response.status < 300:
                response.close()
                raise FederationError(response.status)
            return response
        finally:
            # HTTPResponse owns its own file handle on the connection.
            conn.close()
    except (OSError, http.client.HTTPException, ValueError) as err:
        raise FederationError() from err


def read_json(response):
    try:
        with response:
            payload = response.read(MAX_RESPONSE + 1)
            if len(payload) > MAX_RESPONSE:
                raise FederationError()
            value = json.loads(payload)
            if not isinstance(value, dict):
                raise FederationError()
            return value
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as err:
        raise FederationError() from err
