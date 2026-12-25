"""Trace actual preference reads without wall-time assertions."""
from pathlib import Path
import sys
import unittest

from flask import Flask
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens import i18n
from akealens.db import Database
from test_i18n import environment


class Preferences(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db._conn.close)
        self.db.migrate()
        self.app = Flask('preferences')
        self.app.extensions['akealens'] = {'db': self.db}
        self.one, self.two = [self.db.add_user('local', n, n, 'admin', 'hash') for n in ('a','b')]
        self.db.save_preferences(self.one, language='de')
        self.db.save_preferences(self.two, language='it')
        self.user = self.one
        self.app.current_user = lambda: {'id': self.user} if self.user else None
        self.reads = []
        self.db._conn.set_trace_callback(lambda sql: self.reads.append(sql)
                                         if 'FROM account_preferences' in sql else None)

    def test_sound_default_and_user_isolation(self):
        self.assertEqual(self.db.preferences(self.one)['play_audio'], 1)
        self.db.save_preferences(self.one, play_audio=0)
        self.db.save_preferences(self.one, language='fr')
        self.db.migrate()
        self.assertEqual(self.db.preferences(self.one)['play_audio'], 0)
        self.assertEqual(self.db.preferences(self.two)['play_audio'], 1)

    def test_locale_query_count(self):
        template = environment('de')
        template.globals['turn_shared'] = lambda: True
        with self.app.test_request_context('/'):
            template.get_template('timeline.html').render(cameras=[dict(id=1,name='Lab')],
                can_add_camera=False, settings={'daily_export_enabled':True})
        self.assertEqual(len(self.reads),1)

    def test_account_and_request_isolation(self):
        with self.app.test_request_context('/'):
            self.assertEqual(i18n.language(), 'de')
            self.user = self.two
            self.assertEqual(i18n.language(), 'it')
            i18n.save_preferences(self.two, language='fr')
            self.assertEqual(i18n.language(), 'fr')
            self.assertEqual(i18n.t('untranslated-test-key'), 'untranslated-test-key')
        self.db.save_preferences(self.two, language='es')
        with self.app.test_request_context('/'):
            self.assertEqual(i18n.language(), 'es')
        self.user = None
        with self.app.test_request_context('/', headers={'Cookie': i18n.COOKIE+'=th'}):
            self.assertEqual(i18n.language(), 'th')
        self.assertEqual(len(self.reads),4)
