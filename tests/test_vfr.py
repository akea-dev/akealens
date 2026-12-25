"""Deterministic wall-time reference alongside the live tests/rtsp/vfr.py experiment."""

from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "source"))
import test_recording_integrity as audit
from akealens.integrity import measure, validated_ranges
from akealens.integrity_alerts import significant
from akealens_motion import Event, save_clip, save_pending, segments
from coverage_map import groups, TICK
from mp4_coverage import segment_profile
from recording_buffer import MemoryBudget, SegmentSpool
from segment_clock import SegmentClock
from timeline_metadata import read_metadata


def mux(root, fault=""):
    # 50 Hz reference grid, keep every second or third frame. 7 s is inside a GOP.
    select = r"select=if(mod(floor(t/30)\,2)\,not(mod(n\,3))\,not(mod(n\,2)))"
    if fault == "loss":
        select += r"*not(between(n\,350\,449))"
    if fault == "delay":
        select += r",settb=1/90000,setpts=if(between(PTS\,630000\,809999)\,810000+(PTS-810000)/100\,PTS)"
    source = "testsrc2=size=96x64:rate=50:duration=150"
    if not fault:
        source = "testsrc2=size=96x64:rate=25:duration=130"
        select = (
            r"settb=1/90000,setpts=5400000*floor(N/1250)+"
            r"min(mod(N\,1250)\,750)*3600+max(mod(N\,1250)-750\,0)*5400"
        )
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        source,
        "-vf",
        select,
        "-fps_mode",
        "passthrough",
        "-enc_time_base",
        "1:90000",
        "-threads",
        "1",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-bf",
        "0",
        "-g",
        "250",
        "-sc_threshold",
        "0",
        "-force_key_frames",
        "expr:gte(t,n_forced*5)",
        "-f",
        "segment",
        "-segment_time",
        "5",
        "-reset_timestamps",
        "1",
        "-segment_format_options",
        "movflags=+frag_keyframe+empty_moov+default_base_moof",
        "-segment_list_type",
        "csv",
        "-segment_list",
        "pipe:1",
        str(root / "%02d.mp4"),
    ]
    return [
        line.split(",") for line in subprocess.check_output(cmd, text=True).splitlines()
    ]


def pts(path):
    data = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v",
            "-show_entries",
            "packet=pts_time",
            "-of",
            "json",
            path,
        ]
    )
    return [float(p["pts_time"]) for p in json.loads(data)["packets"]]


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg"
)
class VariableRate(unittest.TestCase):
    def test_long_sample_does_not_establish_absence(self):
        for fault, count in [("delay", 125), ("loss", 75)]:
            with self.subTest(fault=fault), TemporaryDirectory() as tmp:
                root = Path(tmp)
                name, _, _ = mux(root, fault)[1]
                profile = segment_profile(root / name)
                self.assertEqual(profile.samples, count)
                self.assertGreater(profile.longest, 1.9)
                self.assertEqual(len(profile.intervals), 1)
                self.assertAlmostEqual(profile.duration, 5, delta=0.041)

    def test_archive_and_motion(self):
        fixture = audit.IntegrityTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        first = int(fixture.now + 10)
        cid, other = fixture.cameras
        ctx = replace(fixture.ctx(cid), pre=5, post=25, segment=5)
        ctx = replace(
            ctx,
            audit_detection=lambda at, items: fixture.monitor.observe(
                cid, ctx, at, items
            ),
        )
        ram = Path(self.enterContext(TemporaryDirectory()))
        settings = SimpleNamespace(ram_buffer_enabled=True, ram_buffer_mib=8)
        budget = MemoryBudget(
            settings, ram, lambda _: True, memory=lambda: (2**30, 2**30)
        )
        spool = SegmentSpool(ctx, budget)
        self.addCleanup(spool.close)
        ctx = replace(ctx, segment_spool=spool)
        clock = SegmentClock(spool, first, True)
        for file, left, right in mux(ctx.data_dir):
            name = datetime.fromtimestamp(first + float(left), timezone.utc).strftime(
                "%Y%m%d_%H%M%SZ.mp4"
            )
            clock.entry(f"{name},{left},{right}")
            spool.receive(name, [(ctx.data_dir / file).read_bytes()])
        self.assertEqual(len(segments(ctx)), 30)
        spool.persist([path for _, path in segments(ctx)])
        # Pre-roll straddles 30, post-roll straddles 60. Long active episode spans 90 and 120.
        for offset, state in [
            (31, True),
            (35, False),
            (61, True),
            (61.2, False),
            (89, True),
            (90, True),
            (110, True),
            (119.96, True),
            (120, True),
            (120.04, False),
        ]:
            fixture.emit(ctx, first + offset, "IsMotion", state)
        fixture.emit(fixture.ctx(other), first + 30, "IsPeople", True)
        self.assertTrue(save_clip(ctx, Event(first + 5, first + 150)))
        self.assertTrue(save_pending(ctx))
        (clip,) = ctx.storage.root.glob("*/*.mp4")
        meta = read_metadata(clip)
        stamps = pts(clip)
        expected = [
            t / 1000
            for start in range(0, 150000, 30000)
            for t in range(start, start + 30000, 60 if start % 60000 else 40)
        ]
        self.assertEqual(len(stamps), len(expected))
        from test_join_evidence import frames
        source_frames = [frame for path in sorted(ctx.data_dir.glob('[0-9][0-9].mp4'))
                         for frame in frames(path)]
        self.assertEqual(frames(clip), source_frames)
        drift = max(abs(x - y) for x, y in zip(stamps, expected))
        ranges = validated_ranges(meta, 150)
        gaps = measure(first, first + 150, ranges, TICK)[1]
        self.assertFalse(significant(gaps))
        # Absolute PTS must stay on the reference grid across all file joins.
        self.assertLess(drift, TICK)
        self.assertEqual(gaps, [])
        self.assertEqual(len(groups(meta, 150)), 1)
        boundaries = [
            i
            for i, t in enumerate(expected)
            if i == 0 or int(t / 5) != int(expected[i - 1] / 5)
        ]
        self.assertEqual(len(boundaries), 30)
        for i, j in zip(boundaries, boundaries[1:] + [len(expected)]):
            self.assertLess(
                max(
                    abs((stamps[k] - stamps[i]) - (expected[k] - expected[i]))
                    for k in range(i, j)
                ),
                TICK,
            )
        self.assertAlmostEqual(
            drift, sum(b - a for a, b in gaps if b < first + 150), delta=TICK
        )
        self.assertTrue(all(b - a <= 0.041 for a, b in gaps))
        self.assertEqual(
            len(groups(meta, 150)), 1 + sum(b < first + 150 for a, b in gaps)
        )
        fixture.now = first + 500
        fixture.monitor.reconcile()
        report = fixture.monitor.report(cid, 1, 0, True, overview=True)
        self.assertFalse(report["cards"], str(report["cards"])[:400])
        self.assertFalse(
            fixture.db._all("SELECT id FROM detection_windows WHERE camera=?", (other,))
        )
        windows = fixture.db._all(
            "SELECT start,end FROM detection_windows WHERE camera=? ORDER BY id", (cid,)
        )
        self.assertGreaterEqual(len(windows), 3)
        self.assertEqual(windows[0]["start"], first + 26)
        self.assertAlmostEqual(windows[-1]["end"], first + 145.04)
        print(
            "VFR frames, max drift, groups, gaps:",
            len(stamps),
            drift,
            len(groups(meta, 150)),
            [round(b - a, 4) for a, b in gaps],
        )
