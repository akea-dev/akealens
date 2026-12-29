"""Run with an extracted 50f6548/source directory as the first argument."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def serve(root, port, seed):
    from werkzeug.serving import make_server
    from akealens.__main__ import _open, create_admin
    from akealens.app import create_app
    from akealens.runtime_settings import RuntimeSettings

    config, db = _open({'DATA_DIR': root})
    settings = RuntimeSettings(config, {})
    if seed:
        create_admin(db, 'owner', 'upgrade-fixture-only')
        settings.save(dict(motion_pre_seconds=11, local_keep_days=4, max_export_hours=7,
                           daily_export_retention_minutes=90, hls_max_cameras=3))
    app = create_app(settings, db)
    server = make_server('127.0.0.1', int(port), app)
    print(server.server_port, flush=True)
    server.serve_forever()


def check(old, tab):
    from playwright.sync_api import sync_playwright
    current = Path(__file__).resolve().parents[1] / 'source'
    with tempfile.TemporaryDirectory() as root, sync_playwright() as playwright:
        def start(source, port=0):
            env = dict(os.environ, PYTHONPATH=str(source.resolve()))
            p = subprocess.Popen([sys.executable, __file__, '--serve', root, str(port),
                                  str(int(not port))], env=env, stdout=subprocess.PIPE, text=True)
            try:
                return p, int(p.stdout.readline())
            except BaseException:
                p.terminate()
                p.wait(10)
                raise

        proc, port = start(old)
        try:
            origin = f'http://127.0.0.1:{port}'
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.set_default_timeout(7000)
            page.goto(origin + '/login')
            page.locator('[name=username]').fill('owner')
            page.locator('[name=password]').fill('upgrade-fixture-only')
            page.locator('[name=password]').press('Enter')
            page.wait_for_url(origin + '/')
            route = '/settings?tab=' + tab
            page.goto(origin + route)
            assert not page.locator('[name=revision]').count()
            assert bool(page.locator('[name=max_export_hours]').count()) == (tab == 'advanced')
            proc.terminate()
            proc.wait(10)
            proc, _ = start(current, port)
            page.on('dialog', lambda d: d.accept())
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url == origin + '/settings') as result:
                page.locator('[name=action][value=reset]').click()
            assert 'revision=' not in result.value.request.post_data
            page.wait_for_load_state()
            assert page.locator("main .alert-danger").count()
            assert '/login' not in page.url
            actual = {}
            for group, keys in [('normal', ['motion_pre_seconds', 'max_export_hours',
                                            'daily_export_retention_minutes']),
                                ('advanced', ['hls_max_cameras']),
                                ('storage', ['local_keep_days'])]:
                url = '/settings/storage?tab=settings' if group == 'storage' else '/settings?tab=' + group
                page.goto(origin + url)
                for key in keys:
                    actual[key] = page.locator(f'[name={key}]').first.input_value()
            print(tab, result.value.status, actual, flush=True)
            assert list(actual.values()) == ['11', '7', '90', '3', '4']
            browser.close()
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(10)


if __name__ == '__main__':
    if sys.argv[1] == '--serve':
        serve(sys.argv[2], sys.argv[3], int(sys.argv[4]))
    else:
        for group in ('normal', 'advanced'):
            check(Path(sys.argv[1]), group)
