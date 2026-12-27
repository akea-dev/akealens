"""Check both sides of the private, receive-only gateway signaling path."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.federation import gateway_answer, gateway_offer, local_offer
from akealens.federation_live import SignalBridge
from akealens.gateway import Gateway

PEER = {"site": "abc", "ip": "10.0.0.2", "auth": "first"}
MEDIA = (
    "v=0\r\no=- 1234 1 IN IP4 192.168.1.1\r\n"
    "m=video 777 UDP/TLS/RTP/SAVPF 107\r\n"
    "c=IN IP4 192.168.1.1\r\na=recvonly\r\n"
    "a=candidate:1 1 udp 42 192.168.1.1 40000 typ host\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 8 111\r\na=recvonly\r\n"
    "a=rtpmap:8 PCMA/8000\r\na=rtpmap:111 opus/48000/2\r\n"
    "a=fmtp:111 useinbandfec=1\r\n"
)
ANSWER = MEDIA.replace("recvonly", "sendonly") + "a=candidate:2 1 UDP 42 10.0.0.2 8555 typ host\r\n"


class MediaTest(unittest.TestCase):
    def test_allow_only_expected_media(self):
        offer = gateway_offer(MEDIA)
        self.assertNotIn("192.168", offer)
        self.assertNotIn("candidate", offer)
        self.assertEqual(local_offer(MEDIA), offer)
        self.assertEqual(gateway_offer(offer), offer)
        talk = MEDIA + "m=audio 9 UDP/TLS/RTP/SAVPF 8\r\na=sendonly\r\n"
        self.assertIn("a=sendonly", gateway_offer(talk, talk=True))
        for invalid in [
            talk,
            MEDIA.replace("recvonly", "sendrecv"),
            MEDIA.replace("m=audio", "m=application"),
            MEDIA * 500,
            MEDIA + "x\r",
            "",
            None,
        ]:
            with self.assertRaises(ValueError):
                gateway_offer(invalid)
        with self.assertRaises(ValueError):
            gateway_offer(MEDIA, talk=True)

    def test_answer_only_configured_address_and_active_codec(self):
        sdp = gateway_answer(ANSWER, PEER["ip"])
        self.assertNotIn("192.168", sdp)
        self.assertEqual(sdp.count("a=candidate:"), 1)
        self.assertIn("10.0.0.2 8555 typ host", sdp)
        self.assertIn("PCMA", sdp)
        self.assertNotIn("111", sdp)
        self.assertEqual(sdp, gateway_answer(sdp, PEER["ip"]))
        for ip, port in [("10.0.0.1", 8555), (PEER["ip"], 443), ("0.0.0.0", 8555)]:
            with self.assertRaises(ValueError):
                gateway_answer(ANSWER, ip, port)

    def test_loopback_bridge_reuses_registration_and_rekeys(self):
        class Edge:
            def post(self, peer, cid, action, data):
                self.last = peer, cid, action, data
                return {"sdp": ANSWER}

        gateway = Gateway()
        gateway.proc = object()
        edge = Edge()
        bridge = SignalBridge(edge)
        opener = build_opener(ProxyHandler({}))
        with patch("akealens.federation_live.api") as register:
            try:
                name = bridge.source(gateway, PEER, 3, "hd")
                self.assertEqual(name, bridge.source(gateway, PEER, 3, "hd"))
                self.assertEqual(register.call_count, 1)
                path = gateway.registered[name][0].removeprefix("webrtc:")
                req = Request(path, MEDIA.encode(), {"Content-Type": "application/sdp"})
                with opener.open(req, timeout=5) as response:
                    self.assertEqual(response.read().decode(), gateway_answer(ANSWER, PEER["ip"]))
                self.assertEqual(edge.last[1:3], (3, "live"))
                self.assertNotIn("candidate", edge.last[3]["sdp"])
                req.add_header("Origin", "https://example.invalid")
                with self.assertRaises(HTTPError) as rejected:
                    opener.open(req, timeout=5)
                self.assertEqual(rejected.exception.code, 404)
                rejected.exception.close()
                self.assertNotEqual(name, bridge.source(gateway, {**PEER, "auth": "second"}, 3, "hd"))
                gateway.proc = object()
                gateway.registered.clear()
                bridge.source(gateway, PEER, 3, "sd")
                self.assertEqual(len(bridge.routes), 1)
            finally:
                gateway.stop.set()
                bridge.thread.join(5)
            self.assertFalse(bridge.thread.is_alive())
