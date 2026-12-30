"""Pair two independent administrator sessions through the actual settings UI."""
import os
import threading
import unittest

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import test_federation_modes as modes
from test_federation_sites import Quiet


class SiteBrowserTest(unittest.TestCase):
    def test_handover_from_an_empty_site(self):
        case = modes.ModeTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        fx = case.fx
        case.b.db._run("DELETE FROM cameras")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),args=['--no-sandbox'])
            errors = []

            def open_page(app, client, width, lang, theme, uid):
                server = make_server('127.0.0.1', 0, app, threaded=True, request_handler=Quiet)
                threading.Thread(target=server.serve_forever,kwargs=dict(poll_interval=.01),daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                origin = f'http://127.0.0.1:{server.server_port}'
                cookie = app.config['SESSION_COOKIE_NAME']
                app.extensions['akealens']['db'].save_preferences(uid, language=lang,theme=theme)
                page = browser.new_page(viewport=dict(width=width,height=760),has_touch=True,is_mobile=width<500)
                page.on('pageerror',lambda error:errors.append(str(error)))
                page.set_default_timeout(7000)
                page.context.add_cookies([dict(name=cookie,value=client.get_cookie(cookie).value,url=origin)])
                page.goto(origin+'/settings/federation')
                return page

            b = open_page(fx.edge,fx.issuer,320,'de','dark',fx.owner)
            a = open_page(fx.base,fx.client,1280,'en','light',fx.admin)
            b.locator('details:has(button[value=issue]) > summary').tap()
            for mode in ('live','recordings','managed'):
                b.locator(f'input[name=mode][value={mode}]').check()
                self.assertEqual(b.locator('[data-limited]').is_visible(),mode!='managed')
                self.assertEqual(b.locator('[data-handover]').is_visible(),mode=='managed')
                self.assertTrue(b.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
            b.locator('[name=handover]').check()
            b.locator('button[value=issue]').tap()
            code = b.locator('input[readonly]').first.input_value()
            a.locator('details:has(button[value=prepare]) > summary').first.click()
            a.locator('form:has(button[value=prepare]) details > summary').click()
            for key in ('ip','host','pin','port'):
                a.locator('#site-'+key).fill(str(fx.addr[key]))
            a.locator('#site-code').fill(code)
            a.locator('button[value=prepare]').click()
            expect(a.locator('button[value=pair]')).to_be_visible()
            self.assertFalse(case.b.config['in'])
            self.assertFalse(case.a.config['out'])
            b.goto(b.url)
            b.locator('button[value=approve]').tap()
            expect(b.locator('button[value=approve]')).to_have_count(0)
            a.locator('button[value=pair]').click()
            expect(a.locator('button[value=disconnect]')).to_be_visible()
            b.goto(b.url)
            expect(b.locator('input[name=admin_confirm_password]')).to_be_visible()
            self.assertTrue(b.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
            self.assertEqual(case.a.config['out'][case.edge]['mode'],'managed')
            self.assertEqual(case.b.config['in'][case.site]['mode'],'managed')
            self.assertFalse(errors)
            browser.close()
