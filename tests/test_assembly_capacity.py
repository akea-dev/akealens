import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(SOURCE))
from akealens.capacity_worker import PublicationProgress
from akealens_motion import controller
from camera_context import CameraContext
from recorder import finalization
from recording_activity import RecordingActivity


class AssemblyCapacity(unittest.TestCase):
    def test_capacity_child_competes_with_the_real_process_and_releases_on_exit(self):
        with tempfile.TemporaryDirectory() as root, patch('os.sched_getaffinity', return_value=range(4)):
            code = """
from recorder import finalization
import os, sys
os.sched_getaffinity = lambda _: range(4)
try:
    with finalization.slot(sys.argv[1]):
        os._exit(0)
except finalization.Busy:
    sys.exit(2)
"""
            def child():
                return subprocess.run([sys.executable, '-c', code, root], timeout=5,
                                      env=dict(os.environ, PYTHONPATH=str(SOURCE))).returncode
            with finalization.slot(root):
                self.assertEqual(child(), 0)
                with finalization.slot(root):
                    self.assertEqual(child(), 2)
                self.assertEqual(child(), 0)

    def test_saturated_controller_retains_journal_without_spending_retry(self):
        with tempfile.TemporaryDirectory() as root, patch('os.sched_getaffinity', return_value=range(2)):
            ctx = CameraContext('one', 'camera.invalid', data_dir=Path(root), finalization_dir=root)
            ctx.ensure_dirs()
            start = time.time() - 60
            journal = ctx.data_dir / 'motion-journal.json'
            journal.write_text(json.dumps(dict(pending=[dict(start=start, end=start+3)])))
            stop = threading.Event()

            class Tick:
                def get(self, timeout):
                    stop.set()
                    raise queue.Empty

            with patch('akealens_motion._save_clip', return_value=True) as saved:
                with finalization.slot(root):
                    controller(ctx, Tick(), stop)
                saved.assert_not_called()
                first = json.loads(journal.read_text())
                self.assertEqual(first['pending'][0]['start'], start)
                self.assertNotIn('retries', first)
                stop.clear()
                controller(ctx, Tick(), stop)
                saved.assert_called_once()
                self.assertEqual(json.loads(journal.read_text())['pending'], [])

    def test_open_tail_excluded_and_overdue_work_cannot_pass_by_draining_late(self):
        activity = RecordingActivity('one')
        camera = SimpleNamespace(worker=SimpleNamespace(ctx=SimpleNamespace(recording_activity=activity)))
        progress = PublicationProgress([camera], 10)
        activity.track('current', 100, 200, 'recording', 100)
        activity.track('closed', 0, 100, 'assembling', 110)
        progress.sample(112)
        self.assertEqual(progress.pending, 1)
        self.assertEqual(progress.limits(), ['archive_backlog'])
        activity.phase('closed', 'acknowledged', 122)
        progress.sample(136)
        activity.phase('closed', 'indexed', 137)
        progress.sample(138)
        self.assertEqual(progress.summary(), dict(peak=1, pending=0, max_seconds=36, limit=35))
        self.assertEqual(progress.limits(), ['archive_delay'])
