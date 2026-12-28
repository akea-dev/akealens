"""Real FFmpeg native archive, authenticated compatibility and mixed export checks."""
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens import compatible_playback
from akealens.export_core import ExportError, concat_files, stream_signature
from akealens.export_range import trim
from recording_validation import media_identity
from timeline_metadata import receipt_path
import test_media_downloads


def native(path, duration=3):
    subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=15',
        '-f', 'lavfi', '-i', 'sine=sample_rate=8000', '-t', str(duration), '-c:v', 'libx264',
        '-threads', '1', '-g', '15', '-bf', '0', '-video_track_timescale', '90000', '-c:a', 'pcm_alaw',
        '-movflags', '+frag_keyframe+empty_moov+default_base_moof', str(path)
    ], check=True)


def historical(mov, mp4):
    subprocess.run([
        'ffmpeg', '-v', 'error', '-i', str(mov), '-c:v', 'copy', '-c:a', 'aac',
        '-ar', '16000', '-ac', '1', '-b:a', '64k', '-movflags',
        '+frag_keyframe+empty_moov+default_base_moof', str(mp4)
    ], check=True)


def video_packets(path):
    result = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=data_hash',
        '-show_data_hash', 'sha256', '-of', 'json', str(path)
    ])
    return [p['data_hash'] for p in json.loads(result)['packets']]


ffmpeg = unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')


@ffmpeg
class NativeExports(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.mov = self.root / 'event.mov'
        native(self.mov)
        self.mp4 = self.root / 'historic.mp4'
        historical(self.mov, self.mp4)

    def test_all_native_and_mixed_exports_preserve_every_video_packet(self):
        originals = {p: p.read_bytes() for p in (self.mov, self.mp4)}
        for i, sources in enumerate(([self.mov] * 3, [self.mov, self.mp4, self.mov],
                                     [self.mp4, self.mov, self.mp4])):
            with self.subTest(i=i):
                work = self.root / str(i)
                work.mkdir()
                self.assertEqual(concat_files(sources, work, 0), 3)
                result = work / 'day.mp4'
                self.assertEqual(list(work.iterdir()), [result])
                self.assertEqual([s[1] for s in stream_signature(result)], ['h264', 'aac'])
                self.assertEqual(video_packets(result), sum([video_packets(p) for p in sources], []))
                audio = json.loads(subprocess.check_output([
                    'ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'packet=pts_time',
                    '-of', 'json', str(result)
                ]))
                pts = [float(p['pts_time']) for p in audio['packets']]
                self.assertGreater(min(b - a for a, b in zip(pts, pts[1:])), .05)
                subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(result),
                                '-fps_mode', 'passthrough', '-enc_time_base:v', '1:90000',
                                '-f', 'null', '-'], check=True, capture_output=True)
                for p, content in originals.items():
                    self.assertEqual(p.read_bytes(), content)

    def test_receive_clock_jitter_survives_strict_aac_conversion(self):
        # Simulate two successive PCMA packets arriving a tick apart, as
        # observed on both Tapo feeds. Fixed-size AAC frames need a sample clock.
        from akealens.export_core import compatible_mp4
        jitter = self.root / 'jitter.mov'
        subprocess.run([
            'ffmpeg', '-v', 'error', '-i', str(self.mov), '-c:v', 'copy', '-c:a', 'pcm_alaw',
            '-af', "asetnsamples=n=560:p=0,asetpts='PTS-if(eq(mod(N,2800),560),559,0)'",
            '-movflags', '+frag_keyframe+empty_moov+default_base_moof', str(jitter)
        ], check=True)
        result = self.root / 'client.mp4'
        compatible_mp4(jitter, result, 0, time.monotonic()+15, lambda: None)
        self.assertEqual(video_packets(result), video_packets(jitter))
        for path in (jitter, result):
            audio = json.loads(subprocess.check_output([
                'ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                'packet=dts_time:stream=duration', '-of', 'json', str(path)
            ]))
            ticks = [float(p['dts_time']) for p in audio['packets']]
            gap = min(b-a for a,b in zip(ticks, ticks[1:]))
            if path == jitter:
                self.assertLess(gap, .001)
            else:
                self.assertGreater(gap, .05)
                self.assertAlmostEqual(float(audio['streams'][0]['duration']), 3, delta=.12)

    def test_native_keyframe_trim_and_failed_staging_leave_original_intact(self):
        target = self.root / 'slice.mov'
        target.hardlink_to(self.mov)
        before = self.mov.read_bytes()
        cut = trim(target, 1.1, 1.9, 0, time.monotonic() + 15, lambda: None)
        self.assertIsNotNone(cut)
        self.assertEqual(cut[:2], (1, 2))
        self.assertEqual(video_packets(target), video_packets(self.mov)[15:30])
        work = self.root / 'interrupted'
        work.mkdir()
        with patch('akealens.export_core.compatible_mp4', side_effect=ExportError('cancelled')):
            with self.assertRaisesRegex(ExportError, 'cancelled'):
                concat_files([self.mov, self.mp4], work, 0)
        self.assertEqual(list(work.iterdir()), [])
        self.assertEqual(self.mov.read_bytes(), before)


