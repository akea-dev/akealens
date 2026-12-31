import sys
import json
import queue
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from akealens.runtime_settings import RuntimeSettings, validate, BY_KEY
from akealens.config import Settings
from camera_context import CameraContext
from akealens_motion import MotionWatchdog, controller, motion_states, onvif_loop, Event, save_clip
from event_receipt import Receipt
from motion_policy import MotionPolicy

class SettingsTests(unittest.TestCase):
    def test_env_initial_values_and_atomic_overrides(self):
        with tempfile.TemporaryDirectory() as d:
            env={'DATA_DIR':d,'MOTION_PRE_SECONDS':'5','MOTION_POST_SECONDS':'5','MOTION_EVENTS':'IsMotion','BUFFER_SEGMENT_SECONDS':'5','MAX_CAMERAS_PER_USER':'2'}
            base=Settings.from_env(env); s=RuntimeSettings(base,env)
            self.assertEqual((s.motion_pre_seconds,s.motion_post_seconds,s.motion_events,s.buffer_segment_seconds),(5,5,'IsMotion',5))
            self.assertFalse(s.path.exists())
            sig=s.recording_signature();s.save({'daily_export_enabled':False})
            self.assertEqual(sig,s.recording_signature())
            s.save({'motion_pre_seconds':9,'go2rtc_enabled':False});self.assertEqual(sig,s.recording_signature());self.assertTrue(s.startup['go2rtc_enabled'])
            before=s.path.read_bytes()
            with self.assertRaises(ValueError):s.save({'motion_pre_seconds':6,'buffer_segment_seconds':0})
            self.assertEqual(s.path.read_bytes(),before);self.assertEqual(s.motion_pre_seconds,9)
            with patch('akealens.runtime_settings.os.replace',side_effect=OSError('failed')):
                with self.assertRaises(OSError):s.save({'motion_pre_seconds':10})
            self.assertEqual(s.motion_pre_seconds,9);self.assertEqual(s.path.read_bytes(),before)
            reload=RuntimeSettings(base,env);self.assertEqual(reload.motion_pre_seconds,9);self.assertFalse(reload.daily_export_enabled);self.assertFalse(reload.startup['go2rtc_enabled']);self.assertEqual(reload.legacy_pre_seconds,5)
            reload.reset({'motion_pre_seconds'});self.assertEqual(reload.motion_pre_seconds,5)
            self.assertNotIn('secret',reload.path.read_text().lower()); self.assertEqual(reload.path.stat().st_mode & 0o777,0o600)
    def test_daily_export_retention_setting(self):
        with tempfile.TemporaryDirectory() as d:
            base=Settings(data_dir=Path(d)); s=RuntimeSettings(base,{})
            self.assertEqual(s.daily_export_retention_minutes,180)
            sig=s.recording_signature()
            s.save({'daily_export_retention_minutes':360})
            self.assertEqual(s.recording_signature(),sig)
            self.assertEqual(RuntimeSettings(base,{}).daily_export_retention_minutes,360)
            s.reset({'daily_export_retention_minutes'})
            self.assertEqual(s.daily_export_retention_minutes,180)
            self.assertEqual(RuntimeSettings(base,{'DAILY_EXPORT_RETENTION_MINUTES':'240'}).daily_export_retention_minutes,240)
            self.assertEqual(RuntimeSettings(base,{'DAILY_EXPORT_RETENTION_MINUTES':'99999'}).daily_export_retention_minutes,180)
            for value in (0,29,1441,'1.5'):
                with self.assertRaises(ValueError):s.save({'daily_export_retention_minutes':value})
    def test_legacy_recording_policy_loads_without_spurious_override(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Settings(data_dir=Path(directory))
            self.assertEqual(RuntimeSettings(base, {'MOTION_EVENTS': 'IsPeople,IsMotion'}).motion_events, 'IsMotion')
            self.assertEqual(RuntimeSettings(base, {'MOTION_EVENTS': 'IsPeople'}).motion_events, 'IsPeople')
            settings_path = base.data_dir / 'application-settings.json'
            settings_path.write_text(json.dumps({'version':1,'values':{'motion_events':'IsMotion,IsPeople'}}))
            self.assertEqual(RuntimeSettings(base, {}).motion_events, 'IsMotion')

    def test_validation(self):
        for k,v in [('motion_events',''),('motion_events','custom'),('go2rtc_lan_ip','127.0.0.1'),('go2rtc_lan_ip','8.8.8.8'),('motion_state_timeout','0'),('disk_min_free_gb','nan'),('live_video_copy','bad')]:
            with self.subTest(k=k,v=v),self.assertRaises(ValueError):validate(BY_KEY[k],v)
    def test_corrupt_file_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            base=Settings(data_dir=Path(d));p=Path(d)/'application-settings.json';p.write_text('broken')
            s=RuntimeSettings(base,{});self.assertTrue(s.load_error)
            with self.assertRaises(OSError):s.save({'motion_pre_seconds':7})
            self.assertEqual(p.read_text(),'broken')

class MotionTests(unittest.TestCase):
    def test_queued_episode_policy(self):
        for old, new in ((60, 10), (10, 60)):
            with self.subTest(old=old), tempfile.TemporaryDirectory() as d:
                live = [dict(motion_pre_seconds=5, motion_post_seconds=old, motion_events='IsMotion',
                             motion_state_timeout=300, buffer_segment_seconds=5, max_clip_seconds=300)]
                slot = [None]
                ctx = CameraContext(name='test', host='camera', data_dir=Path(d), segment=5,
                                    post=old, policy_slot=slot, rotation_settings=lambda:live[0])
                events, stop, starts = queue.Queue(), threading.Event(), []
                for at, state in ((0,True),(2,False),(2+old,True),(3+old,False),(3.1+2*old,True)):
                    events.put((1000+at, 'IsMotion', state))
                def report(kind, detail):
                    if kind == 'motion':
                        current = slot[0]
                        starts.append((current.post, current.pre, current.motion_state_timeout, current.motion_events))
                        live[0] = dict(live[0], motion_post_seconds=new, motion_pre_seconds=8,
                                       motion_state_timeout=90, motion_events='IsPeople')
                    if events.empty():
                        stop.set()
                with patch('akealens_motion.time.time', return_value=1000), patch('akealens_motion.prune_buffer'):
                    controller(ctx, events, stop, report)
                self.assertEqual(starts, [(old,5,300,{'ismotion'}), (new,8,90,{'ispeople'})])

    def test_continuous_switch_during_silence_without_worker_restart(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = dict(motion_pre_seconds=5, motion_post_seconds=25, motion_events='IsMotion',
                       motion_state_timeout=30, buffer_segment_seconds=5, max_clip_seconds=120)
            now = 1000
            live, stop, clips = [cfg], threading.Event(), []
            ctx = CameraContext(name='test', host='camera', data_dir=Path(d), segment=5,
                                motion_ingress=threading.Lock(), policy_slot=[None],
                                rotation_settings=lambda:live[0])

            class Silence(queue.Queue):
                def get(self, block=True, timeout=None):
                    nonlocal now
                    if block:
                        now += 1
                        if now == 1003:
                            live[0] = dict(cfg, motion_events='Continuous')
                        if now == 1023:
                            live[0] = cfg
                        if now == 1040:
                            stop.set()
                    raise queue.Empty

            with patch('akealens_motion.time.time', lambda:now), patch('akealens_motion.prune_buffer'), \
                 patch('akealens_motion.save_clip', lambda c,e:clips.append(e)):
                controller(ctx, Silence(), stop)
            self.assertEqual([(c.start,c.end,c.pre,c.detections) for c in clips], [(1003,1023,0,[])])

    def test_authoritative_timeout_and_refresh(self):
        policy = MotionPolicy(300, 25)
        policy.observe(0, 'ismotion', True)
        policy.observe(1, 'ispeople', True)
        policy.observe(295, 'ismotion', True)
        self.assertIsNone(policy.advance(594))
        self.assertEqual(policy.status, 'active')
        self.assertIsNone(policy.advance(595))
        self.assertEqual(policy.status, 'unknown')
        self.assertEqual(policy.episode.end, 620)
        self.assertEqual(policy.advance(621).reason, 'expired')

    def test_motion_alarm_fallback_and_equal_receipt_order(self):
        policy = MotionPolicy(30, 5)
        topic = 'tns1:VideoSource/MotionAlarm'
        policy.observe(10, 'state', True, 'VideoSource/VideoLoss')
        self.assertIsNone(policy.episode)
        policy.observe(10, 'state', True, topic)
        self.assertEqual(policy.source, 'motionalarm')
        self.assertEqual(policy.observe(11, 'state', True, topic).kind, 'confirmation')
        policy.observe(12, 'state', False, topic)
        self.assertEqual(policy.episode.end, 17)
        policy.observe(12, 'state', True, topic)
        self.assertIsNone(policy.episode.end)
        policy.observe(12, 'state', False, topic)
        self.assertEqual(policy.episode.end, 17)

    def test_local_clock_step_interrupts_the_episode_and_accepts_new_receipts(self):
        for changed in (Receipt(500, 12), Receipt(5000, 12)):
            with self.subTest(changed=changed):
                policy = MotionPolicy(30, 5)
                policy.observe(Receipt(1000, 10), 'ismotion', True)
                policy.observe(Receipt(1001, 11), 'ismotion', True)
                completed = policy.advance(changed)
                self.assertEqual((completed.start, completed.end, completed.reason), (1000, 1001, 'clock'))
                self.assertEqual(policy.status, 'unknown')
                policy.observe(changed, 'ismotion', True)
                self.assertEqual(policy.episode.start, changed.wall)
                self.assertEqual(policy.status, 'active')

    def test_initial_people_is_stale_and_recent_classification_is_latched(self):
        policy = MotionPolicy(30, 5, True)
        policy.observe(1, 'ispeople', True, operation='initialized')
        policy.observe(2, 'ismotion', True)
        policy.observe(3, 'ispeople', True)
        self.assertFalse(policy.episode.qualified)
        policy.observe(4, 'ispeople', False)
        policy.observe(5, 'ispeople', True)
        policy.observe(6, 'ispeople', False)
        self.assertTrue(policy.episode.qualified)
        policy.observe(7, 'ismotion', False)
        policy.observe(8, 'ismotion', True)
        self.assertTrue(policy.episode.qualified)
        self.assertIsNone(policy.episode.end)
        policy.observe(9, 'ismotion', False)
        self.assertTrue(policy.advance(15).qualified)
        policy.observe(19.5, 'ispeople', True)
        policy.observe(20, 'ismotion', True)
        self.assertTrue(policy.episode.qualified)

    def test_watchdog_requests_once_and_only_motion_refreshes(self):
        for timeout, grace in ((30, 15), (300, 30), (3600, 30)):
            with self.subTest(timeout=timeout):
                watchdog = MotionWatchdog(timeout)
                self.assertEqual(watchdog.remaining(100), float('inf'))
                watchdog.confirm('ismotion', 100)
                self.assertEqual(watchdog.remaining(100), grace)
                watchdog.confirm('ismotion', 100 + grace - 1)
                self.assertEqual(watchdog.remaining(100 + grace), grace - 1)
                self.assertEqual(watchdog.remaining(100 + 2 * grace), 0)
                watchdog.request()
                self.assertEqual(watchdog.response(), 'no initialized state observed')
                self.assertEqual(watchdog.remaining(1000), float('inf'))
                watchdog.request()
                watchdog.initialized([('ispeople', True, '', 'initialized')])
                self.assertEqual(watchdog.response(), 'partial initialized state observed')
                watchdog.request()
                watchdog.initialized([('ismotion', False, '', 'initialized')])
                self.assertEqual(watchdog.response(), 'authoritative initialized state observed')
                watchdog.confirm('ismotion', None)
                self.assertEqual(watchdog.remaining(1000), float('inf'))

    def test_subscription_watchdog_and_failed_synchronization(self):
        for fault in (None, RuntimeError('ActionNotSupported')):
            with self.subTest(fault=fault):
                watchdog = MotionWatchdog(30)
                context = CameraContext(name='test', host='camera', motion_watchdog=watchdog)
                stop = threading.Event()
                now = [100.0]
                calls = []

                def wait(seconds):
                    boundaries = (106, 125, 145)
                    now[0] = min(now[0] + seconds, next(t for t in boundaries if t > now[0]))
                    if now[0] == 106:
                        watchdog.confirm('ismotion', now[0])
                    if now[0] == 125:
                        watchdog.confirm('ismotion', None)
                    if now[0] >= 145:
                        stop.set()

                def soap(*args, **kwargs):
                    calls.append(now[0])
                    if fault is not None:
                        raise fault

                with patch.object(watchdog.wake, 'wait', side_effect=wait), \
                     patch('akealens_motion.time.time', side_effect=lambda: now[0]), \
                     patch('akealens_motion.time.monotonic', side_effect=lambda: now[0]), \
                     patch('akealens_motion._register_webhook', return_value=('token','callback')), \
                     patch('akealens_motion.subscribe_webhook', return_value='subscription'), \
                     patch('akealens_motion.unsubscribe'), patch('akealens_motion.soap', side_effect=soap):
                    onvif_loop(context, queue.Queue(), stop)
                self.assertEqual(calls, [100] if fault else [100, 121])

    def test_parser_valid_boolean(self):
        c=CameraContext(name='test',host='camera');xml='<NotificationMessage><SimpleItem Name="IsMotion" Value="true"/><SimpleItem Value="0" Name="IsPeople"/><SimpleItem Name="IsMotion" Value="invalid"/></NotificationMessage>'
        self.assertEqual(list(motion_states(c,xml)),[('ismotion',True),('ispeople',False)])
    def scenario(self, notifications, final, *, post=5, mode=None, journal=None, rotation=300):
        with tempfile.TemporaryDirectory() as d:
            ctx=CameraContext(name='test',host='camera',data_dir=Path(d),pre=5,post=post,segment=5,rotation_default=rotation,
                              motion_events=mode or frozenset({'ismotion', 'ispeople'}), motion_state_timeout=300)
            if journal:
                (ctx.data_dir / 'motion-journal.json').write_text(json.dumps(journal))
            stop=threading.Event(); clock=[1000];clips=[];reports=[];start=1000
            pending=list(notifications)
            class Events:
                def get(self,timeout):
                    clock[0]+=1
                    if clock[0]>start+final:stop.set();raise queue.Empty
                    if pending and pending[0][0]<=clock[0]-start:
                        at,*item=pending.pop(0);return (start+at,*item)
                    raise queue.Empty
            with patch('akealens_motion.time.time',side_effect=lambda:clock[0]),patch('akealens_motion.save_clip',side_effect=lambda c,e:clips.append((e.start-start,e.end-start))),patch('akealens_motion.prune_buffer'):
                controller(ctx,Events(),stop,lambda k,d:reports.append((k,d)))
            return clips,reports
    def test_dec23_short_pulses_are_finals_not_rotations(self):
        # Seconds relative to 13:06 UTC. Parallel MotionAlarm confirms IsMotion.
        changes = [8.404,9.269,44.497,47.849,50.503,51.569,79.236,80.687,
                   94.585,95.564,95.867,97.281,98.422,99.763]
        events = []
        for i, at in enumerate(changes):
            events.extend([(at,'ismotion',i%2==0),
                           (at,'state',i%2==0,'VideoSource/MotionAlarm','changed')])
        clips,_ = self.scenario(events,160,post=25,rotation=120)
        self.assertEqual([(round(a,3),round(b,3)) for a,b in clips],
                         [(8.404,34.269),(44.497,76.569),(79.236,124.763)])

    def test_active_120_second_rotation_and_postroll_equality(self):
        clips,_ = self.scenario([(1,'ismotion',True),(110,'ismotion',True),
                                 (220,'ismotion',True),(251,'ismotion',False),
                                 (276,'ismotion',True),(281,'ismotion',False)],
                                330,post=25,rotation=120)
        self.assertEqual(clips,[(1,121),(121,241),(241,306)])

    def test_c210_trace_stale_person_never_extends_capture(self):
        alt = ('VideoSource/MotionAlarm', 'changed')
        events = [(0.016, 'ismotion', True), (0.016, 'state', True, *alt),
                  (0.361, 'ispeople', True), (0.959, 'ispeople', True),
                  (0.959, 'ismotion', True), (0.959, 'state', True, *alt),
                  (3.531, 'ismotion', False), (3.531, 'state', False, *alt)]
        for mode in ({'ismotion', 'ispeople'}, {'ispeople'}):
            clips, reports = self.scenario(events, 340, post=25, mode=mode)
            self.assertEqual(len(clips), 1)
            self.assertAlmostEqual(clips[0][0], 0.016)
            self.assertAlmostEqual(clips[0][1], 28.531)
            self.assertIn(('motion_state', 'inactive'), reports)

    def test_person_only_late_qualification_preserves_earlier_splits(self):
        mode = {'ispeople'}
        events = [(1, 'ismotion', True), (250, 'ismotion', True),
                  (360, 'ispeople', True), (380, 'ismotion', False),
                  (420, 'ismotion', True), (430, 'ispeople', True), (445, 'ismotion', False)]
        clips, _ = self.scenario(events, 480, mode=mode)
        self.assertEqual(clips, [(1, 301), (301, 385)])

    def test_person_only_bounded_staging_reports_late_qualification(self):
        with patch('akealens_motion.MAX_UNQUALIFIED_SECONDS', 305):
            clips, reports = self.scenario(
                [(1,'ismotion',True), (250,'ismotion',True), (500,'ismotion',True),
                 (620,'ispeople',True), (630,'ismotion',False)], 660, mode={'ispeople'})
        self.assertEqual(clips, [(301, 601), (601, 635)])
        self.assertTrue(any(kind == 'error' and 'staging limit' in detail for kind, detail in reports))

    def test_journal_recovers_only_qualified_clips(self):
        journal = {'active': {'start': 994, 'end': 1020},
                   'pending': [{'start': 980, 'end': 990}], 'unqualified': [994]}
        clips, _ = self.scenario([], 20, mode={'ispeople'}, journal=journal)
        self.assertEqual(clips, [(-20, -10)])

    def test_continuous_confirmed_motion_and_normal_stop(self):
        clips,reports=self.scenario([(1,'ismotion',True),(250,'ismotion',True),(500,'ismotion',True),(620,'ismotion',False)],650)
        self.assertEqual(len(clips),3);self.assertEqual(clips[-1][1],625);self.assertIn(('motion_state','inactive'),reports)
    def test_short_event(self):
        clips,_=self.scenario([(1,'ismotion',True),(4,'ismotion',False)],30)
        self.assertEqual(clips,[(1,9)])

    def test_motion_resumes_during_post_roll(self):
        clips,_=self.scenario([(1,'ismotion',True),(4,'ismotion',False),(6,'ismotion',True),(40,'ismotion',False)],60)
        self.assertEqual(clips,[(1,45)])
    def test_person_state_does_not_merge_separate_episodes(self):
        clips,_=self.scenario([(1,'ismotion',True),(4,'ismotion',False),(6,'ispeople',True),(9,'ispeople',False),(12,'ismotion',True),(40,'ismotion',False)],60)
        self.assertEqual(clips, [(1, 9), (12, 45)])
    def test_separate_events_after_post_roll(self):
        clips,_=self.scenario([(1,'ismotion',True),(4,'ismotion',False),(10,'ismotion',True),(20,'ismotion',False)],45)
        self.assertEqual(clips,[(1,9),(10,25)])
    def test_resumed_motion_still_has_finite_cap(self):
        clips,_=self.scenario([(1,'ismotion',True),(4,'ismotion',False),(6,'ismotion',True),(250,'ismotion',True),(320,'ismotion',False)],350)
        self.assertEqual(clips,[(1,301),(301,325)])
    def test_continuation_does_not_repeat_preroll(self):
        from mp4_coverage import Profile
        profile = Profile(((0, 5),), 100, .05, 5)
        self.enterContext(patch('mp4_coverage.segment_profile', return_value=profile))
        with tempfile.TemporaryDirectory() as d:
            ctx=CameraContext(name='test',host='camera',data_dir=Path(d),pre=5,post=5,segment=5)
            files=[(t,Path(d)/f'{t}.mp4') for t in range(990,1030,5)]
            selections=[]
            with patch('akealens_motion.segments',return_value=files),patch('akealens_motion.join',side_effect=lambda parts,*args,**kw:selections.append(parts)):
                save_clip(ctx,Event(1001,1011))
                save_clip(ctx,Event(1011,1021,continuation=True))
            self.assertEqual([p.stem for p in selections[0]],['995','1000','1005','1010'])
            self.assertEqual([p.stem for p in selections[1]],['1015','1020'])
            with patch('akealens_motion.segments',return_value=files),patch('akealens_motion.join',side_effect=lambda parts,*args,**kw:selections.append(parts)):
                save_clip(ctx,Event(1021,1023,continuation=True,episode_id='a'*32))
            self.assertEqual(len(selections), 2)  # crossing segment already belongs to part two

if __name__=='__main__':unittest.main()
