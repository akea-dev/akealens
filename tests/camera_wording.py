"""Check camera settings through real HTTP forms with a simulated connection probe."""
import logging

from playwright.sync_api import expect
from test_admin_overview import AdminOverview, CATALOGS, LANGUAGES, ProbeResult


def check_help(page, catalog, key, title, extra=''):
    trigger = page.locator(f'[data-help-key="{key}"]')
    trigger.tap()
    expect(page.locator('#setting-help-title')).to_have_text(catalog[title])
    expect(page.locator('#setting-help-text')).to_have_text(catalog['help_' + key] + extra)
    assert page.locator('#setting-help-dialog').evaluate(
        'd => d.scrollWidth <= d.clientWidth + 1 && d.getBoundingClientRect().right <= innerWidth + 1')
    page.locator('.setting-help-close').tap()


def check(fixture, page, origin, lang, width):
    db, cid = fixture.db, fixture.cid
    catalog = CATALOGS[lang]
    db.save_preferences(fixture.admin_id, language=lang)
    page.set_viewport_size(dict(width=width, height=720))
    path = f'/cameras/{cid}'
    probe = fixture.state['probe']
    probe.reset_mock()
    page.goto(origin + '/cameras/new')
    expect(page.locator('label[for=stream]')).to_have_text(catalog['Video quality'])
    check_help(page, catalog, 'camera_stream', 'Video quality')
    check_help(page, catalog, 'camera_host', 'Lokale IP-Adresse oder DNS-Name der Kamera',
               '\n\n' + catalog['network_ports'].format(rtsp=554, onvif=2020))
    page.goto(origin + '/settings?tab=advanced')
    expect(page.locator('label[for=native_audio]')).to_have_text(catalog['setting_native_audio'])
    check_help(page, catalog, 'native_audio', 'setting_native_audio')
    page.goto(origin + path)
    facts = page.locator('#summary [data-recording-preference]')
    expect(facts).to_contain_text(catalog['Video quality'])
    expect(facts).to_contain_text(catalog['preferred_recording_format'])
    page.locator('#tab-recording').tap()
    expect(page.locator('label[for=native_audio]')).to_have_text(catalog['setting_native_audio'])
    check_help(page, catalog, 'camera_audio', 'setting_native_audio')
    notice = page.locator('[data-audio-change]')
    expect(notice).to_be_hidden()
    page.select_option('#native_audio', '1')
    expect(notice).to_be_visible()
    expect(notice).to_have_text(catalog['camera_audio_change'])
    page.select_option('#native_audio', 'inherit')
    expect(notice).to_be_hidden()
    check_help(page, catalog, 'camera_stream', 'Video quality')
    probe.assert_not_called()
    messages = []

    def accept(dialog):
        messages.append(dialog.message)
        dialog.accept()

    page.on('dialog', accept)
    try:
        for stream, ok in [('stream2', True), ('stream1', False)]:
            probe.return_value = ProbeResult(ok, ok, ok, 'ok' if ok else 'unavailable')
            page.select_option('#stream', stream)
            with page.expect_navigation():
                page.locator('[data-recording-review] button[type=submit]').tap()
            warning = messages.pop()
            assert catalog['impact_camera'] in warning and catalog['Video quality'] in warning and stream in warning and not messages
            row = db.camera_by_id(cid)
            assert row['stream'] == stream and bool(row['enabled']) == ok
            assert bool(row['resume_after_check']) != ok
        expect(page.locator('body')).to_contain_text(catalog['credential_check_failed'])
        assert probe.call_count == 2
        probe.return_value = ProbeResult(True, True, True, 'ok')
        page.locator('#tab-overview').tap()
        with page.expect_navigation():
            page.locator('#overview form[action$="/test"] button[type=submit]').tap()
        row = db.camera_by_id(cid)
        assert row['enabled'] and not row['resume_after_check'] and probe.call_count == 3
        assert not messages
    finally:
        page.remove_listener('dialog', accept)


def main():
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    fixture = AdminOverview()
    fixture.setUp()
    try:
        fixture.db.set_camera_status(fixture.cid, enabled=1)
        page, origin = fixture.camera_browser()
        page.route('**/vendor/hls/hls.min.js', lambda route: route.fulfill(content_type='application/javascript', body=''))
        for path in ('/cameras/new', f'/cameras/{fixture.cid}', '/settings?tab=advanced'):
            assert fixture.viewer.get(path).status_code == 403
        for lang in LANGUAGES:
            for width in (360, 1280):
                check(fixture, page, origin, lang, width)
                print(lang, width, 'OK', flush=True)
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    main()
