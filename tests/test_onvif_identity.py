"""Exercise both ONVIF request paths offline, without printing request data."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens import ptz
from akealens_motion import renew_webhook, subscribe_webhook, unsubscribe
from camera_context import CameraContext


class Identity(unittest.TestCase):
    def test_ptz_import_does_not_load_the_recorder(self):
        # Discovery imports the recorder in this process. Inspect a fresh interpreter.
        source = Path(ptz.__file__).resolve().parents[1]  # Also works with the image layout under /app.
        code = """
import sys
sys.path.insert(0, sys.argv[1])
import akealens.ptz
for name in sorted(sys.modules):
    if name in ('akealens_motion', 'akealens_recorder', 'recorder') or name.startswith('recorder.'):
        print(name)
"""
        result = subprocess.run([sys.executable, '-I', '-c', code, str(source)],
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [])

    def test_round_trip(self):
        replies = [
            '<Capabilities><Media><XAddr>http://other.invalid/media</XAddr></Media>'
            '<PTZ><XAddr>http://other.invalid/ptz</XAddr></PTZ></Capabilities>',
            '<Profiles token="x&amp;y"><PTZConfiguration/></Profiles>', '', '', '',
        ]
        for name in ("operator", "A&B", """é&lt; <A>'" &"""):
            ctx = CameraContext(name="test", host="camera.invalid", user=name, password="fixture")
            # move_camera binds its default SOAP function at import time.
            with patch("akealens.onvif_transport.socket") as network:
                connect = network.create_connection
                socket = connect.return_value.__enter__.return_value
                socket.recv.side_effect = [
                    chunk
                    for reply in replies
                    for chunk in (f'HTTP/1.1 200 OK\r\n\r\n<s:Envelope xmlns:s="urn:test">{reply}</s:En'.encode(),
                                  b'velope>')
                ]
                ptz.move_camera(ctx, "up", sleep=lambda _: None)
                unsubscribe(ctx, f"http://{ctx.onvif_netloc}/events")
                self.assertEqual([c.args[0] for c in connect.call_args_list], [('camera.invalid', 2020)] * 5)
                self.assertEqual([c.kwargs['timeout'] for c in connect.call_args_list], [4, 4, 4, 4, 5])
                self.assertEqual(socket.sendall.call_count, 5)
                self.assertEqual(socket.recv.call_count, 10)
                commands = []
                for i, call in enumerate(socket.sendall.call_args_list):
                    root = ElementTree.fromstring(call.args[0].split(b"\r\n\r\n")[-1])
                    commands.append(root.find("{*}Body")[0].tag.split("}")[-1])
                    self.assertTrue(root.findtext(".//{*}Username") == name)
                    self.assertTrue(root.findtext(".//{*}Password"))
                    if i in (2, 3):
                        self.assertEqual(root.findtext(".//{*}ProfileToken"), "x&y")
                self.assertEqual(commands, ['GetCapabilities', 'GetProfiles', 'ContinuousMove', 'Stop', 'Unsubscribe'])

    def test_subscription_uses_configured_endpoint_and_deadlines(self):
        ctx = CameraContext(name="test", host="camera.invalid", user="fixture", password="fixture")
        with patch("akealens.onvif_transport.socket") as network:
            connect = network.create_connection
            socket = connect.return_value.__enter__.return_value
            socket.recv.side_effect = [
                b'HTTP/1.1 200 OK\r\n\r\n<Envelope>' + reply + b'</Envelope>'
                for reply in (b'<Events><XAddr>http://other.invalid/service</XAddr></Events>',
                              b'<SubscriptionReference><Address>http://other.invalid/sub</Address></SubscriptionReference>',
                              b'')
            ]
            subscription = subscribe_webhook(ctx, "http://callback.invalid/events")
            self.assertEqual(subscription, "http://camera.invalid:2020/sub")
            renew_webhook(ctx, subscription)
            self.assertEqual([c.args[0] for c in connect.call_args_list], [('camera.invalid', 2020)] * 3)
            self.assertEqual([c.kwargs['timeout'] for c in connect.call_args_list], [30, 30, 15])
            self.assertEqual([c.args[0].split(b' ')[1] for c in socket.sendall.call_args_list],
                             [b'/onvif/device_service', b'/service', b'/sub'])
