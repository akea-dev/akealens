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

    def capacity(self, running=True, quality='2k', at=100):
        run = dict(profile='quick', quality=quality, stale=False, stages=[], real=1, simulated=1, stage=0)
        if running:
            run.update(status='running', phase='baseline')
        else:
            run.update(status='completed', ended=at, highest=3, recommended=2)
        return dict(active=running, quality=quality, configured=1, enabled=1, run=run)

    def fragment(self, **options):
        return self.env.get_template('system_performance.html').render(capacity=self.capacity(**options))

    def test_capacity_initially_hidden_and_inactive(self):
        self.page.add_init_script("Object.defineProperty(document,'hidden',{configurable:true,value:true})")
        self.open_view('performance', capacity=self.capacity())
        for _ in range(3):
            self.page.clock.run_for(3000)
            if self.paths():
                self.reply(-1, body=self.fragment())
        self.assertEqual(self.paths(), [])
        section = self.page.locator('[data-capacity]')
        section.evaluate('node => node.hidden = true')
        self.page.evaluate('setHidden(false)')
        self.page.clock.run_for(30000)
        self.assertEqual(self.paths(), [])
        section.evaluate('node => node.hidden = false')
        self.page.evaluate('setHidden(false); setHidden(false)')
        self.assertEqual(self.paths(), ['/capacity_fragment'])
        self.page.evaluate('setHidden(true); setHidden(false)')
        self.assertTrue(self.page.evaluate('calls[0].signal.aborted'))
        self.reply(1, body=self.fragment())
        self.reply(0, 503)
        self.assertTrue(self.page.locator('[data-capacity-refresh-error]').is_hidden())
        self.page.clock.run_for(3000)
        self.assertEqual(self.paths(), ['/capacity_fragment'] * 3)
        self.reply(2, body=self.fragment(running=False))
        self.page.evaluate('setHidden(true); setHidden(false)')
        self.page.clock.run_for(60000)
        self.assertEqual(self.paths(), ['/capacity_fragment'] * 3)

    def test_capacity_stops_on_access_loss(self):
        for status in (403, 401, 'login', 'redirect'):
            for submit in (False, True):
                with self.subTest(status=status, submit=submit):
                    self.open_view('performance', capacity=self.capacity())
                    if submit:
                        self.page.evaluate("document.querySelector('[value=cancel]').click()")
                    else:
                        self.page.clock.run_for(3000)
                    self.reply(0, status)
                    self.page.evaluate('setHidden(true); setHidden(false)')
                    self.page.clock.run_for(30000)
                    self.assertEqual(self.paths(), ['/capacity_action' if submit else '/capacity_fragment'])
                    self.assertNotIn(i18n.t('capacity_refresh_error'), self.page.inner_text('[data-capacity]'))
                    self.assertTrue(self.page.locator('[value=cancel]').is_disabled())

    def test_capacity_slow_poll_and_stale_success_after_failure(self):
        self.open_view('performance', capacity=self.capacity())
        cancel = self.page.locator('[value=cancel]')
        cancel.focus()
        self.page.clock.run_for(17999)
        self.assertEqual(self.paths(), ['/capacity_fragment'])
        self.assertFalse(self.page.evaluate('calls[0].signal.aborted'))
        self.page.clock.run_for(3001)
        self.reply(1, 503)
        self.reply(0, body=self.fragment(running=False))
        error = self.page.locator('[data-capacity-refresh-error]')
        self.assertTrue(error.is_visible())
        self.assertTrue(cancel.is_visible())
        self.page.clock.run_for(3000)
        self.reply(2, body=self.fragment())
        self.assertTrue(error.is_hidden())
        self.assertTrue(cancel.evaluate('node => node === document.activeElement'))
        self.assertEqual(self.paths(), ['/capacity_fragment'] * 3)

    def test_capacity_quality_timeout_and_recovery(self):
        self.open_view('performance', capacity=self.capacity(running=False))
        selector = self.page.locator('[data-capacity-form] select')
        details = self.page.locator('[data-capacity-details=benchmark]')
        details.evaluate('node => node.open = true')
        selector.focus()
        selector.select_option('1080p')
        self.reply(0, body=None)
        self.page.clock.run_for(15000)
        error = self.page.locator('[data-capacity-refresh-error]')
        self.assertTrue(error.is_visible())
        self.page.clock.run_for(3000)
        self.reply(1, 503)
        self.assertEqual(self.page.locator('[data-capacity-result] time').get_attribute('data-local-time'), '100')
        self.assertEqual(selector.input_value(), '1080p')
        self.page.clock.run_for(3000)
        self.assertEqual(self.paths(), ['/capacity_fragment'] * 3)
        self.assertTrue(self.page.evaluate("calls.every(call => call.url.endsWith('?quality=1080p'))"))
        self.reply(2, body=self.fragment(running=False, quality='1080p', at=200))
        self.page.evaluate('html => calls[0].finish(html)', self.fragment(running=False))
        self.assertEqual(self.page.locator('[data-capacity-result] time').get_attribute('data-local-time'), '200')
        self.assertTrue(error.is_hidden())
        self.assertTrue(details.evaluate('node => node.open'))
        self.assertTrue(selector.evaluate('node => node === document.activeElement'))
        self.assertEqual(selector.input_value(), '1080p')

    def test_capacity_superseded_quality_and_focused_summary(self):
        self.open_view('performance', capacity=self.capacity(running=False))
        selector = self.page.locator('[data-capacity-form] select')
        selector.select_option('1080p')
        selector.select_option('2k')
        self.assertTrue(self.page.evaluate('calls[0].signal.aborted'))
        summary = self.page.locator('[data-capacity-details=benchmark] > summary')
        summary.focus()
        self.reply(1, body=self.fragment(running=False, at=200))
        self.reply(0, 503)
        self.assertTrue(summary.evaluate('node => node === document.activeElement'))
        self.assertTrue(self.page.locator('[data-capacity-refresh-error]').is_hidden())
        self.page.clock.run_for(60000)
        self.assertEqual(self.paths(), ['/capacity_fragment'] * 2)

    def test_capacity_lost_start_hidden_during_submission(self):
        self.open_view('performance', capacity=self.capacity(running=False))
        self.page.evaluate("""() => {
          const button = document.querySelector('[value=quick]');
          button.click();
          button.form.requestSubmit(button);
          setHidden(true);
        }""")
        self.reply(0, 'lost')
        self.page.clock.run_for(30000)
        self.assertEqual(self.paths(), ['/capacity_action'])
        self.page.evaluate('setHidden(false); setHidden(false)')
        # A second click must not start another test before the deferred read.
        self.page.evaluate("document.querySelector('[value=quick]').click()")
        self.assertEqual(self.paths(), ['/capacity_action', '/capacity_fragment'])
        self.page.evaluate('setHidden(true); setHidden(false)')
        self.reply(1, 403)
        self.reply(2, body=self.fragment())
        self.page.clock.run_for(2999)
        self.assertEqual(self.paths(), ['/capacity_action', '/capacity_fragment', '/capacity_fragment'])
        self.page.clock.run_for(1)
        self.assertEqual(self.page.evaluate('calls.map(c => c.action || c.method)'), ['quick', 'GET', 'GET', 'GET'])
        self.assertTrue(self.page.locator('[value=cancel]').is_enabled())

    def test_capacity_cancel_timeout_cannot_replay_or_replace_new_action(self):
        self.open_view('performance', capacity=self.capacity())
        self.page.clock.run_for(3000)
        self.page.evaluate("document.querySelector('[value=cancel]').click()")
        self.assertTrue(self.page.evaluate('calls[0].signal.aborted'))
        self.page.evaluate('setHidden(true); setHidden(false)')
        self.page.clock.run_for(14999)
        self.assertEqual(self.paths(), ['/capacity_fragment', '/capacity_action'])
        self.page.clock.run_for(1)
        self.reply(2, body=self.fragment(running=False))
        self.page.evaluate("document.querySelector('[value=full]').click()")
        self.reply(3, 202)
        self.reply(4, body=self.fragment())
        self.reply(1, 403)
        self.reply(0, body=self.fragment(running=False))
        self.assertTrue(self.page.locator('[data-capacity-action-error]').is_hidden())
        self.assertTrue(self.page.locator('[data-capacity-pending]').is_hidden())
        self.assertTrue(self.page.locator('[value=cancel]').is_enabled())
        self.page.clock.run_for(3000)
        self.assertEqual(self.page.evaluate('calls.map(c => c.action || c.method)'),
                         ['GET', 'cancel', 'GET', 'full', 'GET', 'GET'])
