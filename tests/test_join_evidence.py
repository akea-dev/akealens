"""Numbered frames with real muxer CSV, not inferred ideal segment starts."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'source'))
from akealens_motion import coverage_gaps, join
from akealens.export_range import report_coverage, source_ranges
from akealens.integrity import validated_ranges, measure
from coverage_map import TICK, groups
from join_evidence import annotate, JoinEvidence, partition
from mp4_coverage import segment_coverage
from segment_clock import SegmentClock
from timeline_metadata import read_metadata, write_metadata


def mux(root, drop=False, rate='15', jitter=True):
    # The first frame of each GOP is late. The next frame catches up.
    delays = [64,20,5,72] if rate == '15' else [32,14,5,21]
    cuts = [6,10,16,20] if rate == '15' else [6,12,15,21]
    fps = 15 if rate == '15' else 50/3
    shift = ''.join(f'+if(eq(N\\,{round(t*fps)})\\,{ms*90}\\,0)' for t,ms in zip(cuts,delays))
    if rate == '15':
        # Spread catch-up across two frames for a delay longer than one frame.
        shift += r'+if(eq(N\,301)\,900\,0)'
    filters = "drawtext=text='%{n}':fontsize=16:x=2:y=2,settb=1/90000,setpts=PTS"
    if jitter:
        filters += shift
    if drop:
        filters += r',select=not(eq(n\,89))'
    cmd = ['ffmpeg','-v','error','-f','lavfi','-i',f'testsrc2=size=128x96:rate={rate}:duration=24',
           '-vf',filters,'-enc_time_base','1:90000','-fps_mode','passthrough','-c:v','libx264',
           '-threads','1','-g','200','-bf','0','-sc_threshold','0','-force_key_frames',','.join(map(str,cuts))]
    # Use the same fragmented container on both sides. A regular MP4 edit
    # list can hide the final reference frame at 50/3 fps on FFmpeg 7.
    flags = '+frag_keyframe+empty_moov+default_base_moof'
    subprocess.run(cmd+['-movflags', flags, str(root/'source.mp4')],check=True)
    csv = subprocess.check_output(cmd+['-f','segment','-segment_time','5','-reset_timestamps','1',
        '-segment_format_options','movflags='+flags,
        '-segment_list_type','csv','-segment_list','pipe:1',str(root/'%02d.mp4')],text=True)
    return [row.split(',') for row in csv.splitlines()]


def frames(path):
    data = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-an',
                                     '-fps_mode','passthrough','-f','framemd5','-'])
    return [row.split(b',')[-1] for row in data.splitlines() if not row.startswith(b'#')]


class Joins(unittest.TestCase):
    def test_tail_correction_requires_adjacent_clock_and_uniform_predecessors(self):
        from join_evidence import correct_tails
        from mp4_coverage import Profile
        left = (10, 14.96, 'receive', 'a'*16, 4)
        right = (14.98, 19.94, 'receive', 'a'*16, 5)
        p = Profile(((0,4.96),),83,.06,4.96,.06,.04)
        for clock, profile in [(right,p), (right[:-1]+(6,),p), (right[:3]+('b'*16,5),p),
                               ((15.04,*right[1:]),p), ((16.98,*right[1:]),p),
                               ((14.95,*right[1:]),p), (None,p), (right,p._replace(last_sample=None)),
                               (right,p._replace(longest=.07))]:
            segments = [[10,4.96],[clock[0] if clock else 14.98,4.96]]
            correct_tails(segments,[left,clock],[profile,p])
            self.assertAlmostEqual(segments[0][1],4.98 if clock==right and profile==p else 4.96)

    def test_real_muxer(self):
        for rate, drop in [('15',False),('50/3',False),('15',True)]:
            root = Path(self.enterContext(tempfile.TemporaryDirectory()))
            rows = mux(root,drop,rate,jitter=not drop)
            for native in (False, True):
                with self.subTest(rate=rate,drop=drop,native=native):
                    origin = 100.25
                    sp = SimpleNamespace(clocks={},lock=threading.Lock())
                    clock = SegmentClock(sp,origin,native)
                    clock.header('[info] Duration: N/A, start: 100.250000, bitrate: N/A')
                    excerpts, clocks, profiles = [], [], []
                    for file,left,right in rows:
                        name = datetime.fromtimestamp(origin+float(left),timezone.utc).strftime('%Y%m%d_%H%M%SZ.mp4')
                        clock.entry(f'{name},{left},{right}')
                        clocks.append(sp.clocks[name])
                        excerpts.append((sp.clocks[name][0],root/file))
                    segments = segment_coverage(excerpts,profiles=profiles)
                    meta = dict(version=1,clock=clock.mode,start=origin,motion=origin,requested_end=origin+24,
                                segments=segments)
                    old = coverage_gaps(segments,TICK)
                    self.assertTrue(old)
                    annotate(meta,clocks,profiles)
                    target = root/f'assembled-{native}.mp4'
                    write_metadata(target,meta)
                    join([path for _,path in excerpts],target)
                    actual = frames(target)
                    self.assertEqual(actual, [frame for _, path in excerpts for frame in frames(path)])
                    self.assertEqual(actual, frames(root/'source.mp4'))
                    self.assertEqual(len(actual),(360 if rate=='15' else 400)-drop)
                    saved = read_metadata(target)
                    self.assertEqual(meta,saved)
                    evidence = JoinEvidence()
                    evidence.add(saved)
                    ranges = validated_ranges(saved,24)
                    confirmed,uncertain = partition(measure(origin,origin+24,ranges,TICK)[1],evidence.intervals())
                    export = report_coverage(ranges,origin,origin+24,evidence.intervals())
                    if drop:
                        self.assertAlmostEqual(export['missing'],.067)
                        self.assertTrue(confirmed)
                        self.assertFalse(uncertain)
                    else:
                        self.assertEqual(confirmed,[])
                        self.assertEqual(uncertain,old)
                        self.assertEqual(export['missing'],0)
                        self.assertGreater(export['uncertain_seconds'],0)
                    self.assertEqual(len(groups(saved,24)),len(old)+1)
                    self.assertAlmostEqual(source_ranges(target,24,0,saved)[1][2],segments[0][1])

    def test_dec20_mode_change_without_authoritative_transition(self):
        # Regression control. A cadence change in either direction
        # does not certify a camera mode transition.
        from akealens.integrity_alerts import significant
        from join_evidence import ambiguous
        begin = 1797781660.060050
        stop = begin+1.140568
        for before,after in ((.04,.06),(.06,.04)):
            left = ['a'*16,3,begin,before,before]
            right = ['a'*16,4,stop,after,after]
            self.assertFalse(ambiguous(left,right,begin,stop))
            self.assertEqual(significant([[begin,stop]]),[[begin,stop]])
            self.assertEqual(significant([[begin,stop],[stop,stop+4]]),[[begin,stop+4]])
            self.assertFalse(significant([[begin,begin+.8],[stop,stop+.8]]))

    def test_missing_frame_on_a_stable_grid_with_both_csv_end_conventions(self):
        from join_evidence import ambiguous
        for fps in (15, 25, 50/3):
            period = 1 / fps
            start = 6.0
            end = start - period
            right = ['a'*16, 4, start, period, period]
            for csv_end in (round(end, 6), start):
                with self.subTest(fps=fps, csv_end=csv_end):
                    left = ['a'*16, 3, csv_end, period, period]
                    self.assertFalse(ambiguous(left, right, end, start))
                    # Catch-up at either edge still makes loss uncertain.
                    self.assertTrue(ambiguous(left, right[:-1]+[period/2], end, start))
                    self.assertTrue(ambiguous(left[:-1]+[period/2], right, end, start))

    def test_rotation_and_discontinuity(self):
        from join_evidence import ambiguous
        left = ['a'*16,3,120,.066,.066]
        right = ['a'*16,4,120.072,.066,.001]
        self.assertTrue(ambiguous(left,right,120,120.072))
        evidence = JoinEvidence()
        def part(n,edge):
            return dict(episode_id='a'*32,part=n,clock='receive',segments=[[0,120] if not n else [120.072,6]],
                        **{'head_clock' if n else 'tail_clock':edge})
        evidence.add(part(1,right))
        evidence.add(part(0,left))
        self.assertEqual(evidence.intervals(),[(120,120.072)])
        for session,sequence in [('b'*16,4),('a'*16,5)]:
            self.assertFalse(ambiguous(left,[session,sequence,*right[2:]],120,120.072))
        self.assertEqual(partition([[119,120.072]],evidence.intervals())[0],[[119,120.072]])
