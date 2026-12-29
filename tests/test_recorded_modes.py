"""End-to-end playback with historical modes across a signed Federation link."""

from datetime import datetime
import shutil
import subprocess
import time
import unittest

import test_admin_overview as overview
import test_federation_sites as sites
from timeline_metadata import write_metadata


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class RecordedModes(unittest.TestCase):
    def test_previous_modes_survive_policy_change_and_drive_remote_playback(self):
        from playwright.sync_api import expect

        fx = sites.FederationTest()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.fed.db.set_camera_status(1, enabled=0, status="offline")
        fx.fed.db.save_preferences(fx.admin, language="en")
        peer = fx.pair(("archive",))
        start = datetime.fromisoformat(fx.day + "T10:00:00").timestamp()
        source = fx.tmp / "input.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=2",
                        "-t", "60", "-c:v", "libx264", "-g", "6", "-threads", "1", "-preset",
                        "ultrafast", "-movflags", "+faststart", str(source)], check=True)
        for minute, mode in enumerate(("continuous", "motion", "person", None)):
            path = fx.clip.with_name(f"Tapo {fx.day} event 10-{minute:02}-00.mp4")
            at = start + minute * 60
            meta = dict(version=1, start=at, motion=at, requested_end=at+60)
            if mode == "continuous":
                meta.update(continuous=True, detections=[[at+3, at+7, "motion"], [at+42, at+42.1, "person"],
                                                          [at+44, at+45, "person"], [at+49, at+60, "person"]])
            elif mode == "motion":
                meta.update(recording_mode=mode, detections=[[at, at+11, "person"], [at+45, at+50, "person"]])
            elif mode:
                meta.update(recording_mode=mode)
            write_metadata(path, meta)
            shutil.copyfile(source, path)

        def archive():
            return fx.issuer.get("/api/timeline/1?day=" + fx.day).json

        for _ in range(60):
            original = archive()
            if len(original["events"]) == 4:
                break
            time.sleep(.15)
        self.assertEqual(len(original["events"]), 4)
        expected = [[start+3, start+7, "motion"], [start+42, start+71, "person"],
                    [start+105, start+110, "person"]]
        self.assertEqual(original["detections"], expected)
        for current in ("IsPeople", "Continuous", "IsMotion"):
            fx.remote.state["settings"].save({"motion_events": current})
            self.assertEqual(archive()["detections"], expected)
            self.assertEqual(fx.viewer.get(fx.timeline).json["detections"], expected)
        self.app, self.admin = fx.base, fx.client
        page, origin = overview.AdminOverview.camera_browser(self)
        page.set_viewport_size(dict(width=768, height=900))
        page.goto(origin)
        page.locator("#nvr-camera").select_option(peer["site"] + ".1")
        expect(page.locator("#nvr-date-title")).to_contain_text(original["timezone"])
        page.locator("#nvr-date").fill(fx.day)
        expect(page.locator("#nvr-count")).to_have_text("7")
        expect(page.locator("#nvr-detection-link-count")).to_have_text("3")
        expect(page.locator("#nvr-events [data-event-id]")).to_have_count(4)
        expect(page.locator("#nvr-events .motion")).to_have_count(1)
        people = page.locator("#nvr-events .person")
        expect(people).to_have_count(2)
        expect(people.last).to_contain_text("29")
        page.locator("#nvr-detection-link").click()
        page.locator("#nvr-show-motion").uncheck()
        expect(page.locator("#nvr-detection-count")).to_have_text("2 / 3")
        expect(page.locator("#nvr-count")).to_have_text("2")
        if not page.evaluate("""document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"')"""):
            self.skipTest("Chromium has no H.264 decoder")
        people.first.press("Enter")
        page.wait_for_function("""() => {
          const v = document.getElementById('nvr-video');
          return v.currentSrc.includes('10-01-00.mp4') && v.videoWidth === 96 &&
            !v.seeking && v.currentTime >= 45 && v.currentTime < 49 && !v.paused;
        }""")
        # Hiding the second clip at the source removes both the later person
        # group and the tail of the group starting on continuous footage.
        headers = {"X-CSRF-Token": "test"}
        for method in ("delete", "restore"):
            target = archive()["events"][1]
            url = target["action_url"]
            identity = dict(identity=target["identity"])
            scope = fx.issuer.post(url, json=dict(identity, action="scope"), headers=headers)
            self.assertEqual(scope.status_code, 200)
            command = dict(identity, action=method, confirm=True, scope_token=scope.json["token"])
            self.assertTrue(fx.issuer.post(url, json=command, headers=headers).json["ok"])
            visible = fx.viewer.get(fx.timeline).json
            if method == "delete":
                self.assertEqual(len(visible["events"]), 3)
                self.assertEqual(visible["detections"], [expected[0], [start+42, start+60, "person"]])
            else:
                self.assertEqual(visible["detections"], expected)
        fx.fed.db.save_role("user", "user", {peer["site"] + ".1": []})
        self.assertEqual(fx.viewer.get(fx.timeline).status_code, 403)
