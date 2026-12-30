import logging
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from akealens.application_log import History
from akealens.recorder_incidents import Incidents, retain


class Diagnostics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = SimpleNamespace(data_dir=Path(tmp.name),log_mode=1,log_capacity=50000,
                                        log_keep=True,rec_enabled=False)
        self.h = History()
        self.h.configure(self.settings)

    def test_safe_details_survive_handoff(self):
        from akealens.application_log import camera_label
        ctx = SimpleNamespace(name='camera-12')
        self.h.event('storage','Clip saved',ctx,clip='1234',duration=118.4,size=24800000,
                     target='local',elapsed=2.8,reason='secret',url='rtsp://a:b@c')
        self.h.event('ONVIF','Notification',ctx,IsMotion='false',Unknown='unknown')
        self.h.add('ONVIF','Subscription renewed',12,logging.DEBUG)
        self.assertEqual(len(self.h.rows),2)
        self.assertEqual(self.h.rows[0][4],12)
        self.assertIn('duration=118.400s size=24.800MB',self.h.rows[0][5])
        self.assertNotIn('secret',str(self.h.rows))
        self.assertEqual(camera_label('rtsp://secret@host'),'')
        self.assertEqual(camera_label('Front\nFake line'),'')
        self.h.save(self.settings)
        restored=History()
        restored.restore(self.settings)
        self.assertEqual(restored.rows[1][5],'Notification · IsMotion=false Unknown=unknown')
        self.assertEqual(restored.rows[0][5],self.h.rows[0][5])

    def test_filters_and_export(self):
        for n in range(32481):
            self.h.add('recorder','launch' if n<1245 else 'stop',1 if n else 2)
        filters = dict(q='LaUnCh',component='recorder',severity='INFO')
        page = self.h.page(0,filters)
        self.assertEqual((page['count'],page['matching'],len(page['rows'])),(32481,1245,1000))
        self.assertEqual(len(self.h.page(0,filters,True)),1245)
        self.assertEqual(len(self.h.page(0,{},True)),32481)
        self.assertEqual(self.h.page(0,dict(camera='2'))['rows'][0][0],1)

    def test_minimum_keeps_restart_boundaries_only_for_info(self):
        self.settings.log_mode = 0
        for _ in range(2):
            history = History()
            history.restore(self.settings)
            history.add('recorder', 'launch')
            history.save(self.settings)
        self.assertEqual([r[5] for r in history.rows], ['Restart', 'Restart'])
        self.assertEqual(len({r[6] for r in history.rows}), 2)

    def test_restore_resize_delete(self):
        for i in range(50000):
            self.h.add('recorder','launch',i+1)
        self.h.save(self.settings)
        path = self.settings.data_dir/'application-v1.json'
        self.assertTrue(path.is_file())
        self.settings.log_capacity = 1000
        h = History()
        h.restore(self.settings)
        self.assertFalse(path.exists())
        self.assertEqual(len(h.rows),1000)
        self.assertEqual(h.rows[-2][4],50000)
        self.assertEqual(h.rows[-1][5],'Restart')
        h.save(self.settings)
        h.clear(self.settings)
        self.assertFalse(path.exists())
        path.write_bytes(b'not JSON')
        h.restore(self.settings)
        self.assertEqual(len(h.rows),1)
        self.settings.log_keep = False
        h.restore(self.settings)
        self.assertFalse(path.exists())

    def test_handoff_fails_closed_on_timeout_and_storage_failure(self):
        from unittest.mock import patch
        self.h.add('recorder', 'launch', 1)
        with patch('akealens.application_log.time.monotonic', side_effect=[1, 3]):
            self.h.save(self.settings, deadline=2)
        self.assertEqual(list(self.settings.data_dir.iterdir()), [])
        with patch('akealens.application_log.os.replace', side_effect=OSError('disk full')):
            self.h.save(self.settings)
        self.assertEqual(list(self.settings.data_dir.iterdir()), [])
        self.assertEqual(self.h.dropped, 1)
        self.assertEqual(self.h.rows[-1][5], 'launch')

    def test_video_details(self):
        from akealens.stream_diagnostics import VideoStats
        from mp4_coverage import segment_profile
        from test_mp4_coverage import headers, fragment
        path = self.settings.data_dir/'video.mp4'
        path.write_bytes(headers()+fragment(0))
        original = segment_profile(path)
        stats = VideoStats()
        self.assertEqual(segment_profile(path,details=stats),original)
        self.assertEqual(stats.report(original.duration)['peak_bin_bps'],32)
        self.assertEqual(stats.total,8)

    def test_notification_and_renewal(self):
        from unittest.mock import Mock, patch
        from queue import Queue
        from akealens_motion import deliver_detection
        from akealens.supervisor import Supervisor
        ctx = SimpleNamespace(name='camera-2',policy_slot=None,audit_detection=None,
                              motion_watchdog=None,motion_events=('ismotion','ispeople'))
        found = [('ismotion',True,'','Changed'),('ispeople',False,'','Changed'),
                 ('private',True,'secret','Changed')]
        events = Queue()
        with patch('akealens_motion.history',self.h):
            deliver_detection(ctx,SimpleNamespace(wall=1),found,events,{},Mock())
        self.assertEqual(events.qsize(),2)
        self.assertEqual(self.h.rows[-1][4],2)
        self.assertIn('IsMotion=true IsPeople=false',self.h.rows[-1][5])
        self.assertIn('Unknown=unknown',self.h.rows[-1][5])
        self.assertNotIn('secret',str(self.h.rows))
        camera = dict(status='offline',last_error=None)
        db = Mock()
        db.camera_by_id.return_value = camera
        transitions = []
        supervisor = SimpleNamespace(db=db, clock=lambda: 1, integrity=None,
                                     camera_online=lambda prior: transitions.append(prior['status']))
        with patch('akealens.supervisor.history',self.h):
            Supervisor._on_status(supervisor,2,'online','')
            camera['status']='online'
            Supervisor._on_status(supervisor,2,'online','renewed')
            self.assertEqual(self.h.rows[-1][5],'online')
            self.settings.log_mode=2
            self.h.configure(self.settings)
            Supervisor._on_status(supervisor,2,'online','renewed')
            self.assertEqual(self.h.rows[-1][2:6],('DEBUG','ONVIF',2,'Subscription renewed'))
            self.assertEqual(transitions, ['offline'])

    def test_levels(self):
        for mode, expected in enumerate((3,4,5)):
            self.settings.log_mode = mode
            self.h.configure(self.settings)
            before = self.h.serial
            for level in (10,20,30,40,50):
                self.h.add('recorder','launch',1,level)
                self.h.handle(logging.LogRecord('akealens',level,'',1,'go2rtc stopped; restarting in 5 seconds',(),None))
            self.assertEqual(self.h.serial-before,2*expected)
        self.h.add('recorder','rtsp://test:secret@example')
        self.assertNotIn('secret',str(self.h.rows))
        self.assertEqual(self.h.rows[-1][2],'CRITICAL')

    def test_concurrent(self):
        def work(n):
            for i in range(1000):
                self.h.add('recorder','launch',n)
                if not i%100:
                    settings = SimpleNamespace(**vars(self.settings))
                    settings.log_capacity = 1000 if i % 200 else 50000
                    self.h.configure(settings)
                    rows = self.h.page(0,dict(camera=str(n)),True)
                    self.assertTrue(all(r[4]==n for r in rows))
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(work,range(1,5)))
        ids = [r[0] for r in self.h.rows]
        self.assertEqual(ids,sorted(set(ids)))

    def test_disabled_and_pressure(self):
        m = Incidents({'settings':self.settings})
        for _ in range(10):
            m.emit(1,'snapshot')
            self.assertTrue(m.events.empty())
            m.configure(True)
            m.emit(1,'launch')
            m.configure(False)
        m.configure(True)
        for _ in range(4200):
            m.emit(2,'sample')
        m.emit(1,'exit','error')
        self.assertEqual(m.events.qsize(),3585)
        m.emit(1,'launch','retry')
        m.emit(1,'progress',1)
        m.emit(1,'segment',1)
        self.assertEqual(m.events.qsize(),3588)
        for _ in range(1000):
            m.emit(2,'watchdog')
        m.emit(3,'launch','initial')
        m.emit(3,'progress',1)
        m.emit(3,'segment',1)
        m.emit(3,'exit','error')
        self.assertEqual(m.events.reserved[3],4)
        self.assertEqual([m.events.get_nowait()[1][2] for _ in range(m.events.qsize())][-4:],
                         ['launch','progress','segment','exit'])
        self.assertGreater(m.events.dropped()[2]['critical'],0)
        rows = [(i,i,1,'exit' if i==1500 else 'sample',[]) for i in range(3000)]
        counts = Counter()
        self.assertIn(rows[1500],retain(rows,1024,counts))
        self.assertEqual(counts['aggregated']+counts['truncated'],3000-len(retain(rows,1024,Counter())))
        self.assertGreater(counts['aggregated'],0)
