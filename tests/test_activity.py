"""Browser-level tests for archive activity, including a real long clip."""
import shutil
import subprocess
import unittest
from datetime import datetime

import test_admin_overview as overview
import test_timeline_publication as publication
from akealens_motion import save_pending
from timeline_metadata import write_metadata


class RecordingActivity(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_playable_jump_and_recording_start(self):
        fx = publication.TimelinePublication()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.db.save_preferences(fx.viewer, language="en")
        fx.db.save_role("user", "user", {"local.1": ["archive"]})
        path, _ = fx.pending(fx.contexts[0], 0)
        start = datetime.fromisoformat(fx.day + "T10:00:00").timestamp()
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=2",
                        "-t", "960", "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
                        "-movflags", "+faststart", "-y", str(path)], check=True)
        write_metadata(path, dict(version=1, start=start, motion=start, requested_end=start + 960,
                                  continuous=True, detections=[[start+900, start+910, "motion"],
                                                               [start+904, start+905, "person"]]))
        self.assertTrue(save_pending(fx.contexts[0]))
        self.assertEqual(len(fx.timeline(fx.viewer, 1)["detections"]), 2)
        fx.admin = fx.client(fx.viewer)
        page, origin = overview.AdminOverview.camera_browser(fx)
        page.set_viewport_size(dict(width=1280, height=800))
        page.goto(origin + "/")
        page.wait_for_function("document.querySelector('#nvr-date').value")
        page.locator("#nvr-date").evaluate(
            "(el, day) => {el.value=day;el.dispatchEvent(new Event('change'))}", fx.day)
        page.locator("#nvr-events .person").wait_for()
        self.assertEqual(page.locator("#nvr-events strong").all_text_contents(),
                         ["10:15:04", "10:15:00", "10:00:00"])
        self.assertIn("16 min", page.locator("#nvr-summary").text_content())
        if not page.evaluate("""document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')"""):
            self.skipTest("Chromium has no H.264 decoder")
        page.locator("#nvr-events .person").press("Enter")
        playing = """target => {
          const v=document.getElementById('nvr-video');
          return v.currentTime >= target && v.currentTime < target+4 && !v.paused &&
                 v.readyState >= 2 && v.videoWidth === 96 && !v.seeking;
        }"""
        page.wait_for_function(playing, arg=904)
        page.locator("#nvr-events [data-event-id]").tap()
        page.wait_for_function(playing, arg=0)
        self.assertEqual(page.locator("#nvr-events .selected").count(), 1)

    def test_busy_day_preserves_view_and_focus(self):
        fx = overview.AdminOverview()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        page, origin = fx.camera_browser()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        start = 1796425200
        files = [dict(id=str(i), identity=str(i), start=start + i*300, end=start + (i+1)*300,
                      duration=300, offset=0, continuous=True, url=f"/media/test-{i}.mp4") for i in range(288)]
        detections = [[start + i, start + i + 2, "motion"] for i in range(0, 86000, 60)]
        detections.extend([start + i, start + i + 1, "person"] for i in range(1, 86000, 30))
        detections.sort()
        day = dict(start=start, end=start+86400, day="2026-12-05", today="2026-12-05", timezone="UTC",
                   days=["2026-12-05"], camera=dict(id=1, name="Garden", enabled=False, status="offline"),
                   now=start+86400, events=files, detections=detections, unplaced=[], errors=0, indexing=0)
        page.route("**/api/timeline/**", lambda route: route.fulfill(json=day))
        page.set_viewport_size(dict(width=360, height=800))
        page.goto(origin + "/")
        panel = page.locator("#nvr-events-panel")
        if not panel.evaluate("p => p.open"):
            panel.locator("summary").tap()
        page.wait_for_function("document.querySelectorAll('#nvr-events button').length === 50")
        self.assertEqual(int(page.locator("#nvr-count").inner_text()), len(detections)+len(files))
        summary = page.locator("#nvr-summary").text_content()
        self.assertIn("24 hr", summary)
        page.locator("#nvr-later").tap()
        focus = page.locator("#nvr-events button").nth(23)
        focus.focus()
        before = page.evaluate("""() => {
            const el = document.activeElement;
            el.scrollIntoView({block:'center'});
            return [el.dataset.key, el.parentElement.scrollTop];
        }""")
        self.assertGreater(before[1], 0)
        detections.append([start + 86100, start + 86101, "person"])
        page.locator("#nvr-refresh").evaluate("button => button.click()")
        page.wait_for_function("n => +document.querySelector('#nvr-count').innerText === n",
                               arg=len(detections)+len(files))
        self.assertEqual(before, page.evaluate("""() =>
          [document.activeElement.dataset.key, document.getElementById('nvr-events').scrollTop]"""))
        page.locator("#nvr-activity-view [value=recordings]").tap()
        self.assertEqual(int(page.locator("#nvr-count").inner_text()), len(files))
        self.assertEqual(page.locator("#nvr-events [data-event-id]").count(), 50)
        self.assertEqual(summary, page.locator("#nvr-summary").text_content())
        page.locator("#nvr-activity-view [value=detections]").tap()
        page.locator("#nvr-show-person").tap()
        self.assertEqual(page.locator("#nvr-events button.motion").count(), 50)
        page.reload()
        page.wait_for_function("document.querySelectorAll('#nvr-events button.motion').length === 50")
        self.assertFalse(page.locator("#nvr-show-person").is_checked())
        self.assertEqual(errors, [])

        # A cross-file detection belongs to the part containing its start.
        # The trigger clip may overlap the group. Deleted media, gaps and
        # multiple pending notifications cannot increase playable coverage.
        result = page.evaluate("""() => {
          const first = {id:'a', start:0, end:20, episode:'live', continuous:true};
          const second = {id:'b', start:20, end:40, episode:'live', continuous:true};
          const overlap = {id:'c', start:15, end:30};
          const removed = {id:'d', start:45, end:60, continuous:true, deleted:true};
          const day = {start:0, end:100, events:[first,overlap,second,removed],
            provisional:[{id:'p1', episode:'live', start:30, status:'recording'},
              {id:'p2', episode:'next', start:70}, {id:'p2', episode:'next', start:70}],
            detections:[[19,24,'motion'],[21,26,'person'],[42,43,'motion'],[50,53,'person']]};
          const groups = new Map([['live',[first,second]],['c',[overlap]],['d',[removed]]]);
          const {rows,covered,recordings} = recordingActivity.derive(day, groups);
          return [rows.map(r=>r.key), covered, recordings,
            rows.filter(r=>r.kind).map(r=>r.file.id), rows.at(-1).status];
        }""")
        self.assertEqual(result, [["pending:next", "record:d", "person:21", "motion:19", "record:c",
                                  "record:live"], 40, 2, ["b", "a"], "recording"])
