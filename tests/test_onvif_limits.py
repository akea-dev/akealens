"""Bound camera replies without requiring a Content-Length or a closed socket."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens import onvif_transport


class SoapLimits(unittest.TestCase):
    def setUp(self):
        self.sock = MagicMock()
        connect = self.enterContext(patch("akealens.onvif_transport.socket.create_connection"))
        connect.return_value.__enter__.return_value = self.sock
        self.header = b"HTTP/1.1 200 OK\r\n\r\n"
        self.end = b"</s:Envelope>"

    def request(self, chunks):
        self.sock.recv.side_effect = chunks
        return onvif_transport.soap(SimpleNamespace(user="fixture", password="synthetic"),
                                    "http://camera.invalid/onvif", "<Request/>", timeout=5)

    def test_fragmented_envelope_without_content_length(self):
        chunks = [self.header, b"<s:Envelope>ok</s:En", b"velope>\r\n"]
        self.assertEqual(self.request(chunks), b"".join(chunks).decode())
        self.assertEqual(self.sock.recv.call_count, 3)

    def test_fault_keeps_private_reply_out_of_diagnostics(self):
        for status, expected in ((b"HTTP/1.1 401 private", "HTTP 401"),
                                 (b"HTTP/1.0 200 OK", "HTTP 200"),
                                 (b"private 200 OK", "invalid HTTP status")):
            with self.subTest(status=status), self.assertRaises(RuntimeError) as exc:
                self.request([status, b"\r\n\r\n<s:Fault>private</s:Fault>", self.end])
            self.assertEqual(str(exc.exception), f"ONVIF error: {expected} (SOAP fault)")

    def test_total_timeout_includes_connect_and_last_read(self):
        with patch("akealens.onvif_transport.time.monotonic", side_effect=[1, 2, 3, 6]):
            with self.assertRaises(TimeoutError):
                self.request([self.header + self.end])
        self.sock.settimeout.assert_called_with(3)

    def test_size_limit_includes_headers(self):
        self.assertEqual(onvif_transport.SOAP_LIMIT, 2 * 1024 * 1024)
        size = onvif_transport.SOAP_LIMIT - len(self.header) - len(self.end)
        chunks = [self.header] + [b"x" * 65536] * (size // 65536)
        self.assertEqual(len(self.request(chunks + [b"x" * (size % 65536), self.end])), onvif_transport.SOAP_LIMIT)
        with self.assertRaisesRegex(ValueError, "too large"):
            self.request(chunks + [b"x" * (size % 65536 + 1), self.end])

    def test_unsafe_declarations_rejected_before_processing(self):
        for declaration in (b"<!DOCTYPE root>", b"<!ENTITY example>"):
            with self.subTest(declaration=declaration), self.assertRaisesRegex(ValueError, "document type"):
                self.request([self.header, declaration, self.end])
