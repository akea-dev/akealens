"""Motion detection, ring buffer and reliable local event archiving."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import hashlib
import json
import os
import queue
import re
import secrets
import socket
import stat
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import subprocess
import math
from xml.sax.saxutils import escape
import threading
import time
import weakref
from dataclasses import replace
from datetime import datetime, timezone


from akealens_storage.base import ARCHIVE_NAME_SLOTS, PENDING_NAME, StorageError, VIDEO_SUFFIXES
from recorder import finalization
from recorder.journal import Event, event_id, read_journal, restore, saved_id, snapshot
from recorder.handoff import isolate, same_content
from recorder.notifications import check_declarations, notification_items
from recorder.selection import select_segments
from recorder.native import FormatBoundary, expected_content, layout
from akealens.application_log import history, PROPERTIES
from durable_files import ensure_dir, publish, sync_dir, sync_file, write_json
from akealens.quarantine import LOCK as quarantine_lock, preserve_recovery
from timeline_metadata import metadata_path, read_metadata, write_metadata
from akealens_recorder import log
from recording_buffer import disk_segments, segment_start
from event_receipt import Receipt, local_receipt
from motion_policy import Episode, PERSON, MotionPolicy, MotionReceipt, MOTION_SOURCES, people_only, property_name
from coverage_map import tolerance
from join_evidence import annotate, correct_tails, JoinEvidence, partition
from mp4_coverage import (GAP_TOLERANCE, MAX_COVERAGE_RANGES, audio_boundary,
                          segment_coverage, segment_intervals, segment_profile)
from recording_activity import recording_id
from recording_validation import (media_identity, peek_validation, plausible_duration, take_validation,
                                  validate_and_publish, validated_duration, validated_media, verification_key)
from timeline_index import current_key, store_duration

# the camera's subscription is short-lived: ask for a new one before it expires
SUBSCRIPTION_SECONDS = 300
MAX_UNQUALIFIED_SECONDS = 1800
MAX_UNQUALIFIED_BYTES = 512 * 1024**2
# Keep camera classification chatter off the durable motion control path.
PERSON_CHECKPOINT_SECONDS = 5
# An object identity cannot be supplied as the name of an ONVIF property.
EXTERNAL_TRIGGER = object()

WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PASSWORD_DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
BASE64_ENCODING = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-soap-message-security-1.0#Base64Binary"


def _ignore(kind, detail=""):
    """Default status sink: the single-user programs only log."""


# ---------- ONVIF motion events ----------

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


def reach(ctx, url):
    """The camera advertises its LAN address: swap in the host and port we actually reach it on."""
    return re.sub(r"//[^/]+/", f"//{ctx.onvif_netloc}/", url, count=1)


def recorder_items(ctx, items):
    for item in items:
        name, _, topic, _ = item
        if name in ctx.motion_events or any(word in name + topic.lower() for word in
                                            ('motion', 'person', 'people', 'animal', 'pet', 'vehicle', 'detect', 'alarm')):
            yield item


def detection_items(ctx, reply):
    yield from recorder_items(ctx, notification_items(reply))


def motion_states(ctx, reply):
    for name, state, topic, *_ in detection_items(ctx, reply):
        if state is not None and (prop := property_name(name, topic)) is not None:
            yield prop, state


def audit_detection(ctx, at, items, values=None):
    if ctx.audit_detection:
        try:
            if values is None:
                ctx.audit_detection(at, items)
            else:
                ctx.audit_detection(at, items, values)
        except Exception:
            log.warning("Detection audit unavailable; recorder delivery continues")

def deliver_detection(ctx, receipt, found, events, states, report):
    """Deliver a batch in wire order using its single local receipt."""
    found = tuple(found)
    # Both consumers see the same immutable settings even if a callback
    # publishes another snapshot before this batch leaves the queue.
    values = ctx.rotation_settings() if ctx.policy_slot and ctx.rotation_settings else None
    audit_detection(ctx, receipt, found, values)
    report("onvif_notification", receipt.wall)
    received_count = len(found)
    found = tuple(recorder_items(ctx, found))
    if ctx.motion_watchdog is not None:
        ctx.motion_watchdog.initialized(found)
    changes = 0
    summary = {}
    for name, value, topic, operation in found:
        prop = property_name(name, topic)
        if prop is not None and value is not None and states.get(prop) != value:
            states[prop] = value
            changes += 1
            summary[PROPERTIES.get(prop,'Unknown')] = 'true' if value else 'false'
        elif prop is None or value is None:
            summary['Unknown'] = 'unknown'
        item = (receipt, name, value, topic, operation)
        events.put(item if values is None else (*item, values))
    if len(found) < received_count:
        summary["Unknown"] = "unknown"
    if summary:
        history.event('ONVIF','Notification',ctx,**summary)
    return changes


def unsubscribe(ctx, pull_url):
    """Best-effort cleanup so reconnects do not accumulate camera subscriptions."""
    try:
        soap(ctx, pull_url,
             '<Unsubscribe xmlns="http://docs.oasis-open.org/wsn/b-2"/>', timeout=5)
    except Exception:
        pass


# Token-addressed ONVIF callback shared by camera workers.
_WEBHOOK_LOCK = threading.RLock()
_WEBHOOK_ROUTES = {}
_WEBHOOK_SERVER = None


def _start_webhook_server():
    global _WEBHOOK_SERVER
    with _WEBHOOK_LOCK:
        if _WEBHOOK_SERVER is not None:
            return
        port = int(os.getenv("ONVIF_WEBHOOK_PORT", "8081"))

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 10  # Bound idle header/body reads on camera callback sockets.

            def reply(self, status, body=b"", content_type="text/plain; charset=utf-8"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, fmt, *args):
                return  # request path contains the bearer token

            def do_GET(self):
                self.reply(200, b"ok") if self.path == "/healthz" else self.reply(404)

            def do_POST(self):
                with _WEBHOOK_LOCK:
                    route = _WEBHOOK_ROUTES.get(urlsplit(self.path).path)
                if route is None:
                    self.reply(404)
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self.reply(400)
                    return
                if size < 1 or size > 262144:
                    self.reply(413)
                    return
                try:
                    raw = self.rfile.read(size)
                    if len(raw) != size:
                        self.reply(400)
                        return
                except (OSError, ValueError):
                    self.reply(400, b"invalid ONVIF event")
                    return
                ctx, events, states, guard, report = route
                changes = 0
                with guard:
                    receipt = Receipt.now()
                    with _WEBHOOK_LOCK:
                        registered = _WEBHOOK_ROUTES.get(urlsplit(self.path).path) is route
                    if not registered or (ctx.drain and ctx.drain.cutoff is not None):
                        self.reply(404)
                        return
                    try:
                        found = tuple(notification_items(raw.decode("utf-8")))
                    except (UnicodeError, ValueError):
                        audit_detection(ctx, receipt, (('__parse_error__', None, '', ''),))
                        self.reply(400, b"invalid ONVIF event")
                        return
                    changes = deliver_detection(ctx, receipt, found, events, states, report)
                if changes:
                    log.info("onvif webhook: received %d state change(s)", changes)
                body = (b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
                        b'<s:Body/></s:Envelope>')
                self.reply(200, body, "application/soap+xml; charset=utf-8")

            def do_HEAD(self):
                self.reply(200) if self.path == "/healthz" else self.reply(404)

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        _WEBHOOK_SERVER = Server(("0.0.0.0", port), Handler)
        _WEBHOOK_SERVER.worker = threading.Thread(target=_WEBHOOK_SERVER.serve_forever,
                                                 name="onvif-webhook", daemon=True)
        _WEBHOOK_SERVER.worker.start()
        log.info("onvif webhook listener ready on port %d", port)


def webhook_running():
    return bool(_WEBHOOK_SERVER and _WEBHOOK_SERVER.worker.is_alive())


def _register_webhook(ctx, events, report=_ignore):
    base_url = os.getenv("ONVIF_WEBHOOK_BASE_URL", "").strip().rstrip("/")
    parts = urlsplit(base_url)
    if parts.scheme != "http" or not parts.netloc or parts.path not in ("", "/"):
        raise RuntimeError("ONVIF_WEBHOOK_BASE_URL must be http://host:port")
    _start_webhook_server()
    token = secrets.token_urlsafe(32)
    path = "/onvif/notify/" + token
    with _WEBHOOK_LOCK:
        _WEBHOOK_ROUTES[path] = (ctx, events, {}, ctx.motion_ingress or threading.Lock(), report)
    return token, base_url + path


def _unregister_webhook(token):
    if token:
        with _WEBHOOK_LOCK:
            route = _WEBHOOK_ROUTES.pop("/onvif/notify/" + token, None)
        if route is not None:
            # Let an accepted callback finish before enqueuing the disconnect reset.
            with route[3]:
                pass


def subscribe_webhook(ctx, callback_url):
    device = f"http://{ctx.onvif_netloc}/onvif/device_service"
    caps = soap(ctx, device, '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl">'
                             '<Category>All</Category></GetCapabilities>')
    found = re.search(r"<[^>]*Events[^>]*>\s*<[^>]*XAddr[^>]*>([^<]+)<", caps)
    events_url = reach(ctx, found[1]) if found else f"http://{ctx.onvif_netloc}/onvif/service"
    body = (
        '<Subscribe xmlns="http://docs.oasis-open.org/wsn/b-2">'
        '<ConsumerReference><wsa:EndpointReference xmlns:wsa="http://www.w3.org/2005/08/addressing">'
        f'<wsa:Address>{callback_url}</wsa:Address>'
        '</wsa:EndpointReference></ConsumerReference>'
        f'<InitialTerminationTime>PT{SUBSCRIPTION_SECONDS + 30}S</InitialTerminationTime>'
        '</Subscribe>'
    )
    reply = soap(ctx, events_url, body)
    address = re.search(r"SubscriptionReference>.*?Address[^>]*>([^<]+)<", reply, re.S)
    if not address:
        raise RuntimeError("camera returned no webhook subscription reference")
    return reach(ctx, address[1])


def renew_webhook(ctx, subscription_url):
    return soap(ctx, subscription_url,
                '<Renew xmlns="http://docs.oasis-open.org/wsn/b-2">'
                f'<TerminationTime>PT{SUBSCRIPTION_SECONDS + 30}S</TerminationTime>'
                '</Renew>', timeout=15)


class MotionWatchdog:
    """Coordinate one optional synchronization request per silent interval."""
    def __init__(self, timeout):
        self.grace = min(timeout / 2, 30)
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.current = (None, None)
        self.attempted = None
        self.initial = None

    def confirm(self, source, last_active):
        with self.lock:
            current = (source, last_active)
            if current != self.current:
                self.current = current
                self.wake.set()

    def remaining(self, now):
        with self.lock:
            source, at = self.current
            if at is None or self.current == self.attempted:
                return math.inf
            return max(0, at + self.grace - now)

    def request(self):
        with self.lock:
            self.attempted = self.current
            self.initial = set()

    def initialized(self, items):
        with self.lock:
            if self.initial is not None:
                self.initial.update(property_name(name, topic) for name, value, topic, operation in items
                                    if value is not None and operation == 'initialized')

    def response(self):
        with self.lock:
            items, self.initial = self.initial, None
            source, _ = self.current
            if items and (source in items if source else any(p in items for p in MOTION_SOURCES)):
                return 'authoritative initialized state observed'
            return 'partial initialized state observed' if items and items - {None} else 'no initialized state observed'


def onvif_loop(ctx, events, stop, report=_ignore):
    backoff = 5

    while not stop.is_set():
        token = subscription = None
        failed = False

        try:
            token, callback = _register_webhook(ctx, events, report)
            subscription = subscribe_webhook(ctx, callback)
            backoff = 5
            report("online", "")

            watchdog = ctx.motion_watchdog
            sync_supported = True
            response_due = math.inf

            def sync_state(reason):
                nonlocal sync_supported, response_due
                if not sync_supported or not ctx.option('motion_sync_enabled', ctx.motion_sync_enabled) or stop.is_set():
                    return
                if watchdog is not None:
                    if response_due != math.inf:
                        log.info("onvif %s: synchronization %s", ctx.name, watchdog.response())
                    watchdog.request()
                log.info("onvif %s: synchronization requested (%s)", ctx.name, reason)
                try:
                    soap(ctx, subscription, '<SetSynchronizationPoint xmlns="http://www.onvif.org/ver10/events/wsdl"/>', timeout=5)
                except Exception as err:
                    # Keep the working subscription and avoid retry loops on unsupported cameras.
                    sync_supported = False
                    if watchdog is not None:
                        watchdog.response()
                    response_due = math.inf
                    message = ctx.scrub(str(err))
                    status = 'unsupported' if 'actionnotsupported' in message.lower() else 'failed'
                    log.info("onvif %s: synchronization %s: %s", ctx.name, status, message)
                else:
                    log.info("onvif %s: synchronization accepted; awaiting initialized state", ctx.name)
                    if watchdog is not None:
                        response_due = time.monotonic() + 5

            renewal = time.monotonic() + SUBSCRIPTION_SECONDS - 45
            sync_state('subscription')
            while not stop.is_set():
                now = time.monotonic()
                if now >= response_due:
                    log.info("onvif %s: synchronization %s", ctx.name, watchdog.response())
                    response_due = math.inf
                if now >= renewal:
                    renew_webhook(ctx, subscription)
                    renewal = time.monotonic() + SUBSCRIPTION_SECONDS - 45
                    report("online", "renewed")
                    sync_state('renewal')
                    continue
                if watchdog is None:
                    stop.wait(max(0, renewal - now))
                    continue
                watchdog.wake.clear()
                if stop.is_set():
                    break
                silence = watchdog.remaining(now) if sync_supported and ctx.option(
                    'motion_sync_enabled', ctx.motion_sync_enabled) else math.inf
                if silence == 0 and response_due == math.inf:
                    # A nearby renewal can satisfy the same request, but never
                    # defer the watchdog all the way to the freshness deadline.
                    if renewal - now <= min(5, watchdog.grace / 2):
                        silence = math.inf
                    else:
                        sync_state('motion silence')
                        continue
                if response_due != math.inf:
                    silence = math.inf  # Keep one initialized-response window in flight.
                watchdog.wake.wait(max(0, min(silence, renewal - now, response_due - now)))

        except Exception as err:
            failed = True
            message = ctx.scrub(str(err))
            log.warning(
                "onvif webhook: %s (retry within %ss)",
                message, backoff
            )
            report("offline", message)

        finally:
            _unregister_webhook(token)

            if subscription:
                unsubscribe(ctx, subscription)

            # Reset stale motion states after a disconnect.
            if token and not stop.is_set():
                with ctx.motion_ingress or nullcontext():
                    receipt = Receipt.now()
                    audit_detection(ctx, receipt, [('__reset__', False, '', 'reset')])
                    events.put((receipt, "__reset__", False))

        if failed:
            if ctx.recovery:
                ctx.recovery.wait("onvif", (ctx.onvif_address, ctx.onvif_port), stop, backoff)
            else:
                stop.wait(backoff)
            backoff = min(backoff * 2, 120)

# ---------- ring buffer and events ----------

def detection_slice(rows, left, right):
    return [[max(start, left), min(end, right), kind] for start, end, kind in rows
            if max(start, left) < min(end, right)]


class DetectionTrack:
    """Bound markers by ONVIF freshness, independent of pre/post-roll and video rotation."""

    def __init__(self):
        self.open = {}

    def update(self, rows, policy, now, *, classifications=False, observed=None):
        changed = False
        person, receipt = policy.states.get(PERSON, (False, None))
        signals = {'motion': policy.active_receipt, 'person': receipt if person else None}
        if classifications:
            del signals['motion']
        for kind, signal in signals.items():
            active = signal and now.elapsed_since(signal) < policy.timeout
            current = self.open.get(kind)
            if current and (not active or current[1] < now.wall):
                current[1] = min(current[1], now.wall)
                self.open.pop(kind)
                if current[1] <= current[0]:
                    rows.remove(current)
                current = None
                changed = True
            if active:
                expiry = signal.wall + policy.timeout
                if current:
                    current[1] = expiry
                elif len(rows) < 1024:
                    # A subscription's initial state may predate this event.
                    # Only a real rising edge starts an All Motion marker.
                    if classifications and not (observed and observed.name == PERSON
                                                and observed.kind == 'transition'
                                                and observed.reason == 'classification'):
                        continue
                    self.open[kind] = [now.wall, expiry, kind]
                    rows.append(self.open[kind])
                    changed = True
        return changed

    def split(self, clip, boundary):
        rows = clip.detections
        clip.detections = detection_slice(rows, clip.start, boundary)
        # Keep references to active rows only in the successor. The completed
        # half is immutable by the time the assembly thread receives it.
        return [row for row in rows if row[1] > boundary]


def segments(ctx):
    """Ring buffer files as (epoch second the segment starts at, path), oldest first."""
    spool = ctx.segment_spool
    if spool:
        disk = spool.directory.read()
    else:
        try:
            disk = disk_segments(ctx.buffer_dir)
        except FileNotFoundError:
            # Legacy callers may run before the first buffer is created.
            return []
    ram = {}
    if spool:
        with spool.lock:
            ram = spool.ram_files.copy()
    found = [(start, path) for name, (start, path, _) in disk.items() if name not in ram]
    for name, (path, _) in ram.items():
        start = segment_start(name)
        if start is not None and not path.is_symlink():
            found.append((start, path))
    return sorted(found)


def retention_start(ctx, event):
    # Recovered clips can have a longer pre-roll or nominal segment than
    # the replacement worker. Retain their full source interval.
    pre = 0 if event.detections is not None and ctx.continuous else max(ctx.pre, event.pre or 0)
    return event.start - pre - 2 * max(ctx.segment, event.nominal or 0)


def prune_buffer(ctx, event, now):
    """Drop segments that no event can need: keep ctx.pre seconds before now, or before the open event."""
    keep_from = retention_start(ctx, event) if event else now - ctx.pre - 2 * ctx.segment
    for start, path in segments(ctx):
        if start < keep_from:
            if ctx.segment_spool:
                ctx.segment_spool.discard(path)
            else:
                path.unlink(missing_ok=True)


def assembly_part(out):
    return out.with_suffix('.mov.part' if out.suffix == '.mov' else '.part')


def recover_part(out):
    part = assembly_part(out)
    if not part.exists() or out.exists():
        return False
    metadata = read_metadata(out)
    # A crash can leave a valid fMP4 prefix with its original full sidecar.
    # New journal entries retain their input segments until atomic publication.
    # Never promote a prefix as the committed part or acknowledge its journal.
    if out.suffix == '.mov' or (metadata and metadata.get('episode_id')):
        part.rename(part.with_name(part.name + '.interrupted-' + secrets.token_hex(4)))
        sync_dir(part.parent)
        return False
    try:
        seconds = validated_duration(part)
        if not metadata or not plausible_duration(metadata, seconds):
            raise ValueError('missing or inconsistent assembly metadata')
    except (OSError, ValueError):
        # Preserve interrupted assembly for manual diagnosis, then retry from segments.
        part.rename(part.with_name(part.name + '.interrupted-' + secrets.token_hex(4)))
        log.warning("Unrecoverable interrupted assembly retained: %s", out.name)
        return False
    # A playable .part can be a finalized prefix of the intended concat.
    # The sidecar was prepared from the inputs, before assembly completed.
    if metadata.pop('segments', None) is not None:
        metadata.pop('gaps', None)
        metadata['interrupted'] = True
        write_metadata(out, metadata)
    publish(part, out)
    log.info("Recovered interrupted assembly: %s", out.name)
    return True


def recover_interrupted(ctx):
    """Called once by the motion controller before it starts writing new clips."""
    examined = 0
    recovered = []
    for folder in ctx.events_dir.glob('[0-9]' * 8):
        if folder.is_symlink() or not folder.is_dir():
            continue
        for part in folder.glob('*.part'):
            if part.is_symlink() or not re.fullmatch(r'\d{6}(?:_\d{1,18})?(?:\.mov)?\.part', part.name):
                continue
            if examined >= 8:
                log.warning("More interrupted assemblies retained for manual recovery")
                return recovered
            examined += 1
            target = part.with_suffix('' if part.name.endswith('.mov.part') else '.mp4')
            if recover_part(target):
                recovered.append(target)
    return recovered


def join(parts, out, drain=None, *, expected=None):
    """Stream copy one consistent recording format, then publish atomically."""
    native = out.suffix == '.mov'
    for index, path in enumerate(parts):
        if path.suffix != out.suffix:
            raise FormatBoundary(index)
    list_file = out.with_suffix(".mov.txt" if native else ".txt")
    part = assembly_part(out)
    if recover_part(out):
        return
    if native and expected is None:
        expected = expected_content(parts)
    # The longest track (usually AAC padding) is not the video clock.
    # A duration directive shifts the next file without dropping any packet.
    metadata = read_metadata(out) or {}
    timing = metadata.get('segments', ())
    manifest = []
    for number, path in enumerate(parts):
        manifest.append(f"file '{path.resolve().as_posix()}'\n")
        if len(timing) == len(parts):
            manifest.append(f"duration {timing[number][1]:.9f}\n")
        elif native or metadata.get('skips'):
            profile = segment_profile(path)
            if profile:
                manifest.append(f"duration {profile.duration:.9f}\n")
    list_file.write_text(''.join(manifest))
    try:
        # MOV already carries the H.264 decoder configuration. Inserting
        # Annex B headers at every file would change the stored packets.
        command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                   *(["-auto_convert", "0"] if native else []), "-i", str(list_file),
                   *(["-map", "0:v:0", "-map", "0:a:0?"] if native else []), "-c", "copy",
                   "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
                   "-f", "mov" if native else "mp4", str(part)]
        if drain is None:
            subprocess.run(command, stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=600)
        else:
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
                drain.assembly = proc
                try:
                    try:
                        code = proc.wait(timeout=600)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        raise
                    if code:
                        raise subprocess.CalledProcessError(code, command)
                finally:
                    drain.assembly = None
        if native and layout(part)[1:] != expected:
            raise ValueError("native assembly differs from the input frame or media byte count")
        validate_and_publish(part, out, publish)
    finally:
        list_file.unlink(missing_ok=True)
        part.unlink(missing_ok=True)


def event_segments(ctx, event, *, available=None, persistent_only=False):
    if available is None:
        available = segments(ctx)
    if persistent_only and ctx.segment_spool:
        available = [(start, ctx.buffer_dir / path.name) for start, path in available
                     if path.name in ctx.segment_spool.durable]
    return select_segments(available, event, pre=ctx.pre, segment=ctx.segment,
                           intervals=segment_intervals if persistent_only else None)


def quarantine_clip(ctx, event):
    # Sibling of the rolling files, on the same filesystem. Links survive pruning.
    folder = ctx.buffer_dir / "quarantine" / str(event_id(event))
    with quarantine_lock:
        ensure_dir(folder)
        if folder.is_symlink() or folder.parent.is_symlink():
            raise OSError("invalid quarantine directory")
        marker = folder / "event.json"
        if marker.is_file() and not marker.is_symlink():
            if event.episode_id:
                prior = json.loads(marker.read_bytes())
                if (prior.get('episode_id'), prior.get('part')) != (event.episode_id, event.part):
                    raise OccupiedName("Different recording already in quarantine")
            return folder
        for _, path in event_segments(ctx, event, persistent_only=True):
            target = folder / path.name
            try:
                os.link(path, target)
            except FileExistsError:
                if target.is_symlink() or not target.samefile(path):
                    raise OSError("invalid existing quarantine segment")
        for source in folder.glob("*.m??"):
            if source.suffix in VIDEO_SUFFIXES:
                sync_file(source)
        # The marker makes the complete set of links durable.
        write_json(marker, vars(event))

    return folder


def measured_segments(spool, excerpts, end, observations=None):
    if not getattr(spool, 'clocks', None):
        return None
    with spool.lock:
        clocks = [spool.clocks.get(path.name) for _, path in excerpts]
    if not all(clocks) or len({item[2] for item in clocks}) != 1:
        return None
    if clocks[0][0] > end or any(a[0] >= b[0] for a, b in zip(clocks, clocks[1:])):
        return None
    if observations is not None:
        observations.extend(clocks)
    return [(item[0], path) for item, (_, path) in zip(clocks, excerpts)], clocks[0][2]


def coverage_gaps(coverage, precision=GAP_TOLERANCE):
    gaps = []
    end = None
    for start, duration in sorted(coverage):
        if end is not None and start - end > precision:
            gaps.append([end, start])
        end = max(end, start + duration) if end is not None else start + duration
    return gaps


def clip_target(ctx, event):
    when = datetime.fromtimestamp(event.start)
    target = ctx.events_dir / f"{when:%Y%m%d}" / f"{when:%H%M%S}_{event_id(event)}.mp4"
    # On recovery the camera option may already have changed. The prior
    # atomic rename, then the durable segments, determine the real format.
    native = target.with_suffix('.mov')
    return native if native.is_file() else target


class SplitRecording(Exception):
    """Return two journal entries to the controller, without publishing either."""

    def __init__(self, clip, first, boundary):
        super().__init__("Recording format changed")
        if not first < boundary <= clip.end or not clip.episode_id:
            raise ValueError("uncertain recording format boundary")
        # A mode switch may even be inside pre-roll. In that case anchor
        # the first file at the first included GOP, before the trigger.
        left = replace(clip, end=boundary, final=False, stop_reason=None)
        if boundary <= clip.start:
            left.start, left.pre, left.continuation = first, 0, True
            left.episode_start = min(first, clip.episode_start)
            left.slot = 0
        right = replace(clip, start=boundary, continuation=True, pre=0,
                        episode_start=left.episode_start, part=clip.part + 1, slot=0)
        if clip.triggers:
            left.triggers = [row for row in clip.triggers if row[0] < boundary]
            right.triggers = [row for row in clip.triggers if row[0] >= boundary]
        if clip.detections is not None:
            left.detections = detection_slice(clip.detections, left.start, boundary)
            right.detections = detection_slice(clip.detections, boundary, clip.end)
        if clip.people:
            left.people = detection_slice(clip.people, first, boundary)
            right.people = detection_slice(clip.people, boundary, clip.end)
        self.clips = left, right


class OccupiedName(FileExistsError):
    """Ask the controller to journal a different filename before assembly."""


_pending_names = weakref.WeakValueDictionary()
_pending_registry = threading.Lock()


def _pending_lock(ctx, id_):
    # MOV and MP4 share the controller's numeric name. Keep it reserved until
    # both video and sidecar are retired, even across a directory sync.
    with _pending_registry:
        return _pending_names.setdefault((ctx.events_dir, id_), threading.Lock())


def save_clip(ctx, event):
    # Keep the same admission policy for background work and shutdown tails.
    # Never wait on a semaphore while holding the controller or drain budget.
    with finalization.slot(ctx.finalization_dir):
        name_lock = _pending_lock(ctx, str(event_id(event)))
        if not name_lock.acquire(blocking=False):
            raise finalization.Busy
        try:
            return _save_clip(ctx, event)
        finally:
            name_lock.release()


def _save_clip(ctx, event):
    selected = event_segments(ctx, event, persistent_only=True)
    parts = [path for _, path in selected]
    when = datetime.fromtimestamp(event.start)
    target = clip_target(ctx, event)
    day_dir = target.parent
    if target.is_file():
        # Two independent pre-rolls may split at the very same GOP. A prior
        # atomic rename is proof only for its own journal entry.
        prior = read_metadata(target) or {}
        if event.episode_id and prior.get('episode_id'):
            if (prior.get('episode_id'), prior.get('part')) != (event.episode_id, event.part):
                if event.slot >= 999_999:
                    raise FileExistsError("No free recording filename")
                raise OccupiedName("Different recording already pending at this timestamp")
            if prior['motion'] != event.start or prior['requested_end'] != event.end:
                raise FileExistsError("Pending recording window differs from the journal")
        elif prior.get('episode_id'):
            raise FileExistsError("Pending recording belongs to a different episode")
        # A crash after rename can leave a playable prefix, even with the
        # complete sidecar. Only this replay path reads and compares payloads.
        if prior and (not event.episode_id or prior.get('episode_id')) and same_content(parts, target, prior):
            sync_file(target)
            sync_dir(target.parent)
            return True
        isolate(ctx.data_dir, target)
        log.warning("Inconsistent pending assembly isolated before replay for %s", ctx.name)
        target = target.with_suffix('.mp4')
    if parts and parts[0].suffix == '.mov':
        target = target.with_suffix('.mov')
    if recover_part(target):
        if event.episode_id:
            raise OccupiedName("Recovered legacy recording already pending")
        return True
    if getattr(ctx.segment_spool, 'diagnostics', None):
        ctx.segment_spool.observe('selection', event, parts, ctx.pre if event.pre is None else event.pre)
    if not parts:
        log.warning("no buffered video for the event at %s", when)
        return False
    ensure_dir(day_dir)
    def assemble(excerpts, extra_gaps=()):
        # Publish metadata before the video so recovery has the original time window.
        gaps = [[before + ctx.segment, after]
                for (before, _), (after, _) in zip(excerpts, excerpts[1:])
                if after - before >= ctx.segment * 2]
        metadata = {"version": 1, "start": excerpts[0][0],
                    "motion": event.start, "requested_end": event.end}
        paths = [path for _, path in excerpts]
        for index, path in enumerate(paths[1:], 1):
            if path.suffix != paths[0].suffix:
                raise SplitRecording(event, excerpts[0][0], excerpts[index][0])
        if target.suffix == '.mov':
            try:
                expected = expected_content(paths)
            except FormatBoundary as change:
                raise SplitRecording(event, excerpts[0][0], excerpts[change.index][0]) from change
            metadata['native_content'] = list(expected)
        if event.episode_id:
            metadata.update(episode_version=1, episode_id=event.episode_id,
                            episode_start=event.episode_start, part=event.part,
                            final=event.final)
        diagnostics = getattr(ctx.segment_spool, 'diagnostics', None)
        counts = [] if diagnostics and diagnostics.monitor.enabled else None
        # Segment ownership and recovery stay keyed by the immutable filenames.
        # Map to presentation time only after selecting the files for this clip.
        observations = []
        measured = measured_segments(ctx.segment_spool, excerpts, event.end, observations)
        timed, clock = measured if measured else (excerpts, None)
        skips = []
        profiles = []
        coverage = segment_coverage(timed, counts, skips=skips, profiles=profiles)
        # FFmpeg concat maps streams from the first file. After a silent
        # reconnect it would silently discard AAC when the microphone returns.
        if target.suffix == '.mp4' and len(paths) > 1:
            boundary = audio_boundary(paths, profiles)
            if boundary is not None:
                raise SplitRecording(event, excerpts[0][0], excerpts[boundary][0])
        if coverage is not None:
            if clock:
                metadata.update(clock=clock, start=coverage[0][0])
                if not event.interrupted and not event.stop_reason:
                    correct_tails(coverage, observations, profiles)
            if skips:
                metadata['skips'] = skips
            metadata["segments"] = coverage
            gaps = coverage_gaps(coverage, tolerance(metadata))
            if clock and not event.interrupted and not event.stop_reason:
                annotate(metadata, observations, profiles, diagnostics)
                joins = JoinEvidence()
                joins.add(metadata)
                gaps, _ = partition(gaps, joins.intervals())
        if event.stop_reason:
            metadata['stop_reason'] = event.stop_reason
        if event.interrupted:
            metadata["interrupted"] = True
        if coverage is None:
            gaps.extend(extra_gaps)
        # Segments retain exact ranges even when redundant gap annotations
        # would make the bounded sidecar too large.
        if gaps and len(gaps) + len(coverage or ()) <= MAX_COVERAGE_RANGES:
            metadata["gaps"] = sorted(gaps)
        if coverage and len(coverage) > 600:
            # Keep the same on-disk reader bound for pathological fragmentation.
            if len(json.dumps(metadata, separators=(',', ':'))) > 65536:
                metadata.pop('gaps', None)
            if len(json.dumps(metadata, separators=(',', ':'))) > 65536:
                for key in ('segments', 'skips', 'clock', 'head_clock', 'tail_clock', 'uncertain_joins'):
                    metadata.pop(key, None)
        if event.detections is not None:
            metadata['continuous'] = True
            metadata['detections'] = detection_slice(event.detections, event.start, event.end)
            # Never sacrifice measured coverage to an unusually noisy camera.
            while metadata['detections'] and len(json.dumps(metadata, separators=(',', ':'))) > 65536:
                del metadata['detections'][-32:]
                log.warning('Timeline marker limit reached for %s', ctx.name)
        if event.triggers:
            metadata['triggers'] = list(event.triggers)
            # Retain measured timing evidence even during an automation storm.
            while metadata['triggers'] and len(json.dumps(metadata, separators=(',', ':'))) > 65536:
                metadata['triggers'].pop()
            if not metadata['triggers']:
                metadata.pop('triggers')
        if event.recording_mode in ('motion', 'person') and event.detections is None:
            metadata['recording_mode'] = event.recording_mode
            if event.recording_mode == 'motion' and event.people:
                left = max(metadata['start'], event.start - (event.pre or 0))
                metadata['detections'] = detection_slice(event.people, left, event.end)
                while metadata['detections'] and len(json.dumps(metadata, separators=(',', ':'))) > 65536:
                    del metadata['detections'][-32:]
                if not metadata['detections']:
                    metadata.pop('detections')
            if len(json.dumps(metadata, separators=(',', ':'))) > 65536:
                metadata.pop('recording_mode')
        write_metadata(target, metadata)
        if target.suffix == '.mov':
            join(paths, target, ctx.drain, expected=expected)
        elif ctx.drain:
            join(paths, target, ctx.drain)
        else:
            join(paths, target)
        if counts is not None:
            samples = sum(counts) if coverage and counts and None not in counts else None
            ctx.segment_spool.observe("assembly", target, samples)

    try:
        assemble(selected)
    except (subprocess.CalledProcessError, ValueError):
        if not event.interrupted or (ctx.drain and ctx.drain.cutoff is not None):
            raise
        good, bad = [], []
        for start, path in selected:
            result = validated_media(path, None)
            if not result.cacheable:
                raise
            if result.seconds:
                good.append((start, path))
            else:
                bad.append([start, start + ctx.segment])
        if not good or not bad:
            raise
        quarantine_clip(ctx, event)
        assemble(good, bad)
    history.event('storage','Clip assembled',ctx,clip=event_id(event),part=event.part,segments=len(parts))
    log.info("clip saved: event at %s, %d segments, ends %s", when.strftime("%H:%M:%S"), len(parts),
             datetime.fromtimestamp(event.end).strftime("%H:%M:%S"))
    return True


# Extra grace for a stalled producer after the usual segment close deadline.
TAIL_GRACE_SECONDS = 30


def idle_policy(ctx, policy, values=None):
    if not ctx.policy_slot or not ctx.rotation_settings or policy.episode is not None:
        return ctx
    if values is None:
        values = ctx.rotation_settings()
    if values['buffer_segment_seconds'] != ctx.segment or values is ctx.policy_slot[-1]:
        return ctx
    ctx = ctx.with_motion_settings(values)
    policy.post = 0 if ctx.continuous else ctx.post
    policy.only_people = people_only(ctx.motion_events)
    policy.timeout = ctx.motion_state_timeout
    if ctx.motion_watchdog:
        ctx.motion_watchdog.grace = min(policy.timeout / 2, 30)
        ctx.motion_watchdog.wake.set()
    ctx.policy_slot[:] = [ctx, values]
    return ctx


def controller(ctx, events, stop, report=_ignore):
    journal = ctx.data_dir / "motion-journal.json"
    spool = ctx.segment_spool
    recovered_assemblies = recover_interrupted(ctx)
    pending = []
    staged = []
    stage_floor = -math.inf
    stage_limited = False
    stage_sizes = {}
    event = None
    policy = MotionPolicy(ctx.motion_state_timeout, 0 if ctx.continuous else ctx.post, people_only(ctx.motion_events))
    markers = DetectionTrack()
    people = []
    last_status = None
    retries = {}
    acknowledgements = {}
    activity = ctx.recording_activity

    max_clip = ctx.clip_duration()

    # Recover unfinished events before any rolling-buffer cleanup. Never
    # rename away the journal until uncertain sources have durable links.
    if journal.exists():
        damage, excluded = set(), []
        try:
            pending, retries = restore(read_journal(journal), time.time(), damage=damage, excluded=excluded)
        except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
            damage.add(None)
        # There should be no assembled media for a staged detection. A
        # conflicting rename must not become eligible on the next snapshot.
        for clip in excluded:
            if clip_target(ctx, clip).is_file():
                damage.add(event_id(clip))
        if damage:
            with quarantine_lock:
                inputs = (path for _, path in segments(ctx) if path.parent == ctx.buffer_dir)
                preserve_recovery(ctx.data_dir, journal, inputs, 'journal')
                # A malformed journal cannot establish ownership of other
                # pending renames. Keep their bytes out of automatic release.
                accepted = {str(event_id(clip)) for clip in pending}
                for path in pending_recordings(ctx):
                    id_ = recording_id(path.name)
                    if id_ and id_ not in accepted and (None in damage or int(id_) in damage):
                        isolate(ctx.data_dir, path)
                write_json(journal, snapshot(None, pending, [], retries))
            log.warning("invalid motion journal quarantined for %s", ctx.name)
            report("error", f"Damaged motion journal preserved in buffer/quarantine. Recovered {len(pending)} clips")

    def track(clip, phase, now):
        if activity is not None:
            pre = 0 if clip.continuation else (ctx.pre if clip.pre is None else clip.pre)
            mode = 'continuous' if clip.detections is not None else clip.recording_mode
            activity.track(str(event_id(clip)), clip.start - pre, clip.end, phase, now, clip.episode_id, mode)

    def reserve(clip):
        # An earlier failed part may still be waiting for retry, with no
        # pending file yet. Never share its retry budget or acknowledgement.
        used = {event_id(item) for item in pending if item is not clip}
        while event_id(clip) in used:
            clip.slot += 1

    for clip in pending:
        track(clip, 'pending', time.time())
    if activity is not None:
        for path in recovered_assemblies:
            if not journal_references(ctx, path):
                activity.acknowledge(recording_id(path.name), path, time.time())

    person_changes = False
    checkpoint = None

    def persist():
        nonlocal person_changes, checkpoint
        at = last_tick.wall if last_tick else None
        write_json(journal, snapshot(event, pending, staged, retries, observed_at=at))
        # An open interval is only durable up to the last processed receipt.
        person_changes = bool(event and event.people and at is not None and event.people[-1][1] > at)
        checkpoint = last_tick
        if activity is not None:
            for id_, target in acknowledgements.items():
                if target is None:
                    activity.phase(id_, 'quarantine_error', time.time())
                else:
                    activity.acknowledge(id_, target, time.time())
            acknowledgements.clear()

    def protect(available=None):
        clips = pending + staged + ([event] if event else [])
        if spool and clips:
            if available is None:
                available = segments(ctx)
            candidates = {path.name: path for clip in clips
                          for stamp, path in event_segments(ctx, clip, available=available)
                          if clip.qualified or stamp >= stage_floor}
            spool.persist(candidates.values())
            # Use the same snapshot we persisted. A concurrent upload may be
            # visible to segments() before its predecessors are durable.
            return available[-1] if available else None

    def tail_ready(clip, latest):
        if latest is None:
            return False
        start, path = latest
        if start >= clip.end:
            return True
        # A complete tail needs no successor. Check actual video timestamps
        # on the durable copy, since GOP lengths vary and RAM files can move.
        if path.name not in spool.durable:
            return False
        intervals = segment_intervals(ctx.buffer_dir / path.name) or ()
        return any(start + offset < clip.end <= start + offset + duration
                   for offset, duration in intervals)

    def discard_staged():
        if activity is not None:
            for clip in staged:
                activity.discard(str(event_id(clip)))
        staged.clear()

    def bound_staging(now, available):
        nonlocal stage_floor, stage_limited, stage_sizes
        first = staged[0] if staged else event
        requested = first.start - (0 if first.continuation else ctx.pre) - ctx.segment
        floor = max(stage_floor, now - MAX_UNQUALIFIED_SECONDS)
        size = 0
        sizes = {}
        for stamp, path in reversed(available):
            if stamp < max(floor, requested):
                break
            length = stage_sizes.get(path.name)
            if length is None:
                try:
                    length = path.stat().st_size
                except FileNotFoundError:
                    continue  # A RAM segment can move to disk during the snapshot.
            sizes[path.name] = length
            size += length
            if size > MAX_UNQUALIFIED_BYTES:
                floor = stamp + 0.000001
                break
        stage_floor = floor
        stage_sizes = sizes
        while staged and staged[0].end <= stage_floor:
            clip = staged.pop(0)
            if activity is not None:
                activity.discard(str(event_id(clip)))
        if floor > requested and not stage_limited:
            stage_limited = True
            report("error", "Unclassified motion exceeded the staging limit; older footage may be unavailable if subsequently qualified")

    def prune(now):
        protected = pending + ([event] if event and event.qualified else [])
        if event and not event.qualified:
            first = staged[0] if staged else event
            earliest = max(first.start, min(stage_floor + ctx.pre + 2 * ctx.segment, now))
            protected.append(Event(earliest, now))
        oldest = min(protected, key=lambda item: retention_start(ctx, item)) if protected else None
        prune_buffer(ctx, oldest, now)

    def stage_or_queue(clip, now):
        if clip.qualified:
            pending.append(clip)
            track(clip, 'pending', now)
        else:
            staged.append(clip)
            track(clip, 'classifying', now)

    def finish_episode(episode, now):
        nonlocal event, stage_floor, stage_limited
        if event is None:
            return
        event.final = True
        event.end = episode.end
        event.interrupted = episode.reason == 'clock'
        history.event('recorder','Episode ended' if episode.qualified else 'Episode discarded',
                      ctx,clip=event_id(event),reason=(episode.reason or 'post_roll_elapsed')
                      if episode.qualified else 'not_qualified')
        if episode.qualified and event.end >= event.start:
            if event.people is not None:
                event.people = detection_slice(event.people, event.start - event.pre, event.end)
            stage_or_queue(event, now)
        elif activity is not None:
            activity.discard(str(event_id(event)))
        discard_staged()
        event = None
        stage_floor, stage_limited = -math.inf, False
        stage_sizes.clear()

    def assemble(clip, failures):
        if failures >= 3:
            # A probe or storage failure must never turn a suspect pending
            # rename into publishable media when the retry budget expires.
            target = clip_target(ctx, clip)
            if target.is_file():
                prior = read_metadata(target) or {}
                if not prior.get('episode_id') or (prior['episode_id'], prior['part']) == (clip.episode_id, clip.part):
                    isolate(ctx.data_dir, target)
            folder = quarantine_clip(ctx, clip)
            report("error", f"Clip assembly failed three times; segments preserved in {folder.name} (buffer/quarantine)")
        elif save_clip(ctx, clip) is False:
            raise OSError("No persisted video for motion event at " +
                          datetime.fromtimestamp(clip.start).isoformat(timespec="seconds"))

    def pending_assemblies():
        # Rotations are queued in order. Even a retry can discover a format
        # boundary and renumber its successors. Other episodes are independent.
        seen = set()
        for item in pending:
            if item.episode_id:
                if item.episode_id in seen:
                    continue
                seen.add(item.episode_id)
            yield item

    last_prune = retry_storage_at = 0.0
    last_tick = None
    dirty = True
    job = None
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clip-assembly") if spool else None

    consumed = False
    try:
        while not stop.is_set() or (ctx.drain and not events.empty()):
            try:
                at, name, value, *details = events.get(timeout=1)
            except queue.Empty:
                at, name, value, details = None, None, None, []

            if name is None and ctx.motion_ingress is not None:
                # A callback may have captured its receipt while the queue was
                # empty. Consume it before expiring motion on the current clock.
                with ctx.motion_ingress:
                    try:
                        while name is None:
                            at, name, value, *details = events.get_nowait()
                    except queue.Empty:
                        # No receipt is waiting or being audited. Never change an open episode.
                        ctx = idle_policy(ctx, policy)
                    current = Receipt.now()
            else:
                current = Receipt.now()
            if ctx.drain and ctx.drain.cutoff is not None:
                current = Receipt(ctx.drain.cutoff, ctx.drain.cutoff_mono)
            now = current.wall
            receipt = local_receipt(at) if name else current
            logical_now = receipt.wall
            # A quiet continuous stream has no motion episode to detect a clock
            # change. Close the old interval before pruning against the new clock.
            if event and event.detections is not None and last_tick is not None:
                wall = logical_now - last_tick.wall
                elapsed = max(0., receipt.elapsed_since(last_tick))
                if wall < 0 or abs(wall - elapsed) > 2 + .001 * elapsed:
                    event.end = max(event.start, last_tick.wall + elapsed)
                    event.interrupted = event.final = True
                    stage_or_queue(event, now)
                    event = None
                    markers = DetectionTrack()
                    last_prune = retry_storage_at = 0.
                    dirty = True
                    log.warning("Recorder clock changed during continuous recording for %s", ctx.name)
            last_tick = receipt
            previous_end = policy.episode.end if policy.episode else None
            previous_source = policy.source
            previous_active = policy.last_active
            done = policy.advance(receipt)
            changed = done is not None
            if done is not None and event and event.detections is None:
                finish_episode(done, now)
            if previous_active is not None and policy.last_active is None:
                log.warning("motion %s: %s expired after %ds without confirmation",
                            ctx.name, previous_source, ctx.motion_state_timeout)

            if policy.receipt is None and people:
                # A clock step breaks the mapping to the pre-roll buffer.
                people = []
                markers = DetectionTrack()
            external = name is EXTERNAL_TRIGGER
            observed = None
            initial = False
            if external:
                ctx = idle_policy(ctx, policy, details[0] if details else None)
                if not ctx.continuous:
                    policy.trigger(receipt)
            elif name is not None:
                values = details.pop() if len(details) == 3 else None
                ctx = idle_policy(ctx, policy, values)
                observed = policy.observe(receipt, name.lower(), value, *details)
                initial = observed.kind == 'initial'
                if observed.name in MOTION_SOURCES and observed.name != policy.source and observed.kind == 'transition':
                    log.debug("motion %s: ignored alternate source %s", ctx.name, observed.name)
            if previous_source != policy.source and policy.source:
                log.info("motion %s: authoritative source %s", ctx.name, policy.source)
            if ctx.motion_watchdog is not None:
                active = policy.active_receipt
                ctx.motion_watchdog.confirm(policy.source, active.monotonic if active is not None else None)
            if activity is not None:
                person, person_receipt = policy.states.get(PERSON, (False, None))
                activity.update_signals(policy.last_active is not None,
                                        person and receipt.elapsed_since(person_receipt) < policy.timeout,
                                        logical_now, initial)

            # Only real ONVIF observations drive the dashboard and watchdog.
            # Continuous video uses the same spool, journal and rotation as a
            # qualified episode, even when the camera sends no notifications.
            if event and event.detections is not None and not ctx.continuous:
                event.end = max(event.start, logical_now)
                event.final = True
                stage_or_queue(event, now)
                event = None
                markers = DetectionTrack()
                changed = True
            if ctx.continuous or policy.only_people:
                if people:
                    people = []
                    markers = DetectionTrack()
            else:
                # Remember recent classifications for pre-roll without opening
                # an episode or writing a journal while the camera is idle.
                classified = markers.update(people, policy, receipt, classifications=True, observed=observed)
                if event is None:
                    if people and people[0][1] <= logical_now - ctx.pre:
                        people[:] = [row for row in people if row[1] > logical_now - ctx.pre]
                else:
                    person_changes |= classified
            episode = policy.episode
            if ctx.continuous:
                if episode and previous_active is None and policy.last_active is not None:
                    report("motion", MotionReceipt(policy.source, policy.last_active))
                episode = Episode(event.start if event else logical_now, True)
                previous_end = None
            if episode is not None:
                if event is None:
                    max_clip = ctx.clip_duration()
                    event = Event(episode.start, episode.start + max_clip, qualified=episode.qualified,
                                  episode_id=secrets.token_hex(16), episode_start=episode.start,
                                  pre=0 if ctx.continuous else ctx.pre, nominal=ctx.segment,
                                  detections=[] if ctx.continuous else None)
                    if not ctx.continuous:
                        event.recording_mode = 'person' if policy.only_people else 'motion'
                        if not policy.only_people:
                            event.people = people
                    history.event('recorder','Recording started' if episode.qualified else 'Motion detected',
                                  ctx,clip=event_id(event),pre=event.pre,
                                  trigger='Continuous' if ctx.continuous else 'External' if external
                                  else PROPERTIES.get(policy.source,'Unknown'))
                    if not ctx.continuous and not external:
                        report("motion", MotionReceipt(policy.source, episode.start))
                    changed = True
                elif previous_end is not None and episode.end is None:
                    if event.triggers and previous_active is None and policy.last_active is not None:
                        report("motion", MotionReceipt(policy.source, policy.last_active))
                    history.event('recorder','Motion resumed',ctx,clip=event_id(event))
                if ctx.continuous:
                    changed |= markers.update(event.detections, policy, receipt)
                if previous_end is None and episode.end is not None:
                    history.event('recorder','Motion ended' if not episode.reason else 'Motion expired',
                                  ctx,clip=event_id(event),post=ctx.post,reason=episode.reason)
                if episode.qualified and not event.qualified:
                    history.event('recorder','Recording started',ctx,clip=event_id(event),
                                  trigger='External' if external else 'IsPeople',pre=ctx.pre)
                    for clip in staged:
                        clip.qualified = True
                        stage_or_queue(clip, now)
                    staged.clear()
                    stage_sizes.clear()
                    event.qualified = True
                    changed = True
                # The spool exposes only closed uploads. Reserve the first closed
                # successor for the next part, so even a very short tail owns media.
                target = event.start + max_clip
                limit = min(logical_now, episode.end) if episode.end is not None else logical_now
                while target <= limit:
                    boundary = target
                    if spool:
                        try:
                            closed = segments(ctx)
                        except OSError as err:
                            report("error", ctx.scrub(str(err)))
                            break
                        boundary = next((at for at, _ in closed if target <= at < limit), None)
                        if boundary is None:
                            break
                    event.end = boundary
                    # Close each 24/7 file independently for retention, deletion
                    # and download. Playback already joins adjacent episodes.
                    remaining = None
                    next_triggers = None
                    if event.triggers:
                        next_triggers = [row for row in event.triggers if row[0] >= boundary]
                        event.triggers = [row for row in event.triggers if row[0] < boundary]
                    if ctx.continuous:
                        event.final = True
                        remaining = markers.split(event, boundary)
                    elif event.people is not None:
                        event.people = detection_slice(people, event.start - event.pre, boundary)
                        people = [row for row in people if row[1] > boundary]
                    history.event('recorder','Rotation',ctx,clip=event_id(event),part=event.part)
                    stage_or_queue(event, now)
                    max_clip = ctx.clip_duration()
                    target = boundary + max_clip
                    event = Event(boundary, target, continuation=True, qualified=episode.qualified,
                                  episode_id=secrets.token_hex(16) if ctx.continuous else event.episode_id,
                                  episode_start=boundary if ctx.continuous else event.episode_start,
                                  part=0 if ctx.continuous else event.part + 1, pre=0, nominal=ctx.segment,
                                  detections=remaining, triggers=next_triggers,
                                  recording_mode=event.recording_mode,
                                  people=people if event.recording_mode == 'motion' else None)
                    changed = True
                if external:
                    if event.triggers is None:
                        event.triggers = []
                    if len(event.triggers) < 128:
                        event.triggers.append([logical_now, value])
                        changed = True
                # Keep protecting late GOPs while waiting for the successor.
                end = episode.end if episode.end is not None else target
                if spool and episode.end is None and logical_now >= target:
                    # Avoid rewriting an unchanged journal on every confirmation
                    # while waiting for delayed closure or a stream reconnect.
                    end += (1 + int((logical_now - target) // ctx.segment)) * ctx.segment
                if event.end != end:
                    event.end = end
                    changed = True

            status = policy.status
            if status != last_status:
                report("motion_state", status)
                last_status = status

            # Every mandatory checkpoint includes the current classifications.
            # Batch only additional writes. A sudden power loss may truncate
            # recent markers, never a recording obligation or its boundaries.
            dirty |= changed or (person_changes and (
                checkpoint is None or receipt.elapsed_since(checkpoint) >= PERSON_CHECKPOINT_SECONDS))
            if changed and event:
                track(event, 'recording' if ctx.continuous or policy.last_active is not None else 'postroll', now)
            if now < retry_storage_at:
                continue
            try:
                available = None
                if event is not None and not event.qualified:
                    available = segments(ctx)
                    bound_staging(now, available)
                if dirty:
                    persist()
                    dirty = False
                latest_closed = protect(available)
                if retry_storage_at:
                    retry_storage_at = 0
                    if event:
                        track(event, 'recording' if ctx.continuous or policy.last_active is not None else 'postroll', now)
            except OSError as err:
                if event:
                    track(event, 'persistence_error', now)
                report("error", "Recording persistence failed: " + ctx.scrub(str(err)))
                if spool and dirty:
                    spool.fail()
                retry_storage_at = now + 2
                continue

            if ctx.drain and ctx.drain.budget:
                if (event is None or ctx.continuous) and events.empty():
                    ctx.drain.idle.set()
                if ctx.drain.cutoff is not None:
                    # Consume accepted receipts and persist the producer tail.
                    # A completed but unacknowledged assembly is idempotent on recovery.
                    continue
            clip = None
            if job and job[1].done():
                clip, future = job
                job = None
            elif not job:
                for candidate in pending_assemblies():
                    failures, retry_at = retries.get(event_id(candidate), (0, 0))
                    closed_split = candidate.episode_id and not candidate.final and spool
                    complete_at = 0 if candidate.interrupted or closed_split else candidate.end + ctx.segment + 3
                    if now < max(retry_at, complete_at):
                        continue
                    # A closed successor proves the sequential writer advanced
                    # past the tail. Keep protecting late uploads until then,
                    # but publish available footage on a sustained outage.
                    if (spool and candidate.final and not candidate.interrupted
                            and now < complete_at + TAIL_GRACE_SECONDS
                            and not tail_ready(candidate, latest_closed)):
                        continue
                    track(candidate, 'assembling', now)
                    if executor:
                        job = (candidate, executor.submit(assemble, candidate, failures))
                    else:
                        clip, future = candidate, None
                    break

            if clip is not None:
                try:
                    if future:
                        future.result()
                    else:
                        assemble(clip, retries.get(event_id(clip), (0, 0))[0])
                except finalization.Busy:
                    # No attempt was made. The journal, retries and protection
                    # still include this clip, even if shutdown follows now.
                    track(clip, 'pending', time.time())
                    continue
                except OccupiedName:
                    # No assembly attempt. Keep this clip and all its sources
                    # protected until the new name is durable and acknowledged.
                    old = event_id(clip)
                    clip.slot += 1
                    reserve(clip)
                    if old in retries:
                        retries[event_id(clip)] = retries.pop(old)
                    if activity is not None:
                        activity.discard(str(old))
                    track(clip, 'pending', time.time())
                    dirty = True
                except SplitRecording as split:
                    # The writer may have moved on while the assembly worker
                    # inspected the closed inputs. Only the controller mutates
                    # journal state. Persist both halves before the next job.
                    for other in pending + staged + ([event] if event else []):
                        if other.episode_id == clip.episode_id and other.part > clip.part:
                            other.part += 1
                            other.episode_start = split.clips[0].episode_start
                    index = pending.index(clip)
                    pending[index:index+1] = split.clips
                    retries.pop(event_id(clip), None)
                    if activity is not None:
                        activity.discard(str(event_id(clip)))
                    for half in split.clips:
                        reserve(half)
                        track(half, 'pending', time.time())
                    dirty = True
                except Exception as err:
                    log.exception("could not save or preserve clip; will retry")
                    report("error", ctx.scrub(str(err)))
                    retries[event_id(clip)] = (retries.get(event_id(clip), (0, 0))[0] + 1, time.time() + 30)
                    track(clip, 'assembly_error', time.time())
                else:
                    pending.remove(clip)
                    failures, _ = retries.pop(event_id(clip), (0, 0))
                    if activity is not None:
                        acknowledgements[str(event_id(clip))] = clip_target(ctx, clip) if failures < 3 else None
                    dirty = True
                try:
                    persist()
                    dirty = False
                except OSError as err:
                    report("error", "Recording persistence failed: " + ctx.scrub(str(err)))
                    if spool:
                        spool.fail()
                    continue

            if now - last_prune > 10:
                prune(now)
                last_prune = now
        consumed = True
    finally:
        try:
            plan = ctx.drain
            if plan and plan.cutoff is not None and event is not None:
                event.end = max(event.start, plan.cutoff)
                event.interrupted = event.final = True
                event.stop_reason = plan.reason
                if event.qualified:
                    pending.append(event)
                event = None
                discard_staged()
                dirty = True
            if dirty or person_changes:
                persist()
            if spool:
                protect()
                prune(time.time())
            if consumed and plan and plan.cutoff is not None and stop.is_set():
                plan.durable = True
                # At most one best-effort tail assembly after the recovery
                # checkpoint. Never compete with an existing assembly job.
                if (pending and not job and not retries and plan.budget.remaining() > 10
                        and spool and ctx.storage and not plan.immediate):
                    tail = pending[-1]
                    try:
                        if any(item is tail for item in pending_assemblies()) and save_clip(ctx, tail):
                            pending.pop()
                            target = clip_target(ctx, tail)
                            acknowledgements[str(event_id(tail))] = target
                            persist()
                            if plan.budget.remaining() > 5:
                                save_pending(ctx, report, clips=[target])
                    except finalization.Busy:
                        log.info("Final assembly queued for recovery")
                    except Exception:
                        log.exception("Final assembly deferred to recovery for %s", ctx.name)
        except OSError as err:
            report("error", "Could not drain recording buffer: " + ctx.scrub(str(err)))
        finally:
            if executor:
                executor.shutdown(wait=True, cancel_futures=True)

# ---------- archive publication ----------

def journal_references(ctx, clip):
    """Wait until clip assembly is acknowledged before moving its only published name."""
    suffix = clip.stem.partition("_")[2]
    if not suffix:
        return False
    try:
        payload = read_journal(ctx.data_dir / "motion-journal.json")
        events = payload["pending"]
        if payload["active"]:
            events.append(payload["active"])
        return any(str(saved_id(item)) == suffix for item in events)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, AttributeError):
        return True


def pending_recordings(ctx):
    for day in sorted(ctx.events_dir.glob("[0-9]" * 8)):
        if day.is_dir() and not day.is_symlink():
            yield from sorted(p for p in day.glob("[0-9]*.m??") if p.suffix in VIDEO_SUFFIXES)


class ArchiveConflict(StorageError):
    """One occupied destination must not stall unrelated publications."""


def archive_offset(marker):
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return 0
    if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 3:
        raw = marker.read_bytes()
        if raw.isdigit() and 1 <= int(raw) < ARCHIVE_NAME_SLOTS:
            # The previous attempt may have failed to sync the marker rename.
            sync_dir(marker.parent)
            return int(raw)
    raise ArchiveConflict("Invalid archive offset; pending source retained")


def archive_destination(folder, title, clip, metadata):
    """Resolve already archived episodes, including conflicting RC1 pending files."""
    marker = None
    reserved = 0
    if metadata and metadata.get('episode_id'):
        marker = clip.with_name(f".{clip.name}.{metadata['episode_id']}.{metadata['part']}.archive")
        reserved = archive_offset(marker)
    # Identical pre-roll bytes can belong to different episodes. Never
    # conflate them, even on hard links. Check the sidecar before the bytes.
    prefix, _, stamp = title.rpartition('_')
    for offset in range(reserved, ARCHIVE_NAME_SLOTS):
        if offset:
            if not stamp.isdigit() or int(stamp) + offset >= 10**18:
                raise ArchiveConflict("Existing archive differs; pending source retained")
            title = f"{prefix}_{int(stamp) + offset}"
        dest = folder / (title + clip.suffix)
        local = dest.exists()
        if dest.is_symlink() or (local and not dest.is_file()):
            raise ArchiveConflict("Invalid archive destination; pending source retained")
        remote = not local and dest.with_suffix(clip.suffix + '.nas').exists()
        if not local and not remote:
            break
        previous = read_metadata(dest) or {}
        if not metadata or not metadata.get('episode_id'):
            if previous.get('episode_id'):
                raise ArchiveConflict("Unknown pending owner; pending source retained")
            break
        if not previous.get('episode_id'):
            raise ArchiveConflict("Unknown archive owner; pending source retained")
        if (previous['episode_id'], previous['part']) == (metadata['episode_id'], metadata['part']):
            if previous != metadata:
                raise ArchiveConflict("Existing archive metadata differs; pending source retained")
            break
        if reserved:
            raise ArchiveConflict("Reserved archive name changed owner; pending source retained")
    else:
        raise ArchiveConflict("No free archive filename; pending source retained")
    if remote:
        raise ArchiveConflict("Already archived on NAS; pending source retained")
    if offset and not reserved:
        # Pin this part's name before publication. A retry must find even
        # a hidden copy when a preceding archive has since been removed.
        write_json(marker, offset)
    return title, dest, marker if offset else None


def save_pending(ctx, report=_ignore, *, clips=None, retries=None):
    """Publish completed clips. Return None when a busy resource needs a short retry."""
    if ctx.storage is None:
        raise StorageError("local archive not configured")
    healthy = True
    deferred = False
    activity = ctx.recording_activity
    if retries is None:
        retries = {}
    if clips is None:
        for path in tuple(retries):
            if not path.is_file():
                retries.pop(path)
    for clip in pending_recordings(ctx) if clips is None else clips:
        if not PENDING_NAME.fullmatch(clip.name) or clip.is_symlink() or not clip.is_file():
            continue
        id_ = recording_id(clip.name)
        if activity is not None and activity.awaiting_ack(id_):
            continue
        if journal_references(ctx, clip):
            continue
        day_dir = clip.parent
        try:
            when = datetime.strptime(day_dir.name + clip.stem[:6], "%Y%m%d%H%M%S")
        except ValueError:
            continue
        title = f"{ctx.playlist_prefix} {when:%Y-%m-%d} event {when:%H-%M-%S}"
        title += clip.stem[6:]  # Preserve the epoch suffix; legacy clips have none.
        lock = ctx.archive_lock
        if lock is not None:
            if not lock.acquire(blocking=False):
                return None
            lock.release()
        try:
            source_key = verification_key(clip)
            source_identity = source_key[:4]
            previous, deadline, delay = retries.get(clip, (None, 0, 0))
            if previous != source_identity:
                delay = 0
            elif time.monotonic() < deadline:
                healthy = False
                continue
            metadata = read_metadata(clip)
            if activity is not None and id_:
                now = time.time()
                if not activity.phase(id_, 'archiving', now) and metadata:
                    mode = 'continuous' if metadata.get('continuous') else metadata.get('recording_mode')
                    activity.track(id_, metadata['start'], metadata['requested_end'], 'archiving', now,
                                   metadata.get('episode_id'), mode)
            handoff = peek_validation(clip, metadata, source_key)
            media = handoff
            if media is None:
                # Recovery has no in-memory proof of the atomic rename. Even
                # a playable MOV ending at a fragment boundary can be short.
                if (clip.suffix == '.mov' and
                        (not metadata or metadata.get('native_content') != list(layout(clip)[1:]))):
                    raise ValueError('missing or inconsistent native recording evidence')
                try:
                    with finalization.slot(ctx.finalization_dir):
                        media = validated_media(clip, metadata)
                except finalization.Busy:
                    # The archive loop retries its sweep on a short timer.
                    return None
            if media.seconds is None:
                raise ValueError('invalid pending recording')
            if verification_key(clip) != source_key or read_metadata(clip) != metadata:
                raise ValueError('pending recording changed during validation')
            if activity is not None:
                activity.phase(id_, 'validated', time.time())
        except (OSError, ValueError):
            log.warning("Invalid pending recording retained: %s", clip.name)
            report("error", "Invalid pending recording retained: " + clip.name)
            if activity is not None:
                activity.phase(id_, 'archive_error', time.time())
            healthy = False
            continue
        # Avoid blocking worker shutdown during camera deletion. Serialize
        # final publication and pending-source unlink with web mutations.
        name_lock = _pending_lock(ctx, id_)
        if not name_lock.acquire(blocking=False):
            deferred = True
            continue
        if lock is not None and not lock.acquire(blocking=False):
            name_lock.release()
            return None
        try:
            # A competing camera may have held the lock throughout a prior
            # retry. Never refresh the proof or run media probes under lock.
            if handoff is not None and take_validation(clip, metadata, source_key) is not handoff:
                deferred = True  # Expired, evicted or already consumed.
                continue
            if (clip.is_symlink() or verification_key(clip) != source_key
                    or read_metadata(clip) != metadata):
                healthy = False
                continue
            publication_started = time.monotonic()
            # Never overwrite a finalized archive with an unrelated clip.
            folder = ctx.storage._folder(f"{when:%Y-%m-%d}")
            title, dest, marker = archive_destination(folder, title, clip, metadata)
            if dest.exists():
                if not dest.samefile(clip):
                    if dest.stat().st_size != clip.stat().st_size:
                        raise ArchiveConflict("Existing archive differs; pending source retained")
                    import filecmp
                    if not filecmp.cmp(dest, clip, shallow=False):
                        raise ArchiveConflict("Existing archive differs; pending source retained")
                sync_file(dest)
                sync_dir(dest.parent)
            else:
                ctx.storage.put(clip, f"{when:%Y-%m-%d}", title, metadata=metadata)
            if activity is not None:
                activity.phase(id_, 'published', time.time())
                if metadata:
                    at, label = (metadata.get('triggers') or [(metadata['motion'], '')])[-1]
                    if not activity.latest or at > activity.latest[1]['epoch']:
                        activity.latest = (dest, dict(day=f"{when:%Y-%m-%d}", name=dest.name,
                                                      epoch=at, label=label))
            # Optional cache I/O must never prevent publication or source cleanup.
            # Hard links retain the validated identity; copied or uncertain
            # files are checked by the bounded timeline worker instead.
            index = ctx.data_dir / 'timeline-index.sqlite3'
            key = proof = None
            try:
                key = current_key(dest)
                if (media_identity(dest.stat()) == source_identity
                        and metadata is not None and read_metadata(dest) == metadata):
                    proof = (media, metadata, source_identity)
                    if store_duration(index, dest, key, *proof):
                        key = None
            except Exception:
                log.warning('Timeline index write deferred: %s', title)
            if activity is not None:
                activity.phase(id_, 'indexed' if key is None and proof else 'indexing', time.time())
            if ctx.recording_published is not None:
                try:
                    ctx.recording_published(dest)
                except Exception:
                    log.warning('Timeline snapshot invalidation deferred')
            if key is not None and ctx.index_recording is not None:
                try:
                    ctx.index_recording(index, dest, key, priority=0, proof=proof)
                except Exception:
                    log.warning('Timeline index queue unavailable; recovery will retry')
            clip.unlink(missing_ok=True)
            if marker is not None:
                # Retire the binding only once the source unlink is durable.
                sync_dir(day_dir)
                marker.unlink(missing_ok=True)
            metadata_path(clip).unlink(missing_ok=True)
            history.event('storage','Clip saved',ctx,clip=id_,target='local',duration=media.seconds,
                          size=source_identity[2],elapsed=time.monotonic()-publication_started)
            retries.pop(clip, None)
            report("uploaded", title)
        except (StorageError, OSError) as err:
            history.event('storage','Publication failed',ctx,30,clip=id_,target='local',
                          reason='storage' if isinstance(err,StorageError) else 'io')
            if activity is not None:
                activity.phase(id_, 'archive_error', time.time())
            if not isinstance(err, (ArchiveConflict, FileExistsError, IsADirectoryError)):
                raise
            # Keep retry state bounded. Disk remains the durable work queue.
            delay = min(600, max(30, delay * 2))
            if len(retries) >= 256 and clip not in retries:
                retries.pop(next(iter(retries)))
            retries[clip] = source_identity, time.monotonic() + delay, delay
            reason = ctx.scrub(f"{clip.name}: {err}")
            log.error("Archive conflict: %s", reason)
            report("error", reason)
            healthy = False
        finally:
            name_lock.release()
            if lock is not None:
                lock.release()
    # The recorder may be writing a new clip here. Never remove its directory.
    return None if deferred else healthy and not retries


def archive_loop(ctx, stop, report=_ignore, interval=60):
    activity = ctx.recording_activity
    next_sweep = 0
    lock_retry = .5
    volume_retry = 5
    retries = {}
    while not stop.is_set():
        # Consume notifications before work. Acknowledgements that arrive during
        # publication remain queued and signalled for the next iteration.
        batch, overflow = activity.take() if activity is not None else ((), False)
        now = time.monotonic()
        if overflow or now >= next_sweep:
            batch, next_sweep = None, now + interval
        if batch != ():
            try:
                healthy = save_pending(ctx, report, clips=batch, retries=retries)
                if healthy is None:
                    next_sweep = min(next_sweep, time.monotonic() + lock_retry)
                    lock_retry = min(5, lock_retry * 2)
                else:
                    lock_retry = .5
                    volume_retry = 5
                    report("archive_state", "ok" if healthy else "error")
            except (StorageError, OSError) as err:
                report("archive_state", "error")
                log.error("local archive failed: %s", ctx.scrub(str(err)))
                report("error", ctx.scrub(str(err)))
                stop.wait(volume_retry)
                volume_retry = min(600, volume_retry * 2)
                next_sweep = 0
                continue
            except Exception as err:
                report("archive_state", "error")
                log.exception("local archive failed")
                report("error", ctx.scrub(str(err)))
                stop.wait(interval)
                next_sweep = 0
                continue
        if not stop.is_set():
            delay = max(0, next_sweep - time.monotonic())
            (activity.wake if activity is not None else stop).wait(delay)
