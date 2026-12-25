"""Run with an H.264/AAC-capable Chromium to exercise real decoder transitions."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

source = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(source))
from akealens_motion import join
from recording_fixture import recording_segments


def run():
    with TemporaryDirectory() as folder, sync_playwright() as playwright:
        root = Path(folder)
        _, files = recording_segments(root, duration=6, segment=2, audio=True)
        items = []
        start = 0
        for number, path in enumerate(files):
            out = root / f'part-{number}.mp4'
            join([path], out)
            info = json.loads(subprocess.check_output([
                'ffprobe','-v','error','-show_streams','-of','json',str(out)]))
            seconds = float(info['streams'][0]['duration'])
            items.append(dict(part=number, start=start, end=start+seconds, duration=seconds,
                              final=number==len(files)-1, url='http://localhost/'+out.name))
            start += seconds
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),
                                              args=['--no-sandbox'])
        page = browser.new_page()
        page.route('http://localhost/**',lambda route: route.fulfill(
            path=root/route.request.url.split('/')[-1]) if route.request.url.endswith('mp4')
            else route.fulfill(content_type='text/html',body='<video muted autoplay></video>'))
        page.goto('http://localhost/')
        page.add_script_tag(path=source/'akealens/static/episode.js')
        page.evaluate("""items=>{
          const video=document.querySelector('video');
          window.results={transitions:[],errors:[],stalls:[],frames:[]};
          function frame(t,m){results.frames.push(m.mediaTime);video.requestVideoFrameCallback(frame);}
          video.requestVideoFrameCallback(frame);
          video.addEventListener('waiting',()=>{if(video.currentTime>0)results.stalls.push(video.currentTime);});
          video.addEventListener('error',()=>results.errors.push(video.error.message));
          window.playlist=episodeStream(video,items[0],()=>items,
            item=>results.transitions.push(item.part),()=>results.errors.push('fallback'));
        }""", items)
        page.wait_for_function("document.querySelector('video').ended || results.errors.length",timeout=15000)
        result = page.evaluate("results")
        assert not result['errors'] and not result['stalls'], result
        assert result['transitions']==list(range(1,len(items))), result
        assert page.evaluate("document.querySelector('video').getVideoPlaybackQuality().totalVideoFrames")==120
        assert all(a<b for a,b in zip(result['frames'],result['frames'][1:]))
        page.evaluate("""()=>{const v=document.querySelector('video');v.pause();v.currentTime=3.5;}""")
        page.wait_for_function("!document.querySelector('video').seeking && document.querySelector('video').readyState>=2")
        assert abs(page.evaluate("document.querySelector('video').currentTime")-3.5)<.05
        page.evaluate("playlist.stop()")
        print(browser.version, 'frames', len(result['frames']), 'transitions', result['transitions'],
              'waiting',result['stalls'],'seek OK')
        # Same source segment appears in two episodes. MSE must not replay it.
        from timeline_metadata import write_metadata
        repeated = root/'repeated.mp4'
        cut = items[1]['duration']
        write_metadata(repeated,dict(version=1,start=0,motion=0,requested_end=6,
                       clock='receive',segments=[[0,cut],[cut,items[2]['duration']]]))
        join(files[1:3],repeated)
        page.evaluate("""items=>{
          const v=document.querySelector('video');
          v.pause();v.removeAttribute('src');v.load();
          const list=items.map((p,i)=>({...p,id:String(i),identity:String(i),sequence:'one'}));
          list[2].url='http://localhost/repeated.mp4';
          list[2].sequence_skip=list[1].duration;
          list[2].duration+=list[1].duration;
          window.overlap={next:[],errors:[],times:[]};
          function frame(t,m){overlap.times.push(m.mediaTime);v.requestVideoFrameCallback(frame);}
          v.requestVideoFrameCallback(frame);
          window.playlist=episodeStream(v,list[0],()=>list,p=>overlap.next.push(p.id),
            ()=>overlap.errors.push('fallback'));
          v.play();
        }""",items)
        page.wait_for_function("document.querySelector('video').ended || overlap.errors.length",timeout=14000)
        state=page.evaluate("overlap")
        assert not state['errors'] and state['next']==['1','2'], state
        assert abs(state['times'][-1]-result['frames'][-1])<.06, state
        assert all(a<b for a,b in zip(state['times'],state['times'][1:])),state
        page.evaluate('playlist.stop()')
        print('Shared segment skipped in MSE')
        # Seek into the middle file, then cross a motion boundary with part=0 again.
        page.evaluate("""items=>{
          const v=document.querySelector('video');
          v.pause();v.removeAttribute('src');v.load();
          const parts=items.map((p,i)=>({...p,id:String(i),identity:String(i),
            sequence:'first',episode:String(i),part:0,final:true,closed:true,
            start:p.start+i*.150,end:p.end+i*.150}));
          window.mid={transitions:[],errors:[],stalls:[]};
          v.addEventListener('waiting',()=>{if(v.currentTime>1.5)mid.stalls.push(v.currentTime);});
          window.playlist=episodeStream(v,parts[1],()=>parts,
            p=>mid.transitions.push(p.id),()=>mid.errors.push('fallback'),()=>false,1);
          v.addEventListener('loadedmetadata',()=>{
            v.currentTime=Math.min(1,Math.max(0,v.duration-.05));
            mid.seek=v.currentTime;v.play();
          },{once:true});
        }""",items)
        page.wait_for_function("mid.errors.length || (mid.seek!==undefined && document.querySelector('video').ended)",timeout=10000)
        assert page.evaluate('mid') == dict(transitions=['2'], errors=[], stalls=[], seek=1), page.evaluate('mid')
        page.evaluate('playlist.stop()')
        print('mid-part entry across episode IDs OK')
        for rate in (1, 8):
            # Playback catches up before the next timeline poll publishes
            # the successor. A temporary stall is expected, a terminal ended is not.
            page.evaluate("""([items,rate])=>{
              const video=document.querySelector('video');
              video.pause();video.removeAttribute("src");video.load();
              window.available=items.slice(0,1);
              window.growing=[];
              window.playlist=episodeStream(video,items[0],()=>available,
                item=>growing.push(item.part),()=>growing.push('fallback'));
              video.addEventListener('loadedmetadata',()=>{video.playbackRate=rate;video.play();},{once:true});
            }""",[items,rate])
            page.wait_for_function("document.querySelector('video').currentTime>1.75",timeout=8000)
            page.wait_for_timeout(2300)
            assert not page.evaluate("document.querySelector('video').ended"), 'premature end'
            page.evaluate('items=>window.available=items',items)
            page.wait_for_function("document.querySelector('video').ended",timeout=8000)
            assert page.evaluate('growing')==[1,2]
            page.evaluate('playlist.stop()')
            print(rate, 'x growing episode resumed through two boundaries')
        # The first network chunk is much shorter than the requested seek.
        # Use the recorder's actual rotation length and cross into another episode.
        _, long_files = recording_segments(root/'long', duration=126, segment=6, rate=15,
                                          audio=True, resolution='320x240')
        join(long_files[:20],root/'long0.mp4')
        join(long_files[20:],root/'long1.mp4')
        page.evaluate("""()=>{
          const v=document.querySelector('video');
          v.pause();v.removeAttribute('src');v.load();
          window.longRun={starts:[],next:[],errors:[]};
          const items=[0,1].map(i=>({id:i,sequence:'seq',identity:String(i),episode:String(i),
            part:0,final:true,closed:true,start:i*120.15,end:i?126.15:120,
            duration:i?6:120,url:'/long'+i+'.mp4'}));
          v.addEventListener('error',()=>longRun.errors.push('error'));
          v.addEventListener('playing',()=>longRun.starts.push(v.currentTime));
          window.playlist=episodeStream(v,items[0],()=>items,p=>longRun.next.push(p.id),
            ()=>longRun.errors.push('fallback'),()=>false,112);
          v.addEventListener('loadedmetadata',()=>{
            v.currentTime=Math.min(112,Math.max(0,v.duration-.05));
            v.playbackRate=2;v.play();
          },{once:true});
        }""")
        page.wait_for_function('longRun.starts.length || longRun.errors.length',timeout=12000)
        assert abs(page.evaluate('longRun.starts[0]')-112)<.25, page.evaluate('longRun')
        page.wait_for_function("document.querySelector('video').ended || longRun.errors.length",timeout=16000)
        measured=page.evaluate('longRun')
        assert measured['next']==[1] and not measured['errors'] and len(measured['starts'])==1, measured
        print('112 s seek and transition OK', measured)
        page.evaluate('playlist.stop()')
        browser.close()


if __name__ == '__main__':
    run()
