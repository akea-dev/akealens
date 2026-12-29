"""HLS copy-by-default, explicit overrides and the independent FFmpeg fallback."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.config import Settings
from akealens.runtime_settings import RuntimeSettings
from akealens.live import ffmpeg_command
from camera_context import CameraContext


class LiveVideoCopyTests(unittest.TestCase):
    def test_parallel_cameras_reserve_capacity_and_release_independently(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import Mock
        from akealens.live import LiveManager
        with tempfile.TemporaryDirectory() as folder:
            entered, release = threading.Event(), threading.Event()
            def spawn(*args, **kwargs):
                if not entered.is_set():
                    entered.set()
                    assert release.wait(5)
                return Mock(poll=lambda:None)

            popen = Mock(side_effect=spawn)
            limit = Mock(return_value=2)
            manager = LiveManager(Path(folder),popen,limit=limit)
            ctx = CameraContext(name='test',host='192.168.1.42',stream='stream2')
            self.addCleanup(manager.close)
            with ThreadPoolExecutor(max_workers=4) as pool:
                first = pool.submit(manager.start,1,ctx)
                self.assertTrue(entered.wait(3))
                try:
                    same = pool.submit(manager.start,1,ctx)
                    second = pool.submit(manager.start,2,ctx).result(timeout=3)
                    self.assertTrue(second)
                    self.assertIsNone(manager.start(3,ctx))
                finally:
                    release.set()
                self.assertEqual(first.result(),same.result())
                self.assertEqual(popen.call_count,2)
                self.assertNotEqual(first.result(),second)
                self.assertEqual(manager.get(2,first.result(),'index.m3u8')[1],410)
                two = manager.stream_for(2)
                (two.directory/'index.m3u8').write_bytes(b'#EXTM3U')
                limit.return_value=1
                self.assertEqual(manager.start(2,ctx),second)
                one = manager.stream_for(1)
                entered.clear()
                release.clear()
                def wait(timeout):
                    entered.set()
                    assert release.wait(5)
                one.process.wait.side_effect=wait
                stopping = pool.submit(manager.invalidate,[1])
                self.assertTrue(entered.wait(3))
                try:
                    self.assertEqual(pool.submit(manager.get,2,second,'index.m3u8').result(3),(b'#EXTM3U',200))
                    limit.return_value=2
                    self.assertIsNone(manager.start(3,ctx))
                finally:
                    release.set()
                stopping.result()
                self.assertTrue(manager.start(3,ctx))
                manager.close()
                self.assertFalse(two.directory.exists())
                self.assertIsNone(manager.stream_for(3))
                with self.assertRaises(RuntimeError):
                    manager.start(1,ctx)

    def test_failed_start_releases_capacity(self):
        from unittest.mock import Mock
        from akealens.live import LiveManager
        with tempfile.TemporaryDirectory() as folder:
            popen = Mock(side_effect=[OSError('spawn failed'),Mock(poll=lambda:None)])
            manager = LiveManager(Path(folder),popen)
            self.addCleanup(manager.close)
            ctx = CameraContext(name='test',host='192.168.1.42',stream='stream2')
            with patch('akealens.live.shutil.disk_usage',return_value=Mock(free=0)):
                with self.assertRaises(OSError):
                    manager.start(1,ctx)
            with self.assertRaises(OSError):
                manager.start(1,ctx)
            self.assertTrue(manager.start(2,ctx))

    def test_shared_idle_timeout_and_stale_playlist(self):
        from akealens.live import LiveManager, IDLE, STARTUP
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            clock = Mock(return_value=0)
            popen = Mock()
            popen.return_value.poll.return_value = None
            manager = LiveManager(Path(folder),popen,clock)
            self.addCleanup(manager.close)
            ctx = CameraContext(name='test',host='192.168.1.42',stream='stream2',live_video_copy=True)
            token = manager.start(1,ctx)
            playlist = manager.stream_for(1).directory/'index.m3u8'
            playlist.write_bytes(b'#EXTM3U')
            clock.return_value = IDLE-1
            self.assertEqual(manager.get(1,token,playlist.name)[1],200)
            clock.return_value = IDLE+1
            self.assertEqual(manager.start(1,ctx),token)
            popen.assert_called_once()
            clock.return_value += IDLE+1
            self.assertEqual(manager.get(1,token,playlist.name)[1],410)
            self.assertFalse(playlist.exists())
            manager.start(1,ctx)
            clock.return_value += STARTUP+1
            manager._reap()
            self.assertIsNone(manager.stream_for(1))
            token = manager.start(1,ctx)
            playlist = manager.stream_for(1).directory/'index.m3u8'
            playlist.write_bytes(b'#EXTM3U')
            os.utime(playlist,(1,1))
            self.assertEqual(manager.get(1,token,playlist.name)[1],410)

    def test_profile_persistence_and_active_stream(self):
        from unittest.mock import Mock
        from akealens.live import LiveManager
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = RuntimeSettings(Settings(data_dir=root),{})
            self.assertEqual(settings.hls_profile,'HD')
            with self.assertRaises(ValueError):
                settings.save({'hls_profile':'stream3'})
            settings.save({'hls_profile':'SD'})
            self.assertEqual(RuntimeSettings(settings.base,{}).hls_profile,'SD')
            popen = Mock()
            popen.return_value.poll.return_value = None
            manager = LiveManager(root,popen)
            self.addCleanup(manager.close)
            ctx = CameraContext(name='test',host='192.168.1.42',stream='stream1')
            gateway = Mock(enabled=True, lock=__import__('threading').RLock())
            gateway.proc.poll.return_value = None
            gateway.source.side_effect = lambda ctx, cid, quality: f'camera_{cid}_{quality}'
            token = manager.start(1,ctx,settings.hls_profile,gateway=gateway)
            self.assertIn('rtsp://127.0.0.1:8554/camera_1_sd',popen.call_args.args[0])
            hd = manager.start(1,ctx,'HD',gateway=gateway)
            self.assertNotEqual(hd,token)
            self.assertIn('rtsp://127.0.0.1:8554/camera_1_hd',popen.call_args.args[0])
            self.assertEqual(manager.stream_for(1,token).profile,'SD')
            self.assertEqual(manager.stream_for(1,hd).profile,'HD')
            gateway.proc.poll.return_value = 1
            gateway.source.side_effect = RuntimeError()
            emergency = manager.start(1,ctx,'HD',gateway=gateway)
            self.assertIn('/stream2',' '.join(popen.call_args.args[0]))
            self.assertEqual(manager.stream_for(1,emergency).route,'emergency')
            self.assertEqual(manager.get(1,hd,'index.m3u8')[1],410)
            manager.invalidate([1])
            self.assertFalse(manager.keys())

    def test_hd_registration_timeout_prefers_ready_shared_sd(self):
        import threading
        from unittest.mock import Mock
        from akealens.live import LiveManager
        ctx = CameraContext(name='test', host='192.0.2.20', stream='stream1')
        for outcome in ('current', 'new_profile', 'missing', 'stale', 'startup', 'old_gateway',
                        'different_camera', 'new_credentials'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as d:
                popen = Mock(side_effect=lambda *a, **kw: Mock(poll=lambda: None))
                manager = LiveManager(Path(d), popen=popen)
                gateway = Mock(enabled=True, lock=threading.RLock())
                gateway.proc.poll.return_value = None
                gateway.source.return_value = 'camera_1_sd'
                try:
                    if outcome != 'missing':
                        sd = manager.start(1, ctx, 'SD', gateway=gateway)
                        playlist = manager.stream_for(1, sd).directory / 'index.m3u8'
                        if outcome != 'startup':
                            playlist.write_bytes(b'#EXTM3U\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n')
                        if outcome == 'stale':
                            os.utime(playlist, (1,1))
                        if outcome == 'old_gateway':
                            gateway.proc = Mock(poll=lambda: None)
                    current = ctx
                    if outcome == 'different_camera':
                        current = replace(ctx, host='192.0.2.21')
                    elif outcome == 'new_profile':
                        current = replace(ctx, stream='stream2')
                    elif outcome == 'new_credentials':
                        current = replace(ctx, password='rotated')
                    gateway.source.side_effect = TimeoutError()
                    probe = manager.start(1, current, 'HD', gateway=gateway, shared_only=True)
                    tokens = {manager.start(1, current, 'HD', gateway=gateway) for _ in range(10)}
                    self.assertEqual(len(tokens), 1)
                    token = tokens.pop()
                    if outcome in ('current', 'new_profile'):
                        self.assertEqual((token, probe), (sd, sd))
                        self.assertEqual(popen.call_count, 1)
                    else:
                        self.assertIsNone(probe)
                        self.assertEqual(manager.stream_for(1, token).route, 'emergency')
                        self.assertEqual(popen.call_count, 1 if outcome == 'missing' else 2)
                finally:
                    manager.close()

    def test_sd_recorder_uses_direct_hd_emergency_copy(self):
        from unittest.mock import Mock
        from akealens.live import LiveManager
        with tempfile.TemporaryDirectory() as folder:
            popen = Mock(return_value=Mock(poll=lambda: None))
            manager = LiveManager(Path(folder),popen)
            self.addCleanup(manager.close)
            ctx = CameraContext(name='test',host='192.168.1.42',stream='stream2',live_video_copy=False)
            token = manager.start(1,ctx,'SD')
            self.assertEqual(token,manager.start(1,ctx,'HD'))
            self.assertEqual(manager.stream_for(1,token).profile,'HD')
            command = popen.call_args.args[0]
            self.assertIn('/stream1',command[command.index('-i')+1])
            self.assertEqual(command[command.index('-c:v')+1],'copy')

    def test_default_and_saved_override(self):
        with tempfile.TemporaryDirectory() as d:
            base = Settings(data_dir=Path(d))
            settings = RuntimeSettings(base, {})
            self.assertTrue(settings.defaults['live_video_copy'])
            self.assertTrue(settings.live_video_copy)
            signature = settings.recording_signature()
            settings.save({'live_video_copy': False})
            self.assertEqual(settings.recording_signature(), signature)
            settings = RuntimeSettings(base, {})
            self.assertFalse(settings.live_video_copy)
            settings.reset({'live_video_copy'})
            self.assertTrue(settings.live_video_copy)
            self.assertFalse(RuntimeSettings(base, {'LIVE_VIDEO_COPY': '0'}).live_video_copy)
            self.assertTrue(RuntimeSettings(base, {'LIVE_VIDEO_COPY': '1'}).live_video_copy)

    def test_ffmpeg_copy_default_and_opt_out(self):
        ctx = CameraContext(name='test', host='192.168.1.42', stream='stream2')
        with patch.dict(os.environ, {}, clear=True), patch('akealens.live.has_x264', return_value=True):
            copied = ffmpeg_command(ctx, Path('/tmp/hls'))
            encoded = ffmpeg_command(replace(ctx, live_video_copy=False), Path('/tmp/hls'))
            self.assertEqual(copied[copied.index('-c:v') + 1], 'copy')
            self.assertEqual(encoded[encoded.index('-c:v') + 1], 'libx264')
            self.assertEqual(copied[copied.index('-c:a') + 1], 'aac')
            with patch.dict(os.environ, {'LIVE_VIDEO_COPY': '0'}):
                legacy = ffmpeg_command(ctx, Path('/tmp/hls'))
                self.assertEqual(legacy[legacy.index('-c:v') + 1], 'libx264')
        with patch('akealens.live.has_x264', return_value=False):
            fallback = ffmpeg_command(replace(ctx, live_video_copy=False), Path('/tmp/hls'))
            self.assertEqual(fallback[fallback.index('-c:v') + 1], 'copy')



class LiveChanges(unittest.TestCase):
    def test_hls_change(self):
        from unittest.mock import Mock
        from akealens.live import LiveManager
        with tempfile.TemporaryDirectory() as d:
            spawn = Mock(side_effect=lambda *a, **kw: Mock(poll=lambda: None))
            manager = LiveManager(Path(d), popen=spawn, limit=lambda:1)
            self.addCleanup(manager.close)
            ctx = CameraContext(name='original', host='127.0.0.1', stream='stream2')
            token = manager.start(1, ctx)
            old = manager.stream_for(1)
            self.assertEqual(manager.start(1, replace(ctx, name='rename')), token)
            self.assertIsNone(manager.start(2, ctx))
            new = manager.start(1, replace(ctx, host='127.0.0.2'))
            self.assertNotEqual(token, new)
            self.assertFalse(old.directory.exists())
            old.process.terminate.assert_called_once()
            self.assertEqual(manager.get(1, token, 'index.m3u8')[1], 410)
            self.assertEqual(manager.get(1, token, 'seg-00000001.ts')[1], 410)
            manager.invalidate([2])
            self.assertIsNotNone(manager.stream_for(1))
            manager.invalidate([1])
            self.assertIsNone(manager.stream_for(1))
            self.assertEqual(spawn.call_count, 2)


if __name__ == '__main__':
    unittest.main()
