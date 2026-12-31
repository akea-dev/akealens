"""Independent frame order and clock checks for #152."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'source'))
from akealens.archive_time import recording_intervals
from akealens.integrity import measure, validated_ranges
from akealens.export_range import source_ranges, report_coverage
from akealens_motion import measured_segments, coverage_gaps, join
from coverage_map import align_rotation_edges, groups, media_position, TICK
from mp4_coverage import segment_coverage, segment_profile
from recording_fixture import recording_segments
from recording_validation import Media, media_identity
from timeline_index import connect_index, current_key, indexed_media, store_duration
from segment_clock import SegmentClock
from timeline_metadata import read_metadata, write_metadata


def metadata(segments, clock=None):
    result = dict(version=1, motion=segments[0][0], start=segments[0][0], segments=segments,
                  requested_end=sum(segments[-1]))
    if clock:
        result['clock'] = clock
    return result


def spool():
    return SimpleNamespace(lock=threading.Lock(), clocks={})


class ClockTests(unittest.TestCase):
    def test_rotation_edge_rescaling_only(self):
        for delta, mode, adjust in [(.0001, 'receive', True), (.6, 'receive', False),
                                    (.0001, 'estimated', False)]:
            a = dict(episode='one', part=0, clock=mode, start=100.8, end=220.2, duration=119.4)
            b = dict(episode='one', part=1, clock=mode, start=220.2+delta, end=340.2, duration=120)
            align_rotation_edges([a,b])
            self.assertEqual(a['end']==b['start'], adjust)
            self.assertEqual(a['duration'],119.4)

    def test_filename_rounding_at_rotation(self):
        old = metadata([[100,119.4]])
        self.assertAlmostEqual(220-sum(recording_intervals(None,'',119.4,0,old)[0][:2]), .6)
        first = metadata([[100.8,119.4]], 'receive')
        second = metadata([[220.2,120]], 'receive')
        spans = validated_ranges(first,119.4)+validated_ranges(second,120)
        self.assertAlmostEqual(spans[0][1], spans[1][0])
        self.assertEqual(measure(100.8,340.2,spans,TICK)[1], [])
        self.assertEqual(report_coverage(spans,100.8,340.2)['missing'], 0)
        # Same integer filenames can also represent a real loss.
        second = metadata([[220.8,120]], 'receive')
        spans = validated_ranges(first,119.4)+validated_ranges(second,120)
        self.assertAlmostEqual(measure(100.8,340.2,spans,TICK)[1][0][0],220.2)
        self.assertEqual(report_coverage(spans,100.8,340.2)['missing'], .6)

    def test_legacy_span_does_not_advance_media(self):
        m = metadata([[100,4.6],[105,4.6],[111,2.6]])
        a,b = recording_intervals(None,'',11.8,0,m)
        self.assertAlmostEqual(b[0]-a[0]-a[1],1.4)
        self.assertAlmostEqual(b[2],9.2)
        self.assertAlmostEqual(media_position(groups(m,11.8)[0][4],106),5.6)
        self.assertAlmostEqual(source_ranges(None,11.8,0,m)[2][2],9.2)
        legacy = metadata([[100,4.8],[106,6]])
        self.assertEqual(len(recording_intervals(None,'',10.8,0,legacy)),2)
        self.assertNotIn('clock',legacy)

    def test_csv_timescale_noise_does_not_accumulate_as_missing_time(self):
        spans = [(i, i+.9999) for i in range(240)]
        self.assertEqual(report_coverage(spans,0,240)['missing'],0)
        self.assertEqual(measure(0,240,spans,TICK)[1],[])

    def test_fragment_hole_and_missing_segment_are_different(self):
        m = metadata([[100,2],[102.4,2],[110,2]], 'receive')
        m['skips'] = [[1,.4]]
        self.assertEqual([r[2] for r in source_ranges(None,6.4,0,m)], [0,2.4,4.4])
        self.assertEqual(len(recording_intervals(None,'',6.4,0,m)),3)
        spans = validated_ranges(m,6.4)
        self.assertEqual(report_coverage(spans,100,112)['missing'],6)
        self.assertEqual(coverage_gaps(m['segments'], TICK),measure(100,112,spans,TICK)[1])

    def test_stale_proof_cannot_replace_measured_index(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path, index = root/'clip.mp4', root/'index.db'
        path.touch()
        key, identity = current_key(path), media_identity(path.stat())
        media = Media(4, ())
        old = metadata([[100,4]])
        write_metadata(path,old)
        self.assertTrue(store_duration(index,path,key,media,old,identity))
        new = metadata([[100.8,4]], 'receive')
        write_metadata(path,new)
        with closing(connect_index(index)) as db:
            self.assertIsNone(indexed_media(db,key,identity,new))
        self.assertFalse(store_duration(index,path,key,media,old,identity))
        self.assertTrue(store_duration(index,path,key,media,new,identity))
        with closing(connect_index(index)) as db:
            self.assertEqual(db.execute('SELECT start,end FROM coverage_media').fetchall(),[(100.8,104.8)])
            self.assertEqual(indexed_media(db,key,identity,new).seconds,4)

    def test_uncertain_and_restarted_inputs(self):
        sp = spool()
        name = '19700101_000140Z.mp4'
        paths = [(100,Path(name))]
        clock = SegmentClock(sp,99,False)
        clock.entry(name+',0,4')
        self.assertIsNone(measured_segments(sp, paths,110))
        clock.header('[info] Duration: N/A, start: 100.750000, bitrate: N/A')
        clock.entry(name+',0,4')
        self.assertEqual(measured_segments(sp, paths,110)[0][0][0],100.75)
        next_clock = SegmentClock(sp,105,False)
        next_clock.header('Duration: N/A, start: 105.250000, bitrate: 128')
        next_clock.entry('19700101_000145Z.mp4,0,5')
        self.assertEqual(sp.clocks['19700101_000145Z.mp4'][0]-sp.clocks[name][1],.5)
        self.assertIsNone(measured_segments(spool(), paths,110))

    def test_numbered_frames_across_midnight_and_rotations(self):
        def hashes(path):
            data = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-an',
                                            '-fps_mode','passthrough','-f','framemd5','-'])
            return [line.split(b',')[-1] for line in data.splitlines() if not line.startswith(b'#')]

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, files = recording_segments(root, duration=250, segment=5, rate=5, keyframes=2,
                                          resolution='96x64', numbered=True)
        epoch = 86340.8
        sp = spool()
        clock = SegmentClock(sp,epoch-.1,False)
        clock.header('Duration: N/A, start: 86340.800000, bitrate: N/A')
        entries = []
        for i, path in enumerate(files):
            # Independent GOP grid. At 5 fps a new keyframe occurs every ten frames.
            left = 2*((5*i+1)//2)
            right = 2*((5*(i+1)+1)//2)
            name = datetime.fromtimestamp(epoch+left,timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
            clock.entry(f'{name},{left},{right}')
            target = root/name
            path.rename(target)
            entries.append((int(epoch+left),target))
        self.assertEqual(len(entries),50)
        expected = hashes(source)
        self.assertEqual(len(expected),1250)
        actual, spans = [], []
        for i in range(0,len(entries),24):
            selected, mode = measured_segments(sp,entries[i:i+24],epoch+250)
            m = metadata(segment_coverage(selected),mode)
            part = root/f'part-{i}.mp4'
            write_metadata(part,m)
            join([p for _,p in selected],part)
            actual.extend(hashes(part))
            seconds = segment_profile(part).duration
            saved = read_metadata(part)
            self.assertEqual(len(recording_intervals(part,'',seconds,0,saved)),1)
            spans += validated_ranges(saved,seconds)
            for at,n,offset,*_ in source_ranges(part,seconds,0,saved):
                self.assertAlmostEqual(at-epoch, i*5+offset)
        self.assertEqual(expected,actual)
        self.assertEqual(measure(epoch,epoch+250,spans,TICK)[1],[])
        self.assertEqual(report_coverage(spans,epoch,epoch+250)['missing'],0)
        dropped = spans[:24]+spans[25:]
        self.assertEqual(report_coverage(dropped,epoch,epoch+250)['missing'],6)
