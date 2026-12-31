"""On-demand WebRTC bridging between paired Akealens sites.

Only SDP crosses the authenticated Federation endpoint. The controller's
go2rtc is the ICE client on the private link. The browser talks to its
usual local gateway, including on the existing external TURN path.
"""

import asyncio
import hashlib
import secrets
import threading
import time

from flask import abort, request, session

from .cameras import safe_context
from .federation import gateway_answer, gateway_offer
from .federation_transport import FederationError
from .gateway import SiteCheck, api, validate_offer
from .turn import relay_answer, relay_offer


class SignalBridge:
    """Loopback-only signaling for go2rtc's WHEP and backchannel clients."""

    def __init__(self, fed):
        self.fed = fed
        self.port = None
        self.routes = {}
        self.ready = threading.Event()
        self.lock = threading.RLock()
        self.thread = None
        self.process = None

    def _exchange(self, peer, cid, profile, offer):
        talk = profile == "talk"
        reply = self.fed.post(
            peer,
            cid,
            "talk" if talk else "live",
            {"profile": profile, "sdp": gateway_offer(offer, talk=talk)},
        )
        return gateway_answer(reply["sdp"], peer["ip"])

    async def _run(self):
        from aiohttp import web

        async def negotiate(req):
            # The capability URL is private to this gateway process.
            with self.lock:
                route = self.routes.get(req.match_info["token"])
            if not route or "Origin" in req.headers:
                raise web.HTTPNotFound()
            peer, cid, profile = route
            ws = None
            try:
                async with asyncio.timeout(10):
                    if profile == "talk":
                        ws = web.WebSocketResponse(max_msg_size=70000)
                        await ws.prepare(req)
                        data = await ws.receive_json()
                        if data["type"] != "webrtc/offer":
                            raise ValueError()
                        offer = data["value"]
                    elif req.method == "POST" and req.content_type == "application/sdp":
                        offer = await req.text()
                    else:
                        raise web.HTTPBadRequest()
                    answer = await asyncio.to_thread(self._exchange, peer, cid, profile, offer)
                    if ws is None:
                        return web.Response(text=answer, content_type="application/sdp")
                    await ws.send_json({"type": "webrtc/answer", "value": answer})
                    # The client closes this socket once ICE connects.
                    async for _ in ws:
                        pass
                    return ws
            except (FederationError, KeyError, TypeError, ValueError, OSError, TimeoutError):
                if ws is not None and ws.prepared:
                    await ws.close()
                    return ws
                raise web.HTTPServiceUnavailable() from None

        app = web.Application(client_max_size=65536)
        app.router.add_route("*", "/{token}", negotiate)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            self.port = runner.addresses[0][1]
            self.ready.set()
            while not self.closed.is_set():
                await asyncio.sleep(1)
        finally:
            await runner.cleanup()

    def source(self, gateway, peer, cid, profile):
        # Hold no gateway lock while negotiating with a remote site.
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.ready.clear()
                self.routes.clear()
                self.closed = gateway.stop
                self.thread = threading.Thread(
                    target=asyncio.run, args=(self._run(),), name="site-signaling", daemon=True
                )
                self.thread.start()
            if not self.ready.wait(2):
                raise RuntimeError("signaling unavailable")
            generation = hashlib.sha256(peer["auth"].encode()).hexdigest()[:16]
            name = f"site_{peer['site']}_{generation}_{cid}_{profile}"
            with gateway.lock:
                if gateway.proc is None:
                    raise RuntimeError("no gateway")
                if self.process is not gateway.proc:
                    self.routes.clear()
                    self.process = gateway.proc
                if name not in gateway.registered:
                    if len(self.routes) >= 256:
                        raise RuntimeError("source limit")
                    token = secrets.token_urlsafe()
                    scheme = "ws" if profile == "talk" else "http"
                    source = f"webrtc:{scheme}://127.0.0.1:{self.port}/{token}"
                    api("/api/streams", "PUT", [("name", name), ("src", source)], timeout=2)
                    gateway.registered[name] = [source]
                    self.routes[token] = (peer, cid, profile)
            return name


