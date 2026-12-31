"""Historical clip timing and current camera policy use different defaults."""
import os
import unittest
from datetime import datetime
from unittest.mock import patch

import test_recording_deletion as archive
from akealens.app import create_app
from akealens.cameras import context_for
from akealens.recordings import recording_identity
from akealens.runtime_settings import FACTORY, legacy_pre_seconds
from timeline_metadata import write_metadata


class LegacyRecordingSettings(unittest.TestCase):
    def start(self, raw, expected):
        # Keep the real environment in place through both HTTP requests and restart.
        self.enterContext(patch.dict(os.environ, MOTION_PRE_SECONDS=raw, MOTION_EVENTS='IsMotion'))
        fx = self.fx = archive.RecordingDeletion()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.app.config['PROPAGATE_EXCEPTIONS'] = False
        state = fx.app.extensions['akealens']
        vault = state['vault']
        fx.db.set_camera_status(fx.cid, username_enc=vault.encrypt('fixture'), password_enc=vault.encrypt('test'))
        settings = state['settings']
        self.assertFalse(settings.load_error)
        self.assertEqual(settings.legacy_pre_seconds, expected)
        settings.save({'motion_pre_seconds': 12})
        fx.db.save_recording_options(fx.cid, {'motion_pre_seconds': 5})
        return settings

    def check_pre(self, expected):
        fx = self.fx
        state = fx.app.extensions['akealens']
        camera = fx.db.camera_by_id(fx.cid)
        self.assertEqual(context_for(camera, state['vault'], state['settings']).pre, expected)

    def check_archive(self, clock):
        fx = self.fx
        exact = datetime.fromisoformat(fx.day + 'T10:09:59').timestamp()
        write_metadata(fx.b, dict(version=1, start=exact, motion=exact+1, requested_end=exact+3,
                                  segments=[[exact, 3]], clock='receive'))
        fx.app.extensions['akealens']['invalidate_archive'](fx.cid)
        with self.subTest(route='timeline'):
            response = fx.a_client.get(fx.url)
            self.assertEqual(response.status_code, 200)
            old, timed = response.json['events']
            self.assertEqual((old['start'], old['approx']), (datetime.fromisoformat(fx.day+'T'+clock).timestamp(), True))
            self.assertEqual((timed['start'], timed['approx']), (exact, False))
        # Derive identities from the files so a broken timeline cannot hide a scope failure.
        for path, start, approx in ((fx.a, clock, True), (fx.b, '10:09:59', False)):
            with self.subTest(route='scope', clip=path.name):
                fx.app.extensions['akealens']['invalidate_archive'](fx.cid)
                event = dict(action_url=f'/api/recordings/{fx.cid}/{fx.day}/{path.name}',
                             identity=recording_identity(path))
                response = fx.action(fx.a_client, event, 'scope')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['start'][:19], f'{fx.day} {start}')
                self.assertIs(response.json['approximate'], approx)

    def test_historical_value_above_current_input_limit(self):
        settings = self.start('180', 180)
        fx = self.fx
        with self.assertRaises(ValueError):
            settings.save({'motion_pre_seconds': 180})
        response = fx.a_client.post(f'/cameras/{fx.cid}/recording',
                                    data=dict(csrf_token='test', motion_pre_seconds=180))
        self.assertEqual(response.status_code, 400)
        with self.subTest(camera='override'):
            self.check_pre(5)
        self.check_archive('09:57:00')
        fx.db.save_recording_options(fx.cid, {'motion_pre_seconds': None})
        with self.subTest(camera='inherit'):
            self.check_pre(12)
        fx.app = create_app(fx.settings, fx.db)
        fx.a_client = fx.client(fx.admin)
        restarted = fx.app.extensions['akealens']['settings']
        self.assertEqual((restarted.motion_pre_seconds, restarted.legacy_pre_seconds), (12, 180))
        self.check_pre(12)
        restarted.reset({'motion_pre_seconds'})
        self.check_pre(180)
        self.check_archive('09:57:00')

    def test_valid_environment_and_explicit_zero(self):
        self.start('18', 18)
        # Older callers can still pass the plain infrastructure settings.
        self.assertEqual(legacy_pre_seconds(self.fx.settings), 18)
        self.fx.db.save_recording_options(self.fx.cid, {'motion_pre_seconds': 0})
        self.check_pre(0)
        self.check_archive('09:59:42')

    def test_zero_historical_estimate(self):
        self.start('0', 0)
        self.check_pre(5)
        self.check_archive('10:00:00')

    def test_invalid_text_keeps_startup_warning_and_fallback(self):
        with self.assertLogs('akealens.settings', level='WARNING') as warnings:
            self.start('invalid', FACTORY['motion_pre_seconds'])
        self.assertIn('MOTION_PRE_SECONDS', ' '.join(warnings.output))
        self.check_archive('09:59:50')
        self.check_pre(5)
