"""Cleanup of idle federation grants must never lose an active peer's revocation check."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.federation_live import negotiate
from akealens.federation_transport import FederationError
from akealens.gateway import Gateway

KEY = (1, "site_live", "session")
LOCAL = (1, 2, "session")
IDLE = b'{"site_live":{"consumers":null}}'


class SitePruningTest(unittest.TestCase):
    def setUp(self):
        gateway = self.gateway = Gateway()
        gateway.proc = object()
        gateway.registered[KEY[1]] = ["source"]
        gateway.viewers[LOCAL] = 999
        self.allowed = True

    def register(self, key=KEY):
        with patch("akealens.federation_live.api", return_value=b"v=0"):
            negotiate(self.gateway, KEY[1], "offer", key, lambda: self.allowed)
        return self.gateway.site_checks[key].ready

    def test_idle_source_releases_only_remote_checks(self):
        now = self.register()
        other = (2, KEY[1], "viewer")
        now = max(now, self.register(other))
        with patch("akealens.gateway.api", return_value=IDLE) as poll:
            self.gateway._prune_sites(now - 1)
            poll.assert_not_called()
            self.gateway._prune_sites(now)
            self.gateway._prune_sites(now + 1)
            poll.assert_called_once()
            self.assertIn(KEY, self.gateway.site_checks)
            self.gateway._prune_sites(now + 10)
            self.assertEqual(poll.call_count, 2)
        self.assertFalse(self.gateway.site_checks)
        self.assertEqual(self.gateway.viewers, {LOCAL: 999})

    def test_unknown_or_shared_stream_preserves_checks(self):
        now = self.register()
        with patch("akealens.gateway.api") as poll:
            for item in ({"consumers": [{"id": 1}]}, {}, None, {"consumers": "unknown"}):
                poll.return_value = json.dumps({KEY[1]: item}).encode()
                self.gateway._prune_sites(now)
                now += 11
                self.assertIn(KEY, self.gateway.site_checks)
            poll.return_value = IDLE
            self.gateway._prune_sites(now)
            poll.side_effect = TimeoutError()
            self.gateway._prune_sites(now + 11)
            poll.side_effect = None
            self.gateway._prune_sites(now + 22)
            self.assertIn(KEY, self.gateway.site_checks)
        self.allowed = False
        with patch.object(self.gateway, "_terminate") as stop:
            self.gateway.expire(100)
            stop.assert_called_once()
            self.assertFalse(self.gateway.viewers)

    def test_renegotiation_while_polling(self):
        now = self.register()
        with patch("akealens.gateway.api", return_value=IDLE):
            self.gateway._prune_sites(now)

        def replace(*args, **kwargs):
            self.register()
            return IDLE

        with patch("akealens.gateway.api", side_effect=replace):
            self.gateway._prune_sites(now + 11)
        self.assertIn(KEY, self.gateway.site_checks)
        self.assertFalse(self.gateway.site_checks[KEY].idle)

    def test_pending_offer_keeps_authority(self):
        def offer(*args, **kwargs):
            with patch("akealens.gateway.api") as poll:
                self.gateway._prune_sites(10**12)
                poll.assert_not_called()
            with self.assertRaises(FederationError) as failure:
                self.register()
            self.assertEqual(failure.exception.status, 429)
            raise TimeoutError()

        with patch("akealens.federation_live.api", side_effect=offer), self.assertRaises(TimeoutError):
            negotiate(self.gateway, KEY[1], "offer", KEY, lambda: True)
        self.assertIn(KEY, self.gateway.site_checks)
        self.assertLess(self.gateway.site_checks[KEY].ready, float("inf"))
