"""Connection edits using isolated cameras with the same ID on both sites."""
import unittest
from unittest.mock import patch

from playwright.sync_api import expect

import test_managed_cameras as managed
from akealens.i18n import CATALOGS, LANGUAGES


class CameraConnection(unittest.TestCase):
    def setUp(self):
        self.fx = managed.ManagementTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.a, self.b = self.fx.a, self.fx.b

    def test_cancelled_dialogs_use_controller_language(self):
        peer = self.fx.case.manage()
        site = 'Workshop North'
        self.a.change('out', peer['site'], dict(peer, name=site))
        db = self.b.db
        db.change_credential_default('tapo', None, self.b.vault.encrypt('fixture-only'), None, set(), vault=self.b.vault)
        db.set_talk_secret(1, None, inherit=True)
        profile = db.credential_default('tapo')['name']
        original = [node.db.camera_by_id(1) for node in (self.a, self.b)]
        save = self.enterContext(patch.object(db, 'save_connection', wraps=db.save_connection))
        record = self.enterContext(patch.object(db, 'save_recording_options', wraps=db.save_recording_options))
        page, origin = self.enterContext(self.fx.camera_browser())
        messages = []

        def cancel(dialog):
            if dialog.type == 'beforeunload':
                dialog.accept()  # Discard the previous draft and fetch a fresh editor.
            else:
                messages.append((dialog.type, dialog.message))
                dialog.dismiss()

        page.on('dialog', cancel)
        for controller, edge in [*((lang, 'de') for lang in LANGUAGES), ('de', 'en')]:
            self.a.db.save_preferences(self.fx.fx.admin, language=controller)
            db.save_preferences(self.fx.fx.owner, language=edge)
            catalog = CATALOGS[controller]
            name = original[1]['name']
            for edit in ('connection', 'recording', 'detach'):
                tab = 'recording' if edit == 'recording' else 'connection'
                page.goto(f'{origin}{self.fx.root}1?case={controller}-{edge}-{edit}#{tab}')
                if edit == 'recording':
                    page.select_option('#stream', 'stream2')
                    expected = f"{name}\n{catalog['Video quality']} · stream1 → stream2\n{catalog['impact_camera']}"
                else:
                    page.fill('#host', '192.168.5.9')
                    expected = catalog['impact_camera']
                    if edit == 'detach':
                        page.select_option('#tapo-mode', 'individual')
                        page.fill('#tapo_password', 'replacement-only')
                        expected += '\n' + catalog['camera_detach'].format(name=name, profile=profile)
                messages.clear()
                submit = page.locator(f'[data-{tab}-review] button[type=submit]')
                submit.tap()
                expect(submit).to_be_enabled()
                with self.subTest(controller=controller, edge=edge, edit=edit):
                    self.assertEqual(messages, [('confirm', site + ' · ' + expected)])
        save.assert_not_called()
        record.assert_not_called()
        self.assertEqual([node.db.camera_by_id(1) for node in (self.a, self.b)], original)
        for node in (self.a, self.b):
            node.state['probe'].assert_not_called()
