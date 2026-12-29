"""Delay only the response. A real name POST has already reached the server."""
import unittest

from playwright.sync_api import expect

import test_admin_overview as fixture
from akealens.i18n import CATALOGS


class CameraSaveRace(unittest.TestCase):
    setUp = fixture.AdminOverview.setUp
    camera_browser = fixture.AdminOverview.camera_browser

    def exercise(self, mobile):
        page, origin = self.camera_browser()
        page.set_viewport_size({'width': 360 if mobile else 1280, 'height': 760})
        act = page.tap if mobile else page.click
        writes = []
        page.on('request', lambda r: writes.append(r.url) if r.method == 'POST' else None)
        url = f'{origin}/cameras/{self.cid}'
        page.goto(url + '#connection')
        page.evaluate("""() => {
            const send = window.fetch;
            const wait = new Promise(resolve => {window.release = resolve});
            window.fetch = async (...args) => {
                const response = await send(...args);
                if (args[1]?.method === 'POST') {
                    document.body.dataset.held = 'yes';
                    await wait;
                }
                return response;
            };
        }""")
        page.fill('#name', 'After')
        submit = '#connection button[type=submit]'
        act(submit)
        expect(page.locator('body')).to_have_attribute('data-held', 'yes')
        read = lambda: self.db.camera_by_id(self.cid)
        self.assertEqual(read()['name'], 'After')
        act('#tab-recording')
        selection = page.locator('#stream')
        locked = selection.is_disabled()
        if not locked:
            selection.select_option('stream2')
            expect(page.locator('#tab-recording [data-panel-dirty]')).to_be_visible()
        else:
            page.evaluate("document.querySelector('[data-recording-review]').requestSubmit()")
            expect(page.locator('#recording button[type=submit]')).to_be_disabled()
        with page.expect_event("load"):
            page.evaluate('window.release()')
        self.assertEqual(len(writes), 1)
        self.assertEqual(read()['stream'], 'stream1')
        self.assertEqual(page.input_value('#name'), 'After')
        if not locked:
            self.assertEqual(selection.input_value(), 'stream2', 'a newer draft was silently lost')
        expect(selection).to_be_enabled()
        self.state['probe'].assert_not_called()

        # A failed save must leave the draft, dirty cue and retry controls intact.
        page.fill('#name', 'Retry')
        endpoint = page.locator('[data-connection-review]').get_attribute('action')
        page.route('**' + endpoint, lambda r: r.abort(), times=1)
        dialogs = []
        def cancel(dialog):
            dialogs.append(dialog.message)
            dialog.dismiss()
        page.once('dialog', cancel)
        act(submit)
        expect(page.locator(submit)).to_be_enabled()
        self.assertEqual(len(dialogs), 1)
        self.assertEqual(read()['name'], 'After')
        expect(page.locator('#tab-connection [data-panel-dirty]')).to_be_visible()
        expect(page.locator('#name')).to_have_value('Retry')
        with page.expect_event("load"):
            act(submit)
        self.assertEqual(read()['name'], 'Retry')
        self.assertEqual(len(writes), 3)
        self.assertEqual(read()['stream'], 'stream1')
        self.state['probe'].assert_not_called()

        # Release the editor when an explicit review is cancelled.
        self.db.set_camera_status(self.cid, enabled=1)
        page.reload()
        page.fill('#host', '192.0.2.11')
        page.once('dialog', cancel)
        act(submit)
        expect(page.locator(submit)).to_be_enabled()
        self.assertEqual(dialogs[-1], CATALOGS['en']['impact_camera'])
        self.assertEqual(read()['host'], '192.168.1.4')
        expect(page.locator('#tab-connection [data-panel-dirty]')).to_be_visible()
        page.fill('#host', read()['host'])
        act('#tab-recording')
        selection.select_option('stream2')
        expect(page.locator('#tab-recording [data-panel-dirty]')).to_be_visible()
        self.assertEqual(read()['stream'], 'stream1')
        self.assertEqual(len(writes), 4)
        self.state['probe'].assert_not_called()
        page.once('dialog', lambda dialog: dialog.accept())
        with page.expect_event("load"):
            act('#recording button[type=submit]')
        expect(selection).to_have_value('stream2')
        self.assertEqual(read()['stream'], 'stream2')
        self.assertEqual(len(writes), 6)  # one preview and one confirmed request
        self.state['probe'].assert_called_once()

    def test_desktop(self):
        self.exercise(False)

    def test_touch(self):
        self.exercise(True)
