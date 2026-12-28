"""Rasterize the production canvas renderer with fixed inputs in Chromium."""
import importlib.util
import os
from pathlib import Path
import unittest


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'requires Chromium')
class TimelinePaint(unittest.TestCase):
    def test_sequence_download(self):
        from playwright.sync_api import sync_playwright
        js = (Path(__file__).resolve().parents[1]/'source/akealens/static/timeline.js').read_text()
        grouping = js[js.index('  let stream=null, groups='):js.index('  function episodeTime(')]
        download = js[js.index('  function setDownload('):js.index('  function positionAt(')]
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
            page = browser.new_page()
            page.set_content('<a id="download"></a><a id="original" hidden></a>'
                             '<button id="export"></button><div id="export-status"></div>')
            page.evaluate("""() => {
              const time=String,$=id=>document.getElementById(id),data={day:'2026-12-20'};
              window.akealensT=k=>k;
              const currentEvents=()=>['a','b','c'].map((episode,i)=>({episode,start:2*i,end:2*i+2,sequence:'a',
                url:i===1?'/camera/b.mov':'/camera/'+episode+'.mp4',
                part:0,final:true,closed:true,sequence_closed:true,sequence_token:'token',duration:2}));
            """+grouping+download+"""
              window.requests=[];
              document.addEventListener('episode-export',e=>requests.push(e.detail));
              regroup();
              const parts=currentEvents();
              for(const part of parts){setDownload(part);$('download').click();}
              setDownload({...parts[1],sequence_closed:false});
              window.pending=[$('download').getAttribute('aria-disabled'),$('download').title,
                $('download').hasAttribute('href'),$('download').hidden,$('original').hidden];
              $('download').dataset.restricted='1';
              setDownload(parts[1]);
              window.restricted=['original','download'].every(id=>$(id).hidden&&!$(id).hasAttribute('href'));
              $('download').dataset.restricted='0';
              setDownload(parts[1]);
            }""")
            self.assertEqual(page.evaluate('requests'),[dict(sequence='token',day='2026-12-20')]*3)
            self.assertEqual(page.evaluate('pending'),['true','sequence_pending',False,False,True])
            self.assertTrue(page.evaluate('restricted'))
            self.assertEqual(page.locator('#original').get_attribute('href'), '/camera/b.mov?download=1')
            self.assertIn('0 – 6',page.locator('#download').get_attribute('title'))
            self.assertIsNone(page.locator('#download').get_attribute('aria-disabled'))
            browser.close()

    def test_native_source_selection_and_cancellation(self):
        from playwright.sync_api import sync_playwright
        script = Path(__file__).resolve().parents[1]/'source/akealens/static/app.js'
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
            page = browser.new_page()
            page.add_script_tag(path=script)
            page.evaluate("""()=>{
              // Model browsers that cannot report decoded audio bytes and
              // browsers that accept only the MOV video track.
              function exercise(url, counter, simulate) {
                const v=new EventTarget(), loads=[], starts=[];
                Object.assign(v,{getAttribute:()=>v.src, pause(){}, load(){loads.push(v.src);},
                                currentTime:0,preload:'none'});
                if(counter!==null)v.webkitAudioDecodedByteCount=counter;
                const stop=archiveSource(v,url,offset=>starts.push(offset??'requested'));
                simulate(v,kind=>v.dispatchEvent(new Event(kind)),stop);
                stop();
                return [loads,starts,v.preload];
              }
              const mov='/clip.mov', metadata=(v,fire)=>fire('loadedmetadata');
              window.legacy=exercise('/old.mp4',null,metadata);
              window.unsupported=exercise(mov,null,metadata);
              window.before=exercise(mov,0,(v,fire)=>{fire('error');fire('loadedmetadata');});
              window.short=exercise(mov,0,(v,fire)=>{fire('loadedmetadata');fire('ended');fire('loadedmetadata');});
              window.cancel=exercise(mov,0,(v,fire,stop)=>{stop();fire('error');fire('loadedmetadata');});
              for(const bytes of [0,128]){
                window['audio'+bytes]=exercise(mov,bytes,(v,fire)=>{
                  fire('loadedmetadata');v.currentTime=13;fire('playing');
                  v.currentTime=13.5;fire('timeupdate');fire('loadedmetadata');fire('ended');
                });
              }
            }""")
            mov, mp4 = '/clip.mov', '/clip.mov?compatible=1'
            self.assertEqual(page.evaluate('legacy'), [['/old.mp4'], ['requested'], 'metadata'])
            self.assertEqual(page.evaluate('unsupported'), [[mp4], ['requested'], 'metadata'])
            self.assertEqual(page.evaluate('before'), [[mov, mp4], ['requested'], 'metadata'])
            self.assertEqual(page.evaluate('short'), [[mov, mp4], ['requested', 'requested'], 'metadata'])
            self.assertEqual(page.evaluate('cancel'), [[mov], [], 'metadata'])
            self.assertEqual(page.evaluate('audio0'), [[mov, mp4], ['requested', 13.5], 'metadata'])
            self.assertEqual(page.evaluate('audio128'), [[mov], ['requested'], 'metadata'])
            browser.close()

    def test_seams(self):
        from playwright.sync_api import sync_playwright
        js = (Path(__file__).resolve().parents[1]/'source/akealens/static/timeline.js').read_text()
        draw = js[js.index('  function draw()'):js.index('  function updateNav()')]
        snap = next(line for line in js.splitlines() if 'function snapTime(' in line)
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
            for scale in (1,2):
                page = browser.new_page(device_scale_factor=scale)
                page.set_content('<style>:root{--nvr-track:black;--nvr-record:red;--nvr-deleted:blue;'
                                 '--nvr-tick:black;--nvr-continuous:blue;--nvr-motion:#ff9900;--nvr-person:#d00000}</style><canvas></canvas>')
                page.evaluate("""() => {
                  const canvas=document.querySelector('canvas'),seek=document.createElement('input');
                  const data={now:100,day:'archive',today:'today',start:0,end:100},cursor=-5;
                  const $=()=>({}),time=String,clip=(t,a,b)=>Math.max(a,Math.min(t,b));
                  const provisionalEvents=()=>[],currentEvents=()=>data.events,span=()=>customSpan;
                  let viewStart,customSpan;
                """+draw+snap+"""
                  window.render=(width,start,seconds,events,y)=>{
                    canvas.style.width=width+'px'; viewStart=start;customSpan=seconds;
                    data.events=events.map(e=>Object.freeze(e));
                    data.visibleDetections=events[0].detections;
                    draw();
                    const d=devicePixelRatio, row=canvas.getContext('2d').getImageData(0,y*d,canvas.width,1);
                    return [Array.from(row.data).filter((_,i)=>i%4===0),snapTime(10.055)];
                  };
                }""")
                def render(events, width=616, start=0, seconds=60, y=45):
                    return page.evaluate('a=>render(...a)',[width,start,seconds,events,y])
                def clip(a,b,url='A',**more):
                    return dict(start=a,end=b,url=url,**more)
                pieces=[clip(1.03,5.023),clip(5.023,10.023),clip(10.095,15.023),
                        clip(15.028,20.023),clip(20.087,25.03),clip(27,30),clip(31,35,'B')]
                single=[clip(1.03,25.03),*pieces[5:]]
                for view in [(616,0,60),(616,.41,60),(480,2,60)]:
                    pixels, target=render(pieces,*view)
                    self.assertEqual(pixels,render(single,*view)[0])
                    self.assertEqual(target,10.055)
                zoom,_=render(pieces,616,8,5)
                self.assertEqual(zoom[int((8+2.055*120)*scale)],0)
                for status in [dict(url='B'),dict(interrupted=True),dict(deleted=True),
                               dict(approx=True),dict(outage=True)]:
                    pair=[pieces[1],clip(10.095,15.023,**status)]
                    self.assertNotEqual(render(pair)[0],render([clip(5.023,15.023)])[0])
                marked=[clip(1,30,continuous=True,detections=[[3,15,'motion'],[5,8,'person']])]
                for y, expected in [(35,[0,255,255,255,0]), (45,[0,0,0,0,0]), (57,[0,0,208,0,0])]:
                    pixels,_=render(marked,y=y)
                    self.assertEqual([pixels[(8+t*10)*scale] for t in [2,4,6,12,20]], expected)
                # Dense subpixel ticks must leave most of the accent strip clear.
                dense=[clip(0,100,continuous=True,detections=[[n/10,n/10+.01,'motion'] for n in range(1000)])]
                pixels,_=render(dense,width=316,seconds=100,y=35)
                self.assertTrue(0 < sum(pixels) < 255*150*scale)
                page.close()
            browser.close()
