"""Real Chromium form submission with the production template and JS.

The backend is simulated so these tests never launch a recording benchmark.
"""
import os
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
from test_i18n import environment, i18n, base
from akealens.capacity import assessment


class CapacityBrowser(unittest.TestCase):
    def test_actions_and_recovery(self):
        action = '/settings/checks/capacity'
        fragment = action + '/fragment'
        state = {'run': None, 'active': False, 'configured': 2, 'enabled': 2,
                 'buffer': None, 'cancelling': False}
        requests = []
        failure = {'post': None, 'fragment': False}
        with patch.object(i18n, 'language', return_value='en'):
            env = environment('en')
            env.globals['url_for'] = lambda name, **kw: action
            template = env.get_template('system_performance.html')

            def render(quality='1080p'):
                if state['active']:
                    return template.render(capacity=dict(state, quality=state['run']['quality']))
                report = dict(status='completed', profile='full', quality=quality, stale=False, ended=100,
                              highest=5 if quality == '2k' else 8, recommended=4 if quality == '2k' else 7)
                return template.render(capacity=dict(state, run=report, quality=quality, assessment=assessment(report, 2)))

            def serve(route):
                url = urlsplit(route.request.url)
                path = url.path
                quality = parse_qs(url.query).get('quality', ['1080p'])[0]
                if path == '/':
                    route.fulfill(content_type='text/html', body=(
                        '<section data-capacity data-fragment="' + fragment + '">' +
                        render() + '</section><script src="/status-refresh.js"></script>'
                        '<script src="/capacity.js"></script>'))
                elif path in ('/capacity.js', '/status-refresh.js'):
                    route.fulfill(content_type='application/javascript',
                                  body=(base / 'static' / path[1:]).read_text())
                elif path == fragment:
                    if failure['fragment']:
                        failure['fragment'] = False
                        route.fulfill(status=503)
                    else:
                        route.fulfill(content_type='text/html', body=render(quality))
                elif path == action and route.request.method == 'POST':
                    body = route.request.post_data or ''
                    requests.append(body)
                    if failure['post'] == 'network':
                        failure['post'] = None
                        route.abort()
                        return
                    if failure['post'] == 'http':
                        failure['post'] = None
                        route.fulfill(status=400)
                        return
                    if failure['post'] == 'redirect':
                        failure['post'] = None
                        route.fulfill(status=307, headers={'Location': action})
                        return
                    if 'name="action"\r\n\r\ncancel' in body:
                        state.update(active=False, run=None)
                    else:
                        profile = 'full' if 'name="action"\r\n\r\nfull' in body else 'quick'
                        state.update(active=True, run=dict(status='running', profile=profile,
                            stale=False, stage=0, real=2, simulated=0,
                            phase='baseline', stages=[], recovering=profile == 'full',
                            quality='2k' if 'name="quality"\r\n\r\n2k' in body else '1080p'))
                    route.fulfill(status=202, content_type='application/json', body='{}')
                else:
                    route.fulfill(status=404)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=os.getenv('CHROMIUM_EXECUTABLE'),
                    args=['--no-sandbox', '--disable-dev-shm-usage'])
                try:
                    page = browser.new_page()
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.add_init_script("window.akealensT = key => key;")
                    page.route('**/*', serve)
                    page.goto('http://akealens.test/')
                    quick = page.locator('button[value=quick]')
                    full = page.locator('button[value=full]')
                    sizing = page.locator('input[name=size_ram]')
                    expect(sizing).to_have_count(0)
                    cancel = page.locator('button[value=cancel]')
                    error = page.locator('[data-capacity-action-error]')
                    refresh_error = page.locator('[data-capacity-refresh-error]')
                    expect(page.locator('[data-capacity-result]')).to_have_attribute('data-overview', '7')
                    expect(page.locator('[data-assessment]')).to_contain_text('About 5 more cameras')
                    page.locator('[data-capacity-details=benchmark] > summary').click()
                    page.locator('select[name=quality]').select_option('2k')
                    expect(page.locator('[data-capacity-result]')).to_have_attribute('data-overview', '4')
                    expect(page.locator('[data-capacity-details=benchmark]')).to_have_attribute('open', '')
                    quick.click()
                    expect(cancel).to_be_visible()
                    expect(page.locator('progress:indeterminate')).to_be_visible()
                    expect(page.locator('[data-assessment]')).to_have_attribute('data-assessment', 'unavailable')
                    self.assertIn('name="action"\r\n\r\nquick', requests[-1])
                    self.assertIn('name="quality"\r\n\r\n2k', requests[-1])
                    self.assertIn('name="csrf_token"\r\n\r\ntest', requests[-1])
                    self.assertNotIn('name="size_ram"', requests[-1])
                    cancel.click()
                    expect(quick).to_be_enabled()
                    self.assertIn('name="action"\r\n\r\ncancel', requests[-1])
                    page.locator('select[name=quality]').select_option('1080p')
                    expect(page.locator('[data-capacity-result]')).to_have_attribute('data-overview', '7')
                    full.click()
                    expect(cancel).to_be_visible()
                    self.assertIn('name="action"\r\n\r\nfull', requests[-1])
                    expect(sizing).to_have_count(0)
                    expect(page.get_by_text(i18n.t('capacity_recovering'), exact=True)).to_be_visible()
                    cancel.click()
                    expect(quick).to_be_enabled()
                    expect(sizing).to_have_count(0)
                    self.assertNotIn('name="size_ram"', requests[-1])

                    failure['post'] = 'http'
                    failure['fragment'] = True
                    quick.click()
                    expect(error).to_contain_text('HTTP 400')
                    expect(refresh_error).to_be_visible()
                    expect(quick).to_be_enabled()
                    expect(refresh_error).to_be_hidden(timeout=10000)
                    self.assertEqual(len(requests), 5)  # only GET was retried
                    failure['post'] = 'network'
                    quick.click()
                    expect(error).to_be_visible()
                    expect(quick).to_be_enabled()
                    self.assertEqual(len(requests), 6)
                    quick.click()
                    expect(cancel).to_be_visible()
                    expect(error).to_be_hidden()
                    self.assertEqual(len(requests), 7)
                    # Following this redirect would re-submit the command.
                    failure['post'] = 'redirect'
                    cancel.click()
                    expect(refresh_error).to_be_visible()
                    expect(cancel).to_be_disabled()
                    self.assertEqual(len(requests), 8)
                    self.assertEqual(errors, [])
                finally:
                    browser.close()

    def test_headlines_use_current_recommendation_only(self):
        report = dict(status='completed', profile='quick', quality='2k', ended=10, stale=False,
                      highest=6, recommended=5, stages=[], reasons=[], bound='lower')
        cases = (
            (None, 2, 'ui_capacity_untested', None),
            (report, 2, 'ui_capacity_lower_more', 3),
            (report, 4, 'ui_capacity_lower_one', 1),
            (dict(report, status='capacity_reached', bound='exact'), 4, 'ui_capacity_one', 1),
            (dict(report, status='capacity_reached', bound='exact'), 2, 'capacity_assess_available', 3),
            (report, 5, 'capacity_assess_at', 0),
            (report, 6, 'capacity_assess_above', 0),
            (dict(report, stale=True), 2, 'ui_capacity_outdated', None),
            (dict(report, status='failed', bound='partial', safety_stop=True,
                  reasons=['temperature']), 2, 'capacity_safety_stop', None),
            (dict(report, status='failed', bound='partial'), 2, 'ui_capacity_failed', None),
            (dict(report, status='cancelled', bound='partial'), 2, 'capacity_cancelled', None),
        )
        with patch.object(i18n, 'language', return_value='en'):
            template = environment('en').get_template('system_performance.html')
            for run, enabled, label, count in cases:
                with self.subTest(label=label):
                    html = template.render(capacity=dict(run=run, active=False, enabled=enabled, configured=enabled,
                                           assessment=assessment(run, enabled)))
                    headline = i18n.t(label, count=count)
                    self.assertIn(headline, html.split('</h2>', 1)[0])
                    self.assertEqual(i18n.t('ui_capacity_total') in html, count is not None)
                    self.assertIn('data-capacity-details="benchmark">', html)
                    if label == 'capacity_safety_stop':
                        self.assertIn(i18n.t('capacity_reason_temperature'), html.split('<details', 1)[0])

    def test_disabled_or_unknown_memory_has_a_reason(self):
        with patch.object(i18n, 'language', return_value='en'):
            template = environment('en').get_template('system_performance.html')
            for reason in ('disabled', 'memory_unknown'):
                buffer = dict(reason=reason, mode="disk", used=0, spill_bytes=0, peak=0, fallbacks=0, cameras={})
                html = template.render(capacity=dict(run=None, active=False, configured=1, enabled=1, buffer=buffer))
                self.assertNotIn('name="size_ram"', html)
                self.assertIn(i18n.t('capacity_buffer_reason_' + reason), html)

    def test_disk_dependence_and_storage_safety_stop(self):
        stage = dict(real=1, simulated=2, complete=True,
                     storage={'recorder': dict(peak_mib=131, limit_mib=896)}, drain_seconds=0)
        report = dict(status='completed', profile='full', quality='2k', ended=10, stale=False,
                      highest=3, recommended=2, stages=[stage], reasons=[],
                      highest_with_fallback=3, highest_without_fallback=None)
        with patch.object(i18n, 'language', return_value='en'):
            template = environment('en').get_template('system_performance.html')

            def render(run):
                return template.render(capacity=dict(run=run, active=False, configured=1, enabled=1,
                                                      assessment=assessment(run, 1)))

            html = render(report)
            summary = html.split('<details', 1)[0]
            self.assertIn(i18n.t('buffer_with_spill'), summary)
            self.assertIn(i18n.t('buffer_unobserved'), summary)
            self.assertIn('131 / 896 MiB', html)
            self.assertNotIn(i18n.t('capacity_path_archive'), html)
            self.assertIn('<dd>0 s</dd>', html)
            stopped = dict(report, status='failed', safety_stop=True, recommended=None,
                           reasons=['test_budget'], stages=[dict(stage, complete=False, stop='unsafe')])
            html = render(stopped)
            self.assertIn(i18n.t('capacity_safety_stop'), html)
            self.assertIn(i18n.t('capacity_reason_test_budget'), html)
            self.assertNotIn(i18n.t('ui_capacity_total'), html)

    def test_diagnostics_fit_all_languages_at_desktop_and_mobile_widths(self):
        metrics = dict.fromkeys(('cpu', 'container_cpu', 'cpu_throttle', 'io_wait', 'io_pressure',
                                 'memory_pressure', 'temperature', 'web_ms'))
        metrics.update(cores={'cpu0': 99.2}, effective_cores=4, free_memory_mib=2345, disks={},
                       process_cpu={'recorder': 15, 'archive': 7, 'export': 4.2, 'simulator': 6,
                                    'ffprobe': 2.2, 'go2rtc': 3, 'python': 3.1})
        stage = dict(real=2, simulated=4, metrics=metrics,
                     steady_cpu={'cpu': {'mean': 55, 'p95': 80}, 'container_cpu': None},
                     reasons=['cpu_throttle'], warnings=['busy_core'], recording=[],
                     stop='cpu_protection', phase='validating', recovery='passed', cpu_protection=[dict(
                         seconds=6.2, samples=3, thresholds={'cpu_throttle': 12}, peaks={'cpu_throttle': 30})],
                     buffer={'peak': 5432100, 'fallbacks': 1, 'spill_bytes': 455988,
                             'live_spill_bytes': 455988, 'simulated_spill_bytes': 0, 'transitions': 1,
                             'fallback_reasons': {'memory_pressure': 1}}, observed_ingress_mbit_s=6.2, complete=False)
        report = dict(status='capacity_reached', profile='full', quality='2k', ended=10, legacy=True,
                      stale=True, highest=5, recommended=3, stages=[stage], reasons=stage['reasons'])
        state = dict(run=report, quality='2k', active=False, configured=2, enabled=2, buffer=None,
                     assessment=assessment(report, 2))
        css = (base / 'static/app.css').read_text()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),
                                                  args=['--no-sandbox', '--disable-dev-shm-usage'])
            try:
                page = browser.new_page()
                for language in i18n.LANGUAGES:
                    with patch.object(i18n, 'language', return_value=language):
                        template = environment(language).get_template('system_performance.html')
                        panel = template.render(capacity=state)
                        profiles = [dict(id=1, mode='Continuous', audio='native', rotation=60),
                                    dict(id=2, mode='IsPeople', audio='missing', pre=12, post=30)]
                        current = dict(report, legacy=False, stale=False, highest=3, recommended=2, cpu_recovered=True,
                                       first_unsuccessful=5, bound='range',
                                       stages=[dict(stage, drain_seconds=5.4, storage={
                                           'recorder': dict(peak_mib=201, limit_mib=350),
                                           'archive': dict(peak_mib=852, limit_mib=1900)})],
                                       workload=dict(cameras=profiles, segment=6, rotation=120, integrity=True),
                                       assumptions=dict(width=2560, height=1440, fps=20, video='H.264',
                                                        nominal_mbit_s=4, profiles=profiles))
                        above = template.render(capacity=dict(state, run=current, enabled=3,
                                                             assessment=assessment(current, 3)))
                        for width in (320, 1280):
                            page.set_viewport_size({'width': width, 'height': 800})
                            for theme in ('light', 'dark'):
                                with self.subTest(language=language, width=width, theme=theme):
                                    page.set_content(f'<html lang="{language}" data-theme="{theme}">'
                                                     f'<style>{css}</style><section class="card" data-capacity>'
                                                     f'{panel}</section></html>')
                                    expect(page.get_by_text(i18n.t('capacity_legacy'), exact=True)).to_be_visible()
                                    page.locator('[data-capacity-details=benchmark] > summary').click()
                                    page.locator('[data-capacity-details=stage-1] > summary').click()
                                    expect(page.get_by_text(i18n.t('capacity_busy_core'), exact=True)).to_be_visible()
                                    expect(page.get_by_text(i18n.t('capacity_recovery_passed'), exact=True)).to_be_visible()
                                    expect(page.get_by_text(i18n.t('capacity_cpu_observation', seconds=6.2, count=3), exact=True)).to_be_visible()
                                    expect(page.get_by_text(i18n.t('capacity_process_simulator'), exact=True)).to_be_visible()
                                    expect(page.get_by_text(i18n.t('capacity_drain_time'), exact=True)).to_have_count(0)
                                    self.assertTrue(page.evaluate(
                                        'document.documentElement.scrollWidth <= window.innerWidth'))
                                    page.set_content(f'<html lang="{language}" data-theme="{theme}">'
                                                     f'<style>{css}</style><section class="card" data-capacity>'
                                                     f'{above}</section></html>')
                                    expect(page.get_by_text(i18n.t('capacity_cpu_recovered_summary'), exact=True)).to_be_hidden()
                                    page.locator('[data-capacity-details=profiles] > summary').click()
                                    expect(page.locator('[data-capacity-details=profiles]')).to_contain_text(
                                        i18n.t('capacity_short_rotation', seconds=60))
                                    expect(page.locator('[data-capacity-details=profiles]')).to_contain_text(
                                        i18n.t('capacity_video_only'))
                                    page.locator('[data-capacity-details=benchmark] > summary').click()
                                    expect(page.get_by_text(i18n.t('capacity_cpu_recovered_summary'), exact=True)).to_be_visible()
                                    page.locator('[data-capacity-details=stage-1] > summary').click()
                                    expect(page.get_by_text('201 / 350 MiB', exact=True)).to_be_visible()
                                    expect(page.get_by_text('852 / 1900 MiB', exact=True)).to_be_visible()
                                    expect(page.get_by_text('5.4 s', exact=True)).to_be_visible()
                                    expect(page.locator('[data-assessment]')).to_have_attribute('data-assessment', 'above')
                                    expect(page.locator('meter')).to_have_attribute('aria-valuetext', '150%')
                                    expect(page.get_by_text(i18n.t('capacity_untested_range', first=4, last=4),
                                                            exact=True)).to_be_visible()
                                    self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            finally:
                browser.close()
