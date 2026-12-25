"""STUN wire integrity and bounded diagnostic paths (no real network)."""
import hmac
import struct
import unittest
from unittest.mock import patch

from test_turn import CFG
from akealens import turn_probe as p


class ProbeTests(unittest.TestCase):
    def test_wire_response_integrity_and_transaction(self):
        txn = b'abcdefghijkl'
        key = b'test-key'
        # Independent HMAC construction; fingerprint follows integrity.
        body = p.attr(p.LIFETIME, struct.pack('!I', 60))
        mac = hmac.digest(key, struct.pack('!HHI12s',0x0103,len(body)+24,p.COOKIE,txn)+body,'sha1')
        body += p.attr(p.MI,mac) + p.attr(0x8028,b'fake')
        packet = p.header(0x0103,len(body),txn)+body
        self.assertEqual(p.parse(packet,txn,key),(0x0103,{p.LIFETIME:struct.pack('!I',60)}))
        with self.assertRaises(ValueError):p.parse(packet, b'x'*12,key)
        with self.assertRaises(ValueError):p.parse(packet,txn,b'bad-key')
        with self.assertRaises(ValueError):p.parse(p.message(0x0103,txn),txn,key)

    def test_probe_success_releases_allocation(self):
        responses = [(0x0101,{}),(0x0113,{p.ERROR:b'\0\0\x04\x01',p.REALM:CFG.turn_host.encode(),p.NONCE:b'nonce'}),
                     (0x0103,{p.RELAY:p.xor_address(CFG.relay_ip,49160)}),(0x0108,{}),
                     (0x0118,{p.ERROR:b'\0\0\x04\x03'}),(0x0104,{})]
        with patch.object(p.socket,'socket') as factory, patch.object(p,'exchange',side_effect=responses) as exchange:
            sock=factory.return_value.__enter__.return_value
            self.assertEqual(p.probe(CFG),{'listener':'ok','allocation':'ok','permission':'ok'})
            sock.bind.assert_called_once_with((CFG.peer_ip,0))
            sock.connect.assert_called_once_with((CFG.relay_ip,3478))
            sock.settimeout.assert_called_once_with(1.5)
            self.assertEqual([c.args[1] for c in exchange.call_args_list],[1,3,3,8,8,4])
            self.assertIn((p.LIFETIME,b'\0'*4),exchange.call_args.args[2])
            self.assertIn((p.LIFETIME,struct.pack('!I',60)),exchange.call_args_list[2].args[2])

    def test_timeout_and_cleanup(self):
        with patch.object(p.socket,'socket'), patch.object(p,'exchange',side_effect=TimeoutError):
            self.assertEqual(p.probe(CFG),{'listener':'failed','allocation':'untested','permission':'untested'})
        responses = [(0x0101,{}),(0x0113,{p.ERROR:b'\0\0\x04\x01',p.REALM:CFG.turn_host.encode(),p.NONCE:b'nonce'}),
                     (0x0103,{p.RELAY:p.xor_address(CFG.relay_ip,49160)}),(0x0108,{}),
                     (0x0108,{}),(0x0104,{})]
        with patch.object(p.socket,'socket'), patch.object(p,'exchange',side_effect=responses) as exchange:
            self.assertEqual(p.probe(CFG),{'listener':'ok','allocation':'ok','permission':'failed'})
            self.assertEqual(exchange.call_args.args[1],4)
        responses[-2]=(0x0118,{p.ERROR:b'\0\0\x04\x03'})
        responses[-1]=TimeoutError()
        with patch.object(p.socket,'socket'), patch.object(p,'exchange',side_effect=responses):
            self.assertEqual(p.probe(CFG),{'listener':'ok','allocation':'failed','permission':'ok'})
