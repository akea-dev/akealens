"""Effective recording preferences, independent of the web and recorder lifecycles."""
from types import SimpleNamespace
import unittest

from akealens.recording_policy import audio_changed, effective_recording
from akealens.runtime_settings import FACTORY


class RecordingPolicy(unittest.TestCase):
    def test_audio_edits_compare_the_effective_format(self):
        for default in (False, True):
            defaults = dict(FACTORY, native_audio=default)
            for before in (None, 0, 1):
                saved = {} if before is None else dict(native_audio=before)
                self.assertFalse(audio_changed(defaults, saved, {'motion_pre_seconds': 0}))
                for after in (None, 0, 1):
                    with self.subTest(default=default, before=before, after=after):
                        edit = dict(native_audio=after)
                        old = default if before is None else bool(before)
                        new = default if after is None else bool(after)
                        self.assertEqual(audio_changed(defaults, saved, edit), old != new)
                        self.assertIs(effective_recording(defaults, saved)['native_audio'], old)
                        self.assertIs(effective_recording(defaults, edit)['native_audio'], new)

    def test_only_supported_overrides_apply(self):
        local = dict(motion_events='IsPeople', motion_pre_seconds=0, motion_post_seconds=None,
                     native_audio=1, max_clip_seconds=10)
        effective = effective_recording(FACTORY, local)
        self.assertEqual(effective, dict(FACTORY, motion_events='IsPeople', motion_pre_seconds=0,
                                         native_audio=True))
        with self.assertRaises(TypeError):
            effective['motion_pre_seconds'] = 1
        self.assertIs(effective_recording(FACTORY, {}), FACTORY)

    def test_idle_reads_reuse_the_snapshot_and_continuous_suspends_only_motion(self):
        from akealens.cameras import recording_snapshot

        system = FACTORY
        local = dict(motion_events='IsPeople', motion_pre_seconds=0, motion_post_seconds=0, native_audio=1)
        read = recording_snapshot(SimpleNamespace(snapshot=lambda: system), lambda: local)
        active = read()
        self.assertIs(read(), active)
        system = dict(FACTORY, motion_events='Continuous')
        continuous = read()
        self.assertEqual(continuous, dict(system, native_audio=True))
        self.assertIs(read(), continuous)
        local = dict(local, native_audio=0)
        self.assertIs(read(), system)
        system = FACTORY
        restored = read()
        self.assertEqual(restored, dict(active, native_audio=False))
        self.assertIs(read(), restored)
        self.assertTrue(active['native_audio'])
