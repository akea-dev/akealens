"""Isolated local muxer faults, with identical numbered input across runs."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from akealens.live_source import RecorderFeed, diagnostics, resolve
from akealens_recorder import ffmpeg_cmd
from camera_context import CameraContext
from recording_fixture import recording_segments


class FeedTests(unittest.TestCase):
    def test_private_stable_targets_and_copy_only(self):
        from dataclasses import replace
        from unittest.mock import patch
        ctx=CameraContext(name='test',host='127.0.0.1',password='sensitive')
        with patch('akealens.live_source._slots',{}):
            f=RecorderFeed.reserve(ctx)
            self.assertEqual(f.url(), RecorderFeed.reserve(ctx).url())
            for changed in (replace(ctx,name='other'),replace(ctx,stream='stream2'),replace(ctx,host='127.0.0.2')):
                self.assertNotEqual(f.url(),RecorderFeed.reserve(changed).url())
            self.assertNotIn('sensitive',str(f.output()))
            self.assertIn('copy',f.output())
            self.assertIn('-copyinkf:a',f.output())
            self.assertNotIn('aac',f.output())
            self.assertIn('drop_pkts_on_overflow=1',f.output()[-1])
            with patch('akealens.live_source.PUBLISH_SLOTS',4):
                with self.assertRaises(OSError):
                    RecorderFeed.reserve(replace(ctx,name='no-slot'))

    def test_generation_and_credentials(self):
        from dataclasses import replace
        ctx = CameraContext(name='fixture',host='127.0.0.1',password='sensitive')
        older, newer = RecorderFeed(10), RecorderFeed(11)
        older.publish(ctx)
        newer.publish(ctx)
        self.addCleanup(newer.retire,ctx)
        older.retire(ctx)
        self.assertEqual(resolve(ctx,'HD'),newer.source())
        self.assertNotIn('sensitive',resolve(ctx,'HD'))
        self.assertIn('/stream2',resolve(ctx,'SD'))
        self.assertNotEqual(resolve(replace(ctx,password='changed'),'HD'),newer.source())
        from akealens_recorder import pump_stderr
        errors = {}
        pump_stderr(ctx,SimpleNamespace(stderr=['[tcp @ x] Connection to tcp://127.0.0.1:8554?timeout=0 failed: Connection refused']),errors,feed=newer)
        self.assertFalse(errors)
        self.assertEqual(diagnostics(ctx.name)['connect_errors'],1)
        self.assertEqual(resolve(ctx,'HD'),newer.source())
        newer.observe('FIFO queue full')
        newer.observe('Slave muxer #1 failed')
        self.assertIn('/stream1',resolve(ctx,'HD'))
        report=diagnostics(ctx.name)
        self.assertEqual((report['queue_warnings'],report['writer_errors']),(1,1))
        self.assertNotIn('sensitive',str(report))
        newer.retire(ctx)
        self.assertIn('/stream1',resolve(ctx,'HD'))

    def test_publish_only_encoded_input(self):
        from akealens_recorder import can_publish_copy
        ctx=SimpleNamespace(rtsp_url=lambda:'rtsp://127.0.0.1/camera')
        command=ffmpeg_cmd(ctx,Path('/tmp'),3)
        self.assertTrue(can_publish_copy(command))
        command[command.index('-c:v')+1]='libx264'
        self.assertFalse(can_publish_copy(command))
        self.assertFalse(can_publish_copy(['-c:a','copy','-c:v']))

    def test_unchanged_recordings_under_fifo_faults(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            src,_=recording_segments(root,duration=18,audio=True,numbered=True)
            ctx=SimpleNamespace(rtsp_url=lambda:str(src))
            def record(case,extra):
                target=root/case
                target.mkdir()
                args=ffmpeg_cmd(ctx,target,3,str(target/'%02d.mp4'))
                args=['ffmpeg','-v','warning','-nostdin','-i',str(src)]+args[args.index('-c:v'):]
                for opt in ('-strftime','-segment_atclocktime'):
                    args[args.index(opt)+1]='0'
                result=subprocess.run(args+extra,timeout=22,capture_output=True,check=True)
                segments=sorted(target.glob('*.mp4'))
                self.assertGreaterEqual(len(segments),5)
                return [path.read_bytes() for path in segments],result.stderr
            baseline,_=record('base',[])
            output=RecorderFeed(12).output()
            self.assertEqual(record('no-reader',output)[0],baseline)
            # Inject local sinks into the same tee and FIFO, independent of RTSP.
            mux=output[-1].split('fifo_format=')[0]+'fifo_format=mpegts:queue_size='+output[-1].split('queue_size=')[1]
            mux=mux.split('attempt_recovery=')[0].rstrip(':')+']'
            broken=output[:-1]+[mux+'/dev/full']
            actual,errors=record('io-failure',broken)
            self.assertIn(b'No space left',errors)
            self.assertEqual(actual,baseline)
            # Slow FIFO sink and a single queued packet force live shedding.
            small=output[:-1]+[mux.replace('queue_size=128','queue_size=1')+
                               'udp://127.0.0.1:33612?pkt_size=1316&bitrate=1000000&burst_bits=1316']
            actual,errors=record('overflow',small)
            self.assertIn(b'queue full',errors.lower())
            self.assertEqual(actual,baseline)
