"""Issue #10: standalone administration, stored status and real form semantics."""
import os
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch
import re
from urllib.parse import urlsplit
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.app import create_app
from akealens.auth_local import hash_password
from akealens.camera_info import setup_status_rows
from akealens.cameras import ProbeResult
from akealens.config import Settings
from akealens.crypto import Vault
from akealens.db import Database
from akealens.i18n import LANGUAGES, CATALOGS
from akealens.runtime_settings import FIELDS
from session_fixture import authenticate_fixture

BASE = Path(__file__).resolve().parents[1] / 'source' / 'akealens'
ADMIN_PATHS = ['/cameras', '/settings/users', '/settings', '/settings/storage', '/settings/checks']
LEGACY = {'/settings?tab=cameras': '/cameras', '/settings?tab=users': '/settings/users',
          '/settings?tab=storage': '/settings/storage', '/settings?tab=checks': '/settings/checks',
          '/storage': '/settings/storage', '/admin': '/settings/users'}


class AdminOverview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        key = Vault.generate_key()
        vault = Vault(key)
        self.db = db = Database(self.root / 'tapo.db')
        self.addCleanup(self.db.close)
        db.migrate()
        self.admin_id = db.add_user('local', 'admin', 'Admin', 'admin', hash_password('admin-fixture'))
        self.viewer_id = db.add_user('local', 'viewer', 'Viewer', 'user', hash_password('viewer-fixture'))
        self.cid = db.add_camera(self.admin_id, 'Camera with a long name', '192.168.1.4', 554, 2020,
                                 'stream1', vault.encrypt('local-user'), vault.encrypt('local-secret'))
        self.app = create_app(Settings(data_dir=self.root, secret_key='test-key', encryption_key=key,
                                       allow_private_hosts=True), db)
        self.app.testing = True
        self.state = self.app.extensions['akealens']
        self.state['resolver'] = lambda host, port: [(2, 1, 6, '', (host, 0))]
        self.state['probe'] = Mock(return_value=ProbeResult(True, True, False, 'mock failure'))
        self.state['tapo_control'] = Mock(return_value={'info': {'model': 'C200'}})
        self.admin, self.viewer = self.app.test_client(), self.app.test_client()
        for client, uid in ((self.admin,self.admin_id),(self.viewer,self.viewer_id)):
            with client.session_transaction() as sess:
                authenticate_fixture(db, sess, uid)
            db.save_preferences(uid, language='en')

    def drawer(self, response):
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        return html.split('<nav class="drawer-links"', 1)[1].split('</nav>', 1)[0]

    def test_build_migration_and_private_assets(self):
        manifest = self.admin.get('/api/frontend-build')
        build = manifest.json['build']
        self.assertIn('no-store', manifest.cache_control)
        for page in ['/', '/login', *ADMIN_PATHS]:
            response = self.admin.get(page, follow_redirects=True)
            self.assertTrue(response.cache_control.no_store)
            urls = re.findall(r'(?:src|href)="(/static/[^"]+)"', response.text)
            self.assertTrue(urls)
            self.assertTrue(all(url.startswith('/static/'+build+'/') for url in urls))
        with self.admin.get('/static/'+build+'/app.css') as current:
            self.assertTrue(current.cache_control.immutable)
            self.assertTrue(current.cache_control.private)
            with self.admin.get('/static/app.css?v=akealens-ui-46') as old:
                self.assertTrue(old.cache_control.no_store)
                self.assertEqual(old.data, current.data)
        stale = self.admin.get('/static/'+'0'*24+'/app.css')
        self.assertEqual(stale.status_code, 404)
        self.assertTrue(stale.cache_control.no_store)

    def test_cached_legacy_page_and_long_lived_tab(self):
        from threading import Thread
        from playwright.sync_api import sync_playwright, expect
        from werkzeug.serving import make_server

        legacy = [True]
        def serve(environ, respond):
            if legacy[0]:
                script = environ['PATH_INFO']=='/static/app.js'
                respond('200 OK', [('Content-Type', 'application/javascript' if script else 'text/html'),
                                   ('Cache-Control','max-age=3600')])
                return [b'window.oldAsset=true' if script else b'<script src="/static/app.js"></script>']
            return self.app(environ, respond)

        server = make_server('127.0.0.1', 0, serve)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            try:
                page = browser.new_page()
                page.clock.install()
                navigations = []
                page.on('framenavigated', lambda frame: navigations.append(frame.url))
                page.goto(origin+'/login')
                self.assertTrue(page.evaluate('window.oldAsset'))
                legacy[0] = False
                page.evaluate("localStorage.setItem('keep','yes')")
                page.reload()
                self.assertTrue(page.evaluate("!window.oldAsset && typeof window.akealensT==='function'"))
                notice = page.locator('#frontend-update')
                expect(notice).to_be_hidden()
                page.fill('#username','unsaved')
                self.app.view_functions['frontend_version'] = lambda: {'build':'0'*24}
                page.clock.fast_forward(301000)
                expect(notice).to_be_visible()
                page.clock.fast_forward(601000)
                expect(page.locator('#username')).to_have_value('unsaved')
                self.assertEqual(page.evaluate("localStorage.getItem('keep')"), 'yes')
                self.assertEqual(navigations, [origin+'/login']*2)
            finally:
                browser.close()

    def test_frontend_dependencies_removed(self):
        self.assertFalse((BASE/'static/vendor/now-ui-kit').exists())
        self.assertTrue((BASE/'static/vendor/material-icons/material-icons-outlined.woff2').is_file())
        self.assertTrue((BASE.parent/'licenses/now-ui-kit-MIT.txt').is_file())
        self.assertTrue((BASE.parent/'licenses/tapo-uploader-MIT.txt').is_file())
        for path in ('/', '/profile', *ADMIN_PATHS, '/?view=list', '/cameras/new', f'/cameras/{self.cid}'):
            html = self.admin.get(path).get_data(as_text=True)
            self.assertNotRegex(html, r'/static/[^" ]*(?:now-ui-kit|bootstrap|jquery|popper)')
        self.assertRegex(self.admin.get('/').get_data(as_text=True), r'/static/[a-f0-9]{24}/vendor/hls/hls.min.js')

    def test_navigation_legacy_routes_and_role_enforcement(self):
        paths = ['/', *ADMIN_PATHS, '/profile']
        for url in paths + ['/settings?tab=advanced', f'/cameras/{self.cid}', '/cameras/new']:
            with self.subTest(url=url):
                response = self.admin.get(url)
                drawer = self.drawer(response)
                self.assertEqual(re.findall(r'<a href="([^"]+)"', drawer), paths)
                active = url.split('?', 1)[0]
                if active.startswith('/cameras/'):
                    active = '/cameras'
                self.assertEqual(re.findall(r'<a href="([^"]+)"\s+aria-current="page"', drawer), [active])
                html=response.get_data(as_text=True)
                tabs = re.findall(r'<nav class="settings-tabs".*?</nav>',html,re.S)
                if url in ('/settings','/settings?tab=advanced'):
                    self.assertEqual(len(tabs),1)
                    self.assertEqual(re.findall(r'href="([^"]+)"',tabs[0]),['/settings','/settings?tab=advanced','/settings?tab=effective',
                                      '/admin/backup','/settings/integrations'])
                elif url == '/settings/storage':
                    self.assertEqual(len(tabs), 1)
                    self.assertEqual(re.findall(r'href="([^"]+)"', tabs[0]),
                                     ['/settings/storage', '/settings/storage?tab=settings'])
                    self.assertIn('href="/settings/storage" aria-current="page"', tabs[0])
                else:
                    self.assertEqual(tabs,[])
                self.assertIn('id="theme-toggle"',drawer)
                self.assertIn('id="ui-language"',drawer)
                self.assertIn('action="/logout"',drawer)
        for url, target in LEGACY.items():
            self.assertEqual(self.admin.get(url).location,target)
        for url in [*ADMIN_PATHS,*LEGACY,'/settings?tab=advanced',f'/cameras/{self.cid}/info','/cameras/new']:
            self.assertEqual(self.viewer.get(url).status_code,403,url)
            self.assertEqual(self.app.test_client().get(url).status_code,302,url)
        self.assertEqual(re.findall(r'<a href="([^"]+)"',self.drawer(self.viewer.get('/'))),['/','/profile'])
        self.state['probe'].assert_not_called()
        self.state['tapo_control'].assert_not_called()

    def role_form(self, role='user', operation='save', **extra):
        page = self.admin.get('/settings/roles?role=' + role)
        self.assertEqual(page.status_code, 200)
        revision = re.search('name="revision" value="([a-f0-9]+)"', page.text).group(1)
        return dict(csrf_token='test', admin_confirm_password='admin-fixture', role=role,
                    operation=operation, revision=revision, **extra)

    def test_disabled_camera_rejects_control_before_connection(self):
        with patch('akealens.live.move_camera') as move:
            url = f'/cameras/{self.cid}/live/ptz'
            self.assertEqual(self.viewer.post(url, data=dict(csrf_token='test', direction='up')).status_code, 404)
            move.assert_not_called()

    def test_account_mutation_rechecks_admin_after_password(self):
        def concurrent_revocation(*args):
            self.db.revoke_login_sessions(self.admin_id)
            return True

        with patch('akealens.admin.verify_password', side_effect=concurrent_revocation):
            response = self.admin.post(f'/admin/users/{self.viewer_id}/role',
                                       data=dict(csrf_token='test', role='admin', admin_confirm_password='fixture'))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.db.user_by_id(self.viewer_id)['role'], 'user')

    def test_role_additions_and_rename_keep_other_media_running(self):
        role, _, _ = self.db.save_role(None, 'Archive', {'local.1':['archive']})
        self.db.manage_user(self.viewer_id, role=role)
        with self.viewer.session_transaction() as sess:
            authenticate_fixture(self.db, sess, self.viewer_id)
            sid = sess['sid']
        lease = self.db.open_media_access(self.viewer_id, self.cid, sid)
        self.addCleanup(self.db.close_media_access, lease)
        with patch.dict(self.state, revoke_webrtc=Mock()), patch.object(self.state['exports'], 'invalidate') as exports:
            form = self.role_form(role, name='More', **{'camera-local.1':['archive','live']})
            self.admin.post('/settings/roles', data=form)
            self.assertTrue(lease.allowed())
            self.state['revoke_webrtc'].assert_not_called()
            exports.assert_not_called()
        self.assertEqual(self.viewer.get('/api/timeline/1').json['camera']['grants'], ['archive','live'])

    def test_camera_permissions_from_role_editor(self):
        cid = self.cid
        other = self.db.add_camera(0, 'Second lens', '192.168.1.5', 554, 2020, 'stream1', 'u', 'p')
        user_form = '/settings/roles'
        self.assertIn('Second lens', self.admin.get(user_form).text)
        self.assertIn(user_form, self.admin.get(f'/cameras/{cid}').text)
        self.assertIn(user_form, self.admin.get('/settings/users').text)
        self.assertEqual(self.viewer.get(user_form).status_code, 403)
        form = self.role_form(**{f'camera-local.{other}': ['live', 'archive']})
        self.assertEqual(self.viewer.post(user_form, data=form).status_code, 403)
        self.assertEqual(self.admin.post(user_form, data={'operation': 'reset'}).status_code, 400)
        self.admin.post(user_form, data={**form, 'admin_confirm_password': 'wrong'})
        self.assertIsNotNone(self.db.camera_for_user(self.viewer_id, cid))
        self.admin.post(user_form, data=form)
        for path in ('/', '/?view=list', '/profile'):
            self.assertNotIn('Camera with a long name', self.viewer.get(path).get_data(as_text=True))
        for path in (f'/api/timeline/{cid}', f'/api/timeline/{cid}/preview/2026-12-12/sample.mp4',
                     f'/media/{cid}/2026-12-12/sample.mp4', f'/pending/{cid}/20261212/093000.mp4',
                     f'/cameras/{cid}/live', f'/cameras/{cid}/live/{"0" * 32}/index.m3u8'):
            self.assertEqual(self.viewer.get(path).status_code, 404, path)
        for path in (f'/api/export/{cid}', f'/cameras/{cid}/webrtc', f'/cameras/{cid}/live/start',
                     f'/cameras/{cid}/live/ptz'):
            self.assertEqual(self.viewer.post(path, data=form).status_code, 404, path)
        self.assertEqual(self.viewer.get(f'/cameras/{cid}/info').status_code, 403)
        self.assertIsNotNone(self.db.camera_for_user(self.viewer_id, other))
        self.admin.post(user_form, data=self.role_form(operation='reset'))
        self.assertIsNotNone(self.db.camera_for_user(self.viewer_id, cid))
        for role in ('user', 'admin'):
            self.assertEqual(self.admin.post(user_form, data={**form, 'role': role,
                                                             'operation': 'delete'}).status_code, 400)

    def test_role_review_detects_activation_before_permanent_access_is_granted(self):
        url = '/settings/roles'
        user = self.db.add_user('local', 'visitor', 'Visitor', 'user')
        self.db.manage_user(user, active=False)
        self.assertIn('visitor (Deactivated)', self.admin.get(url).text)
        self.assertIsNone(self.db.camera_for_user(user, self.cid))
        form = self.role_form(**{f'camera-local.{self.cid}': ['archive','purge']})
        self.db.manage_user(user, active=True)
        self.assertNotIn('visitor (Deactivated)', self.admin.get(url).text)
        self.admin.post(url, data=form)
        grants = self.db.camera_for_user(user, self.cid)['grants']
        self.assertIn('delete', grants)
        self.assertNotIn('purge', grants)

    def test_local_deletion_permissions_require_archive_and_explicit_permanent_grant(self):
        url = '/settings/roles'
        key = f'camera-local.{self.cid}'
        for rights in [[], ['delete'], ['purge'], ['delete','purge']]:
            self.admin.post(url, data=self.role_form(**{key: ['archive', *rights]}))
            self.assertEqual(set(self.db.rights('user', self.cid)), {'archive', *rights})
        self.admin.post(url, data=self.role_form(**{key: ['live', 'delete', 'purge', 'export']}))
        self.assertEqual(self.db.rights('user', self.cid), ('live',))
        self.admin.post(url, data=self.role_form(operation='reset'))
        self.assertIn('delete', self.db.rights('user', self.cid))
        self.assertNotIn('purge', self.db.rights('user', self.cid))
        role, _, _ = self.db.save_role(None, 'Review', {f'local.{self.cid}': ['archive', 'purge']})
        html = self.admin.get(url + '?role=' + role + '&copy=1').text
        self.assertNotRegex(html, r'value="purge" data-right[^>]*checked')
        new = self.db.add_camera(0, 'Other', 'localhost', 554, 2020, 'stream2', 'u', 'p')
        self.assertFalse(self.db.rights(role, new))
        self.assertNotIn('purge', self.db.rights('user', new))

    def test_create_edit_duplicate_reassign_and_delete_role(self):
        url = '/settings/roles'
        key = f'camera-local.{self.cid}'
        self.assertEqual(self.admin.get(url + '?role=new').text.split('data-rights>')[1].count('checked'), 0)
        new = self.role_form('new', name='Lobby', **{key: ['live', 'export']})
        self.admin.post(url, data=new)
        role = next(key for key, name in self.db.role_names().items() if name == 'Lobby')
        self.assertEqual(self.db.rights(role, self.cid), ('live',))
        self.admin.post(url, data=self.role_form(role, 'copy', name='Visitors', **{key: ['live']}))
        self.assertIn('Visitors', self.db.role_names().values())
        assigning = dict(role=role, admin_confirm_password='admin-fixture', csrf_token='test')
        self.admin.post(f'/admin/users/{self.admin_id}/role', data=assigning)
        self.assertEqual(self.db.user_by_id(self.admin_id)['role'], 'admin')
        self.admin.post(f'/admin/users/{self.viewer_id}/role', data=assigning)
        self.assertIn('viewer', self.admin.get(url+'?role='+role).text)
        self.assertEqual(self.viewer.get('/').status_code, 302)
        self.admin.post(url, data=self.role_form(role, 'delete'))
        self.assertIn(role, self.db.role_names())
        self.admin.post(url, data=self.role_form(role, name='Archive', **{key: ['archive']}))
        self.assertEqual(self.db.role_names()[role], 'Archive')
        self.assertEqual(self.db.rights(role, self.cid), ('archive',))
        self.admin.post(f'/admin/users/{self.viewer_id}/role', data={**assigning, 'role': 'user'})
        self.admin.post(url, data=self.role_form(role, 'delete'))
        self.assertNotIn(role, self.db.role_names())

    def test_live_only_and_archive_only_during_current_session(self):
        cid = self.cid
        key = f'camera-local.{cid}'
        form = self.role_form(**{key:['live']})
        self.admin.post('/settings/roles', data=form)
        self.assertEqual(self.viewer.get(f'/api/timeline/{cid}').json['events'], [])
        self.assertEqual(self.viewer.get('/?view=list&camera='+str(cid)).status_code, 404)
        self.assertEqual(self.viewer.post(f'/cameras/{cid}/live/ptz', data=form).status_code, 404)
        self.assertEqual(self.viewer.post(f'/cameras/{cid}/webrtc', data={**form, 'quality':'talk'}).status_code, 404)
        with self.viewer.session_transaction() as sess:
            sid = sess['sid']
        self.assertTrue(self.db.hls_allowed(self.viewer_id, cid, sid))
        self.admin.post('/settings/roles', data=self.role_form(**{key:['archive']}))
        self.assertFalse(self.db.hls_allowed(self.viewer_id, cid, sid))
        self.admin.post('/settings/roles', data=form)  # stale editor must not restore live
        self.assertEqual(self.viewer.get(f'/cameras/{cid}/live').status_code, 404)
        self.assertEqual(self.viewer.get('/?view=list&camera='+str(cid)).status_code, 200)
        self.assertEqual(self.viewer.post(f'/api/export/{cid}', data=form).status_code, 404)
        other = self.db.add_camera(0, 'Other', 'localhost', 554, 2020, 'stream1', 'u', 'p')
        self.assertTrue(self.db.camera_for_user(self.viewer_id, other, 'ptz'))

    def test_role_and_share_matrix_mobile_desktop(self):
        from playwright.sync_api import sync_playwright
        from threading import Thread
        from werkzeug.serving import make_server

        self.db.add_camera(0, 'Second lens', 'localhost', 554, 2020, 'stream1', 'u', 'p')
        # Exercise an existing share independently of the new pairing flow.
        fed = self.state['federation']
        code = fed.issue(self.db.user_by_id(self.admin_id), 'Edge', {'1': ['live']})
        fed.accept(dict(code=code, action='pair', site='a' * 32, name='Controller'))
        server = make_server('127.0.0.1', 0, self.app, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        cookie = self.app.config["SESSION_COOKIE_NAME"]
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            page = browser.new_page(has_touch=True, is_mobile=True)
            page.set_default_timeout(5000)
            page.context.add_cookies([dict(name=cookie, value=self.admin.get_cookie(cookie).value, url=origin)])
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            for lang in LANGUAGES:
                self.db.save_preferences(self.admin_id, language=lang)
                for path in ('/settings/roles?role=new', '/settings/federation'):
                    with self.subTest(lang=lang, path=path):
                        page.goto(origin + path)
                        self.assertEqual(page.locator('html').get_attribute('lang'), lang)
                        for width in (1280, 768, 320):
                            page.set_viewport_size(dict(width=width, height=720))
                            self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
                        local = path.startswith('/settings/roles')
                        scope = page.locator('[data-rights]' if local else '[data-site-share] [data-rights]')
                        all_rights = scope.locator('[data-bulk=all]')
                        self.assertEqual(scope.locator('[value=export], [data-right][value^=ptz]').count(), 0)
                        self.assertEqual(scope.locator('select').count(), 0)
                        levels = scope.locator('[data-ptz-value]')
                        control = scope.locator('[data-ptz=control]').first
                        management = scope.locator('[data-ptz=management]').first
                        self.assertEqual(levels.count(), 2)
                        self.assertEqual(levels.first.input_value(), 'off')
                        management.tap()
                        self.assertTrue(control.is_checked() and management.is_checked())
                        self.assertEqual(levels.first.input_value(), 'management')
                        control.press('Space')
                        self.assertFalse(control.is_checked() or management.is_checked())
                        control.tap()
                        self.assertEqual(levels.first.input_value(), 'control')
                        self.assertTrue(scope.locator('[data-right][value=live]').first.is_checked())
                        scope.locator('[data-right][value=live]').first.uncheck()
                        self.assertEqual(levels.first.input_value(), 'off')
                        if local:
                            self.assertEqual(page.locator('[data-right][value=purge]:checked').count(), 0)
                            self.assertFalse(page.locator('[data-right]:checked').count())
                            self.assertEqual(page.locator('[data-preset], [data-presets]').count(), 0)
                            row = page.locator('[data-camera-row]').first
                            self.assertEqual(page.locator('[data-camera-row] output, .rights-preview').count(), 0)
                            live = row.locator('[data-right][value=live]')
                            archive = row.locator('[data-right][value=archive]')
                            live.tap()
                            self.assertEqual(page.locator('[data-right]:checked').count(), 1)
                            self.assertTrue(live.is_checked())
                            archive.press('Space')
                            self.assertEqual(page.locator('[data-right]:checked').count(), 2)
                            self.assertTrue(archive.is_checked())
                            self.assertEqual(row.locator('[value=purge]:checked').count(), 0)
                            live.tap()
                            archive.press('Space')
                            self.assertEqual(row.locator('[data-right]:checked').count(), 0)
                        else:
                            self.assertEqual(scope.locator('[data-individual]').count(), 4)
                            for action in ('purge', 'delete'):
                                self.assertTrue(scope.locator(f'[data-bulk=function][value={action}]').is_disabled())
                        per_camera = 4 if local else 3
                        if not all_rights.is_checked():
                            all_rights.tap()
                        self.assertEqual(scope.locator('[data-right]:checked').count(), 2*per_camera)
                        self.assertFalse(scope.locator('[data-individual]:checked').count())
                        self.assertEqual(levels.first.input_value(), 'off')
                        scope.locator('[data-bulk=function][value=live]').press('Space')
                        self.assertEqual(scope.locator('[data-right]:checked').count(), 2*per_camera-4)
                        self.assertTrue(all_rights.evaluate('el=>el.indeterminate'))
                        scope.locator('[data-right][value=talk]').first.tap()
                        self.assertEqual(scope.locator('[data-right]:checked').count(), 2*per_camera-2)
                        scope.locator('[data-bulk=site]').tap()
                        self.assertEqual(scope.locator('[data-right]:checked').count(), 2*per_camera)
                        scope.locator('[data-bulk=camera]').first.tap()
                        self.assertEqual(scope.locator('[data-right]:checked').count(), per_camera)
                        scope.locator('[data-right][value=archive]').first.tap()
                        self.assertEqual(scope.locator('[data-right]:checked').count(), per_camera+1)
                        if local:
                            page.locator('[data-bulk=function][value=purge]').tap()
                            self.assertEqual(page.locator('[data-right][value=purge]:checked').count(), 2)
                            page.locator('[data-bulk=function][value=archive]').tap()
                            self.assertFalse(page.locator('[data-right][value=purge]:checked,[data-right][value=delete]:checked').count())
                            page.locator('[data-right][value=purge]').first.tap()
                            self.assertTrue(page.locator('[data-right][value=archive]').first.is_checked())
            self.assertFalse(errors)
            browser.close()

    def test_hls_profile_admin_form_and_live_label(self):
        settings = self.state['settings']
        before = settings.recording_signature()
        form = dict(csrf_token='test',tab='advanced',action='save')
        for field in FIELDS:
            if field.group == 'advanced':
                value = settings.snapshot()[field.key]
                form[field.key] = str(int(value) if field.kind == 'bool' else value)
        self.assertEqual(settings.hls_max_cameras,8)
        for limit,expected in [(2,2),(0,2),(9,2),(8,8),(1,1)]:
            form['hls_max_cameras']=str(limit)
            self.admin.post('/settings',data=form)
            self.assertEqual(settings.hls_max_cameras,expected)
            self.assertEqual(settings.recording_signature(),before)
        for profile,expected in [('HD','HD'),('invalid','HD'),('SD','SD')]:
            form['hls_profile'] = profile
            self.assertEqual(self.viewer.post('/settings',data=form).status_code,403)
            self.admin.post('/settings',data=form)
            self.assertEqual(settings.hls_profile,expected)
            self.assertEqual(settings.recording_signature(),before)
            self.assertIn(f'value="hls">HLS · {expected}</option>',self.admin.get('/').text)
            self.assertIn(f'value="{expected}" selected',self.admin.get('/settings?tab=advanced').text)

    def test_hls_grants_expire_and_revocation_wins_during_read(self):
        db = self.db
        db.add_camera(self.admin_id,'Second','192.168.1.98',554,2020,'stream1','u','p')
        url = f'/cameras/{self.cid}/live/' + 'a'*32 + '/seg-00000001.ts'
        with patch.object(db, 'camera_session_expiry', wraps=db.camera_session_expiry) as lookup, \
                patch.object(self.state['live_manager'], 'get', return_value=(b'video',200)) as read:
            for _ in range(4):
                self.assertEqual(self.viewer.get(url).data,b'video')
            self.assertEqual(lookup.call_count,1)
            self.assertEqual(self.admin.get(url).status_code,200)
            self.assertEqual(lookup.call_count,2)
            import time
            with patch('akealens.db.time.monotonic',return_value=time.monotonic()+61):
                self.assertEqual(self.viewer.get(url).status_code,200)
            self.assertEqual(lookup.call_count,3)
            def revoke(*args):
                db.save_role('user', 'user', {f'local.{self.cid}': []})
                return b'video',200
            read.side_effect=revoke
            self.assertEqual(self.viewer.get(url).status_code,404)
            read.reset_mock()
            self.assertEqual(self.viewer.get(url).status_code,404)
            read.assert_not_called()
            read.side_effect=None
            self.assertEqual(self.admin.get(url).status_code,200)
            with self.admin.session_transaction() as session:
                db.revoke_login_session(self.admin_id,session['sid'])
            self.assertNotEqual(self.admin.get(url).status_code,200)

    def test_live_diagnostics_are_admin_only(self):
        path = f'/api/live/diagnostics/{self.cid}'
        self.assertEqual(self.viewer.get(path).status_code, 403)
        self.assertEqual(self.admin.get(path).status_code, 403)
        self.assertNotIn('id="nvr-report"', self.admin.get('/', follow_redirects=True).text)
        other = self.db.add_user('local', 'second', 'Second', 'admin', hash_password('second-fixture'))
        form = dict(csrf_token='test', enabled='1')
        self.assertEqual(self.viewer.post('/diagnostics/advanced', data=form).status_code, 403)
        tools = '/diagnostics?tab=tools'
        self.assertNotIn('id="advanced-diagnostics"', self.admin.get('/diagnostics').text)
        self.assertNotIn('id="advanced-diagnostics"', self.admin.get(tools).text)
        self.assertNotIn('id="advanced-diagnostics"', self.viewer.get('/profile').text)
        settings = self.admin.get('/profile').text
        self.assertEqual(settings.count('id="advanced-diagnostics"'), 1)
        self.assertIn('data-help-key="advanced_diagnostics"', settings)
        self.assertNotIn('id="advanced-hint"', settings)
        saved = self.admin.post('/diagnostics/advanced', data=form)
        self.assertEqual(saved.status_code, 303)
        self.assertTrue(saved.location.endswith('/profile#advanced-diagnostics'))
        self.assertIn('data-enabled="1" data-viewer=', self.admin.get('/profile').text)
        self.assertFalse(self.db.preferences(other).get('advanced_diagnostics'))
        self.assertIn('id="nvr-report"', self.admin.get('/', follow_redirects=True).text)
        self.assertIn('id="live-history"', self.admin.get('/diagnostics').text)
        response = self.admin.get(path)
        self.assertEqual(response.status_code,200)
        self.assertEqual(set(response.get_json()), {'signals','busy','active','errors','lock_ms','upstream_ms','last_rejection','hls_slots'})
        self.assertIn('no-store',response.headers['Cache-Control'])
        self.admin.post('/diagnostics/advanced', data=dict(csrf_token='test'))
        self.assertEqual(self.admin.get(path).status_code, 200)
        self.admin.post('/diagnostics/advanced', data=dict(csrf_token='test', enabled='0'))
        self.assertEqual(self.admin.get(path).status_code, 403)
        self.assertNotIn('id="live-history"', self.admin.get('/diagnostics').text)

    def test_hls_start_rechecks_edit_during_resolution(self):
        from unittest.mock import patch
        manager = self.state['live_manager']
        def resolve(host, port):
            self.db.set_camera_status(self.cid, host='192.168.1.99')
            return [(2, 1, 6, '', (host, 0))]
        resolver = self.state['resolver'] = Mock(side_effect=resolve)
        with patch.object(manager, 'start') as start:
            url = f'/cameras/{self.cid}/live/start'
            self.assertEqual(self.admin.post(url, data={'csrf_token':'test'}).status_code, 503)
            resolver.assert_not_called()
            start.assert_not_called()
            self.db.set_camera_status(self.cid, enabled=1)
            self.assertEqual(self.admin.post(url, data={'csrf_token':'test'}).status_code, 409)
            resolver.assert_called_once()
            start.assert_not_called()
            self.db.add_camera(0, 'Second', '192.168.1.98', 554, 2020, 'stream1', 'u', 'p')
            self.db.save_role('user', 'user', {f'local.{self.cid}': []})
            self.assertEqual(self.viewer.post(url, data={'csrf_token':'test'}).status_code, 404)
            start.assert_not_called()

    def test_credential_defaults_encrypted_inheritance_rotation_and_overrides(self):
        db, vault = self.db, self.state['vault']
        old_tapo = 'old-individual-tapo'
        db.set_talk_secret(self.cid, vault.encrypt(old_tapo))
        csrf = {'csrf_token': 'test', 'confirm': 'yes'}
        local = '/settings/camera-credentials/local'
        tapo = '/settings/camera-credentials/tapo'
        self.assertEqual(self.viewer.post(local, data={**csrf, 'source': self.cid}).status_code, 403)
        self.assertIsNone(db.credential_default('local'))
        self.admin.post(local, data={**csrf, 'source': self.cid})
        self.admin.post(tapo, data={**csrf, 'source': self.cid})
        self.assertEqual(vault.decrypt(db.credential_default('local')['password_enc']), 'local-secret')
        self.assertEqual(vault.decrypt(db.credential_default('tapo')['password_enc']), old_tapo)
        next_form = {'csrf_token': 'test', 'name': 'Inheriting camera', 'host': '192.168.1.8',
                     'stream': 'stream1', 'local_mode': 'default', 'tapo_mode': 'default'}
        new = self.admin.post('/cameras/new', data=next_form)
        self.assertEqual(new.status_code, 302)
        inherited = int(new.location.rstrip('/').split('/')[-1])
        self.assertTrue(db.camera_by_id(inherited)['inherit_local'])
        self.assertTrue(db.camera_by_id(inherited)['inherit_tapo'])
        self.assertEqual(vault.decrypt(db.camera_by_id(inherited)['password_enc']), 'local-secret')
        self.assertEqual(vault.decrypt(db.talk_secret(inherited)), old_tapo)
        self.assertEqual(db._one('SELECT password_enc FROM cameras WHERE id=?', (inherited,))['password_enc'], '')

        from unittest.mock import patch
        with patch.object(self.state['live_manager'], 'invalidate') as invalidate:
            self.admin.post(local, data={**csrf, 'password': 'rotated-local', 'affected': inherited})
            invalidate.assert_called_once_with([inherited])
        gateway = Mock()
        with patch.dict(self.state, gateway=gateway):
            self.admin.post(tapo, data={**csrf, 'password': old_tapo, 'affected': inherited})
            self.admin.post(tapo, data={**csrf, 'source': self.cid, 'affected': inherited})
            gateway.revoke.assert_not_called()
            self.admin.post(tapo, data={**csrf, 'password': 'rotated-tapo', 'affected': inherited})
            gateway.revoke.assert_called_once_with(camera_id=inherited)
        self.assertEqual(vault.decrypt(db.camera_for_user(self.admin_id, inherited)['password_enc']), 'rotated-local')
        self.assertEqual(vault.decrypt(db.talk_secret(inherited)), 'rotated-tapo')
        self.assertEqual(vault.decrypt(db.camera_by_id(self.cid)['password_enc']), 'local-secret')
        self.assertEqual(vault.decrypt(db.talk_secret(self.cid)), old_tapo)

        self.admin.post(f'/cameras/{inherited}', data={**next_form, 'local_mode': 'individual',
                                                     'camera_user': 'other-user', 'camera_password': 'other-local'})
        self.assertFalse(db.camera_by_id(inherited)['inherit_local'])
        self.assertTrue(db.camera_by_id(inherited)['inherit_tapo'])
        self.assertEqual(vault.decrypt(db.camera_by_id(inherited)['password_enc']), 'other-local')
        self.admin.post(f'/cameras/{inherited}/talk-settings',
                        data={'csrf_token': 'test', 'password': 'other-tapo'})
        self.assertFalse(db.camera_by_id(inherited)['inherit_tapo'])
        self.assertEqual(vault.decrypt(db.talk_secret(inherited)), 'other-tapo')
        self.admin.post(f'/cameras/{inherited}/talk-settings',
                        data={'csrf_token': 'test', 'tapo_mode': 'default'})
        self.admin.post(f'/cameras/{inherited}', data=next_form)
        self.assertTrue(db.camera_by_id(inherited)['inherit_local'])
        self.assertEqual(vault.decrypt(db.talk_secret(inherited)), 'rotated-tapo')
        self.admin.post(local, data={**csrf, 'password': 'stale-update'})
        self.assertEqual(vault.decrypt(db.camera_by_id(inherited)['password_enc']), 'rotated-local')
        for url in ('/settings', '/settings/checks', f'/cameras/{inherited}', '/cameras/new'):
            text = self.admin.get(url).get_data(as_text=True)
            for secret in ('rotated-local', 'rotated-tapo', 'other-local', 'other-tapo', old_tapo, 'local-secret'):
                self.assertNotIn(secret, text)
        self.state['tapo_control'].assert_not_called()

    def test_unchanged_local_defaults_preserve_activation(self):
        db, cid = self.db, self.cid
        db.change_credential_default('local', None, None, cid, set())
        db.set_camera_status(cid, inherit_local=1, enabled=1)
        stored = db.credential_default('local')
        other = db.add_camera(0, 'Source', 'localhost', 554, 2020, 'stream1',
                              self.state['vault'].encrypt('local-user'), self.state['vault'].encrypt('local-secret'))
        def save(**fields):
            return self.admin.post('/settings/camera-credentials/local',
                data=dict(csrf_token='test', confirm='yes', affected=cid, **fields))
        gateway = Mock()
        with patch.dict(self.state, gateway=gateway), patch.object(self.state['live_manager'], 'invalidate') as invalidate:
            for form in (dict(username='local-user'), dict(password='local-secret'), dict(source=other)):
                self.assertEqual(save(**form).status_code, 302)
                self.assertEqual(db.credential_default('local'), stored)
                self.assertTrue(db.camera_by_id(cid)['enabled'])
            invalidate.assert_not_called()
            gateway.revoke.assert_not_called()
            self.assertEqual(save(password='different').status_code, 302)
            self.assertFalse(db.camera_by_id(cid)['enabled'])
            invalidate.assert_called_once_with([cid])
            gateway.revoke.assert_called_once_with(camera_id=cid)

    def test_activation_matches_tested_connection(self):
        db, cid = self.db, self.cid
        url = f'/cameras/{cid}/test'
        post = lambda **extra: self.admin.post(url, data=dict(csrf_token='test', **extra))
        success = ProbeResult(True, True, True, 'ok')
        self.state['probe'] = lambda ctx: success
        self.assertEqual(post(setup='1').status_code, 303)
        self.assertFalse(db.camera_by_id(cid)['enabled'])
        original = db.save_camera_check

        def edit_after(*args, **kwargs):
            accepted = original(*args, **kwargs)
            self.assertTrue(db.camera_by_id(cid)['enabled'])
            db.set_camera_status(cid, stream='stream2', enabled=0, status='changed')
            return accepted

        with patch.object(db, 'save_camera_check', edit_after):
            response = post()
        self.assertEqual(response.status_code, 409)
        self.assertNotIn(b'<strong>Connection OK.', response.data)
        self.assertFalse(db.camera_by_id(cid)['enabled'])
        self.assertEqual(post().status_code, 200)
        self.state['probe'] = lambda ctx: ProbeResult(False, False, False, 'failed')
        self.assertEqual(post().status_code, 200)
        self.assertTrue(db.camera_by_id(cid)['enabled'])
        db.change_credential_default('local', None, None, cid, set())
        db.set_camera_status(cid, enabled=0, inherit_local=1)
        for change in (lambda: db.set_camera_status(cid, host='192.168.1.25'),
                       lambda: db.change_credential_default('local', None, self.state['vault'].encrypt('new'), None, {cid}),
                       lambda: db.begin_camera_deletion(cid, self.root)):
            def probe(ctx):
                change()
                return success
            self.state['probe'] = probe
            self.assertEqual(post().status_code, 409)
            self.assertFalse(db.camera_by_id(cid)['enabled'])

    def test_new_camera_access_before_activation(self):
        db = self.db
        other = db.add_camera(0, 'Other', 'localhost', 554, 2020, 'stream1', 'u', 'p')
        db.save_role('user', 'user', {f'local.{self.cid}': []})
        self.assertIsNone(db.camera_for_user(self.viewer_id, self.cid))
        for lang in LANGUAGES:
            self.db.save_preferences(self.admin_id, language=lang)
            for path in ('/cameras/new', f'/cameras/{other}'):
                html = self.admin.get(path).text.split('<body', 1)[1]
                self.assertIn(CATALOGS[lang]['camera_sharing'], html)
            self.assertIn('href="/settings/roles"', html)
        for enabled in (0, 1):
            db.set_camera_status(other, enabled=enabled)
            self.assertTrue(db.camera_for_user(self.viewer_id, other))
            self.assertTrue(db.camera_for_user(self.admin_id, other))
        db._run('UPDATE users SET active=0 WHERE id=?', (self.viewer_id,))
        self.assertIsNone(db.camera_for_user(self.viewer_id, other))

    def record_statuses(self):
        camera=self.db.camera_by_id(self.cid)
        self.db.save_camera_check(camera,None,'stream',False,{'tcp':True,'rtsp':True,'onvif':False})
        self.db.save_camera_check(camera,None,'camera',True,{'info':{'model':'C200'}})
        secret=self.state['vault'].encrypt('tapo-password')
        self.db.set_talk_secret(self.cid,secret)
        self.db.save_camera_check(camera,secret,'tapo',False,{'error':'camera_info_auth_failed'})
        return camera

    def test_ping_toggle_admin_only(self):
        settings = self.state['settings']
        data = dict(csrf_token='test', tab='advanced', action='save', confirm='yes', ping_present='1')
        for f in FIELDS:
            if f.group == 'advanced' and f.key != 'ping_history':
                value = settings.snapshot()[f.key]
                data[f.key] = str(int(value) if f.kind == 'bool' else value)
        self.assertEqual(self.viewer.post('/settings', data=data).status_code, 403)
        self.assertTrue(self.state['ping_history'].enabled)
        self.admin.post('/settings', data=data)
        self.assertTrue(self.state['ping_history'].enabled)
        url = '/diagnostics/ping'
        self.assertEqual(self.viewer.post(url,data=data).status_code,403)
        self.assertEqual(self.admin.post(url,data={}).status_code,400)
        self.admin.post(url,data={'csrf_token':'test','enabled':'0'})
        self.assertFalse(self.state['ping_history'].enabled)
        self.db.set_camera_status(self.cid, enabled=1)
        self.assertIn('#ping_history', self.admin.get('/diagnostics').text)
        self.admin.post(url, data={'csrf_token':'test', 'action':'reset'})
        self.assertTrue(self.state['ping_history'].enabled)

    def test_storage_review_mobile_cancel_and_changed_risk(self):
        from playwright.sync_api import sync_playwright
        import re
        from akealens.impact import GB
        settings = self.state['settings']
        before = settings.snapshot()
        values = dict(csrf_token='test',tab='storage',action='save',confirm='yes')
        for f in FIELDS:
            if f.group=='storage':
                v = before[f.key]
                values[f.key] = str(int(v) if f.kind=='bool' else v)
        values['disk_min_free_gb']='50'
        with patch('akealens.impact._free_bytes',return_value=400*GB):
            result = self.admin.post('/settings',data=values)
        self.assertEqual(result.status_code,200)
        self.assertIn(CATALOGS['en']['impact_safe'],result.text)
        self.assertIs(settings.snapshot(),before)
        with sync_playwright() as api:
            browser = api.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),
                args=['--no-sandbox','--disable-dev-shm-usage'])
            page = browser.new_page(viewport={'width':320,'height':690},is_mobile=True,has_touch=True)
            def serve(route):
                path = urlsplit(route.request.url).path
                res = result if path=='/review' else self.admin.get(path)
                route.fulfill(status=res.status_code,body=res.get_data(),content_type=res.content_type)
                res.close()
            page.route('**/*',serve)
            page.goto('http://akealens.test/review')
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
            page.locator('.settings-actions a').focus()
            page.keyboard.press('Enter')
            page.wait_for_url('**/settings/storage?tab=settings')
            self.assertIs(settings.snapshot(),before)
            browser.close()
        values['review']=re.search('name="review" value="([^"]+)"',result.text)[1]
        with patch('akealens.impact._free_bytes',return_value=GB):
            changed = self.admin.post('/settings',data=values)
            self.assertIn(CATALOGS['en']['impact_stale'],changed.text)
            self.assertIs(settings.snapshot(),before)
            values['review']=re.search('name="review" value="([^"]+)"',changed.text)[1]
            self.assertEqual(self.admin.post('/settings',data=values).status_code,302)
            self.assertEqual(settings.disk_min_free_gb,50)

    def test_scoped_settings_updates(self):
        from akealens.runtime_settings import RuntimeSettings
        settings = self.state['settings']
        settings.save({'daily_export_enabled': True, 'motion_post_seconds': 0})
        form = dict(csrf_token='test', action='save', tab='normal',
                    motion_events='IsMotion', motion_pre_seconds='12', motion_post_seconds='0',
                    local_keep_days='30', local_quota_gb='0')
        with patch('akealens.settings_page.estimate') as estimate:
            self.assertEqual(self.admin.post('/settings', data=form).status_code, 302)
            loaded = RuntimeSettings(settings.base)
            self.assertTrue(loaded.daily_export_enabled)
            self.assertEqual(loaded.motion_pre_seconds, 12)
            self.assertEqual(loaded.motion_post_seconds, 0)
            self.assertEqual(set(loaded.overrides), {'daily_export_enabled', 'motion_pre_seconds',
                                                     'motion_post_seconds'})
            revision = re.search('name="revision" value="([^"]+)"', self.admin.get('/settings').text)[1]
            patch_form = dict(csrf_token='test', action='save', tab='normal', revision=revision)
            self.admin.post('/settings', data=dict(patch_form, daily_export_enabled='0'))
            self.assertFalse(RuntimeSettings(settings.base).daily_export_enabled)
            saved = settings.snapshot()
            self.admin.post('/settings', data=dict(patch_form, motion_post_seconds='60'))
            self.assertIs(settings.snapshot(), saved)
            self.admin.post('/settings', data=dict(form, tab='advanced', buffer_segment_seconds='9',
                                                   max_clip_seconds='121'))
            self.assertIs(settings.snapshot(), saved)
            estimate.assert_not_called()

    def reset_revision(self, group='tools'):
        url = '/diagnostics?tab=tools' if group == 'tools' else '/settings?tab=' + group
        return re.search('name="revision" value="([^"]+)"', self.admin.get(url).text)[1]

    def test_diagnostic_partial_edit(self):
        settings = self.state['settings']
        form = dict(csrf_token='test', action='save')
        self.admin.post('/diagnostics/options', data=dict(form, integrity_enabled='1', rec_enabled='1'))
        self.admin.post('/diagnostics/options', data=dict(form, ping_history='0'))
        self.assertTrue(self.state['integrity'].enabled)
        self.assertTrue(settings.rec_enabled)
        self.assertFalse(settings.ping_history)
        self.assertTrue(settings.log_keep)
        with patch.object(self.state['integrity'], 'set_enabled', side_effect=OSError):
            self.admin.post('/diagnostics/options', data=dict(form, integrity_enabled='0', rec_enabled='0'))
        self.assertTrue(settings.rec_enabled)
        self.assertTrue(self.state['incidents'].enabled)
        self.admin.post('/diagnostics/options', data=dict(form, action='reset', revision=self.reset_revision()))
        self.assertFalse(settings.rec_enabled)
        self.assertFalse(self.state['integrity'].enabled)

    def test_diagnostic_settings_save_reset_and_validation(self):
        from akealens.application_log import history
        from akealens.runtime_settings import RuntimeSettings
        settings = self.state['settings']
        url = '/diagnostics/options'
        form = dict(csrf_token='test', action='save', log_mode='2', log_capacity='2500')
        self.assertEqual(self.viewer.post(url, data=form).status_code, 403)
        self.assertEqual(self.admin.post(url, data={**form, 'log_capacity':'4500'}).status_code, 400)
        self.assertFalse(self.state['integrity'].enabled)
        self.assertFalse(self.state['incidents'].enabled)
        settings.save({'motion_state_timeout': 360})
        self.addCleanup(history.configure, RuntimeSettings(settings.base))
        self.admin.post(url, data=dict(form, ping_history='1', integrity_enabled='1',
                                      rec_enabled='1', log_keep='1'))
        self.assertEqual(set(settings.overrides), {'motion_state_timeout', 'log_mode', 'log_capacity','rec_enabled'})
        for mask in range(8):
            flags = {key:str(int(bool(mask & (1 << i)))) for i,key in
                     enumerate(('ping_history','integrity_enabled','rec_enabled'))}
            flags['log_keep'] = '0'
            self.assertEqual(self.admin.post(url, data={**form, **flags}).status_code, 303)
            saved = RuntimeSettings(settings.base)
            self.assertEqual(saved.ping_history, bool(mask & 1))
            self.assertEqual(self.state['integrity'].enabled, bool(mask & 2))
            self.assertEqual(self.state['incidents'].enabled, bool(mask & 4))
            self.assertEqual(saved.rec_enabled, bool(mask & 4))
            self.assertFalse(saved.log_keep)
            self.assertEqual((history.mode, history.rows.maxlen), (2, 2500))
        self.admin.post(url, data=form)
        self.assertEqual(self.admin.post(url, data=dict(csrf_token='test',action='reset',revision=self.reset_revision())).status_code, 303)
        self.assertFalse(self.state['integrity'].enabled)
        self.assertEqual(settings.overrides, {'motion_state_timeout':360})
        self.assertEqual((history.mode, history.rows.maxlen), (0, 5000))

    def test_diagnostic_controls(self):
        from akealens.application_log import history
        url = '/diagnostics/options'
        form = dict(csrf_token='test',action='recorder',rec_enabled='0')
        self.assertEqual(self.viewer.post(url,data=form).status_code,403)
        self.assertEqual(self.admin.post(url,data=form).status_code,303)
        self.assertFalse(self.state['incidents'].enabled)
        self.assertEqual(self.admin.post('/settings/recorder',data=dict(csrf_token='test',action='snapshot')).status_code,409)
        self.assertIn('id="ping_history"',self.admin.get('/diagnostics?tab=recorder').text)
        form.update(action='logs',log_mode='2',log_capacity='2500',log_keep='0')
        try:
            self.assertEqual(self.admin.post(url,data=form).status_code,303)
            self.assertEqual(history.rows.maxlen,2500)
            self.assertEqual(history.mode,2)
            history.add('recorder','launch',self.cid)
            response = self.admin.get('/diagnostics/logs?txt=1&q=launch')
            self.assertIn('launch',response.text)
            self.assertIn('no-store',response.headers['Cache-Control'])
            self.assertEqual(self.viewer.get('/diagnostics/logs?txt=1').status_code,403)
        finally:
            self.admin.post(url,data=dict(csrf_token='test',action='logs',reset='1',revision=self.reset_revision()))

    def test_console_matches_export_and_never_shows_raw_topic(self):
        from akealens.application_log import history
        history.event('ONVIF','Notification',self.cid,30,IsPeople='true',Unknown='rtsp://token:secret@host')
        url = '/diagnostics/logs?q=IsPeople'
        page = self.admin.get(url).json
        self.assertEqual(page['camera_names'][str(self.cid)],'Camera with a long name')
        self.assertEqual(page['rows'][-1][5],'Notification · IsPeople=true')
        export = self.admin.get(url+'&txt=1').text
        self.assertIn(f'#{self.cid} Camera with a long name Notification · IsPeople=true',export)
        self.assertRegex(export,r'[.][0-9]{3}[+]00:00 WARN ONVIF')
        self.assertNotIn('secret',export)
        self.assertNotIn('token',str(page))

    def test_log_access_and_cursor(self):
        from akealens.application_log import history
        url = '/diagnostics/logs'
        for endpoint in (url,'/diagnostics/collection'):
            self.assertEqual(self.viewer.get(endpoint).status_code,403)
        history.add('recorder','launch',self.cid,level=30)
        response = self.admin.get(url)
        self.assertIn('no-store', response.headers['Cache-Control'])
        cursor = response.json['rows'][-1][0]
        self.assertEqual(self.admin.get(url+'?after='+str(cursor)).json['rows'],[])
        self.admin.post('/logout',data={'csrf_token':'test'})
        self.assertNotEqual(self.admin.get(url).status_code,200)

    def test_recorder_permissions_and_mode(self):
        self.state['incidents'].configure(True)
        url = '/settings/recorder'
        form = dict(csrf_token='test', action='start', camera=self.cid, hours=48)
        self.assertEqual(self.viewer.post(url, data=form).status_code, 403)
        self.assertEqual(self.viewer.get(url+'.json').status_code, 403)
        self.assertEqual(self.admin.post(url, data={**form, 'hours': 99}).status_code, 400)
        self.assertEqual(self.admin.post(url, data=form).status_code, 302)
        m = self.state['incidents']
        self.assertTrue(m.extended(self.cid))
        self.assertFalse(m.extended(self.cid+1))
        with patch.object(m, 'mode', (1, (self.cid,))):
            self.assertFalse(m.extended(self.cid))
            self.assertIn('name="hours"', self.admin.get('/diagnostics?tab=recorder').text)
        page = self.admin.get('/diagnostics?tab=tools')
        self.assertIn('recorder-diagnostics', page.text)
        self.assertIn('id="ping_history"', page.text)
        self.assertEqual(self.admin.post(url, data={**form, 'action':'snapshot'}).status_code, 302)
        self.assertEqual(m.events.get_nowait()[1][2], 'snapshot')
        self.assertEqual(self.admin.get(url+'.json').status_code, 404)
        from akealens.recorder_incidents import Trace
        import time
        trace = Trace()
        trace.add((time.monotonic(), time.time(), 'snapshot', ()))
        m.flush(self.cid, trace, time.monotonic())
        self.assertIn('snapshot', self.admin.get('/diagnostics?tab=recorder').text)
        self.assertEqual(len(self.admin.get(url+'.json').json['reports']), 1)
        self.assertEqual(self.admin.post(url, data={**form, 'action':'clear'}).status_code, 400)
        self.admin.post(url, data={**form, 'action':'clear', 'confirm':'yes'})
        self.assertFalse(m.reports())
        self.admin.post(url, data={**form, 'action':'stop'})
        self.assertFalse(m.extended(self.cid))

    def test_optional_ping_permissions_and_rates(self):
        import time
        m = self.state['ping_history']
        url = '/diagnostics?ping=1'
        self.assertTrue(m.enabled)
        self.assertFalse(m.path.exists())
        self.assertNotIn('id="ping-1"', self.admin.get(url).text)
        self.db.set_camera_status(self.cid,enabled=1)
        at = int(time.time())//120*120
        for value in (False, 4, 8):
            m.record(self.cid,at-120,value)
        m.record(self.cid+1,at-120,999)
        m.save(at)
        for path in (url, '/diagnostics/health'):
            self.assertEqual(self.viewer.get(path).status_code,403)
            html = self.admin.get(path).text
            self.assertIn('6.00 ms · 2/3 ·',html)
            self.assertIn('33.3 %',html)
            self.assertNotIn('999.00 ms',html)
        self.assertEqual(self.admin.get('/diagnostics?tab=recording').status_code,200)

    def test_status_mapping_and_invalidation(self):
        def statuses(expected):
            html=self.admin.get('/settings/checks').get_data(as_text=True)
            rows=dict(re.findall(r'data-check="([^"]+)" data-state="([^"]+)"',html))
            self.assertEqual(rows,expected)
            return html.split('<main',1)[1].split('</main>',1)[0]
        self.assertNotIn('Last tested:',statuses(dict(rtsp='untested',onvif='untested',
                        api='untested',talkback='optional',recording='disabled')))
        cam=self.record_statuses()
        html=statuses(dict(rtsp='ok',onvif='failed',api='ok',talkback='configured',recording='disabled'))
        self.assertIn('Last tested:',html)
        self.assertIn('Check the event port',html)
        self.assertIn('talkback not tested',html)
        self.assertNotIn('tapo-password',html)
        self.assertNotIn('local-secret',html)
        self.db.set_camera_status(self.cid,enabled=1)
        html=statuses(dict(rtsp='ok',onvif='failed',api='ok',talkback='configured',recording='configured'))
        self.assertIn('Enabled (configuration only)',html)
        self.db.save_camera_check(cam,None,'camera',False,{'error':'camera_info_auth_failed'})
        statuses(dict(rtsp='ok',onvif='failed',api='failed',talkback='configured',recording='configured'))
        self.db.set_camera_status(self.cid,host='192.168.1.5')
        self.assertIn('Last tested:',statuses(dict(rtsp='stale',onvif='stale',
                        api='stale',talkback='configured',recording='configured')))
        self.state['probe'].assert_not_called()
        self.state['tapo_control'].assert_not_called()

    def test_partial_missing_outcome_and_api_success_timestamp(self):
        checks={'stream':{'at':10,'ok':False,'data':{'rtsp':True}},
                'camera':{'at':20,'ok':True,'data':{}},
                'tapo':{'at':30,'ok':False,'data':{'error':'camera_info_auth_failed'}}}
        rows={r['key']:r for r in setup_status_rows(self.db.camera_by_id(self.cid),
                                {'checks':checks,'configured':True})}
        self.assertEqual((rows['rtsp']['state'],rows['rtsp']['at']),('ok',10))
        self.assertEqual((rows['onvif']['state'],rows['onvif']['at']),('untested',None))
        self.assertEqual((rows['api']['state'],rows['api']['at']),('ok',20))
        self.assertIsNone(rows['talkback']['at'])
        self.assertIsNone(rows['recording']['at'])

    def test_targeted_test_does_not_enable_recorder_or_save_failed_secret(self):
        url=f'/cameras/{self.cid}'
        data={'csrf_token':'test','setup':'1'}
        self.assertEqual(self.admin.post(url+'/test',data=data).status_code,303)
        self.assertEqual(self.db.camera_by_id(self.cid)['enabled'],0)
        self.state['tapo_control'].return_value={'error':'camera_info_auth_failed'}
        data.update(auth='tapo',action='read',password='failed-candidate')
        self.assertEqual(self.admin.post(url+'/info',data=data).status_code,502)
        self.assertIsNone(self.db.talk_secret(self.cid))
        self.assertEqual(self.viewer.post(url+'/test',data=data).status_code,403)
        self.assertEqual(self.admin.post(url+'/test',data={}).status_code,400)

    def test_quota_warning_and_unmatched_files(self):
        from akealens_storage.local import LocalStorage
        folder = self.root/'videos'/str(self.admin_id)/f'camera-{self.cid}'/f'Tapo {date.today().isoformat()}'
        folder.mkdir(parents=True)
        mb = 1024 ** 2
        for name, size in [('a.mp4', 490), ('b.mp4', 500), ('c.mp4.part', 2048)]:
            with (folder/name).open('wb') as f:
                f.truncate(size * mb)
        from akealens.retention import run_local_retention
        from datetime import datetime
        settings = self.state['settings']
        settings.save(dict(local_quota_gb=1, local_keep_days=0, disk_min_free_gb=0))
        state = run_local_retention(settings, self.db, self.state['vault'], self.state['resolver'], datetime.now())
        shared = state['shared']
        self.assertEqual((shared['used'], shared['unresolved'], shared['trimmed']), (3038*mb, 2048*mb, 0))
        self.state['supervisor'] = Mock(local_state=state)

        def render():
            # Exclude the complete JavaScript message catalog in the head.
            return self.admin.get('/settings/storage').get_data(as_text=True).split('<body', 1)[1]

        for lang in LANGUAGES:
            self.db.save_preferences(self.admin_id, language=lang)
            with self.subTest(lang=lang), patch.object(LocalStorage, 'inventory', autospec=True,
                                                       side_effect=LocalStorage.inventory) as scan:
                html = render()
                self.assertEqual(scan.call_count, 1)
                self.assertIn(CATALOGS[lang]['quota_full'].format(used='0.97', limit='1.00'), html)
                self.assertIn(CATALOGS[lang]['archive_extra'], html)
                self.assertIn('2.0 GiB', html)
                self.assertIn('3.0 GiB', html)
        self.db.save_preferences(self.admin_id, language='en')
        (folder/'c.mp4.part').unlink()
        shared.update(unresolved=0, used=990*mb)
        html = render()
        self.assertIn('0.97 / 1.00 GiB', html)
        self.assertNotIn('Outside quota', html)
        shared.update(trimmed=1, used=500*mb)
        html = render()
        self.assertIn('Oldest recordings removed to meet quota · 0.49 / 1.00 GiB', html)
        self.assertNotIn('nearly reached', html)
        state.update(disk_low=True, free_gb=1)
        shared.update(limit=0, full=False, trimmed=0)
        html = render()
        self.assertNotIn('/ 0.00 GiB', html)
        self.assertIn(CATALOGS['en']['low_disk'].split('{')[0], html)
        self.assertEqual(self.viewer.get('/settings/storage').status_code, 403)

    def test_storage_metrics_and_partial_or_unknown_capacity(self):
        root=self.root/'videos'/str(self.db.camera_by_id(self.cid)['user_id'])/f'camera-{self.cid}'/f'Tapo {date.today().isoformat()}'
        root.mkdir(parents=True)
        (root/'clip.mp4').write_bytes(b'x'*1024)
        html=self.admin.get('/settings/storage').get_data(as_text=True)
        self.assertIn('class="value-bar archive-meter" min="0" max="100" value="100.0"',html)
        self.assertIn('Share of total recording storage · <strong data-percent="100.0">', html)
        self.assertNotIn('id="nas-form"', html)
        self.assertNotIn('id="local_keep_days"', html)
        with patch('akealens.storage_page.local_storages', side_effect=AssertionError):
            policy = self.admin.get('/settings/storage?tab=settings').text
        self.assertIn('id="settings_category_retention"', policy)
        self.assertIn('id="settings_category_storage_protection"', policy)
        self.assertIn('id="nas-form"', policy)
        self.assertIn('href="/?view=list"',html)
        with patch('akealens.storage_page.shutil.disk_usage', side_effect=OSError), \
             patch('akealens_storage.local.LocalStorage.inventory', side_effect=OSError):
            html=self.admin.get('/settings/storage').get_data(as_text=True)
        self.assertNotIn('class="local-meter"',html)
        self.assertNotIn('class="archive-meter"',html)
        self.assertIn(CATALOGS['en']['Datenträgerstatus nicht verfügbar.'],html)
        self.assertIn(CATALOGS['en']['Ein Teil der Speicherstatistik konnte nicht gelesen werden.'],html)

    def test_settings_save_and_reset_validation(self):
        from werkzeug.datastructures import MultiDict
        settings = self.state['settings']
        for group, key, changed in (('normal','motion_pre_seconds',17), ('advanced','buffer_segment_seconds',8)):
            form = MultiDict([('csrf_token','test'),('tab',group),('action','save')])
            for field in FIELDS:
                if field.group != group:
                    continue
                value = changed if field.key==key else settings.snapshot()[field.key]
                if field.kind=='events':
                    for event in value.split(','):
                        form.add(field.key,event)
                elif field.kind=='bool':
                    if value:
                        form.add(field.key,'1')
                else:
                    form.add(field.key,str(value))
            import re
            def submit(payload):
                response = self.admin.post('/settings',data=payload)
                if group == 'advanced':
                    self.assertEqual(response.status_code,200)
                    old = settings.snapshot()
                    token = re.search('name="review" value="([^"]+)"',response.text)[1]
                    tampered = payload.copy()
                    tampered.update({'review':token})
                    tampered['action']='save'
                    tampered[key]='5'
                    if payload['action']=='save':
                        self.admin.post('/settings', data=tampered)
                        self.assertIs(settings.snapshot(),old)
                    payload['review']=token
                    response = self.admin.post('/settings',data=payload)
                self.assertEqual(response.status_code,302)
            submit(form)
            self.assertEqual(settings.snapshot()[key],changed)
            form[key]='-1'
            self.assertEqual(self.admin.post('/settings',data=form).status_code,302)
            self.assertEqual(settings.snapshot()[key],changed)
            submit({'csrf_token':'test','tab':group,'action':'reset','revision':self.reset_revision(group)})
            self.assertEqual(settings.snapshot()[key],settings.defaults[key])

    def test_setup_order_and_benchmark_access(self):
        self.assertEqual(self.viewer.get('/settings/checks/buffer').status_code, 403)
        self.assertNotIn('data-buffer-url=', self.viewer.get('/').text)
        self.assertIn('data-buffer-url=', self.admin.get('/settings').text)
        fragment = '/settings/checks/capacity/fragment'
        action = '/settings/checks/capacity'
        self.assertEqual(self.viewer.get(fragment).status_code, 403)
        self.assertEqual(self.viewer.post(action, data={'csrf_token':'test', 'action':'quick'}).status_code, 403)
        self.assertEqual(self.admin.post(action, data={'action':'quick'}).status_code, 400)
        manager = self.state['benchmark']
        with patch.object(manager, 'start', return_value=True) as start:
            html = self.admin.get('/settings/checks').get_data(as_text=True)
            ids = [html.index(f'id="{section}"') for section in
                   ('setup-overview', 'setup-cameras', 'remote-access', 'system-performance')]
            self.assertEqual(ids, sorted(ids))
            self.assertNotIn('data-benchmark-state', html)
            performance = self.admin.get('/diagnostics?tab=performance').get_data(as_text=True)
            self.assertIn('data-benchmark-state="untested"', performance)
            self.assertEqual(self.viewer.get('/diagnostics/health').status_code, 403)
            self.admin.get(fragment)
            start.assert_not_called()
            response = self.admin.post(action, data={'csrf_token':'test', 'action':'quick'},
                                       headers={'Accept':'application/json'})
            self.assertEqual(response.status_code, 202)
            start.assert_called_once_with('quick', '1080p')
            start.reset_mock()
            response = self.admin.post(action, data={'csrf_token':'test', 'action':'quick',
                                                      'quality':'2k', 'size_ram':'1'},
                                       headers={'Accept':'application/json'})
            self.assertEqual(response.status_code, 202)
            start.assert_called_once_with('quick', '2k')

    def test_integrity_tab_admin_only_and_localized_empty_state(self):
        self.state['integrity'].set_enabled(True)
        path = '/diagnostics?tab=recording'
        self.assertEqual(self.viewer.get(path).status_code, 403)
        self.assertEqual(self.admin.get(path + '&camera=99999').status_code, 404)
        for code in LANGUAGES:
            self.db.save_preferences(self.admin_id, language=code)
            response = self.admin.get(path)
            html = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn(CATALOGS[code]['integrity_no_events'], html)
            self.assertIn('name="days"', html)
            self.assertNotIn('100%', html)
            monitor = self.state['integrity']
            report = monitor.report(0, 1, 0, True)
            report['totals']['unknown'] = 3
            report['health'] = 'healthy'
            with patch.object(monitor, 'report', return_value=report):
                html = self.admin.get(path).get_data(as_text=True)
            self.assertIn('data-health-state="healthy"', html)
            self.assertIn('data-integrity-unknown', html)
            self.assertIn(CATALOGS[code]['integrity_verification_unavailable'], html)
            self.assertNotIn('100%', html)

    def test_recording_acknowledgement(self):
        self.state['integrity'].set_enabled(True)
        import json
        import time
        now = time.time()
        url = '/diagnostics?tab=recording'
        post = '/diagnostics/recording/acknowledge'
        def add(idx, status='partial'):
            evidence = json.dumps(dict(gaps=[[now-9,now-7]], covered=[[now-10,now-9]]))
            w = self.db._run("""INSERT INTO detection_windows(camera,start,end,active,last_at,
                segment,status,availability,epoch,episode,evidence)
                VALUES(?,?,?,'[]',?,5,?,'present',1,?,?)""",
                (self.cid,now-10,now-2,now-4,status,idx,evidence)).lastrowid
            self.db._run("""INSERT INTO detection_events(camera,received,topic,event_type,state,kind,
                policy,window,epoch,derived) VALUES(?,?,'','IsMotion',1,'motion','{}',?,1,1)""",
                (self.cid,now-8,w))
            return w
        def form(ref=0):
            html = self.admin.get(url).text
            token = re.search(rf'name="incident" value="{ref}"\s*>\s*<input type="hidden" name="snapshot" value="([^"]+)"', html)
            self.assertIsNotNone(token)
            return dict(csrf_token='test',days=1,camera=0,incident=ref,snapshot=token[1])
        first = add(1)
        stale = form()
        self.assertEqual(self.viewer.post(post,data=stale).status_code,403)
        self.assertEqual(self.admin.post(post,data={**stale,'csrf_token':''}).status_code,400)
        add(2,'unknown')
        self.admin.post(post,data=stale)
        self.assertEqual(self.admin.get(url).text.count('class="diagnostic-panel recording-incident"'),2)
        self.assertEqual(self.admin.post(post,data=form(1)).status_code,303)
        self.assertEqual(self.admin.get(url).text.count('class="diagnostic-panel recording-incident"'),1)
        self.admin.post(post,data=form())
        html = self.admin.get(url).text
        self.assertIn('data-integrity-result="ack_clean"',html)
        self.assertNotIn('class="diagnostic-panel recording-incident"',html)
        self.assertIn('id="incident-1"',self.admin.get(url+'&show=all').text)
        self.assertEqual(self.db._one('SELECT status FROM detection_windows WHERE id=?',(first,))['status'],'partial')
        self.db._run("UPDATE detection_windows SET status='missing' WHERE id=?",(first,))
        self.assertIn('id="incident-1"',self.admin.get(url).text)
        add(3,'unknown')
        self.assertEqual(self.admin.get(url).text.count('class="diagnostic-panel recording-incident"'),2)

    def test_plain_gap_overview_and_authorized_details(self):
        self.state['integrity'].set_enabled(True)
        import json
        monitor = self.state['integrity']
        monitor.clock = lambda: 86460
        for i, (status, gaps) in enumerate([
            ('partial', [[86390.25,86405]]), ('partial', [[86395,86405],[86410,86415]]),
            ('missing', [[86420,86430]]), ('pending', []), ('unknown', [])]):
            evidence = dict(gaps=gaps, covered=[[86370,86390.25]] if status == 'partial' else [],
                            recordings=[['day','saved.mp4']] if status == 'partial' else [])
            win = self.db._run("""INSERT INTO detection_windows(camera,start,end,active,last_at,
                segment,status,availability,epoch,episode,evidence)
                VALUES(?,?,?,'[]',86380,10,?,'present',1,?,?)""",
                (self.cid,86420 if status=='missing' else 86370,86430,status,i,json.dumps(evidence))).lastrowid
            self.db._run("""INSERT INTO detection_events(camera,received,topic,event_type,state,kind,
                policy,window,epoch,derived) VALUES(?,86380,'raw-topic','IsMotion',1,'motion','{}',?,1,1)""",
                (self.cid,win))
        url = '/diagnostics?tab=recording'
        html = self.admin.get(url).text.split('id="incidents"')[1].split('<nav')[0]
        self.assertEqual(html.count('<article'),3)
        self.assertIn('Camera with a long name',html)
        self.assertEqual(html.count('14.75 s'),1)
        for at in (86390.25,86405,86410,86415,86420,86430):
            self.assertIn(f'data-local-time="{at}',html)
        self.assertNotIn(CATALOGS['en']['gap_pending'],html)
        for key in ('gap_partial','gap_missing','gap_unknown'):
            self.assertEqual(html.count(CATALOGS['en'][key]),1)
        self.assertNotIn('raw-topic',html)
        self.assertNotIn('saved.mp4',html)
        for ref in (1,2):
            detail = url + f'&incident={ref}'
            self.assertEqual(self.viewer.get(detail).status_code,403)
            self.assertEqual(self.admin.get(detail).text.count('raw-topic'),2)

    def test_stream_incidents_use_existing_admin_filters(self):
        self.state['integrity'].set_enabled(True)
        from akealens.stream_diagnostics import Stream, collect
        monitor = self.state['integrity']
        stream = monitor.streams[self.cid] = Stream(monitor, self.cid, 2)
        stream.observe('receipt')
        collect(monitor)
        path = '/diagnostics?tab=recording'
        for code in LANGUAGES:
            self.db.save_preferences(self.admin_id, language=code)
            html = self.admin.get(path).get_data(as_text=True).split('<body', 1)[1]
            self.assertIn(CATALOGS[code]['stream_diag_receipt'], html)
            self.assertIn(CATALOGS[code]['stream_diag_help'], html)
            self.assertEqual(html.count('name="show"'), 1)
        self.assertEqual(self.viewer.get(path).status_code, 403)

    def test_integrity_primary_status_uses_episode_evidence(self):
        self.state['integrity'].set_enabled(True)
        monitor = self.state['integrity']
        cases = (
            ('ui_integrity_no_motion', {}, {}),
            ('ui_integrity_verified', {'covered': 34}, {}),
            ('ui_integrity_unverified', {'covered': 34, 'unknown': 2}, {}),
            ('ui_integrity_checking', {'covered': 34, 'pending': 2}, {}),
            ('ui_integrity_problems', {'covered': 34, 'missing': 1, 'partial': 1}, {'gaps': 2}),
            ('ui_integrity_incomplete', {'covered': 34}, {'pending_gaps': 1}),
            ('ui_integrity_incomplete', {'covered': 34}, {'health': 'failed'}),
            ('ui_integrity_incomplete', {'covered': 34}, {
                'periods': [{'kind': 'off', 'started': 1797200000, 'ended': 1797200300}]}),
            ('ui_integrity_paused', {'covered': 34}, {'enabled': False}),
        )
        for headline, episodes, overrides in cases:
            with self.subTest(headline=headline, overrides=overrides):
                report = monitor.report(0, 1, 0, True)
                report['episodes'].update(episodes)
                report.update({'enabled': True, 'health': 'healthy', **overrides})
                with patch.object(monitor, 'report', return_value=report):
                    html = self.admin.get('/diagnostics?tab=recording').get_data(as_text=True)
                self.assertIn(f'data-integrity-result="{headline}"', html)
                self.assertIn('<details class="check-details" id="integrity-history">', html)
                self.assertIn(CATALOGS['en']['integrity_scope'], html.split('<body', 1)[1])
                self.assertNotIn('100%', html)
                if 'unknown' in episodes:
                    self.assertIn('<dd>34 / 36</dd>', html)
                if not report['enabled']:
                    self.assertIn(CATALOGS['en']['ui_integrity_historical'], html)

    def camera_browser(self):
        from threading import Thread
        from playwright.sync_api import sync_playwright
        from werkzeug.serving import make_server

        server = make_server('127.0.0.1', 0, self.app)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = f'http://127.0.0.1:{server.server_port}'
        session_name = self.app.config['SESSION_COOKIE_NAME']
        cookie = self.admin.get_cookie(session_name)
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={'width': 768, 'height': 900}, has_touch=True)
        page.context.add_cookies([{'name': session_name, 'value': cookie.value, 'url': origin}])
        page.set_default_timeout(5000)
        return page, origin

    def test_camera_credentials_security_tab_and_legacy_links(self):
        from playwright.sync_api import expect

        page, origin = self.camera_browser()
        page.goto(f'{origin}/cameras/{self.cid}')
        page.locator('.camera-toolbar a[href="/admin/credentials"]').click()
        defaults = page.locator('#camera-credentials')
        expect(defaults).to_be_visible()
        expect(page.locator('.drawer-links a[aria-current=page]')).to_have_attribute('href', '/settings/users')
        local = defaults.locator('#new-local')
        local.locator('summary').click()
        local.locator('input[name=name]').fill('Office profile')
        local.locator('select[name=source]').select_option(str(self.cid))
        expect(local.locator('input[name=password]')).to_be_hidden()
        local.locator('input[name=confirm]').check()
        local.locator('button[type=submit]').click()
        expect(page).to_have_url(origin + '/admin/credentials')
        profile = page.locator('[id^=profile-local-]')
        expect(profile.locator('summary').first).to_contain_text('Office profile')
        self.assertIsNone(self.db.credential_default('local'))
        profile.locator('summary').first.click()
        expect(profile.locator('input[name=password]')).to_have_value('')
        choose = profile.locator('details').filter(has=page.locator('button[value=default]'))
        choose.locator('summary').click()
        choose.locator('input[name=confirm]').check()
        choose.locator('button').click()
        expect(profile.locator('.badge-ok')).to_be_visible()
        self.assertIsNotNone(self.db.credential_default('local'))
        for legacy in ('/settings#camera-credentials', '/settings?view=camera-credentials'):
            page.goto(origin + legacy)
            expect(page).to_have_url(origin + '/admin/credentials')
            expect(defaults).to_be_visible()
        page.goto(origin + '/settings')
        expect(defaults).to_have_count(0)
        expect(page.locator('.settings-form')).to_be_visible()

    def test_camera_tabs_retain_edits_and_only_probe_on_request(self):
        from playwright.sync_api import expect

        page, origin = self.camera_browser()
        page.set_viewport_size({'width': 360, 'height': 740})
        vault = self.state['vault']
        second = self.db.add_camera(0, 'Second', '192.168.1.5', 554, 2020, 'stream1',
                                    vault.encrypt('u'), vault.encrypt('p'))
        requests = []
        page.on('request', lambda req: requests.append(req.url) if not req.url.endswith('/api/frontend-build') else None)
        page.goto(f'{origin}/cameras/{self.cid}#talk')
        expect(page.locator('#features')).to_be_visible()
        requests.clear()
        page.locator('#tab-features').press('Home')
        expect(page.locator('#overview')).to_be_visible()
        page.keyboard.press('ArrowRight')
        expect(page.locator('#connection')).to_be_visible()
        cue = page.locator('#tab-connection [data-panel-dirty]')
        original = page.input_value('#name')
        page.fill('#name', 'New entrance')
        expect(cue).to_be_visible()
        page.fill('#name', original)
        expect(cue).to_be_hidden()
        page.fill('#name', 'New entrance')
        page.tap('#tab-recording')
        expect(cue).to_be_visible()
        page.tap('#tab-connection')
        expect(page.locator('#name')).to_have_value('New entrance')
        self.assertFalse(requests)
        picker = page.locator('.camera-picker')
        picker.locator('summary').tap()
        other = picker.locator(f'a[href="/cameras/{second}#connection"]')
        discarded = []
        def keep_edits(dialog):
            discarded.append(dialog.message)
            dialog.dismiss()
        page.once('dialog', keep_edits)
        other.tap()
        self.assertEqual(discarded, [CATALOGS['en']['camera_discard']])
        expect(page.locator('#name')).to_have_value('New entrance')
        if picker.evaluate('e=>e.open'):
            picker.locator('summary').tap()
        page.tap('#connection button[type=submit]')
        expect(picker.locator('summary strong')).to_have_text('New entrance')
        expect(cue).to_be_hidden()
        expect(page.locator('#connection')).to_be_visible()
        picker.locator('summary').tap()
        other.tap()
        expect(page.locator('#name')).to_have_value('Second')
        expect(page.locator('#connection')).to_be_visible()
        expect(picker.locator('summary')).to_be_in_viewport()
        expect(page.locator('.camera-tabs')).to_be_in_viewport(ratio=1)
        page.tap('#tab-recording')
        page.select_option('#motion_events', 'Continuous')
        expect(page.locator('#motion_pre_seconds')).to_be_hidden()
        page.tap('[data-inherit-recording]')
        expect(page.locator('#motion_events')).to_have_value('')
        expect(page.locator('#motion_pre_seconds')).to_be_visible()
        expect(page.locator('[name=inherit_motion_post_seconds]')).to_be_checked()
        page.goto(f'{origin}/cameras/{second}#network')
        expect(page.locator('#setting-help-dialog')).to_be_visible()
        expect(page.locator('#setting-help-text')).to_contain_text(
            CATALOGS['en']['network_ports'].format(rtsp=554, onvif=2020))
        page.keyboard.press('Escape')
        expect(page.locator('#network [data-help-key=camera_host]')).to_be_focused()
        self.state['probe'].assert_not_called()
        self.state['tapo_control'].assert_not_called()

    def test_camera_setup_failure_cancellation_and_estimate_sources(self):
        from playwright.sync_api import expect
        page, origin = self.camera_browser()
        page.set_viewport_size({'width': 320, 'height': 720})
        page.goto(origin + '/cameras/new')
        expect(page.locator('#local-mode')).to_have_count(0)
        expect(page.locator('#tapo-mode')).to_be_hidden()
        page.fill('#name', 'Gate')
        page.fill('#host', 'http://invalid.example')
        page.fill('#camera_user', 'account')
        page.fill('#camera_password', 'typed-fixture')
        page.select_option('#stream', 'stream2')
        page.once('dialog', lambda dialog: dialog.dismiss())
        with page.expect_response(lambda r: r.url.endswith('/cameras/new') and r.request.method == 'POST') as bad:
            page.tap('[data-camera-create] button[type=submit]')
        self.assertEqual(bad.value.status, 400)
        expect(page.locator('[data-form-dirty]')).to_be_visible()
        expect(page.locator('#camera_password')).to_have_value('typed-fixture')
        self.assertFalse(page.evaluate("() => JSON.stringify([localStorage,sessionStorage]).includes('typed-fixture')"))
        page.fill('#host', '192.0.2.10')
        page.tap('[data-camera-create] button[type=submit]')
        expect(page.locator('#overview h2')).to_have_text('Gate')
        second = int(urlsplit(page.url).path.split('/')[-1])
        self.assertEqual(self.db.camera_by_id(second)['stream'], 'stream2')
        self.assertIsNone(self.db.talk_secret(second))
        self.db.set_camera_status(second, enabled=1)
        self.db.set_camera_status(self.cid, enabled=1)
        self.db.save_recording_options(self.cid, {'motion_events':'Continuous'})
        with patch('akealens.impact.sample_rate', side_effect=lambda _, c: 125000 if c['id'] == second else None):
            page.goto(f'{origin}/cameras/{second}?forecast=1#recording')
        growth = page.locator('[data-camera-forecast]')
        expect(growth).to_be_hidden()
        page.select_option('#motion_events', 'Continuous')
        expect(growth.locator('[data-camera-growth]')).to_contain_text('10.1')
        expect(growth.locator('[data-combined-growth]')).to_contain_text('40.2')
        expect(growth).to_contain_text(CATALOGS['en']['camera_history'])
        page.locator('#stream').select_option('stream1', force=True)
        expect(growth).to_contain_text(CATALOGS['en']['camera_assumption'])
        expect(growth.locator('[data-combined-growth]')).to_contain_text('60.3')
        page.locator('#stream').select_option('stream2', force=True)
        page.select_option('#motion_events', '')
        page.tap('#tab-connection')
        page.fill('#host', '192.0.2.11')
        # The review arrives asynchronously. Forms never become inert, only
        # their editable controls are disabled until the dialog is dismissed.
        submit = page.locator('#connection button[type=submit]')
        page.once('dialog', lambda dialog: dialog.dismiss())
        with page.expect_event('dialog') as warning:
            submit.tap()
        self.assertEqual(warning.value.message, CATALOGS['en']['impact_camera'])
        expect(submit).to_be_enabled()
        expect(page.locator('#host')).to_be_editable()
        expect(page.locator('#tab-connection [data-panel-dirty]')).to_be_visible()
        expect(page.locator('#host')).to_have_value('192.0.2.11')
        self.assertEqual(self.db.camera_by_id(second)['host'], '192.0.2.10')
        self.state['probe'].assert_not_called()
        self.state['tapo_control'].assert_not_called()

    def test_camera_device_controls_follow_confirmed_parent_values(self):
        from playwright.sync_api import expect
        page, origin = self.camera_browser()
        camera = self.db.camera_by_id(self.cid)
        evidence = dict(info=dict(model='Example'), mic_mute='on', mic_volume='40', mic_noise='off',
                        day_night='off', night_vision='wtl_night_vision', night_modes=['wtl_night_vision'],
                        motion=dict(enabled=False, sensitivity=60))
        self.db.save_camera_check(camera, None, 'camera', True, evidence)
        page.goto(f'{origin}/cameras/{self.cid}#camera-controls')
        for key in ('mic_volume', 'mic_noise', 'night_vision'):
            expect(page.locator('#control-' + key)).to_be_hidden()
        for key in ('mic_mute', 'day_night'):
            expect(page.locator('#control-' + key)).to_be_visible()
        expect(page.locator('#motion-sensitivity')).to_be_hidden()
        page.locator('#motion-enabled [value=on]').check()
        expect(page.locator('#motion-sensitivity')).to_have_value('60')
        page.locator('#motion-enabled [value=off]').check()
        expect(page.locator('#motion-sensitivity')).to_be_disabled()
        expect(page.locator('#tab-features [data-panel-dirty]')).to_be_hidden()
        self.state['probe'].assert_not_called()
        self.state['tapo_control'].assert_not_called()
        evidence.update(mic_mute='off', day_night='auto')
        self.db.save_camera_check(camera, None, 'camera', True, evidence)
        page.reload()
        for key in ('mic_volume', 'mic_noise', 'night_vision'):
            expect(page.locator('#control-' + key)).to_be_visible()
        self.assertEqual(page.input_value('#control-mic_volume'), '40')

        # A busy controller keeps the draft. An unverified POST keeps the
        # requested value visible and updates the reported baseline separately.
        from akealens.camera_info import CONTROL_LOCK
        volume = page.locator('#control-mic_volume')
        volume.fill('57')
        page.locator('[data-tapo-confirm] input').check()
        submit = page.locator('form:has(#control-mic_volume) button[name=action]')
        page.once('dialog', lambda dialog: dialog.dismiss())
        with CONTROL_LOCK:
            with page.expect_event('dialog') as warning, page.expect_response(lambda r: r.url.endswith('/info')) as busy:
                submit.tap()
            self.assertEqual(busy.value.status, 409)
            self.assertEqual(warning.value.message, CATALOGS['en']['camera_info_busy'])
            expect(submit).to_be_enabled()
            expect(volume).to_be_editable()
        expect(volume).to_have_value('57')
        expect(page.locator('#tab-features [data-panel-dirty]')).to_be_visible()
        control = self.state['tapo_control']
        control.assert_not_called()
        control.return_value = dict(evidence, mic_volume='60', message='camera_info_unverified')
        with page.expect_response(lambda r: r.url.endswith('/info')):
            submit.tap()
        expect(volume).to_have_attribute('value', '60')
        expect(volume).to_have_value('57')
        expect(page.locator('[data-tapo-current]')).to_contain_text('60')
        expect(page.locator('#tab-features [data-panel-dirty]')).to_be_visible()
        expect(page.locator('body')).to_contain_text(CATALOGS['en']['camera_info_unverified'])
        self.assertEqual(control.call_args.args[0]['changes'], [dict(kind='mic_volume', before='40', value='57')])
        self.assertEqual(control.call_count, 1)

    def test_tapo_drafts_confirmation_and_sweep_are_independent(self):
        from playwright.sync_api import expect
        page, origin = self.camera_browser()
        self.db.set_camera_status(self.cid, enabled=1)
        camera = self.db.camera_by_id(self.cid)
        evidence = dict(info=dict(model='Fixture'), tracking='off', led='on',
                        patrol=dict(sweep=True, action='idle', enabled='off'),
                        motion=dict(enabled=True, sensitivity=60), person=dict(enabled=False, sensitivity=50))
        self.db.save_camera_check(camera, None, 'camera', True, evidence)
        control = self.state['tapo_control']
        control.return_value = evidence
        page.set_viewport_size(dict(width=360, height=780))
        page.goto(f'{origin}/cameras/{self.cid}#camera-controls')
        submit = page.locator('[data-tapo] [value=apply]')
        read = page.locator('[data-tapo-read] button')
        off = page.locator('#motion-enabled [value=off]')
        box = page.locator('[data-tapo-confirm] input')
        sweep = page.locator('[data-sweep=vertical]')
        expect(submit).to_be_disabled()
        expect(sweep).to_be_enabled()
        page.once('dialog', lambda dialog: dialog.dismiss())
        sweep.tap()
        page.select_option('#motion-sensitivity','80')
        off.check()
        expect(page.locator('#motion-sensitivity')).to_be_disabled()
        expect(box).to_be_visible()
        submit.tap()
        expect(box).to_be_focused()
        control.assert_not_called()
        page.locator('#motion-enabled [value=on]').check()
        expect(box).to_be_hidden()
        expect(page.locator('#motion-sensitivity')).to_have_value('80')
        off.check()
        page.locator('#control-led [value=off]').check()
        with page.expect_response(lambda r: r.url.endswith('/info')):
            read.tap()
        expect(off).to_be_checked()
        self.assertNotIn('changes', control.call_args.args[0])
        self.assertNotIn('sweep', control.call_args.args[0])
        control.return_value = dict(evidence, message='tapo_sweep_sent')
        page.once('dialog', lambda dialog: dialog.accept())
        sweep.press('Enter')
        expect(page.locator('[data-sweep-feedback]')).to_have_text(CATALOGS['en']['tapo_sweep_sent'])
        self.assertEqual(control.call_args.args[0]['sweep'],'vertical')
        self.assertNotIn('changes', control.call_args.args[0])
        expect(off).to_be_checked()
        expect(box).not_to_be_checked()
        box.check()
        control.return_value = dict(evidence, message='camera_info_saved', led='off',
                                    motion=dict(enabled=False, sensitivity=60))
        submit.tap()
        expect(page.locator('#camera-controls [role=status].alert')).to_have_text(CATALOGS['en']['camera_info_saved'])
        self.assertEqual(control.call_args.args[0]['changes'], [
            dict(kind='led', value='off', before='on'),
            dict(kind='motion', enabled=False, sensitivity=None, before=evidence['motion'])])
        self.assertEqual(control.call_count, 3)
        expect(page.locator('#tab-features [data-panel-dirty]')).to_be_hidden()
        expect(submit).to_be_disabled()
        self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))

    def test_camera_credential_inheritance_and_manual_deactivation(self):
        from playwright.sync_api import expect

        page, origin = self.camera_browser()
        page.goto(origin + '/cameras/new')
        page.fill('#name', 'Front')
        page.fill('#host', '192.168.1.7')
        page.fill('#camera_user', 'account')
        page.fill('#camera_password', 'account-password')
        page.check('[name=save_local_default]')
        expect(page.locator('#local-mode')).to_have_count(0)
        page.locator('details:has(#tapo-mode) > summary').tap()
        page.select_option('#tapo-mode', 'individual')
        page.fill('#tapo_password', 'talk-password')
        page.check('[name=save_tapo_default]')
        page.click('main button[type=submit]')
        expect(page.locator('#overview h2')).to_have_text('Front')
        page.goto(origin + '/cameras/new')
        for kind in ('local', 'tapo'):
            expect(page.locator(f'#{kind}-mode')).to_have_value('default')
            expect(page.locator(f'#{kind}-fields')).to_be_hidden()
        page.fill('#name', 'West')
        page.fill('#host', '192.168.1.8')
        page.click('main button[type=submit]')
        expect(page.locator('#overview h2')).to_have_text('West')
        cid = int(urlsplit(page.url).path.split('/')[-1])
        self.db.set_camera_status(cid, enabled=1)
        page.reload()
        page.click('.camera-deactivation summary')
        page.check('.camera-deactivation input[name=confirm]')
        page.click('.camera-deactivation button')
        expect(page.locator('.camera-state')).to_contain_text(CATALOGS['en']['camera_disabled'])
        page.goto(origin + '/admin/credentials')
        profile = page.locator('#profiles-local [data-profile-edit]').first
        page.locator('#profiles-local summary').first.click()
        expect(profile).to_contain_text('West')
        expect(profile).to_contain_text('Front')
        page.fill('#profiles-local details[open] input[name=password]', 'replacement-password')
        profile.locator('input[name=confirm]').check()
        profile.locator('button[type=submit]').click()
        expect(page.locator('.alert-success')).to_be_visible()
        page.goto(f'{origin}/cameras/{cid}#connection')
        for secret in ('account-password', 'talk-password', 'replacement-password'):
            self.assertNotIn(secret, page.content())
        page.select_option('#tapo-mode', 'none')
        page.click('#connection button[type=submit]')
        expect(page.locator('.alert-info')).to_be_visible()
        self.assertIsNone(self.db.talk_secret(cid))
        self.assertTrue(self.db.camera_by_id(cid)['inherit_local'])
        page.click('#tab-features')
        expect(page.locator('#camera-controls')).to_have_count(0)
        page.goto(origin + '/diagnostics')
        expect(page.locator(f'#camera-{cid} form')).to_have_count(0)
        page.goto(f'{origin}/cameras/{cid}')
        self.state['probe'].assert_not_called()
        page.click('#overview form[action$="/test"] button[type=submit]')
        expect(page.locator('.alert-danger')).to_be_visible()
        self.assertTrue(self.db.camera_by_id(cid)['manually_disabled'])
        self.state['probe'].return_value = ProbeResult(True, True, True, 'mock success')
        page.click('#overview form[action$="/test"] button[type=submit]')
        expect(page.locator('.alert-success')).to_be_visible()
        self.assertEqual(self.state['probe'].call_count, 2)
        self.assertTrue(self.db.camera_by_id(cid)['enabled'])
        self.assertFalse(self.db.camera_by_id(cid)['manually_disabled'])

    def test_recording_monitoring_switch_is_csrf_protected_and_persists(self):
        url = '/settings/checks/recording'
        self.assertEqual(self.viewer.post(url, data={'csrf_token': 'test'}).status_code, 403)
        self.assertEqual(self.admin.post(url, data={'enabled': '0'}).status_code, 400)
        self.assertEqual(self.admin.post(url, data={'enabled': 'invalid', 'csrf_token': 'test'}).status_code, 400)
        self.assertEqual(self.admin.post(url, data={'csrf_token': 'test'}).status_code, 303)
        self.assertFalse(self.state['integrity'].enabled)
        for code in LANGUAGES:
            self.db.save_preferences(self.admin_id, language=code)
            html = self.admin.get('/diagnostics?tab=recording').get_data(as_text=True)
            from markupsafe import escape
            self.assertIn('id="integrity-monitoring-note"', html)
            self.assertIn(str(escape(CATALOGS[code]['setting_integrity_enabled'])), html)
            self.assertIn(f'data-help-text="{escape(CATALOGS[code]["help_integrity_enabled"])}"', html)
            self.assertIn(CATALOGS[code]['integrity_unmonitored'], html)
        self.assertEqual(self.admin.post(url, data={'enabled': '1', 'csrf_token': 'test'}).status_code, 303)
        self.assertTrue(self.state['integrity'].enabled)
        self.assertEqual(self.db._one("SELECT value FROM application_meta WHERE key='integrity_enabled'"), {'value': '1'})

    def test_compact_two_and_twelve_camera_rows(self):
        from playwright.sync_api import sync_playwright

        def add_camera(number):
            vault = self.state['vault']
            cid = self.db.add_camera(self.admin_id, f'Entrance or hallway {number}', f'192.168.1.{20+number}',
                                     554, 2020, 'stream1', vault.encrypt('camera'), vault.encrypt('secret'))
            camera = self.db.camera_by_id(cid)
            self.db.save_camera_check(camera, None, 'stream', True, {'rtsp':True,'onvif':True})

        add_camera(2)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
            page = browser.new_page(device_scale_factor=1)

            def serve(route):
                result = self.admin.get(urlsplit(route.request.url).path)
                route.fulfill(status=result.status_code, body=result.get_data(), content_type=result.content_type)
                result.close()

            page.route('http://akealens.test/**', serve)
            for count in (2, 12):
                if count == 12:
                    for number in range(3, 13):
                        add_camera(number)
                for width in (320, 768, 1280):
                    page.set_viewport_size({'width':width,'height':900})
                    page.goto('http://akealens.test/settings/checks')
                    self.assertEqual(page.locator('[data-camera-status]').count(), count)
                    self.assertEqual(page.locator('[data-camera-status][open]').count(), 0)
                    self.assertTrue(page.locator('#setup-overview').is_visible())
                    self.assertFalse(page.locator('#remote-access').evaluate('el => el.open'))
                    for theme in ('light','dark'):
                        page.evaluate('(theme) => document.documentElement.dataset.theme = theme', theme)
                        self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))
            self.state['probe'].assert_not_called()
            self.state['tapo_control'].assert_not_called()

    def test_chromium_navigation_layout_and_collapsed_form(self):
        self.state['integrity'].set_enabled(True)
        from playwright.sync_api import sync_playwright
        self.record_statuses()
        inactive = self.db.add_user('local', 'inactive-account', 'Inactive account', 'user')
        self.db._run('UPDATE users SET active=0 WHERE id=?', (inactive,))
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),
                                      args=['--no-sandbox','--disable-dev-shm-usage'])
            page=browser.new_page(viewport={'width':320,'height':720},has_touch=True,is_mobile=True)
            errors=[]
            page.on('pageerror', lambda error:errors.append(str(error)))
            asset_requests = []
            current_client = self.admin
            def serve(route):
                parts = urlsplit(route.request.url)
                if parts.netloc != 'akealens.test':
                    errors.append('Unexpected external request: '+route.request.url)
                    route.abort()
                    return
                path = parts.path + ('?' + parts.query if parts.query else '')
                if parts.path == '/api/files' and route.request.method == 'POST':
                    response = current_client.post(path, json=route.request.post_data_json,
                        headers={'X-CSRF-Token':route.request.headers.get('x-csrf-token','')})
                else:
                    response = current_client.get(path)
                if parts.path.startswith('/static/'):
                    asset_requests.append(parts.path)
                if response.status_code != 200:
                    errors.append(f'{response.status_code}: {path}')
                route.fulfill(status=response.status_code, body=response.get_data(),
                              content_type=response.content_type)
                response.close()
            page.route('**/*', serve)
            page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
            def render(client,url):
                nonlocal current_client
                current_client = client
                asset_requests.clear()
                response = page.goto('http://akealens.test'+url)
                self.assertEqual(response.status,200)
                self.assertTrue(any(re.fullmatch(r'/static/[a-f0-9]{24}/app[.]css', path) for path in asset_requests))
                self.assertFalse(any('now-ui-kit/' in f or 'bootstrap' in f or 'jquery' in f or 'popper' in f
                                     for f in asset_requests), asset_requests)
                self.assertTrue(page.evaluate('typeof window.jQuery==="undefined" && typeof window.Popper==="undefined" && typeof window.bootstrap==="undefined"'))
            def no_overflow():
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
            for lang in LANGUAGES:
                self.db.save_preferences(self.admin_id,language=lang)
                self.db.save_preferences(self.viewer_id,language=lang)
                for path in (*ADMIN_PATHS, '/diagnostics?tab=logs', '/diagnostics?tab=recorder', '/diagnostics?tab=tools', '/diagnostics?tab=recording', '/settings?tab=advanced',
                             '/cameras/new', f'/cameras/{self.cid}', '/admin/credentials', '/diagnostics?tab=performance', '/profile', '/?view=list'):
                    with self.subTest(lang=lang,path=path):
                        render(self.admin,path)
                        if path in ('/settings/users', '/settings', '/settings/storage', '/settings/checks',
                                    '/admin/credentials', f'/cameras/{self.cid}') or path.startswith('/diagnostics?'):
                            nav = page.locator('nav[data-section-tabs]')
                            self.assertEqual(nav.count(), 1)
                            active = nav.locator('[aria-current=page], [aria-selected=true]')
                            self.assertEqual(active.count(), 1)
                            self.assertTrue(active.is_visible())
                            self.assertTrue(nav.evaluate('''bar => {
                                const current = bar.querySelector('[aria-current=page], [aria-selected=true]');
                                const selected = getComputedStyle(current);
                                return Array.from(bar.children).every(link => {
                                    const style = getComputedStyle(link);
                                    return style.borderRadius === selected.borderRadius &&
                                        parseFloat(style.borderRadius) > 0 &&
                                        link.getBoundingClientRect().height >= 44 &&
                                        (link === current || (style.backgroundColor !== selected.backgroundColor &&
                                            parseFloat(style.borderWidth) > 0));
                                });
                            }'''), (lang, path))
                        if path == '/diagnostics?tab=recording':
                            self.assertTrue(page.locator('a[href*="tools#integrity-monitoring-note"]').is_visible())
                        if path == '/profile':
                            advanced = page.locator('#advanced-diagnostics')
                            advanced.locator('.setting-help-trigger').click()
                            self.assertEqual(page.locator('#setting-help-text').text_content(), CATALOGS[lang]['help_advanced_diagnostics'])
                            self.assertFalse(advanced.locator('input[type=checkbox]').is_checked())
                            page.keyboard.press('Escape')
                        if path == '/diagnostics?tab=tools':
                            form = page.locator('form.settings-form')
                            self.assertEqual(form.locator('details.settings-category').count(), 2)
                            self.assertEqual(form.locator('input[type=checkbox]').count(), 4)
                            self.assertEqual(form.locator('select.form-control').count(), 2)
                            self.assertEqual(form.locator('.setting-help-trigger').count(), 7)
                        if path == '/diagnostics?tab=logs':
                            page.locator('#app-logs > summary').focus()
                            page.keyboard.press('Enter')
                            self.assertFalse(page.locator('#log-search').is_visible())
                            page.keyboard.press('Enter')
                            self.assertTrue(page.locator('#log-search').is_visible())
                            page.locator('#log-pause').click()
                            page.locator('#log-search').fill('ffmpeg')
                            page.locator('#log-clear').click()
                            self.assertEqual(page.locator('#log-text').inner_text(), '')
                        if lang=='de' and path in ('/diagnostics?tab=logs','/diagnostics?tab=recorder','/diagnostics?tab=tools') and os.getenv('DIAGNOSTIC_SCREEN_DIR'):
                            for width in (390,1280):
                                page.set_viewport_size({'width':width,'height':850})
                                page.screenshot(path=str(Path(os.environ['DIAGNOSTIC_SCREEN_DIR']) / f"{path.split('=')[-1]}-{width}.png"),full_page=True)
                        for width in (320,390,768,1024,1280):
                            page.set_viewport_size({'width':width,'height':720})
                            for theme in ('light','dark'):
                                page.evaluate("(theme)=>document.documentElement.dataset.theme=theme",theme)
                                no_overflow()
                        page.set_viewport_size({'width':320,'height':720})
                        page.locator('#menu-open').focus()
                        page.keyboard.press('Enter')
                        self.assertTrue(page.locator('#app-menu').evaluate('e=>e.open'))
                        self.assertEqual(page.locator('#app-menu a').count(),7)
                        self.assertTrue(page.locator('#app-menu').evaluate('e=>e.scrollWidth<=e.clientWidth+1'))
                        page.keyboard.press('Escape')
                        page.wait_for_function("!document.querySelector('#app-menu').open && document.querySelector('#menu-open').getAttribute('aria-expanded')==='false'")
                        if path=='/settings/users':
                            self.assertFalse(page.locator('#add-user input[name=admin_confirm_password]').is_visible())
                            page.locator('[data-manage-open=add-user]').click()
                            self.assertTrue(page.locator('#add-user input[name=admin_confirm_password]').is_visible())
                            no_overflow()
                            page.keyboard.press('Escape')
                            self.assertEqual(page.locator('.user-list li:visible').count(), 3)
                            self.assertEqual(len(set(page.locator(".user-list li:visible").evaluate_all("els=>els.map(el=>el.offsetTop)"))), 3)
                            self.assertTrue(page.locator('.manage-actions').evaluate(
                                'el => el.compareDocumentPosition(document.querySelector(".user-list")) & 4'))
                            page.locator('.user-list a', has_text='inactive-account').click()
                            page.locator(".user-list [aria-current=page]", has_text="inactive-account").wait_for(state="visible")
                            self.assertTrue(page.locator('.user-list [aria-current=page]', has_text='inactive-account').is_visible())
                            self.assertEqual(page.locator('#activity-user input[name=active]').input_value(), '1')
                            page.locator('[data-manage-open=delete-user]').click()
                            self.assertIn('inactive-account', page.locator('#delete-user .dialog-subject').inner_text())
                            self.assertTrue(page.locator('#delete-user input[name=admin_confirm_password]').is_visible())
                            page.keyboard.press('Escape')
                        if path.startswith('/cameras') and path != '/cameras/new':
                            picker = page.locator('.camera-picker')
                            self.assertTrue(picker.is_visible())
                            picker.locator('summary').focus()
                            page.keyboard.press('Enter')
                            self.assertTrue(picker.locator('a[aria-current=page]').is_visible())
                            page.keyboard.press('Enter')
                            tabs = page.locator('.camera-tabs [role=tab]')
                            self.assertEqual(tabs.count(), 5)
                            for tab in tabs.all():
                                tab.tap()
                                self.assertEqual(tab.get_attribute('aria-selected'), 'true')
                                panel_id = tab.get_attribute('aria-controls')
                                self.assertEqual(page.locator('[role=tabpanel]:visible').get_attribute('id'), panel_id)
                                for width in (320, 768, 1280):
                                    page.set_viewport_size({'width':width,'height':720})
                                    no_overflow()
                                    self.assertTrue(page.locator('#'+panel_id).evaluate(
                                        'p => p.scrollWidth <= p.clientWidth+1'), (lang, width, panel_id))
                            page.set_viewport_size({'width':320,'height':720})
                        if path == '/admin/credentials':
                            self.assertTrue(page.locator('#camera-credentials').is_visible())
                            self.assertFalse(page.locator('.settings-form').is_visible())
                            page.wait_for_function("document.querySelector('.drawer-links a[aria-current=page]').getAttribute('href')==='/settings/users'")
                            page.locator('#camera-credentials details > summary').first.click()
                            self.assertTrue(page.locator('form[action="/admin/credentials/local"] input[type=password]').is_visible())
                            no_overflow()
                        if path=='/settings/checks':
                            detail = page.locator(f'#camera-{self.cid}')
                            self.assertTrue(detail.evaluate('el => el.open'))
                            detail.locator(':scope > summary').focus()
                            page.keyboard.press('Enter')
                            page.wait_for_function(f"!document.querySelector('#camera-{self.cid}').open")
                            page.keyboard.press('Enter')
                            page.wait_for_function(f"document.querySelector('#camera-{self.cid}').open")
                            no_overflow()
                            selector = page.locator('[data-camera-auth] select')
                            password = page.locator('[data-auth-password] input')
                            self.assertEqual(selector.input_value(), 'camera')
                            self.assertFalse(password.is_visible())
                            selector.select_option('tapo')
                            self.assertTrue(password.is_visible())
                            self.assertEqual(password.get_attribute('placeholder'), '••••••••')
                            self.assertEqual(password.input_value(), '')
                            no_overflow()
                        if path.startswith('/settings') and path in ('/settings','/settings?tab=advanced'):
                            form=page.locator('.settings-form')
                            if path == '/settings':
                                self.assertEqual(form.evaluate("""f=>{
                                    const box=f.elements.daily_export_enabled;
                                    box.checked=false;
                                    const value=()=>new FormData(f).get(box.name);
                                    const result=[value()];
                                    box.disabled=true;
                                    result.push(value());
                                    box.disabled=false;
                                    box.closest('.settings-field').hidden=true;
                                    result.push(value());
                                    box.closest('.settings-field').hidden=false;
                                    box.checked=true;
                                    result.push(value());
                                    return result;
                                }"""), ['0', None, None, '1'])
                            before=form.evaluate('f=>Array.from(new FormData(f).entries())')
                            page.locator('.settings-category').evaluate_all('es=>es.forEach(e=>e.open=false)')
                            self.assertEqual(form.evaluate('f=>Array.from(new FormData(f).entries())'),before)
                            # Fields remain part of a real save request when closed.
                            from werkzeug.datastructures import MultiDict
                            with self.subTest(form=path):
                                self.assertEqual(self.admin.post('/settings',data=MultiDict(before+[('confirm','yes'),('action','save')])).status_code,302)
                                self.assertFalse(self.state['settings'].overrides)
                            # Invalid controls inside closed groups must be revealed for correction.
                            field=form.locator('input[type=number][required]').first
                            field.evaluate("e=>e.value=''")
                            form.evaluate('f=>f.reportValidity()')
                            self.assertTrue(field.evaluate('e=>e.closest("details").open'))
                        self.assertFalse(errors,errors)
                # Login with long translated labels and a deliberately disabled
                # remember-me checkbox (insecure HTTP fixture).
                anonymous = self.app.test_client()
                anonymous.set_cookie('tapo_ui_language',lang)
                render(anonymous,'/login')
                self.assertEqual(page.locator('html').get_attribute('lang'),lang)
                self.assertTrue(page.locator('input[name=remember]').is_disabled())
                self.assertTrue(page.locator('#username').is_visible())
                page.locator('#username').focus()
                page.keyboard.press('Tab')
                self.assertTrue(page.locator('#password').evaluate('e=>document.activeElement===e && getComputedStyle(e).outlineStyle!=="none"'))
                self.assertTrue(page.locator('button.btn-block').evaluate('e=>e.getBoundingClientRect().width===e.form.getBoundingClientRect().width'))
                for width in (320,390,768,1024,1280):
                    page.set_viewport_size({'width':width,'height':720})
                    no_overflow()
                page.set_viewport_size({'width':320,'height':720})
                page.locator('#menu-open').click()
                before_theme=page.locator('html').get_attribute('data-theme')
                page.locator('#theme-toggle').click()
                self.assertNotEqual(page.locator('html').get_attribute('data-theme'),before_theme)
                page.keyboard.press('Escape')
                render(self.viewer,'/profile')
                page.locator('#menu-open').click()
                self.assertEqual(page.locator('#app-menu a').count(),2)
                page.keyboard.press('Escape')
                no_overflow()
                self.assertFalse(errors,errors)
            browser.close()


if __name__ == '__main__':
    unittest.main()
