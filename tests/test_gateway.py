"""Local tests: no real camera, Flask server, or Docker required."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.gateway import Gateway, validate_offer
from akealens.db import Database
from akealens.crypto import Vault
from camera_context import CameraContext


def sdp(audio='recvonly', video='recvonly', extra=''):
    return f'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 102\r\na={video}\r\nm=audio 9 UDP/TLS/RTP/SAVPF 8\r\na={audio}\r\n{extra}'


def talk_sdp(direction='sendonly'):
    return f'v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 8\r\na={direction}\r\n'


class GatewayTests(unittest.TestCase):
    def test_publication_is_ready_before_signalling(self):
        from akealens.gateway import wait_for_publisher
        from akealens.live_source import RecorderFeed
        with patch('akealens.gateway.api') as request, patch('akealens.gateway.time.sleep') as sleep:
            wait_for_publisher('rtsp://user:password@example.test/stream1')
            request.assert_not_called()
            request.side_effect = [b'{"producers":null}', b'{"producers":[{"medias":["video, recvonly, H264"]}]}']
            wait_for_publisher(RecorderFeed(3).source())
            self.assertEqual(request.call_count,2)
            sleep.assert_called_once()
            request.side_effect = None
            request.return_value = b'{"producers":[]}'
            with patch('akealens.gateway.time.monotonic',side_effect=[0,3]):
                with self.assertRaises(TimeoutError):
                    wait_for_publisher(RecorderFeed(3).source())

    def test_offer_scope(self):
        self.assertTrue(validate_offer(sdp(), False))
        self.assertTrue(validate_offer(sdp('sendonly'), True))
        self.assertFalse(validate_offer(talk_sdp(), True))
        self.assertFalse(validate_offer(sdp(), True))
        self.assertFalse(validate_offer(sdp('sendonly', video='sendonly'), True))
        self.assertFalse(validate_offer(sdp('sendonly', video='sendrecv'), True))
        self.assertFalse(validate_offer(sdp('sendonly', video='inactive'), True))
        self.assertFalse(validate_offer(sdp('sendonly'), False))
        self.assertFalse(validate_offer(sdp('sendonly', extra='m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n'), True))
        self.assertFalse(validate_offer(sdp('sendonly', extra='a=recvonly\r\n'), True))
        self.assertFalse(validate_offer(sdp('sendrecv'), True))
        self.assertFalse(validate_offer(talk_sdp('sendrecv'), True))
        self.assertFalse(validate_offer(talk_sdp('recvonly'), True))
        self.assertFalse(validate_offer(talk_sdp(), False))
        self.assertFalse(validate_offer(talk_sdp()+'m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n', True))
        self.assertFalse(validate_offer(talk_sdp()+'a=recvonly\r\n', True))
        self.assertFalse(validate_offer(sdp('sendrecv'), False))
        self.assertFalse(validate_offer(sdp(video='sendonly'), False))
        self.assertFalse(validate_offer(sdp(extra='m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n'), False))
        self.assertFalse(validate_offer('v=0'+'x'*70000, False))

    def test_registration_and_url_encoding(self):
        g=Gateway();g.enabled=True;g.proc=Mock();g.proc.poll.return_value=None
        ctx=CameraContext(name='camera-1',host='192.168.1.42',user='user',password='a@:# /')
        with patch('akealens.gateway.api') as api:
            name=g.source(ctx,1,'hd');self.assertEqual(name,'camera_1_hd')
            self.assertEqual(api.call_args.args[2],[('name',name),('src','rtsp://user:a%40%3A%23%20%2F@192.168.1.42:554/stream1#backchannel=0'),('src','ffmpeg:camera_1_hd#audio=opus')])
            g.source(ctx,1,'hd');self.assertEqual(api.call_count,1)
            g.source(ctx,2,'sd');self.assertIn('/stream2#backchannel=0',api.call_args.args[2][1][1])
            g.source(ctx,1,'talk','a@:# /')
            self.assertEqual(api.call_args.args[2],[('name','camera_1_talk'),
                ('src','tapo://a%40%3A%23%20%2F@192.168.1.42:8800#media=audio')])
            count=api.call_count
            g.source(ctx,1,'talk','a@:# /');self.assertEqual(api.call_count,count)
            g.forget(1);self.assertNotIn('camera_1_talk',g.registered)
            self.assertEqual(api.call_args.args[1],'DELETE')
        g.enabled=False
        with self.assertRaises(RuntimeError):g.source(ctx,1)

    def test_talk_has_no_rtsp_source_and_supports_ipv6(self):
        g=Gateway();g.enabled=True;g.proc=Mock();g.proc.poll.return_value=None
        ctx=CameraContext(name='camera-2',host='2001:db8::42',port=8554,user='u',password='p',stream='stream2')
        with patch('akealens.gateway.api') as api:
            with self.assertRaises(ValueError):
                g.source(ctx,2,'talk')
            api.assert_not_called()
            g.source(ctx,2,'talk','secret')
            self.assertEqual(api.call_args.args[2],[('name','camera_2_talk'),
                ('src','tapo://secret@[2001:db8::42]:8800#media=audio')])
            g.source(ctx,2,'talk','changed')
            self.assertEqual(api.call_count,2)
            self.assertTrue(api.call_args.args[2][-1][1].startswith('tapo://changed@'))

    def test_gateway_revocation_disconnects_an_affected_viewer(self):
        gateway = Gateway()
        gateway.viewers.update({(1, 3, 'a'): 500, (2, 4, 'b'): 400})
        gateway.registered['camera_3_hd'] = ['fixture']
        with patch.object(gateway, '_terminate') as terminate:
            gateway.revoke(1, 4)
            terminate.assert_not_called()
            gateway.revoke(1, 3)
            terminate.assert_called_once()
        self.assertFalse(gateway.viewers)
        self.assertFalse(gateway.registered)

    def test_gateway_session_expiry_and_scope(self):
        gateway = Gateway()
        gateway.viewers.update({(1, 3, 'a'): 500, (2, 4, 'b'): 400})
        with patch.object(gateway, '_terminate') as terminate:
            gateway.revoke(1, session_id='b')
            gateway.revoke(2, except_id='b')
            gateway.expire(399)
            terminate.assert_not_called()
            gateway.expire(400)
            terminate.assert_called_once()
            self.assertFalse(gateway.viewers)

    def test_database_restart_and_encryption(self):
        with tempfile.TemporaryDirectory() as d:
            db=Database(Path(d)/'tapo.db')
            self.addCleanup(db.close)
            db.migrate()
            owner=db.add_user('local','owner','Owner','admin','hash')
            other=db.add_user('local','other','Other','user','hash')
            vault=Vault(Vault.generate_key())
            cid=db.add_camera(owner,'Camera','192.168.1.42',554,2020,'stream1',vault.encrypt('u'),vault.encrypt('p'))
            db.migrate()
            self.assertEqual(db.camera_by_id(cid)['name'],'Camera')
            self.assertEqual(db.camera_for_user(other,cid)["id"],cid)
            db.set_talk_secret(cid,vault.encrypt('secret test'));self.assertNotEqual(db.talk_secret(cid),'secret test');self.assertEqual(vault.decrypt(db.talk_secret(cid)),'secret test')
            db.set_talk_secret(cid,None);self.assertIsNone(db.talk_secret(cid))
            db.set_talk_secret(cid,vault.encrypt('secret test'));db.delete_camera(owner,cid);self.assertIsNone(db.talk_secret(cid))

if __name__=='__main__':unittest.main()
