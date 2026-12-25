from datetime import date
import logging
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'source'))
from akealens.application_log import History
from akealens.impact import effects, simulate, STORAGE, GB
from akealens.runtime_settings import FIELDS
from camera_context import CameraContext
from recording_buffer import SegmentSpool


class Review(unittest.TestCase):
    def test_fields_both_directions(self):
        base = {f.key:f.default for f in FIELDS}
        self.assertEqual(effects(base, base, base), ({}, []))
        for f in FIELDS:
            with self.subTest(key=f.key):
                value = {'ip':'192.168.1.12','bool':not f.default,'events':'IsPeople'}.get(f.kind, f.low)
                if value == f.default:
                    value = f.high
                other = {**base, f.key:value}
                for left,right in ((base,other),(other,base)):
                    changes, warnings = effects(left,right,base)
                    self.assertEqual(list(changes),[f.key])
                    self.assertEqual('impact_restart' in warnings, f.key=='buffer_segment_seconds')
                    self.assertEqual('impact_cpu' in warnings, f.key=='live_video_copy' and not right[f.key])
                    self.assertEqual('settings_restart_pending' in warnings,
                                     f.key.startswith('go2rtc') and right!=base)
        _,warnings = effects(base,dict(base,buffer_segment_seconds=5,disk_min_free_gb=50,
                                      motion_pre_seconds=9),base)
        self.assertEqual(warnings, ['impact_restart'])

    def test_combined_whole_file_prefix(self):
        rows = [('2026-10-25',10*GB)]*32
        def run(age,quota,reserve,free):
            return simulate(rows,dict(zip(STORAGE,(age,quota,reserve))),320*GB,
                            free*GB if free is not None else None,date(2026,10,27))
        self.assertEqual(run(0,0,50,400)['count'],0)
        self.assertEqual(run(0,100,0,400)['total'],220*GB)
        self.assertEqual(run(0,100,225,0)['count'],23)
        self.assertEqual(run(1,100,225,0)['count'],32)
        self.assertEqual(run(0,0,225,None)['count'],0)

    def test_reserve_pause_and_recovery(self):
        config = dict(disk_min_free_gb=0)
        ctx = CameraContext('Test','localhost',rotation_settings=lambda:config)
        spool = type('Spool',(),{'ctx':ctx})()
        with patch('recording_buffer.shutil.disk_usage') as usage:
            usage.return_value.free = 3*GB
            for limit,ok in ((2,True),(50,False),(0,True)):
                config['disk_min_free_gb'] = limit
                self.assertEqual(SegmentSpool.reserve_available(spool),ok)
            usage.return_value.free = GB
            self.assertFalse(SegmentSpool.reserve_available(spool))

    def test_bounded_without_formatting_untrusted_records(self):
        history = History()
        history.mode = 1  # Include informational events for the capacity test.
        secret = 'Authorization: secret\nCookie: token\nrtsp://me:secret@host/<script>'
        for msg,args in [(secret,()), ('ffmpeg: %s',(secret,)),
                         ('live start failed for camera %s: %s',(4,secret))]:
            history.handle(logging.LogRecord('akealens',40,'',1,msg,args,(ValueError,ValueError(secret),None)))
        page = history.page(0)
        self.assertEqual(len(page['rows']),1)
        self.assertNotIn('secret',str(page))
        for n in range(3000):
            history.add('recorder','launch',n)
        self.assertEqual(len(history.page(0)['rows']),1000)
        self.assertEqual(len(history.page(3000)['rows']),1)
        with history.guard:
            history.add('ONVIF','online')
        self.assertEqual(history.dropped,1)
