"""Capacity outcomes, preflight isolation, and administrator protection."""
import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.capacity import BUILD, Benchmark, ProductionRecovery, WORK, assessment, finish, make_work, results
from akealens.capacity_metrics import bottlenecks, classify_process, recovery_healthy, summarize, warnings
from akealens.capacity_worker import (SafetyChecks, VirtualCamera, execute, growth_step, recover, motion_plan,
                                      launch_interval, run_stage, scenarios)
from akealens.config import Settings
from akealens.runtime_settings import RuntimeSettings
from durable_files import write_json
from timeline_metadata import write_metadata


def run():
    return {'schema': 1, 'build': BUILD, 'status': 'running', 'started': time.time(), 'profile': 'full', 'quality': '1080p',
            'stages': [{'complete': True, 'real': 2, 'simulated': 14},
                       {'complete': False, 'real': 2, 'simulated': 18}]}


class CapacityTest(unittest.TestCase):
    def test_recommendation_uses_only_fully_passed_stages(self):
        report = finish(run(), 'capacity_reached', ['storage_io', 'cpu', 'storage_io'])
        self.assertEqual((report['highest'], report['recommended']), (16, 14))
        self.assertEqual(report['reasons'], ['storage_io', 'cpu'])
        self.assertIsNone(finish(run(), 'cancelled')['recommended'])
        five = dict(run(), stages=[{'complete': True, 'real': 2, 'simulated': 3}])
        self.assertEqual(finish(five, 'completed')['recommended'], 4)
        self.assertIsNone(finish(run(), 'failed')['recommended'])
        self.assertIsNone(finish(dict(run(), stages=[]), 'capacity_reached')['recommended'])

    def test_recommendation_assessment_and_limits(self):
        for passed, recommended in ((1, 0), (6, 5), (8, 7), (9, 8)):
            with self.subTest(passed=passed):
                report = finish(dict(run(), stages=[dict(complete=True, real=0, simulated=passed)]), 'completed')
                self.assertEqual(report['bound'], 'lower')
                self.assertEqual(report['recommended'], recommended)
                self.assertEqual(assessment(report, 0)['additional'], recommended)
                self.assertEqual(assessment(report, recommended)['status'], 'at')
                self.assertEqual(assessment(report, recommended + 1)['status'], 'above')
                self.assertEqual(assessment(report, recommended + 1)['additional'], 0)
        self.assertEqual(assessment(report, 2), dict(status='available', additional=6, use=25))
        self.assertIsNone(assessment(dict(report, stale=True), 2)['additional'])
        self.assertIsNone(assessment(report, 2, active=True)['additional'])
        self.assertIsNone(assessment(finish(run(), 'cancelled'), 2)['additional'])
        self.assertIsNone(assessment(None, 2)['additional'])
        zero = finish(dict(run(), stages=[dict(complete=True, real=0, simulated=0),
                                          dict(complete=False, real=0, simulated=1)]), 'capacity_reached', ['cpu'])
        self.assertEqual(zero['recommended'], 0)
        self.assertIsNone(assessment(zero, 0)['use'])
        self.assertEqual(zero['bound'], 'boundary')
        noisy = finish(dict(run(), stages=run()['stages'] + [dict(complete=True, real=2, simulated=20)]),
                       'capacity_reached', ['cpu'])
        self.assertIsNone(noisy['recommended'])
        self.assertEqual(noisy['bound'], 'partial')

    def test_effective_workload_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self.state(Path(tmp))
            camera = dict(id=1, host='cam', port=554, stream='main', recording={}, password_enc='secret')
            state['db'].all_enabled_cameras = lambda: [camera, dict(camera, id=2, recording={})]
            manager = Benchmark(state)
            before = manager.camera_signature()
            camera['recording'].update(motion_events='Continuous')
            mixed = manager.camera_signature()
            self.assertNotEqual(before, mixed)
            camera['recording']['motion_pre_seconds'] = 99
            self.assertEqual(mixed, manager.camera_signature())
            state['settings'].save(dict(motion_events='Continuous'))
            continuous = manager.camera_signature()
            self.assertNotEqual(mixed, continuous)
            state['settings'].save(dict(max_clip_seconds=60))
            self.assertNotEqual(continuous, manager.camera_signature())
            state['settings'].save(dict(motion_events='IsMotion', max_clip_seconds=120, log_keep=False))
            self.assertEqual(mixed, manager.camera_signature())
            self.assertNotIn('secret', json.dumps(manager.workload()))

    def test_resource_change_stales_a_saved_estimate(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = Benchmark(self.state(Path(tmp)))
            with patch('akealens.capacity.cpu_capacity', return_value=4):
                signature, _ = manager.camera_signature()
                write_json(manager.result_path('1080p'), finish(dict(run(), signature=signature), 'completed'))
                self.assertFalse(manager.status('1080p')['run']['stale'])
            with patch('akealens.capacity.cpu_capacity', return_value=2):
                state = manager.status('1080p')
                self.assertTrue(state['run']['stale'])
                self.assertIsNone(state['assessment']['additional'])

    def test_reference_inherits_global_settings_and_caps_only_test_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self.state(Path(tmp))
            manager = Benchmark(state)
            before, cfg = manager.workload()
            self.assertEqual(scenarios(cfg, False), [dict(id=None, mode='IsMotion', preferred='aac',
                                                         pre=10, post=25, audio='aac', rotation=120)])
            state['settings'].save(dict(motion_events='Continuous', native_audio=True))
            after, cfg = manager.workload()
            self.assertNotEqual(before, after)
            self.assertEqual(scenarios(cfg, False), [dict(id=None, mode='Continuous', preferred='native',
                                                         pre=0, post=0, audio='native', rotation=30)])
            self.assertEqual(scenarios(cfg, True)[0]['rotation'], 60)
            self.assertEqual(state['settings'].max_clip_seconds, 120)
            self.assertEqual(manager.camera_signature(), (after, 0))

    def test_profiles_mix_modes_and_use_actual_audio_after_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self.state(Path(tmp))
            state['settings'].save(dict(native_audio=True))
            base = dict(host='private', port=554, stream='main')
            state['db'].all_enabled_cameras = lambda: [
                dict(base, id=1, recording=dict(motion_events='Continuous')),
                dict(base, id=2, recording=dict(motion_events='Continuous')),
                dict(base, id=3, recording=dict(motion_events='IsPeople', motion_pre_seconds=18,
                                               motion_post_seconds=31, native_audio=0)),
                dict(base, id=4, recording={})]
            formats = {1: 'native', 2: 'native', 3: 'pending', 4: 'missing'}
            state['supervisor'] = SimpleNamespace(recording_audio=lambda cid: {'format': formats[cid]},
                                                  buffer_status=lambda: {})
            manager = Benchmark(state)
            signature, cfg = manager.workload()
            profiles = scenarios(cfg, True)
            self.assertEqual([p['id'] for p in profiles], [1, 3, 4, 2])
            self.assertEqual([(p['mode'], p['audio'], p['pre'], p['post']) for p in profiles], [
                ('Continuous', 'native', 0, 0), ('IsPeople', 'aac', 18, 31),
                ('IsMotion', 'missing', 10, 25), ('Continuous', 'native', 0, 0)])
            self.assertNotIn('private', json.dumps(cfg))
            warm, _, end, events = motion_plan(4, cfg, True)
            self.assertGreaterEqual(warm, 18 + cfg['segment'])
            self.assertGreaterEqual(end, 2 * profiles[0]['rotation'])
            self.assertEqual(len({at for at, _, on in events if not on}), 2)
            write_json(manager.result_path('1080p'), finish(dict(run(), signature=signature), 'completed'))
            self.assertFalse(manager.status()['run']['stale'])
            formats[2] = 'aac'
            self.assertTrue(manager.status()['run']['stale'])
            changed, cfg = manager.workload()
            self.assertEqual((cfg['cameras'][1]['preferred'], cfg['cameras'][1]['audio']), ('native', 'aac'))
            state['integrity'] = SimpleNamespace(enabled=True)
            self.assertNotEqual(changed, manager.workload()[0])
            settings = state['settings']
            settings.save(dict(motion_events='Continuous'))
            with patch.object(settings, 'snapshot', wraps=settings.snapshot) as read:
                _, continuous = manager.workload(include_resources=False)
                read.assert_called_once_with()
            profiles = continuous['cameras']
            self.assertTrue(all((p['mode'], p['pre'], p['post']) == ('Continuous', 0, 0) for p in profiles))
            self.assertEqual([(p['preferred'], p['audio']) for p in profiles],
                             [('native', 'native'), ('native', 'aac'), ('aac', 'aac'), ('native', 'missing')])

    def test_stage_growth_uses_tightest_resource(self):
        def step(cpu, **metrics):
            stats = dict(free_memory_pct=75, disks={'archive': {'free_mib': 4096, 'latency_ms': 1}}, **metrics)
            return growth_step(dict(simulated=8, metrics=stats, steady_cpu={'cpu': {'p95': cpu}}), 1792)

        self.assertEqual([step(cpu) for cpu in (30, 50, 68, 86)], [8, 4, 2, 1])
        for metric in ('temperature', 'io_wait', 'io_pressure', 'memory_pressure', 'web_ms', 'cpu_throttle'):
            self.assertEqual(step(20, **{metric: {'p95': 90 if metric != 'web_ms' else 350}}), 1)
        self.assertEqual(step(20, temperature={'p95': 72}, temperature_change=4), 1)
        self.assertEqual(growth_step(dict(simulated=8, metrics={}, steady_cpu={}), 1792), 1)
        self.assertEqual(growth_step(dict(simulated=8, metrics={'free_memory_pct': 4},
                                          steady_cpu={'cpu': {'p95': 20}}), 1792), 4)
        self.assertEqual(growth_step(dict(simulated=8, metrics={'free_memory_pct': 75,
            'disks': {'archive': {'free_mib': 1950, 'latency_ms': 1}}},
            steady_cpu={'cpu': {'p95': 20}}), 1792), 1)

    def test_missing_observations_are_not_zero(self):
        samples = [self.sample()] * 8
        info = summarize(samples)
        self.assertIsNone(info['temperature'])
        self.assertIsNone(info['container_cpu'])
        self.assertIsNone(info['thermal_throttle'])
        self.assertEqual(bottlenecks(info, samples), [])

    @staticmethod
    def sample(**changes):
        return dict(dict(cpu=43, container_cpu=None, cpu_throttle=None, io_wait=None, io_pressure=None,
                         memory_pressure=None, temperature=None, web_ms=None, disks={}, cores={'cpu0': 35},
                         free_memory_mib=500, free_memory_pct=50, effective_cores=1, thermal_throttle=None, interval=2),
                    **changes)

    def test_burst_sustained_mean_and_core_warning(self):
        normal = [self.sample(cores={'cpu0': 99})] * 15
        burst = normal + [self.sample(cpu=100, container_cpu=100, cpu_throttle=0)]
        self.assertEqual(bottlenecks(summarize(burst), burst), [])
        self.assertEqual(warnings(summarize(burst)), ['busy_core'])
        sustained = [self.sample(cpu=70, container_cpu=70, cpu_throttle=0)] * 16
        self.assertEqual(bottlenecks(summarize(sustained), sustained), ['container_limits', 'cpu'])
        intermittent = normal + [self.sample(cpu=86)] * 3
        self.assertEqual(bottlenecks(summarize(intermittent), intermittent), ['cpu'])
        quotas = [self.sample(container_cpu=42, cpu_throttle=4)] * 12
        self.assertEqual(bottlenecks(summarize(quotas), quotas), ['cpu_throttle'])

    def test_emergency_distinguishes_a_transient_and_preserves_combined_container_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            checks = SafetyChecks(dict(source=tmp, archive=tmp, ram=tmp, reserve=1.75), synthetic=True)
            self.assertEqual(checks.check(self.sample(cpu=100, container_cpu=100, cpu_throttle=0)), [])
            normal = self.sample(container_cpu=40, cpu_throttle=0)
            self.assertEqual(checks.check(normal), [])
            high = dict(normal, container_cpu=95)
            self.assertEqual(checks.check(high), [])
            self.assertEqual(checks.check(dict(normal, cpu_throttle=14)), [])
            self.assertEqual(checks.check(high), ['container_limits', 'cpu_throttle'])
            self.assertEqual(checks.tripped, [dict(seconds=6.0, samples=3,
                thresholds={'container_limits': 95, 'cpu_throttle': 12}, peaks={'container_limits': 95, 'cpu_throttle': 14})])
            self.assertEqual(checks.check(dict(normal, free_memory_mib=12, free_memory_pct=1)), [])
            self.assertEqual(checks.check(dict(normal, memory_pressure=6)), ['memory'])
            self.assertEqual(checks.check(dict(normal, temperature=82)), ['temperature'])

    def test_cpu_guard_uses_consecutive_measured_intervals(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = dict(source=tmp, archive=tmp, ram=tmp, reserve=1.75)
            for high, signal in ((dict(cpu=100), 'cpu'), (dict(container_cpu=96), 'container_limits'),
                                 (dict(cpu_throttle=12), 'cpu_throttle')):
                with self.subTest(signal=signal):
                    checks = SafetyChecks(config, synthetic=True)
                    normal = dict.fromkeys(high, 40 if signal != 'cpu_throttle' else 0)
                    for expected in ([], [], [signal]):
                        self.assertEqual(checks.check(self.sample(**high)), expected)
                    self.assertEqual(checks.tripped[0]['seconds'], 6)
                    self.assertEqual(checks.check(self.sample(**normal)), [])
                    for _ in range(3):
                        self.assertEqual(checks.check(self.sample(interval=1.75, **high)), [])
                    self.assertEqual(checks.check(self.sample(interval=1.75, **high)), [signal])
                    self.assertEqual(checks.tripped[0]['samples'], 4)
            checks = SafetyChecks(config, synthetic=True)
            for _ in range(3):
                self.assertEqual(checks.check(self.sample(cpu=94.9, container_cpu=92)), [])
            self.assertEqual(checks.check(self.sample(cpu=99, container_cpu=92, interval=3)), [])
            self.assertEqual(checks.check(self.sample(cpu=99, container_cpu=92, interval=3)), ['cpu'])
            self.assertEqual(checks.tripped[0]['samples'], 2)

    def test_delayed_or_missing_cpu_measurement_stops_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = dict(source=tmp, archive=tmp, ram=tmp, reserve=1.75)
            no_interval = self.sample(cpu=100)
            no_interval.pop('interval')
            for late in (self.sample(interval=5, cpu=100), self.sample(cpu=None), self.sample(cpu=float('nan')), no_interval):
                checks = SafetyChecks(config, synthetic=True)
                self.assertEqual(checks.check(self.sample(cpu=100)), [])
                self.assertEqual(checks.check(late), ['metrics_unavailable'])
            checks = SafetyChecks(config, synthetic=True)
            self.assertEqual(checks.check(self.sample(cpu=92, container_cpu=98)), [])
            self.assertEqual(checks.check(self.sample(cpu=60)), ['metrics_unavailable'])
            self.assertEqual(SafetyChecks(config, synthetic=True).check(self.sample(cpu=None, container_cpu=40)), [])

    def test_stage_classifies_cpu_only_and_mixed_protection_differently(self):
        variations = (
            ({}, True, 'cpu_protection', ['cpu']),
            ({'io_wait': 27}, True, 'unsafe', ['storage_io', 'cpu']),
            ({'web_ms': 900}, True, 'unsafe', ['web', 'cpu']),
            ({'temperature': 82}, True, 'unsafe', ['temperature', 'cpu']),
            ({'thermal_throttle': True}, True, 'unsafe', ['temperature', 'cpu']),
            ({'free_memory_mib': 100}, True, 'cpu_protection', ['cpu']),
            ({'memory_pressure': 6}, True, 'unsafe', ['memory', 'cpu']),
            ({'disks': {'archive': dict(free_mib=12, busy_pct=0, latency_ms=0, read_mib_s=0, write_mib_s=0)}},
             True, 'unsafe', ['storage_space', 'cpu']),
            ({'interval': 5}, True, 'technical', ['metrics_unavailable']),
            ({}, False, 'technical', ['cpu', 'cleanup']),
        )
        for extra, cleaned, stop, reasons in variations:
            with self.subTest(extra=extra, cleaned=cleaned), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)
                clock = [100.]
                sample = self.sample(cpu=99)
                final = {**sample, **extra}
                if extra.get('disks'):
                    sample = dict(sample, disks={'archive': {**extra['disks']['archive'], 'free_mib': 2048}})
                samples = Mock()
                samples.sample.side_effect = [sample, sample, final]
                config = dict(source=tmp, archive=tmp, ram=tmp, reserve=1.75, segment=5, parent=os.getpid())
                spool = SimpleNamespace(completed=1, failures=0, accepted_bytes=0, sync_seconds=0, persisted=0,
                                        pending=0, last_completed=100)
                camera = SimpleNamespace(spool=spool, errors=0, uploads=0, worker=Mock())
                camera.worker.ctx.recording_activity.backlog.return_value = (0, 0)
                budget = Mock()
                load = Mock(live=None, merger=None, error=None, done=False, playback_bytes=0, export_bytes=0)
                load.close.return_value = cleaned
                def wait_for_sample(seconds, _):
                    clock[0] += seconds
                with patch('akealens.capacity_worker.time.monotonic', side_effect=lambda: clock[0]), \
                        patch('akealens.capacity_worker.wait', side_effect=wait_for_sample), \
                        patch('akealens.capacity_worker.UserLoad', return_value=load):
                    stage = run_stage(dict(run(), real=2), config, samples, path/'result.json', path, budget, [camera],
                                      1234, 48, plan=(10, 20, 30, []))
                self.assertEqual(stage['stop'], stop)
                self.assertEqual(stage['reasons'], reasons)
                self.assertFalse(stage['complete'])
                self.assertEqual(stage['phase'], 'warming')
                self.assertEqual(stage['metrics']['cpu']['peak'], 99)
                camera.worker.stop_event.set.assert_called_once()

    def test_large_launches_allow_probe_time_within_the_checkpoint_window(self):
        self.assertEqual(launch_interval(4, 4), .15)
        self.assertEqual(launch_interval(8, 4), .5)
        self.assertEqual(launch_interval(8, 8), .15)
        for count in range(25):
            self.assertLessEqual(launch_interval(count, 4) * count, 6)

    def test_stage_samples_shutdown_and_rejects_a_hot_or_stalled_drain(self):
        from recording_stop import StopBudget
        for mode, stop in [('normal', None), ('hot', 'cpu_protection'), ('stalled', 'capacity'),
                           ('fallback', 'technical')]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)
                clock = [100.]
                spool = SimpleNamespace(completed=0, failures=0, accepted_bytes=0, sync_seconds=0,
                                        persisted=0, pending=0, last_completed=100, audio=Mock())
                spool.audio.snapshot.return_value = {'format': 'aac'}
                camera = SimpleNamespace(worker=Mock(), spool=spool, errors=0, uploads=0,
                                         clips=Mock(return_value=[path/'a.mp4']), windows=[[100, 102]],
                                         profile=dict(mode='IsMotion', pre=0, audio='aac', rotation=120),
                                         finisher=Mock(), start_drain=Mock(), drained=True, replayed=False)
                camera.worker.ctx.continuous = False
                camera.worker.ctx.recording_activity.backlog.return_value = (0, 0)
                if mode == 'fallback':
                    camera.profile['audio'] = 'native'
                    spool.audio.snapshot.return_value = {'format': 'aac', 'reason': 'probe'}
                if mode in ('normal', 'fallback'):
                    # The closing tail is busy for the first sample. It must
                    # not reset the previously settled live/export workload.
                    camera.finisher.is_alive.side_effect = [True, False]
                else:
                    camera.finisher.is_alive.return_value = True
                manager = Mock(live=Mock(poll=lambda: 0), merger=None, done=True, error=None,
                               playback_bytes=100, export_bytes=200)
                metrics = Mock()

                def advance(seconds, _):
                    clock[0] += seconds
                    if not camera.start_drain.called:
                        spool.completed += 1
                        spool.last_completed = clock[0]
                        camera.uploads = 1

                def sample():
                    if camera.start_drain.called:
                        busy = mode == 'normal' and camera.finisher.is_alive.call_count == 1
                        camera.worker.ctx.recording_activity.backlog.return_value = (1, 1) if busy else (0, 0)
                        return self.sample(cpu=99 if mode == 'hot' else 30)
                    return self.sample()

                metrics.sample.side_effect = sample
                cfg = dict(source=tmp, archive=tmp, ram=tmp, reserve=1.75, segment=5, parent=os.getpid())
                clip = dict(motion=100, requested_end=102, segments=[[100, 2]])
                with (patch('akealens.capacity_worker.time.monotonic', side_effect=lambda: clock[0]),
                      patch('akealens.capacity_worker.time.time', side_effect=lambda: clock[0]),
                      patch('akealens.capacity_worker.wait', side_effect=advance),
                      patch('akealens.capacity_worker.StopBudget', side_effect=lambda **kw: StopBudget(clock[0], **kw)),
                      patch('akealens.capacity_worker.UserLoad', return_value=manager),
                      patch('akealens.capacity_worker.read_metadata', return_value=clip)):
                    stage = run_stage(dict(run(), real=1, profile='quick'), cfg, metrics, path/'result.json',
                                      path, Mock(), [camera], 1234, 16, plan=(0, 0, 12, []))
                camera.start_drain.assert_called_once()
                self.assertEqual(stage['stop'], stop, stage)
                self.assertEqual(stage['complete'], mode == 'normal', stage)
                self.assertGreaterEqual(stage['drain_seconds'], 2)
                if mode == 'hot':
                    self.assertEqual(stage['seconds_over_95'], 6)
                if mode == 'stalled':
                    self.assertEqual(stage['reasons'], ['archive_backlog'])
                if mode == 'fallback':
                    self.assertEqual(stage['reasons'], ['audio_profile'])
                    row, = stage['recording']
                    self.assertEqual((row['audio'], row['expected_audio'], row['audio_reason']),
                                     ('aac', 'native', 'probe'))
                    self.assertEqual(row['errors'], 0)
                    self.assertTrue(row['coverage']['complete'])

    def test_recovery_requires_fresh_production_segments_and_baseline_headroom(self):
        baseline = {1: (True, 1, 5, 100, 0, 0, 'ok')}
        gate = ProductionRecovery(baseline)
        self.assertFalse(gate.ready('3', baseline))
        self.assertFalse(gate.ready('3', baseline))
        self.assertFalse(gate.ready('3', baseline))
        healthy = {1: (True, 2, 5, 105, 0, 0, 'ok')}
        self.assertTrue(gate.ready('3', healthy))
        self.assertFalse(gate.ready('4', healthy))
        delayed = {1: (True, 2, 5, 110, 1, 0, 'ok')}
        self.assertFalse(gate.ready('4', delayed))
        samples = summarize([self.sample(cpu=25, container_cpu=23)])
        self.assertTrue(recovery_healthy(self.sample(cpu=34, container_cpu=30), samples, 1792))
        self.assertFalse(recovery_healthy(self.sample(cpu=45, container_cpu=30), samples, 1792))
        self.assertFalse(recovery_healthy(self.sample(cpu=20, container_cpu=None), samples, 1792))

    def test_classifies_processes_without_combining_simulation_with_recording(self):
        for args, simulated, label in (
            (['go2rtc'], True, 'simulator'), (['go2rtc'], False, 'go2rtc'),
            (['ffmpeg', '-segment_format'], True, 'recorder'), (['ffmpeg', '-stream_loop'], True, 'simulator'),
            (['ffmpeg', '-xerror'], False, 'archive'), (['ffmpeg', '/tmp/day.mp4.part'], False, 'export'),
            (['ffprobe'], True, 'ffprobe'), (['python3'], False, 'python'),
        ):
            self.assertEqual(classify_process(args, simulated), label)

    def test_motion_rotates_cohorts_and_uses_actual_roll_times(self):
        cfg = dict(segment=5, rotation=120, reference=dict(mode='IsMotion', pre=15, post=7, audio='aac'))
        warm, _, archive, quick = motion_plan(8, cfg, full=False)
        self.assertGreaterEqual(warm, 20)
        self.assertEqual([index for _, index, on in quick if on], list(range(8)))
        self.assertEqual([index for _, index, on in quick if not on], list(range(8)))
        self.assertGreater(quick[1][0], quick[0][0])
        self.assertGreaterEqual(archive, quick[-1][0] + 7 + 5)
        def peak(events):
            count = highest = 0
            for _, _, on in events:
                count += 1 if on else -1
                highest = max(highest, count)
            return highest
        self.assertEqual(peak(quick), 2)
        _, _, _, full = motion_plan(8, cfg, full=True)
        self.assertEqual(peak(full), 4)
        cfg['reference']['post'] = 600
        _, _, long_archive, long_plan = motion_plan(8, cfg, full=True)
        self.assertGreaterEqual(long_archive, long_plan[-1][0] + 605)

    def test_archive_proof_must_belong_to_the_current_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            camera = VirtualCamera.__new__(VirtualCamera)
            camera.worker = SimpleNamespace(ctx=SimpleNamespace(storage=SimpleNamespace(root=path)))
            for name, motion in (('late-from-prior-stage.mp4', 50), ('current-stage.mp4', 100)):
                clip = path / name
                clip.touch()
                write_metadata(clip, dict(version=1, start=motion-5, motion=motion, requested_end=motion+10))
            self.assertEqual(camera.clips(since=90), [path / 'current-stage.mp4'])

    def test_inactive_results_survive_restart_independently_and_go_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            state = self.state(path)
            before = Benchmark(state)
            fingerprint, _ = before.camera_signature()
            old_2k = finish(dict(run(), quality='2k', build=1, signature=fingerprint), 'completed')
            write_json(before.result_path('2k'), old_2k)
            report = finish(dict(run(), signature=fingerprint), 'completed')
            before.persist_final(report)
            after = Benchmark(state)
            self.assertEqual(after.status()['quality'], '1080p')
            self.assertFalse(after.status('1080p')['run']['stale'])
            self.assertTrue(after.status('2k')['run']['legacy'])
            self.assertEqual(after.status('2k')['run']['recommended'], old_2k['recommended'])
            state['settings'].save({'ram_buffer_enabled': False})
            self.assertTrue(after.status('1080p')['run']['stale'])
            write_json(after.path, dict(run(), quality='2k'))
            make_work(path / WORK)
            after.recover_interrupted()
            self.assertEqual(results(after.result_path('1080p')), report)
            self.assertEqual(after.status('2k')['run']['reasons'], ['interrupted'])
            self.assertFalse(after.path.exists())
            self.assertFalse((path / WORK).exists())

    def test_restart_after_publishing_terminal_report_keeps_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = Benchmark(self.state(Path(tmp)))
            checkpoint = run()
            final = finish(checkpoint, 'completed')
            write_json(manager.path, checkpoint)
            write_json(manager.result_path('1080p'), final)
            manager.recover_interrupted()
            self.assertEqual(results(manager.result_path('1080p')), final)
            self.assertFalse(manager.path.exists())

    def test_preflight_does_not_modify_production_or_start_a_second_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            state = self.state(path)
            state['settings'].save({'disk_min_free_gb': 1000000})
            active = Benchmark(state)
            keep = path / 'production.mp4'
            keep.write_bytes(b'keep')
            previous = path / WORK
            make_work(previous)
            (previous / 'synthetic.mp4').write_bytes(b'discard')
            with active.lock:
                self.assertTrue(active.start('quick'))
                self.assertFalse(active.start('full'))
            active.thread.join(5)
            self.assertFalse(active.thread.is_alive())
            self.assertEqual(results(active.result_path('1080p'))['reasons'], ['storage_space'])
            self.assertEqual(keep.read_bytes(), b'keep')
            self.assertFalse(previous.exists())

    def test_cancel_reaps_test_process_and_removes_only_test_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            fixture = path / 'benchmark-fixture.mp4'
            fixture.touch()
            manager = Benchmark(self.state(path))
            launched = threading.Event()
            calls = []
            popen = subprocess.Popen

            def launch(*args, **kwargs):
                process = popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                start_new_session=True)
                calls.append(process)
                launched.set()
                return process

            with patch('akealens.capacity.FIXTURE_DIR', path), \
                    patch('akealens.capacity.shutil.which', return_value='/test/go2rtc'), \
                    patch('akealens.capacity.subprocess.Popen', side_effect=launch):
                self.assertTrue(manager.start('quick'))
                self.assertTrue(launched.wait(4))
                self.assertTrue(manager.cancel())
                manager.thread.join(6)
                self.assertFalse(manager.thread.is_alive())
                self.assertIsNotNone(calls[0].poll())
            self.assertEqual(results(manager.result_path('1080p'))['status'], 'cancelled')
            self.assertFalse((path / WORK).exists())
            self.assertTrue(fixture.is_file())

    def test_parent_requires_recovery_clearance_and_a_successful_worker_exit(self):
        for scenario in ('recovered', 'production', 'configuration_changed', 'exit_failure', 'telemetry_timeout'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root/'benchmark-fixture.mp4').touch()
                state = self.state(root)
                state['db'].all_enabled_cameras = Mock(return_value=[dict(id=i, host='cam', port=554, stream='main')
                                                                     for i in (1, 2)])
                state['db'].camera_count = Mock(return_value=2)
                manager = Benchmark(state)
                cleared = []
                launched = threading.Event()
                sample = [0]

                def production():
                    sample[0] += 1
                    stamp = time.time()
                    archive = 'error' if launched.is_set() and scenario == 'production' else 'ok'
                    return {i: (True, stamp, 5, stamp + sample[0]*.001, 0, 0, archive) for i in (1, 2)}

                def launch(*args, **kwargs):
                    config = json.loads(Path(args[0][-1]).read_text())
                    path = Path(config['result'])
                    checkpoint = results(path)
                    stages = [dict(real=2, simulated=n, complete=n != 6, stop='cpu_protection' if n == 6 else None,
                                   reasons=['cpu'] if n == 6 else []) for n in (0, 4, 6)]
                    checkpoint.update(stages=stages, recovering='2', phase='unloading')
                    if scenario == 'telemetry_timeout':
                        checkpoint.update(recovering=None, phase='warming', sampled_at=time.monotonic()-30)
                    write_json(path, checkpoint)
                    permit = Path(config['source'])/'recovered.json'
                    launched.set()
                    if scenario == 'configuration_changed':
                        state['db'].all_enabled_cameras.return_value = []

                    def poll():
                        if not permit.exists():
                            return None
                        if not cleared:
                            cleared.append(json.loads(permit.read_text()))
                            stages[-1]['recovery'] = 'passed'
                            stages.append(dict(real=2, simulated=5, complete=True, stop=None, reasons=[]))
                            write_json(path, finish(checkpoint, 'capacity_reached', ['cpu']))
                        return 1 if scenario == 'exit_failure' else 0

                    return Mock(poll=poll)

                wait = manager.stop.wait
                with patch.object(manager, 'production', side_effect=production), \
                        patch.object(manager.stop, 'wait', side_effect=lambda _: wait(.005)), \
                        patch('akealens.capacity.FIXTURE_DIR', root), \
                        patch('akealens.capacity.shutil.which', return_value='/test/go2rtc'), \
                        patch('akealens.capacity.subprocess.Popen', side_effect=launch), \
                        patch('akealens.capacity.stop_process'):
                    self.assertTrue(manager.start('full'))
                    manager.thread.join(5)
                    self.assertFalse(manager.thread.is_alive())
                result = results(manager.result_path('1080p'))
                self.assertFalse((root / WORK).exists())
                if scenario == 'recovered':
                    self.assertEqual(cleared, [{'stage': '2'}])
                    self.assertEqual((result['status'], result['highest'], result['recommended']), ('capacity_reached', 7, 6))
                    self.assertTrue(result['cpu_recovered'])
                else:
                    self.assertEqual(result['status'], 'failed')
                    self.assertIsNone(result['recommended'])
                    reason = {'exit_failure': 'worker_error', 'telemetry_timeout': 'metrics_unavailable'}.get(scenario, scenario)
                    self.assertEqual(result['reasons'], [reason])
                    self.assertEqual(bool(cleared), scenario == 'exit_failure')

    def test_old_maximum_setting_is_ignored_without_losing_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path/'application-settings.json').write_text(json.dumps(
                {'version': 1, 'values': {'max_cameras_total': 1, 'ram_buffer_mib': 128, 'ram_buffer_enabled': False}}))
            state = self.state(path)
            self.assertNotIn('ram_buffer_mib', state['settings'].snapshot())
            self.assertFalse(state['settings'].ram_buffer_enabled)
            self.assertNotIn('max_cameras_total', state['settings'].snapshot())
            self.assertFalse(state['settings'].load_error)

    def test_real_settings_default_and_custom_archive_roots(self):
        for custom in (False, True):
            with self.subTest(custom=custom), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)
                base = Settings(data_dir=path,
                                storage_local_root=str(path/'archive') if custom else '')
                self.assertIsInstance(base.local_root, str)
                state = self.state(path)
                state['settings'] = RuntimeSettings(base, environ={})
                state['settings'].save({'disk_min_free_gb': 1000000})
                manager = Benchmark(state)
                archive = Path(base.local_root)
                archive.mkdir()
                keep = archive/'production.mp4'
                keep.write_bytes(b'keep')
                self.assertTrue(manager.start('quick'))
                manager.thread.join(5)
                self.assertFalse(manager.thread.is_alive())
                report = results(manager.result_path('1080p'))
                self.assertIsNotNone(report)
                self.assertEqual(report['status'], 'failed')
                self.assertEqual(report['reasons'], ['storage_space'])
                write_json(manager.path, run())
                make_work(archive/WORK)
                manager.recover_interrupted()
                self.assertEqual(results(manager.result_path('1080p'))['reasons'], ['interrupted'])
                self.assertFalse((archive/WORK).exists())
                self.assertEqual(keep.read_bytes(), b'keep')

    def test_unexpected_setup_exception_is_saved_in_resolution_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = Benchmark(self.state(Path(tmp)))
            with patch('akealens.capacity.make_work', side_effect=RuntimeError('test crash')), self.assertLogs():
                self.assertTrue(manager.start('full', '2k'))
                manager.thread.join(5)
            self.assertFalse(manager.thread.is_alive())
            self.assertEqual(manager.status('2k')['run']['reasons'], ['worker_error'])
            self.assertIsNone(manager.status('1080p')['run'])

    def test_marker_inode_exhaustion_rolls_back_only_our_empty_directory(self):
        import errno
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/WORK
            with patch.object(Path, 'touch', side_effect=OSError(errno.ENOSPC, 'no inodes')):
                with self.assertRaises(OSError) as error:
                    make_work(path)
            self.assertEqual(error.exception.errno, errno.ENOSPC)
            self.assertFalse(path.exists())
            make_work(path)
            with self.assertRaises(FileExistsError):
                make_work(path)
            self.assertTrue(path.is_dir())

    def test_parallel_managers_share_the_file_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self.state(Path(tmp))
            first, second = Benchmark(state), Benchmark(state)
            with first.acquire_lock():
                self.assertFalse(second.start('quick', '2k'))

    def test_adaptive_benchmark_runs_and_safe_refinement(self):
        cases = (
            # Field run: 2, 6, 8 (CPU protection), then 7 after safe recovery.
            ('full', 2, {6: ('cpu',)}, 'cpu_protection', [], 68, [0, 4, 6, 5], 7, 6, 'boundary'),
            ('full', 2, {6: ('cpu',), 5: ('cpu_throttle',)}, 'cpu_protection', [], 68, [0, 4, 6, 5], 6, 5, 'boundary'),
            ('full', 2, {6: ('cpu',), 5: ('cpu_throttle',)}, 'cpu_protection', ['adjacent_recovery'],
             68, [0, 4, 6, 5], 6, None, 'partial'),
            ('full', 2, {6: ('cpu',)}, 'cpu_protection', ['budget'], 68, [0, 4, 6], 6, 5, 'range'),
            ('full', 2, {6: ('cpu',)}, 'cpu_protection', ['cleanup'], 68, [0, 4, 6], 6, None, 'partial'),
            ('full', 2, {6: ('cpu',)}, 'cpu_protection', ['recovery'], 68, [0, 4, 6], 6, None, 'partial'),
            ('full', 2, {6: ('cpu',)}, 'cpu_protection', ['cancel'], 68, [0, 4, 6], 6, None, 'partial'),
            ('full', 2, {6: ('cpu', 'web')}, True, [], 68, [0, 4, 6], 6, None, 'partial'),
            ('full', 2, {5: ('cpu',)}, 'cpu_protection', [], 85, [0, 4, 5], 6, 5, 'boundary'),
            ('full', 1, {4: ('container_limits',)}, 'cpu_protection', [], 38, [0, 4, 2, 3], 4, 3, 'boundary'),
            ('full', 0, {4: ('cpu_throttle',), 2: ('cpu_throttle',)}, 'cpu_protection', [], 38, [0, 4, 2, 1], 1, 0, 'boundary'),
            ('full', 0, {0: ('cpu',)}, True, [], 38, [0], None, None, None),
            ('quick', 2, {4: ('cpu',), 2: ('cpu',)}, 'cpu_protection', [], 38, [0, 4, 2], 2, 1, 'range'),
            # Fail at six total, pass four and five after a successful recovery.
            ('full', 2, {4: ('cpu',)}, False, [], 38, [0, 4, 2, 3], 5, 4, 'boundary'),
            # Six pass, ten fail, then test eight and nine.
            ('full', 2, {8: ('cpu',), 7: ('cpu',)}, False, [], 38, [0, 4, 8, 6, 7], 8, 7, 'boundary'),
            ('full', 2, {4: ('memory',), 2: ('memory',)}, False, [], 38, [0, 4, 2, 1], 3, 2, 'boundary'),
            ('full', 2, {4: ('storage_io',)}, False, [], 38, [0, 4, 2, 3], 5, 4, 'boundary'),
            ('full', 2, {4: ('temperature',)}, False, [], 38, [0, 4, 2, 3], 5, 4, 'boundary'),
            ('full', 2, {4: ('cpu',)}, False, ['recovery'], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('cpu',)}, False, ['cleanup'], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('cpu',)}, True, [], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('production',)}, True, [], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('memory',)}, True, [], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('temperature',)}, True, [], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('recording',)}, False, [], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('user_workload',)}, False, [], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {4: ('test_budget',)}, True, [], 38, [0, 4], 2, None, 'partial'),
            ('full', 2, {0: ('cpu',)}, False, [], 38, [0], None, None, None),
            ('full', 0, {}, False, [], 30, [0, 4, 8, 16, 24], 24, 21, 'lower'),
            ('full', 1, {6: ('cpu',)}, False, [], 68, [0, 4, 6, 5], 6, 5, 'boundary'),
            ('quick', 2, {4: ('cpu',)}, False, [], 38, [0, 4, 2], 4, 3, 'range'),
            ('quick', 0, {}, False, [], 38, [0, 4], 4, 3, 'lower'),
        )
        for profile, real, failures, hard, recovery, peak, expected, highest, recommended, bound in cases:
            with self.subTest(profile=profile, real=real, failures=failures, hard=hard, recovery=recovery), \
                    tempfile.TemporaryDirectory() as tmp:
                source = Path(tmp)
                path = source / 'result.json'
                write_json(path, dict(run(), stages=[], real=real, profile=profile))
                config = dict(result=str(path), source=tmp, archive=tmp, ram=tmp, ram_enabled=False,
                              probe_web=False, parent=os.getpid(), rotation=120,
                              reference=dict(mode='IsMotion', pre=0, post=5, audio='aac'),
                              segment=5, reserve=1.75, deadline=time.monotonic() + 600)
                targets = []

                def stage(*args):
                    target = len(args[6])
                    targets.append(target)
                    return dict(real=real, simulated=target, complete=target not in failures,
                                stop=('unsafe' if hard is True else hard or 'capacity') if target in failures else None,
                                reasons=list(failures.get(target, ())),
                                metrics=dict(free_memory_pct=70, disks={'archive': dict(free_mib=4096, latency_ms=2)}),
                                steady_cpu={'cpu': {'p95': peak}})

                def clearance(current, cfg, *_):
                    self.assertTrue(unload.call_args.kwargs['discard'])
                    if recovery == ['cancel']:
                        raise InterruptedError
                    if recovery == ['adjacent_recovery']:
                        return ['recovery'] if current['stages'][-1]['simulated'] == 5 else []
                    if recovery == ['budget']:
                        cfg['deadline'] = time.monotonic() + 1
                        return []
                    return recovery

                def remove_load(*args, discard=False):
                    if discard and recovery == ['cleanup']:
                        raise OSError('Cannot remove test segments')

                with patch('akealens.capacity_worker.Metrics', return_value=SimpleNamespace(cores=4)), \
                        patch('akealens.capacity_worker.wait'), \
                        patch('akealens.capacity_worker.rtsp_server', return_value=(Mock(poll=lambda: None), 1234)), \
                        patch('akealens.capacity_worker.SegmentReceiver'), patch('akealens.capacity_worker.VirtualCamera'), \
                        patch('akealens.capacity_worker.run_stage', side_effect=stage), \
                        patch('akealens.capacity_worker.unload', side_effect=remove_load) as unload, \
                        patch('akealens.capacity_worker.recover', side_effect=clearance) as resume:
                    result = execute(config)
                self.assertEqual(targets, expected)
                self.assertEqual(len(targets), len(set(targets)))
                self.assertEqual((result['highest'], result['recommended'], result['bound']),
                                 (highest, recommended, bound))
                if hard is True or recovery == ['cleanup'] or failures.get(0) or any(reasons[0] in ('recording', 'user_workload')
                                                  for reasons in failures.values()):
                    resume.assert_not_called()
                if hard == 'cpu_protection' and recommended is not None:
                    self.assertTrue(result['cpu_recovered'])
                    self.assertEqual(resume.call_count, len(failures))
                    self.assertTrue(all(s['recovery'] == 'passed' for s in result['stages'] if s['stop'] == hard))
                if recovery == ['cancel']:
                    self.assertEqual(result['status'], 'cancelled')
                self.assertEqual([s['simulated'] for s in result['stages'] if s['complete']],
                                 [n for n in targets if n not in failures])

    def test_insufficient_test_time_does_not_start_the_worker_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'result.json'
            write_json(path, dict(run(), real=2, stages=[]))
            config = dict(result=str(path), source=tmp, archive=tmp, ram=tmp, ram_enabled=False,
                          parent=os.getppid(), probe_web=False, segment=5, rotation=120,
                          reference=dict(mode='IsMotion', pre=0, post=5, audio='aac'),
                          reserve=1.75, deadline=time.monotonic() + 1)
            with patch('akealens.capacity_worker.Metrics'), patch('akealens.capacity_worker.run_stage') as stage:
                report = execute(config)
            stage.assert_not_called()
            self.assertEqual(report['reasons'], ['timeout'])
            self.assertIsNone(report['recommended'])

    def test_recovery_requires_unloaded_cpu_and_matching_production_clearance(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            path = source / 'checkpoint.json'
            metrics = Mock()
            metrics.sample.side_effect = [self.sample(cpu=i) for i in (95, 20, 20, 50, 20, 20, 20)]
            config = dict(source=tmp, archive=tmp, ram=tmp,
                          parent=os.getpid(), segment=2, reserve=1.75, deadline=time.monotonic() + 25)

            def wait_for_sample(*_):
                write_json(source / 'recovered.json', {'stage': '4'})

            with patch('akealens.capacity_worker.wait', side_effect=wait_for_sample):
                self.assertEqual(recover(dict(run(), stage=4), config, metrics, path,
                                         summarize([self.sample(cpu=20)])), [])
            self.assertEqual(metrics.sample.call_count, 7)

    def test_persistent_external_cpu_load_prevents_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            config = dict(source=tmp, archive=tmp, ram=tmp, parent=os.getpid(), segment=2, reserve=1.75, deadline=130.)
            clock = [100.]
            metrics = Mock()
            metrics.sample.return_value = self.sample(cpu=79)
            def wait_for_sample(seconds, _):
                clock[0] += seconds
                write_json(path/'recovered.json', {'stage': '2'})
            with patch('akealens.capacity_worker.time.monotonic', side_effect=lambda: clock[0]), \
                    patch('akealens.capacity_worker.wait', side_effect=wait_for_sample):
                self.assertEqual(recover(dict(run(), stage=2), config, metrics, path/'checkpoint.json',
                                         summarize([self.sample(cpu=20)])), ['recovery'])

    @staticmethod
    def state(path):
        base = Settings(data_dir=path, storage_local_root=str(path/'archive'))
        return {'settings': RuntimeSettings(base, environ={}),
                'db': Mock(camera_count=lambda: 0, all_enabled_cameras=lambda: [])}


if __name__ == '__main__':
    unittest.main()