def negotiate(gateway, name, offer, key, check):
    """Track pending and connected sessions through the normal revoke path."""
    with gateway.lock:
        process = gateway.proc
        if process is None or name not in gateway.registered:
            raise FederationError()
        if len(gateway.site_checks) >= 512 and key not in gateway.site_checks:
            raise FederationError(429)
        if not check():
            raise FederationError(403)
        previous = gateway.site_checks.get(key)
        if previous is not None and not previous():
            gateway.revoke(key[0], key[1], session_id=key[2])
            raise FederationError(403)
        if isinstance(previous, SiteCheck) and previous.ready == float("inf"):
            raise FederationError(429)
        grant = SiteCheck(name, gateway.registered[name], check)
        gateway.site_checks[key] = grant
        gateway.viewers[key] = float("inf")
    try:
        answer = api("/api/webrtc", "POST", [("src", name)], offer.encode(), timeout=8).decode()
        with gateway.lock:
            if (
                process is not gateway.proc
                or key not in gateway.viewers
                or not check()
                or gateway.registered.get(name) is not grant.registration
                or gateway.site_checks.get(key) is not grant
            ):
                raise FederationError(403)
        return answer
    except Exception:
        # On ambiguous failures the upstream may have accepted the session.
        # The ordinary expiry path handles peers whose access is withdrawn.
        if not check():
            gateway.revoke(key[0], key[1], session_id=key[2])
        raise
    finally:
        # ICE can still be completing after the signaling response or timeout.
        with gateway.lock:
            grant.ready = time.monotonic() + 15


def register(app):
    state = app.extensions["akealens"]
    fed, db = state["federation"], state["db"]
    bridge = SignalBridge(fed)
    slots = threading.BoundedSemaphore(2)
    edge_slots = threading.BoundedSemaphore(2)

    def edge(peer, cid, data, talk):
        profile = data.get("profile")
        if profile not in (("talk",) if talk else ("hd", "sd")):
            abort(400)
        offer = gateway_offer(data.get("sdp"), talk=talk)
        gateway = state.get("gateway")
        camera = db.camera_by_id(cid)
        if not camera or not camera["enabled"] or not gateway or not gateway.enabled:
            abort(409)
        if not edge_slots.acquire(False):
            abort(429)
        try:
            secret = db.talk_secret(cid) if talk else None
            if talk and not secret:
                abort(409)
            ctx = safe_context(camera, state["vault"], state["settings"], resolver=state["resolver"])
            name = gateway.source(ctx, cid, profile, state["vault"].decrypt(secret) if talk else None)
            action = "talk" if talk else "live"
            fingerprint = db.check_fingerprint(camera, None, "stream")

            def check():
                current = db.camera_by_id(cid)
                return (
                    current
                    and current["enabled"]
                    and fed.edge_allowed(peer, cid, action)
                    and db.check_fingerprint(current, None, "stream") == fingerprint
                    and (not talk or db.talk_secret(cid) == secret)
                )

            key = (0, cid, "site-" + peer["site"] + "-" + profile)
            answer = negotiate(gateway, name, offer, key, check)
            # Strip Docker, LAN aliases and unrelated TURN candidates.
            return {"sdp": gateway_answer(answer, gateway.lan_ip)}
        except (OSError, RuntimeError):
            raise FederationError() from None
        finally:
            edge_slots.release()

    fed.handler("live")(lambda p, c, d: edge(p, c, d, False))
    fed.handler("talk")(lambda p, c, d: edge(p, c, d, True))

    @app.post("/federation/<site>/cameras/<int:camera_id>/webrtc")
    def federation_webrtc(site, camera_id):
        user = app.current_user()
        if not user:
            abort(401)
        profile = request.form.get("quality", "")
        offer = request.form.get("sdp", "")
        talk = profile == "talk"
        action = "talk" if talk else "live"
        if profile not in ("sd", "hd", "talk") or not validate_offer(offer, talk):
            abort(400)
        uid, sid = user["id"], session["sid"]
        peer = fed.authorize(uid, site, camera_id, action, user=user)
        gateway = state.get("gateway")
        if not gateway or not gateway.enabled:
            abort(503)
        remote = state["turn_remote"]()
        if remote and (not state["settings"].turn_enabled or not relay_offer(offer, state["turn"])):
            abort(403)
        if not slots.acquire(False):
            abort(429)
        try:
            name = bridge.source(gateway, peer, camera_id, profile)

            def check():
                viewer = db.viewer_session(uid, sid)
                return (
                    viewer
                    and fed.config["out"].get(site, {}).get("auth") == peer["auth"]
                    and fed.allowed(uid, site, camera_id, action, user=viewer)
                )

            answer = negotiate(gateway, name, offer, (uid, name, sid), check)
            if remote:
                answer = relay_answer(answer, state["turn"])
                if not talk:
                    state["turn_checks"].relay.observe(state, name, offer)
            return {"sdp": answer}
        except FederationError as exc:
            abort(exc.status)
        except (ValueError, OSError, RuntimeError):
            abort(503)
        finally:
            slots.release()