@ffmpeg
class NativePlayback(unittest.TestCase):
    def setUp(self):
        test_media_downloads.MediaTests.setUp(self)
        self.mov = self.path.with_suffix('.mov')
        native(self.mov)
        self.url = self.media[:-4] + '.mov'
        self.compat = self.url + '?compatible=1'
        self.exports = self.app.extensions['akealens']['exports']
        self.cache = self.exports.playback
        self.enterContext(patch.object(self.exports, 'reserve_bytes', return_value=0))

    def test_mixed_indexed_range_includes_both_clips(self):
        date = '2024-10-01'
        root = self.path.parent.parent / f'Tapo {date}'
        root.mkdir()
        mov = root / f'Tapo {date} event 10-00-00.mov'
        mp4 = root / f'Tapo {date} event 10-00-10.mp4'
        shutil.copyfile(self.mov, mov)
        historical(mov, mp4)
        for _ in range(50):
            timeline = self.client.get(f'/api/timeline/{self.cid}?day={date}')
            if len(timeline.json['events']) == 2:
                break
            time.sleep(.2)
        self.assertEqual({event['title'] for event in timeline.json['events']}, {mov.name, mp4.name})
        start = self.client.post(f'/api/export/{self.cid}',
                                 json={'start': date + 'T09:58:00', 'end': date + 'T10:01:00'},
                                 headers={'X-CSRF-Token': 'test'})
        self.assertEqual(start.status_code, 202)
        for _ in range(50):
            job = self.client.get(start.json['status_url']).json
            if job['status'] != 'running':
                break
            time.sleep(.2)
        self.assertEqual(job['status'], 'ready', job)
        self.assertEqual((job['count'], job['skipped']), (2, 0))
        self.assertAlmostEqual(job['seconds'], 6, delta=.15)
        with self.client.get(job['download']) as result:
            self.assertEqual(result.status_code, 200)
            self.assertIn(b'mp4a', result.data)

    def test_original_compatible_seek_cache_replacement_and_eviction(self):
        original = self.mov.read_bytes()
        with patch.object(compatible_playback, 'compatible_mp4', wraps=compatible_playback.compatible_mp4) as encode:
            with self.client.get(self.url + '?download=1') as direct:
                self.assertEqual(direct.mimetype, 'video/quicktime')
                self.assertEqual(direct.data, original)
                self.assertTrue(direct.headers['Content-Disposition'].startswith('attachment;'))
            with self.client.get(self.media + '?compatible=1') as historical:
                self.assertEqual(historical.data, self.path.read_bytes())
            encode.assert_not_called()
            with self.client.get(self.compat + '&download=1') as output:
                self.assertEqual(output.status_code, 200)
                self.assertEqual(output.mimetype, 'video/mp4')
                self.assertIn(self.path.name, output.headers['Content-Disposition'])
                data = output.data
            cached = next(iter(self.cache.entries.values()))[0]
            self.assertEqual([s[1] for s in stream_signature(cached)], ['h264', 'aac'])
            self.assertEqual(video_packets(cached), video_packets(self.mov))
            with self.client.get(self.compat, headers={'Range': 'bytes=123-500'}) as seek:
                self.assertEqual(seek.status_code, 206)
                self.assertEqual(seek.data, data[123:501])
            with self.client.head(self.compat) as head:
                self.assertEqual(head.content_length, len(data))
            encode.assert_called_once()
            self.assertEqual(self.mov.read_bytes(), original)
            self.mov.rename(self.mov.with_suffix('.old'))
            self.assertEqual(self.client.get(self.compat).status_code, 404)
            native(self.mov, duration=1)
            with self.client.get(self.compat) as changed:
                self.assertNotEqual(changed.data, data)
            self.assertEqual(encode.call_count, 2)
        with patch.object(compatible_playback, 'TTL', 0):
            self.cache.prune()
        self.assertFalse(cached.exists())
        self.assertFalse(self.cache.entries)
        self.assertFalse(self.db._media_access)

    def test_stalled_nas_read_is_cancelled(self):
        from akealens import nas

        def check():
            raise ExportError('cancelled')

        slow = [sys.executable, '-c', 'import sys,time; sys.stdin.read(); time.sleep(15)']
        with patch.object(nas, 'CHILD', slow):
            start = time.monotonic()
            with self.assertRaisesRegex(ExportError, 'cancelled'):
                next(nas.download({}, 'test', 123, 0, 123, check=check))
            self.assertLess(time.monotonic() - start, 5)

    def test_nas_verified_staging_and_pending(self):
        content = self.mov.read_bytes()
        receipt_path(self.mov).write_text(json.dumps({'identity': media_identity(self.mov.stat())}))
        self.mov.unlink()

        def stage(path, dest, reserve, *, check):
            self.assertEqual(path, self.mov)
            check()
            reserve()
            dest.write_bytes(content)

        with patch.object(self.exports.nas, 'stage', side_effect=stage) as stage_call:
            with self.client.get(self.compat) as output:
                self.assertEqual(output.status_code, 200)
                self.assertIn(b'ftyp', output.data[:12])
            stage_call.assert_called_once()
            self.assertFalse(list(self.exports.root.rglob('source.mov')))
        self.pending_path.with_suffix('.mov').write_bytes(content)
        with self.client.get(self.pending[:-4] + '.mov?compatible=1') as output:
            self.assertEqual(output.status_code, 200)
            self.assertEqual(output.mimetype, 'video/mp4')

    def test_reserve_disconnect_concurrency_and_session_revocation(self):
        with patch.object(compatible_playback.shutil, 'disk_usage', return_value=SimpleNamespace(free=1)):
            self.assertEqual(self.client.get(self.compat).status_code, 503)
        env = {'waitress.client_disconnected': lambda: True}
        self.assertEqual(self.client.get(self.compat, environ_overrides=env).status_code, 404)
        with self.cache.requests, self.cache.requests:
            self.assertEqual(self.client.get(self.compat).status_code, 429)
        entered, proceed = threading.Event(), threading.Event()

        def converting(source, output, reserve, deadline, check, **kwargs):
            output.write_bytes(b'partial')
            entered.set()
            self.assertTrue(proceed.wait(5))
            check()

        with patch.object(compatible_playback, 'compatible_mp4', side_effect=converting), ThreadPoolExecutor(1) as pool:
            request = pool.submit(self.client.get, self.compat)
            try:
                self.assertTrue(entered.wait(5))
                self.db.revoke_login_sessions(self.uid)
            finally:
                proceed.set()
            self.assertEqual(request.result(5).status_code, 404)
        self.assertFalse(self.db._media_access)
        self.assertFalse(self.cache.entries)
        self.assertFalse(list(self.exports.root.rglob('compatible.mp4')))
