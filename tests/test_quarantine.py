"""Regression tests for non-destructive defaults and quarantine cleanup."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
from akealens.quarantine import prune_quarantine, quarantine_usage


class QuarantineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / "buffer" / "quarantine"
        self.root.mkdir(parents=True)
        self.journal = self.work / "motion-journal.json"
        self.journal.write_text(json.dumps({"pending": [], "active": None}))

    def event(self, stamp, completed=True):
        folder = self.root / str(stamp * 1_000_000)
        folder.mkdir()
        (folder / "video.mp4").write_bytes(b"x" * 100)
        if completed:
            marker = folder / "event.json"
            marker.write_text("{}")
            os.utime(marker, (stamp, stamp))
        return folder

    def test_default_retains_and_counts(self):
        self.event(1)
        self.event(2, completed=False)
        self.assertEqual(quarantine_usage(self.work), (2, 202))
        self.assertEqual(prune_quarantine(self.work, 200_000), 0)

    def test_expiry_preserves_pending_and_incomplete(self):
        expired = self.event(1)
        pending = self.event(2)
        incomplete = self.event(3, completed=False)
        recent = self.event(190_000)
        self.journal.write_text(json.dumps({"pending": [{"start": 2}], "active": None}))
        self.assertEqual(prune_quarantine(self.work, 200_000, keep_days=1), 1)
        self.assertFalse(expired.exists())
        self.assertTrue(pending.exists())
        self.assertTrue(incomplete.exists())
        self.assertTrue(recent.exists())

    def test_quota_removes_oldest_completed_only(self):
        old = self.event(1)
        new = self.event(2)
        self.assertEqual(prune_quarantine(self.work, 10, quota_gb=150 / 1024**3), 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_expiry_respects_journal_filename_slot(self):
        first = self.event(2)
        second = self.event(3).rename(self.root / "2000001")
        self.journal.write_text(json.dumps({"pending": [{"start": 2, "slot": 1}], "active": None}))
        self.assertEqual(prune_quarantine(self.work, 200_000, keep_days=1), 1)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())

    def test_invalid_journal_is_non_destructive(self):
        old = self.event(1)
        self.journal.write_text("not JSON")
        self.assertEqual(prune_quarantine(self.work, 200_000, keep_days=1), 0)
        self.assertTrue(old.exists())

    def test_symlink_not_followed(self):
        outside = self.work / "outside"
        outside.mkdir()
        (outside / "video.mp4").write_bytes(b"secret")
        (self.root / "123").symlink_to(outside, target_is_directory=True)
        self.assertEqual(quarantine_usage(self.work), (0, 0))
        self.assertEqual(prune_quarantine(self.work, 200_000, keep_days=1), 0)
        self.assertTrue((outside / "video.mp4").exists())


if __name__ == "__main__":
    unittest.main()
