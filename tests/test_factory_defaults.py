"""The factory settings acceptance table is independent of runtime metadata."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from akealens import __version__, __build__
from akealens.config import Settings
from akealens.db import Database
from akealens.gateway import Gateway
from akealens.integrity import RecordingIntegrity
from akealens.live import LiveManager
from akealens.runtime_settings import FIELDS, FACTORY, RuntimeSettings, validate

EXPECTED = dict(
    motion_pre_seconds=10,
    motion_post_seconds=25,
    native_audio=False,
    motion_events='IsMotion',
    local_keep_days=30,
    local_quota_gb=0,
    daily_export_enabled=True,
    motion_state_timeout=300,
    motion_sync_enabled=True,
    buffer_segment_seconds=6,
    max_clip_seconds=120,
    ram_buffer_enabled=True,
    hls_max_cameras=8,
    hls_profile='HD',
    live_video_copy=True,
    go2rtc_enabled=True,
    go2rtc_lan_ip='',
    turn_enabled=False,
    turn_tls_enabled=False,
    turn_ttl_seconds=3600,
    disk_min_free_gb=2,
    max_export_hours=24,
    daily_export_retention_minutes=180,
    ping_history=True,
    rec_enabled=False,
    log_mode=0,
    log_capacity=5000,
    log_keep=True,
)


class FactoryDefaults(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = Database(self.root / 'app.db')
        self.db.migrate()
        self.addCleanup(self.db._conn.close)

    def runtime(self, **env):
        env['DATA_DIR'] = str(self.root)
        return RuntimeSettings(Settings.from_env(env), env)

    def test_clean_install(self):
        cfg = self.runtime()
        self.db.initialize_shared_limits(cfg)
        self.assertEqual(FACTORY, EXPECTED)
        self.assertEqual(cfg.snapshot(), EXPECTED)
        self.assertFalse(cfg.load_error)
        self.assertFalse(RecordingIntegrity(dict(db=self.db, settings=cfg)).enabled)
        self.assertEqual(cfg.overrides, {})
        self.assertEqual(cfg.public_url, '')
        for f in FIELDS:
            self.assertEqual(validate(f, f.default), EXPECTED[f.key])
        self.assertEqual((ROOT / 'VERSION').read_text().strip(), __version__)
        self.assertEqual((ROOT / 'BUILD').read_text().strip(), __build__)

    def test_environment_and_documentation(self):
        sample = (ROOT / 'akealens.env.example').read_text().splitlines()
        compose = (ROOT / 'compose.yaml').read_text()
        for f in FIELDS:
            value = int(f.default) if f.kind == 'bool' else f.default
            self.assertIn(f'# {f.env}={value}', sample)
            self.assertFalse(any(line.startswith(f.env + '=') for line in sample))
            self.assertNotIn(f.env + ':', compose)
        self.assertNotIn('192.168.1.100', compose)

    def test_explicit_legacy_interval_without_segment(self):
        cfg = self.runtime(MAX_CLIP_SECONDS='110')
        self.assertFalse(cfg.load_error)
        self.assertEqual((cfg.buffer_segment_seconds, cfg.max_clip_seconds), (10, 110))

    def camera_context(self, settings, **recording):
        from akealens.cameras import context_for

        camera = dict(id=1, user_id=1, host='camera.test', port=554, onvif_port=2020,
                      stream='stream1', username_enc=None, password_enc=None, recording=recording)
        return context_for(camera, Mock(), settings)

    def test_camera_uses_startup_policy_even_when_edits_are_locked(self):
        env = dict(MOTION_PRE_SECONDS='0', MOTION_POST_SECONDS='750',
                   MOTION_EVENTS='invalid', BUFFER_SEGMENT_SECONDS='0')
        with patch.dict(os.environ, env):
            with self.assertLogs('akealens.settings') as logs:
                settings = self.runtime(**env)
            self.assertTrue(settings.load_error)
            self.assertTrue(any('MOTION_EVENTS' in message for message in logs.output))
            self.assertTrue(any('BUFFER_SEGMENT_SECONDS' in message for message in logs.output))
            with self.assertRaises(OSError):
                settings.save(dict(motion_post_seconds=12))
            ctx = self.camera_context(settings)
            self.assertEqual((ctx.pre, ctx.post, ctx.segment, ctx.motion_events),
                             (0, 750, FACTORY['buffer_segment_seconds'], {'ismotion'}))

    def test_camera_without_runtime_snapshot_reads_only_missing_defaults(self):
        with patch.dict(os.environ, MOTION_PRE_SECONDS='180', MOTION_POST_SECONDS='17',
                        MOTION_EVENTS='invalid', BUFFER_SEGMENT_SECONDS='8'):
            ctx = self.camera_context(Settings(data_dir=self.root), motion_pre_seconds=0, motion_events='IsPeople')
            self.assertEqual((ctx.pre, ctx.post, ctx.segment, ctx.motion_events), (0, 17, 8, {'ispeople'}))

    def test_precedence_and_reset(self):
        env = dict(LOCAL_KEEP_DAYS='72', GO2RTC_LAN_IP='10.5.1.2', LOG_MODE='1', MOTION_PRE_SECONDS='18')
        cfg = self.runtime(**env)
        cfg.save(dict(local_keep_days=0, go2rtc_lan_ip='', log_mode=0, live_video_copy=False))
        upgraded = self.runtime(**env)
        self.assertEqual(
            (upgraded.local_keep_days, upgraded.go2rtc_lan_ip, upgraded.log_mode, upgraded.live_video_copy),
            (0, '', 0, False),
        )
        upgraded.reset(FACTORY)
        self.assertEqual(
            (upgraded.local_keep_days, upgraded.go2rtc_lan_ip, upgraded.log_mode, upgraded.live_video_copy),
            (72, '10.5.1.2', 1, True),
        )
        self.assertEqual(self.runtime().snapshot(), EXPECTED)

    def test_interrupted_retention_initialization(self):
        cfg = self.runtime()
        self.db.initialize_shared_limits(cfg)
        cfg.path.write_text(
            '{"version":1,"values":{"max_clip_seconds":110,"hls_max_cameras":1,"log_keep":false}}'
        )
        self.db._run("INSERT INTO application_meta VALUES ('legacy_retention','1')")
        self.db._run("INSERT INTO application_meta VALUES ('integrity_enabled','1')")
        self.db.migrate()
        cfg = self.runtime()
        self.db.initialize_shared_limits(cfg)
        self.assertFalse(cfg.load_error)
        self.assertEqual(
            (cfg.local_keep_days, cfg.disk_min_free_gb, cfg.max_clip_seconds, cfg.buffer_segment_seconds),
            (0, 1, 110, 10),
        )
        self.assertTrue(RecordingIntegrity(dict(db=self.db, settings=cfg)).enabled)
        self.assertFalse(cfg.log_keep)
        self.assertEqual(cfg.hls_max_cameras, 1)
        cfg.reset(FACTORY)
        self.db.migrate()
        self.db.initialize_shared_limits(cfg)
        self.assertEqual(cfg.snapshot(), EXPECTED)

    def test_no_fake_candidate_or_eager_streams(self):
        gateway = Gateway(self.runtime())
        gateway.config = self.root / 'go2rtc.yaml'
        with patch('threading.Thread.start'):
            gateway.start()
            self.assertIn('candidates: []', gateway.config.read_text())
            with patch('subprocess.Popen') as spawn:
                manager = LiveManager(self.root / 'hls', popen=spawn)
                self.assertEqual(manager.limit(), 8)
                spawn.assert_not_called()
