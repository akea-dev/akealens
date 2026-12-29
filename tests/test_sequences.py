import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from akealens.sequences import annotate, playback_groups


class SequenceTests(unittest.TestCase):
    def pair(self, gap, **flags):
        at = 1797800761.426255
        a = dict(episode='a', part=0, identity='first', start=at-2, end=at, closed=True, final=True)
        b = dict(a, episode='b', identity='next', start=at+gap, end=at+2)
        b.update(flags)
        annotate([a, b])
        return a, b

    def test_boundaries(self):
        for gap in (-.151, -.150, -.001, 0, .149, .150, .151):
            a, b = self.pair(gap)
            self.assertEqual(a['sequence_token'] == b['sequence_token'], abs(gap) <= .15)
        for key in ('deleted', 'interrupted', 'gapped', 'outage'):
            a, b = self.pair(.01, **{key: True})
            self.assertNotEqual(a['sequence'], b.get('sequence'))
        a, b = self.pair(.01, part=1)
        self.assertNotEqual(a['sequence'], b['sequence'])

    def test_growing_chain_and_missing_part(self):
        a, b = self.pair(.1, closed=False, final=False)
        self.assertFalse(a['sequence_closed'])
        c = dict(b, part=2, start=b['end'], end=b['end']+2, identity='third')
        annotate([a,b,c])
        self.assertNotEqual(c['sequence'], b['sequence'])
        c.update(part=1, final=True, closed=True)
        b['closed'] = True
        annotate([a,b,c])
        self.assertTrue(a['sequence_closed'])
        self.assertEqual(a['sequence_token'], c['sequence_token'])

    def test_format_change(self):
        a,b = self.pair(.025)
        a['_signature']='[["video","h264","720p","abc"]]'
        b['_signature']='[["video","h264","1080p","xyz"]]'
        annotate([a,b])
        self.assertNotEqual(a['sequence'],b['sequence'])
        self.assertNotIn('_signature',a)

    def test_same_episode_break(self):
        a,b=self.pair(.151,episode='a',part=1)
        a['final']=False
        annotate([a,b])
        self.assertTrue(a['split_episode'] and b['split_episode'])
        self.assertNotEqual(a['sequence'],b['sequence'])

    def test_internal_clock_jitter_preserves_mapping(self):
        mapped = [[0,1,0,1,[(0,1,0)]], [1.025,2.025,1,2,[(1.025,1,1)]],
                  [2.176,3.176,2,3,[]], [3.18,4.18,3.4,4.4,[]]]
        joined = playback_groups(mapped)
        self.assertEqual(len(joined), 3)
        self.assertEqual(joined[0], [0,2.025,0,2,[(0,1,0),(1.025,1,1)]])
        self.assertEqual(len(mapped[0][-1]),1)

    def test_exact_shared_segments_nested_transitive_and_barriers(self):
        def event(i, first, stop, **flags):
            row = dict(episode=str(i), part=0, final=True, closed=True, identity=str(i),
                       start=first*6, end=stop*6, _head=['run',first],
                       _segments=[[n*6,6] for n in range(first,stop)])
            row.update(flags)
            return row
        rows = [event(3,12,22), event(1,0,7), event(2,6,14), event(4,2,4)]
        annotate(rows)
        self.assertEqual(len({e['sequence_token'] for e in rows}),1)
        self.assertTrue(rows[1]['sequence_duplicate'])
        self.assertEqual([e.get('sequence_skip',0) for e in rows],[0,12,6,12])
        self.assertEqual(sum(e['end']-e['start']-e.get('sequence_skip',0) for e in rows),132)
        for flags in (dict(deleted=True),dict(interrupted=True),dict(outage=True),
                      dict(gapped=True),dict(_head=['other',6]),dict(closed=False),
                      dict(_segments=[]),dict(offset=1)):
            rows = [event(1,0,7),event(2,6,14,**flags)]
            annotate(rows)
            self.assertNotEqual(rows[0]['sequence'],rows[1].get('sequence'))

    def test_real_overlap_export(self):
        import tempfile
        import threading
        import subprocess
        from types import SimpleNamespace
        from akealens.daily_export import Exports, Recording
        from akealens_motion import join
        from recording_fixture import recording_segments

        def frames(path):
            output = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),
                '-map','0:v','-vsync','0','-f','framemd5','-'],timeout=25)
            return [line.split(b',')[-1] for line in output.splitlines() if not line.startswith(b'#')]

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, parts = recording_segments(root,duration=144,segment=6,rate=5,audio=True,numbered=True)
            from timeline_metadata import write_metadata
            parts = parts[1:23]  # exclude encoder priming and final flush
            def assemble(path,first,stop):
                meta = dict(version=1,start=first*6,motion=first*6,requested_end=stop*6,
                            clock='receive',segments=[[n*6,6] for n in range(first,stop)])
                write_metadata(path,meta)
                join(parts[first:stop],path)
                return meta
            original = root/'reference.mp4'
            assemble(original,0,22)
            work = root/'export'
            work.mkdir()
            clips = []
            for i,(first,stop,skip) in enumerate([(0,7,0),(6,14,6),(12,22,12)]):
                path = root/f'part{i}.mp4'
                meta = assemble(path,first,stop)
                clips.append(Recording(path,'',(),meta,(0,132),True,skip))
            job = Exports.__new__(Exports)
            job.settings = SimpleNamespace(legacy_pre_seconds=10,disk_min_free_gb=0)
            job.jobs = {'id':dict(progress={})}
            job.lock = threading.RLock()
            def snapshot(clip,target,*args):
                from recording_validation import validated_media, media_identity
                target.hardlink_to(clip.path)
                media = validated_media(target,None)
                return media.signature,media_identity(target.stat()),media.seconds
            job.prepare = snapshot
            job.run('id',clips,work,None)
            self.assertEqual(job.jobs['id']['status'],'ready',job.jobs)
            # AAC alignment can add a fraction of a second on the output clock.
            # Every source frame and audio packet is accounted for below.
            self.assertFalse(job.jobs['id']['coverage']['unmapped'])
            self.assertEqual(frames(work/'day.mp4'),frames(original))
            def audio(path):
                return subprocess.check_output(['ffprobe','-v','error','-select_streams','a',
                    '-show_packets','-show_data_hash','sha256','-show_entries','packet=data_hash',
                    '-of','csv=p=0',str(path)],timeout=15).splitlines()
            self.assertEqual(audio(work/'day.mp4'),audio(original))
