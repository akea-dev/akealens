"""Bounded ONVIF SOAP requests to a camera endpoint chosen by the caller."""
import base64
import hashlib
import os
import re
import socket
import time
from datetime import datetime, timezone
from xml.sax.saxutils import escape


WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PASSWORD_DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
BASE64_ENCODING = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-soap-message-security-1.0#Base64Binary"


def check_declarations(reply):
    if re.search(r'<!\s*(DOCTYPE|ENTITY)', reply, re.I):
        raise ValueError('ONVIF document type is not supported')


def soap_envelope(ctx, body):
    """SOAP message with a WS-Security UsernameToken (password digest), as ONVIF requires."""
    nonce = os.urandom(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + ctx.password.encode()).digest()).decode()
    return (
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Header>'
        f'<wsse:Security xmlns:wsse="{WSSE}" xmlns:wsu="{WSU}"><wsse:UsernameToken>'
        f'<wsse:Username>{escape(ctx.user)}</wsse:Username>'
        f'<wsse:Password Type="{PASSWORD_DIGEST}">{digest}</wsse:Password>'
        f'<wsse:Nonce EncodingType="{BASE64_ENCODING}">{base64.b64encode(nonce).decode()}</wsse:Nonce>'
        f'<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security></s:Header>'
        f'<s:Body>{body}</s:Body></s:Envelope>'
    ).encode()


SOAP_LIMIT = 2 * 1024 * 1024


def soap(ctx, url, body, timeout=30):
    """POST a SOAP message over a plain socket.

    http.client and urllib hang on this camera: it does not close the connection or give a usable
    Content-Length for every reply, so we read until the end of the SOAP envelope instead.
    """
    host, path = re.match(r"https?://([^/]+)(/.*)", url).groups()
    if host.startswith("["):  # an IPv6 literal: [address]:port
        name, _, rest = host[1:].partition("]")
        port = rest.lstrip(":")
    else:
        name, _, port = host.partition(":")
    payload = soap_envelope(ctx, body)
    head = (f"POST {path} HTTP/1.1\r\nHost: {host}\r\nContent-Type: application/soap+xml; charset=utf-8\r\n"
            f"Content-Length: {len(payload)}\r\n\r\n").encode()
    deadline = time.monotonic() + timeout

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("ONVIF response timed out")
        return seconds

    data = bytearray()
    with socket.create_connection((name, int(port or 80)), timeout=timeout) as sock:
        sock.settimeout(remaining())
        sock.sendall(head + payload)
        while True:
            sock.settimeout(remaining())
            chunk = sock.recv(min(65536, SOAP_LIMIT + 1 - len(data)))
            remaining()
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > SOAP_LIMIT:
                raise ValueError("ONVIF response too large")
            # Only inspect the suffix across the latest packet boundary.
            end = len(data) - len(chunk) + len(chunk.rstrip())
            if data.endswith(b"Envelope>", 0, end):
                break
    reply = data.decode(errors="replace")
    check_declarations(reply)
    status = reply.split("\r\n", 1)[0]
    # A camera may echo account details or private URLs even in a fault.
    # Only the numeric HTTP status belongs in logs and diagnostics.
    match = re.match(r"^HTTP/\d+(?:\.\d+)? ([0-9]{3})(?: |$)", status)
    if not match or match[1] != "200" or "Fault>" in reply:
        reason = f"HTTP {match[1]}" if match else "invalid HTTP status"
        if "Fault>" in reply:
            reason += " (SOAP fault)"
        raise RuntimeError(f"ONVIF error: {reason}")
    return reply
