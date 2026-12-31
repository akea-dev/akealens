"""Real stream copies, failure reporting and the worker's shutdown handle."""
import json
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens_motion import controller, join
from camera_context import CameraContext
from recorder.assembly import run_assembly
from recording_stop import Drain


def frames(path):
    rows = subprocess.check_output(['ffmpeg', '-nostdin', '-v', 'error', '-i', path,
                                    '-map', '0:v', '-f', 'framemd5', '-'], timeout=15)
    return [row.split(b',')[-1] for row in rows.splitlines() if not row.startswith(b'#')]


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
class ClipAssembly(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_resolved_segment_names_and_cleanup(self):
        for suffix in ('.mp4', '.mov'):
            source = self.root / ('source' + suffix)
            args = ['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=96x64:r=12:d=2']
            if suffix == '.mov':
                args += ['-f', 'lavfi', '-i', 'sine=sample_rate=8000:duration=2', '-c:a', 'pcm_alaw']
            subprocess.run([*args, '-c:v', 'libx264', '-bf', '0', '-g', '12',
                            '-movflags', '+frag_keyframe+empty_moov+default_base_moof', source],
                           check=True, timeout=15)
            expected = frames(source)
            self.assertEqual(len(expected), 24)
            for name in ('plain', 'two words', "two 'cameras' here"):
                folder = self.root / (name + suffix)
                folder.mkdir()
                alias = self.root / f'alias{len(name)}{suffix}'
                alias.symlink_to(folder, target_is_directory=True)
                paths = [alias / ('20261231_00000%dZ' % i + suffix) for i in (0, 2)]
                for path in paths:
                    shutil.copyfile(source, path)
                for drain in (None, Drain()):
                    with self.subTest(name=name, suffix=suffix, worker=bool(drain)):
                        out = folder / ('clip' + suffix)
                        join(paths, out, drain)
                        self.assertEqual(frames(out), expected * 2)
                        out.unlink()
                        self.assertFalse(list(folder.glob('*.txt')))
                        self.assertFalse(list(folder.glob('*.part')))
                        if drain:
                            self.assertIsNone(drain.assembly)

    def test_invalid_concat_lines(self):
        for newline in ('\r', '\n'):
            with self.subTest(newline=newline), self.assertRaisesRegex(ValueError, 'line break'):
                join([self.root / f'line{newline}break.mp4'], self.root / 'clip.mp4')
        self.assertFalse(list(self.root.iterdir()))

    def test_unreadable_input_is_actionable_and_private(self):
        for drain in (None, Drain()):
            with self.subTest(worker=bool(drain)):
                with self.assertRaisesRegex(subprocess.CalledProcessError, 'input open') as caught:
                    join([self.root / 'sensitive.mp4'], self.root / 'clip.mp4', drain)
                self.assertNotIn(str(self.root), str(caught.exception))
                self.assertNotEqual(caught.exception.returncode, 0)
                self.assertIsNone(caught.exception.stderr)
                self.assertFalse(list(self.root.iterdir()))
                if drain:
                    self.assertIsNone(drain.assembly)

    def test_worker_retry_keeps_input_without_logging_the_command(self):
        ctx = CameraContext('camera', 'localhost', data_dir=self.root / "camera's clips",
                            drain=Drain(), segment=2, pre=0)
        ctx.ensure_dirs()
        path = ctx.buffer_dir / '19700101_000140Z.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=s=96x64:r=12:d=2', '-c:v', 'libx264', '-bf', '0',
                        '-movflags', '+frag_keyframe+empty_moov+default_base_moof', path],
                       check=True, timeout=15)
        expected = frames(path)
        journal = ctx.data_dir / 'motion-journal.json'
        journal.write_text(json.dumps({'pending': [{'start': 100, 'end': 102}]}))
        report = Mock()

        def once(now):
            stop = threading.Event()

            def tick(timeout):
                stop.set()
                raise queue.Empty

            with patch('akealens_motion.time.time', return_value=now):
                controller(ctx, Mock(get=tick, empty=lambda: True), stop, report)

        def missing_manifest(cmd, drain):
            cmd[cmd.index('-i') + 1] += '.missing'
            run_assembly(cmd, drain)

        with patch('akealens_motion.run_assembly', side_effect=missing_manifest), \
                self.assertLogs('akealens', level='ERROR') as logs:
            once(300)
        for messages in (str(report.call_args_list), str(logs.output)):
            self.assertIn('input open', messages)
            self.assertIn('exit status', messages)
            self.assertNotIn(str(self.root), messages)
            self.assertNotIn('-nostdin', messages)
        self.assertTrue(path.is_file())
        self.assertEqual(len(json.loads(journal.read_text())['pending']), 1)
        self.assertFalse(list(ctx.events_dir.rglob('*.txt')))
        self.assertFalse(list(ctx.events_dir.rglob('*.part')))
        once(340)
        self.assertFalse(json.loads(journal.read_text())['pending'])
        [clip] = ctx.events_dir.rglob('*.mp4')
        self.assertEqual(frames(clip), expected)


class Diagnostics(unittest.TestCase):
    def test_large_unterminated_error(self):
        script = ("import sys;sys.stderr.write('x'*8000000+' private://secret No space left');"
                  "sys.exit(23)")
        for drain in (None, Drain()):
            with self.assertRaisesRegex(subprocess.CalledProcessError, 'storage full') as caught:
                run_assembly([sys.executable, '-c', script], drain, timeout=10)
            self.assertEqual(caught.exception.returncode, 23)
            self.assertLess(len(str(caught.exception)), 100)
            self.assertNotIn('secret', str(caught.exception))
            self.assertIsNone(caught.exception.stderr)

    def test_stalled_process_is_killed_and_reaped(self):
        for script in ('', 'import os;os.close(2);'):
            drain = Drain()
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                run_assembly([sys.executable, '-c', script + 'import time;time.sleep(10)', 'secret'],
                             drain, timeout=.2)
            self.assertNotIn('secret', str(caught.exception))
            self.assertIsNone(drain.assembly)

    def test_stop_can_terminate_the_running_process(self):
        drain = Drain()

        def stop(proc, timeout):
            self.assertIs(proc, drain.assembly)
            proc.kill()
            return wait(proc, timeout)

        from recorder.assembly import _wait as wait
        with patch('recorder.assembly._wait', side_effect=stop), \
                self.assertRaisesRegex(subprocess.CalledProcessError, 'terminated'):
            run_assembly([sys.executable, '-c', 'import time;time.sleep(10)'], drain)
        self.assertIsNone(drain.assembly)
