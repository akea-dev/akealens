"""Exercise both ONVIF request paths offline, without printing request data."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.ptz import move_camera
from akealens_motion import unsubscribe
from camera_context import CameraContext


class Identity(unittest.TestCase):
    def test_round_trip(self):
        replies = [
            '<Capabilities><Media><XAddr>http://camera/media</XAddr></Media>'
            '<PTZ><XAddr>http://camera/ptz</XAddr></PTZ></Capabilities>',
            '<Profiles token="x&amp;y"><PTZConfiguration/></Profiles>', '', '', '',
        ]
        for name in ("operator", "A&B", """é&lt; <A>'" &"""):
            ctx = CameraContext(name="test", host="camera", user=name, password="fixture")
            with patch("akealens_motion.socket.create_connection") as connect:
                socket = connect.return_value.__enter__.return_value
                socket.recv.side_effect = [
                    f'HTTP/1.1 200 OK\r\n\r\n<s:Envelope xmlns:s="urn:test">{reply}</s:Envelope>'.encode()
                    for reply in replies
                ]
                move_camera(ctx, "up", sleep=lambda _: None)
                unsubscribe(ctx, "http://camera/events")
                self.assertEqual(socket.sendall.call_count, 5)
                for i, call in enumerate(socket.sendall.call_args_list):
                    root = ElementTree.fromstring(call.args[0].split(b"\r\n\r\n")[-1])
                    self.assertTrue(root.findtext(".//{*}Username") == name)
                    self.assertTrue(root.findtext(".//{*}Password"))
                    if i in (2, 3):
                        self.assertEqual(root.findtext(".//{*}ProfileToken"), "x&y")
