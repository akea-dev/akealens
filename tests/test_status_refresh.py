"""Real diagnostics pages, a controlled Chromium clock and deferred HTTP replies."""
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from test_i18n import base, environment, i18n


# Deliberately allow even an aborted fetch or response body to finish late.
TRANSPORT = """
sessionStorage.setItem('live-path-1', '["history"]');
window.calls = [];
window.setHidden = hidden => {
  Object.defineProperty(document, 'hidden', {configurable:true, value:hidden});
  document.dispatchEvent(new Event('visibilitychange'));
};
window.fetch = (url, {method='GET', body, signal} = {}) => {
  const path = new URL(url, location.href).pathname;
  if (path === '/recording_buffer_status') return Promise.resolve(new Response('null'));
  return new Promise((resolve, reject) => {
    calls.push({path, url:String(url), method, action:body?.get('action'), signal, resolve, reject});
  });
};
"""


class StatusRefresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),
                                                args=['--no-sandbox', '--disable-dev-shm-usage'])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.enterContext(patch.object(i18n, 'language', return_value='en'))
        self.env = environment('en')
        self.env.globals['url_for'] = lambda name, **kw: '/' + kw.get('filename', name)
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.on('requestfailed', lambda request: self.errors.append(request.url))
        self.page.clock.install(time='2026-01-01T00:00:00Z')
        self.page.clock.pause_at('2026-01-01T00:01:00Z')
        self.page.add_init_script(TRANSPORT)
        self.page.route('**/*', self.serve)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == '/':
            route.fulfill(content_type='text/html', body=self.html)
        else:
            route.fulfill(path=base / 'static' / path[1:])

    def open_view(self, tab, **values):
        template = 'profile.html' if tab == 'profile' else 'setup_checks.html'
        self.html = self.env.get_template(template).render(tab=tab, incidents={}, entries=[], prefs={},
            health=dict(at=100, uptime=10, checks={}, cameras={}, issues=0), turn_external={'state': 'optional'},
            **values)
        self.page.goto('https://akealens.test/')

    def paths(self):
        return self.page.evaluate('calls.map(call => call.path)')

    def reply(self, index, status=200, body=''):
        self.page.evaluate("""([i, status, html]) => {
          const call = calls.at(i);
          if (status === 'lost') return call.reject(new TypeError('connection lost'));
          if (status === 'redirect') return call.resolve({type:'opaqueredirect', status:0});
          call.resolve({ok:status === 'login' || status < 300, status, redirected:status === 'login', url:'#login',
                        text:() => html ?? new Promise(resolve => call.finish = resolve)});
        }""", [index, status, body])

    def test_health_slow_reply_cannot_roll_back_a_newer_snapshot(self):
        self.open_view('health')
        self.page.clock.run_for(29999)
        self.assertEqual(self.paths(), [])
        self.page.clock.run_for(30001)
        self.assertEqual(self.paths(), ['/diagnostics_health'] * 2)
        active = self.page.evaluate('calls.filter(call => !call.signal?.aborted).length')
        self.reply(1, body='<div data-health-live="overview">current</div>')
        self.reply(0, body='<div data-health-live="overview">obsolete</div>')
        self.assertEqual((active, self.page.inner_text('#setup-overview')), (1, 'current'))

    def test_health_body_timeout_outage_and_focus(self):
        self.open_view('health')
        stamp = self.page.locator('#setup-overview time')
        self.page.evaluate("""() => {
          const storage = document.querySelector('[data-health-live=storage]');
          storage.parentNode.open = true;
          storage.innerHTML = '<a href="#" id="focused">Storage</a>';
          storage.firstChild.focus();
        }""")
        self.page.clock.run_for(30000)
        self.reply(0, body=None)
        self.page.clock.run_for(15000)
        self.assertTrue(self.page.evaluate('calls[0].signal?.aborted'))
        self.page.clock.run_for(15000)
        self.reply(1, 503)
        self.assertEqual(stamp.get_attribute('data-local-time'), '100')
        self.page.clock.run_for(30000)
        self.reply(2, body='<div data-health-live="overview"><time data-local-time="200"></time></div>'
                           '<div data-health-live="storage">unfocused</div>')
        self.page.evaluate("""calls[0].finish('<div data-health-live="overview">late</div>')""")
        self.assertEqual(stamp.get_attribute('datetime'), '1970-01-01T00:03:20.000Z')
        self.assertTrue(self.page.evaluate("document.activeElement.matches('details[open] #focused')"))

    def test_health_only_resumes_once_for_the_visible_panel(self):
        self.open_view('health')
        self.page.evaluate('setHidden(true)')
        self.page.clock.run_for(90000)
        self.assertEqual(self.paths(), [])
        self.page.evaluate('setHidden(false); setHidden(false)')
        self.assertEqual(self.paths(), ['/diagnostics_health'])
        panel = self.page.locator('[data-diagnostics-health]')
        panel.evaluate('node => node.hidden = true')
        self.reply(0, 403)
        self.page.clock.run_for(60000)
        self.assertEqual(self.paths(), ['/diagnostics_health'])
        panel.evaluate('node => node.hidden = false')
        self.reply(1, body='<div data-health-live="overview">resumed</div>')
        self.page.clock.run_for(30000)
        self.assertEqual(self.paths(), ['/diagnostics_health'] * 3)

    def test_health_stops_on_access_loss(self):
        for status in (403, 401, 'login', 'redirect'):
            with self.subTest(status=status):
                self.open_view('health')
                self.page.clock.run_for(30000)
                self.reply(0, status)
                self.page.evaluate('setHidden(true); setHidden(false)')
                self.page.clock.run_for(90000)
                self.assertEqual(self.paths(), ['/diagnostics_health'])

    def test_profile_clears_history_without_polling(self):
        self.open_view('profile')
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('live-path-1')"))
        self.page.evaluate('setHidden(true); setHidden(false)')
        self.page.clock.run_for(90000)
        self.assertEqual(self.paths(), [])
