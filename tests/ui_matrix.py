"""Optional release check. Exercise real HTTP templates with disposable local accounts.

Run with python tests/ui_matrix.py. No physical cameras, remote sites or NAS.
Use test_browser_mock.py separately for media playback and simulated network changes.
"""
from pathlib import Path
from urllib.parse import urlsplit
import argparse
import logging

from playwright.sync_api import expect
from test_admin_overview import AdminOverview, CATALOGS, LANGUAGES


SIZES = ((320, 680), (844, 390), (768, 1024), (1280, 800))
ADMIN = ('/cameras', '/cameras/new', '/admin/credentials', '/settings/roles',
         '/diagnostics', '/diagnostics?tab=tools', '/admin/backup',
         '/settings/integrations', '/settings/home-assistant', '/settings/federation', '/settings', '/settings/storage')
COMMON = ('/', '/?view=list', '/profile')


def inspect(page, origin, role, lang, path, cid):
    response = page.goto(origin + path)
    assert response.status == 200 and urlsplit(page.url).path == urlsplit(path).path, (role, path)
    assert page.locator('html').get_attribute('lang') == lang
    if role == 'user':
        assert not page.locator('#drawer-administration, #drawer-system').count()
        assert not page.locator('#nvr-report').count()
    if path == '/cameras/new':
        assert page.locator('p.alert a').evaluate("""link => {
          const style = getComputedStyle(link);
          return style.color === getComputedStyle(link.parentElement).color &&
            style.textDecorationLine === 'underline';
        }""")
    if path == '/admin/backup':
        page.locator('#automatic summary').click()
        assert page.locator('input[name=admin_confirm_password]').is_visible()
        assert page.locator('#restore input[type=file]').is_visible()
    if path == '/settings/home-assistant':
        expected = {'monitor', 'media', 'control', 'ptz', 'ptz_home', 'ptz_manage',
                    'ptz_settings', 'ptz_recall', 'ptz_patrol'}
        actual = page.locator('input[type=checkbox]').evaluate_all('boxes=>boxes.map(b=>b.name)')
        assert sorted(actual) == sorted(f'{key}-{cid}' for key in expected if cid)
    if path == '/diagnostics?tab=tools':
        assert page.locator('#advanced-diagnostics').count() == 0
    if path == '/diagnostics':
        assert page.locator('#advanced-diagnostics').count() == 0
        if cid:
            assert not page.locator(f'#camera-{cid} form').count()
    if path == '/':
        if cid:
            expect(page.locator('#nvr-camera-status')).to_have_text(CATALOGS[lang]['camera_disabled'])
        else:
            assert not page.locator('#nvr-camera').count()
            assert page.locator('main a[href="/cameras/new"]').count() == int(role == 'admin')
    if path == '/cameras' and cid:
        assert page.locator('#overview input[name=reactivate]').count() == 1
        assert not page.locator('#camera-controls').count()
        for tab in ('connection', 'recording', 'features', 'advanced', 'overview'):
            page.locator(f'#tab-{tab}').tap()
            expect(page.locator(f'#{tab}')).to_be_visible()
            check_layout(page, lang, role, path + '#' + tab)
    else:
        check_layout(page, lang, role, path)


def check_layout(page, lang, role, path):
    for width, height in SIZES:
        page.set_viewport_size(dict(width=width, height=height))
        for theme in ('light', 'dark'):
            excess = page.evaluate("""theme => {
              document.documentElement.dataset.theme = theme;
              const width = document.documentElement.scrollWidth - innerWidth;
              return width > 1 ? [width, Array.from(document.querySelectorAll('main *'))
                .filter(e => e.getBoundingClientRect().right > innerWidth + 1)
                .slice(0,5).map(e => [e.tagName, e.id, e.className])] : null;
            }""", theme)
            assert not excess, (lang, role, path, width, theme, excess)


def screenshots(page, origin, fixture, out):
    """Only fictional names, test accounts and reserved example addresses."""
    db, vault = fixture.db, fixture.state['vault']
    db.save_preferences(fixture.admin_id, language='en')
    out.mkdir(parents=True, exist_ok=True)
    capture(page, origin, '/cameras/new', 1100, out / 'camera-new.png')
    db.change_credential_default('local', vault.encrypt('example'), vault.encrypt('test-only'), None, set())
    db.change_credential_default('tapo', None, vault.encrypt('test-only'), None, set())
    cid = db.add_camera(0, 'Garden', '192.0.2.10', 554, 2020, 'stream1', '', '',
                        inherit_local=True, inherit_tapo=True)
    db.save_recording_options(cid, {'motion_events': 'IsPeople', 'motion_pre_seconds': 8})
    for name, path, width in (
        ('camera-overview', f'/cameras/{cid}', 1100),
        ('camera-recording', f'/cameras/{cid}#recording', 390),
        ('camera-credentials', '/admin/credentials', 1100),
        ('diagnostic-tools', '/diagnostics?tab=tools', 1100),
        ('camera-roles', '/settings/roles?role=user', 1100),
    ):
        capture(page, origin, path, width, out / f'{name}.png')


def capture(page, origin, path, width, filename):
    page.set_viewport_size(dict(width=width, height=800))
    page.goto(origin + path)
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    page.evaluate('document.fonts.ready')
    page.screenshot(path=filename, full_page=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    fixture = AdminOverview()
    fixture.setUp()
    try:
        db = fixture.db
        assert db.delete_camera(fixture.admin_id, fixture.cid)
        admin, origin = fixture.camera_browser()
        viewer = admin.context.browser.new_page(has_touch=True)
        name = fixture.app.config['SESSION_COOKIE_NAME']
        viewer.context.add_cookies([dict(name=name, value=fixture.viewer.get_cookie(name).value, url=origin)])
        errors = []
        for page in (admin, viewer):
            page.on('pageerror', lambda err: errors.append(str(err)))
            page.on('response', lambda r: errors.append((r.status, urlsplit(r.url).path)) if r.status >= 400 else None)
            # The Docker build supplies HLS.js. No playback is expected here.
            page.route('**/vendor/hls/hls.min.js', lambda route: route.fulfill(content_type='application/javascript', body=''))
        cid = None
        count = 0
        for phase in ('empty', 'disabled'):
            if phase == 'disabled':
                vault = fixture.state['vault']
                cid = db.add_camera(0, 'Entrance', '192.0.2.20', 554, 2020, 'stream1',
                                    vault.encrypt('camera'), vault.encrypt('test-only'))
                assert db.deactivate(cid)
            for lang in LANGUAGES:
                db.save_preferences(fixture.admin_id, language=lang)
                db.save_preferences(fixture.viewer_id, language=lang)
                for role, page, paths in [('admin', admin, COMMON + ADMIN), ('user', viewer, COMMON)]:
                    for path in paths:
                        inspect(page, origin, role, lang, path, cid)
                        count += 1
                        assert not errors, (lang, phase, role, path, errors)
                print(phase, lang, 'OK', flush=True)
        for path in ADMIN:
            assert fixture.viewer.get(path).status_code == 403, path
        if args.screenshots:
            screenshots(admin, origin, fixture, args.screenshots)
        fixture.state['probe'].assert_not_called()
        fixture.state['tapo_control'].assert_not_called()
        assert not errors, errors
        print(f'{count} page loads, {len(SIZES)} viewport sizes, 2 themes')
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    main()
