"""Connection checks require fresh matching video evidence, not mere worker presence."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from camera_context import CameraContext
from akealens.cameras import probe_camera
from akealens.supervisor import Supervisor, _signature
from akealens.camera_info import setup_status_rows


class CameraProbeTests(unittest.TestCase):
    def setUp(self):
        self.ctx = CameraContext('camera-1', '192.168.1.2', user='local', password='secret')
        self.connect = MagicMock()
        self.onvif = Mock()
        self.runner = Mock(return_value=SimpleNamespace(returncode=0, stdout='codec_name=h264', stderr=''))

    def probe(self, evidence=None):
        return probe_camera(self.ctx, runner=self.runner, connect=self.connect,
                            onvif=self.onvif, recorder_evidence=evidence)

    def test_measured_properties_come_from_the_existing_explicit_read(self):
        result = self.runner.return_value
        result.stdout = 'codec_name=h264\nwidth=1920\nheight=1080\n'
        self.assertEqual(self.probe().video, 'h264 · 1920 × 1080')
        self.runner.assert_called_once()
        result.stdout = 'codec_name=rtsp://example.invalid/private\nwidth=999999999\nheight=bad'
        self.assertEqual(self.probe().video, '')
        self.assertEqual(self.probe('fresh').video, '')
        self.assertEqual(self.runner.call_count, 2)

    def test_fresh_recorder_skips_extra_session(self):
        result = self.probe('fresh')
        self.assertTrue(result.ok)
        self.assertEqual(result.rtsp_diagnostic, 'setup_rtsp_recorder_verified')
        self.runner.assert_not_called()
        self.onvif.side_effect = OSError('secret')
        result = self.probe('fresh')
        self.assertTrue(result.rtsp)
        self.assertFalse(result.onvif)
        self.assertNotIn('secret', result.detail)

    def test_direct_and_suspected_contention(self):
        self.assertTrue(self.probe().ok)
        self.assertIn('v:0', self.runner.call_args.args[0])
        self.runner.return_value = SimpleNamespace(returncode=1, stdout='',
            stderr='rtsp://local:secret@host/stream1: Operation not permitted')
        result = self.probe('active')
        self.assertFalse(result.ok)
        self.assertEqual(result.rtsp_diagnostic, 'setup_rtsp_unverified_busy')
        self.assertNotIn('secret', result.detail)
        result = self.probe()
        self.assertEqual(result.rtsp_diagnostic, 'setup_rtsp_error')
        self.runner.return_value.stderr = '401 Unauthorized'
        self.assertEqual(self.probe('active').rtsp_diagnostic, 'setup_rtsp_error')

    def test_evidence_is_bound_to_worker_and_fresh_frames(self):
        camera = dict(id=1, user_id=0, enabled=1, host=self.ctx.host, port=554,
                      onvif_port=2020, stream='stream1', username_enc='u', password_enc='p')
        worker = SimpleNamespace(alive=True, stop_event=Mock(), ctx=self.ctx,
                                 video_at=95, recorder=('recording', 95))
        worker.stop_event.is_set.return_value = False
        supervisor = Supervisor(None, None, None, worker_factory=Mock(), clock=lambda:100)
        supervisor.running[1] = dict(worker=worker, signature=_signature(camera))
        self.assertEqual(supervisor.rtsp_evidence(camera, self.ctx), 'fresh')
        for stale in (None, 80, 101):
            worker.video_at = stale
            self.assertEqual(supervisor.rtsp_evidence(camera, self.ctx), 'active')
        self.assertIsNone(supervisor.rtsp_evidence({**camera, 'stream':'stream2'}, self.ctx))
        self.assertIsNone(supervisor.rtsp_evidence({**camera, 'enabled':0}, self.ctx))
        worker.stop_event.is_set.return_value = True
        self.assertIsNone(supervisor.rtsp_evidence(camera, self.ctx))

    def test_setup_busy_is_unverified_with_timestamp(self):
        camera = dict(port=554, onvif_port=2020, enabled=True)
        setup = dict(checks={'stream':dict(at=123, ok=False, data=dict(rtsp=False,
                     onvif=True, rtsp_diagnostic='setup_rtsp_unverified_busy'))}, configured=False)
        rows = setup_status_rows(camera, setup)
        self.assertEqual((rows[0]['state'], rows[0]['at']), ('untested', 123))
        self.assertEqual(rows[1]['state'], 'ok')
