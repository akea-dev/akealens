"""Exercise the production timeline modules with fixed inputs in Chromium."""
import importlib.util
import os
from pathlib import Path
import unittest


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'requires Chromium')
class TimelinePaint(unittest.TestCase):
    def download_page(self):
        from playwright.sync_api import sync_playwright
        p = self.enterContext(sync_playwright())
        browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'))
        self.addCleanup(browser.close)
        page = browser.new_page()
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        self.addCleanup(self.assertEqual, errors, [])
        page.set_content('<button id="before">Before</button><a id="original" download hidden>MOV</a>'
                         '<a id="download" download hidden>Download</a><div class="nvr-export">'
                         '<button id="export">Export</button><div id="export-status"></div></div>')
        page.add_script_tag(path=Path(__file__).resolve().parents[1]/'source/akealens/static/timeline-download.js')
        return page

    def test_sequence_playback_clock(self):
        page = self.download_page()
        # The nested duplicate contributes no time. The next two parts each repeat a prefix.
        result = page.evaluate("""() => {
          const {group, members, position} = timelineDownload;
          const rows = [
            {id:'a', sequence:'s', duration:42},
            {id:'copy', sequence:'s', duration:12, sequence_duplicate:true, sequence_skip:12},
            {id:'b', sequence:'s', duration:48, sequence_skip:6},
            {id:'c', sequence:'s', duration:60, sequence_skip:12},
            {id:'other', duration:7}
          ];
          const groups = group(rows), parts = members(groups, rows[2]);
          return [parts.map(p => [p.id, p.elapsedBefore]), parts.total,
                  position(rows[2], 8), position(rows[3], 12), members(groups, rows[4]).total];
        }""")
        self.assertEqual(result, [[['a', 0], ['b', 42], ['c', 84]], 132, 44, 84, 7])

    def test_sequence_download(self):
        page = self.download_page()
        page.evaluate("""() => {
          const {group, createDownload} = timelineDownload;
          const $ = id => document.getElementById(id);
          window.actions = [];
          const setDownload = createDownload({$, time:String, t:k=>k, message:k=>actions.push(k)});
          window.show = ([rows, index, day, restricted, enabled]) => {
            $('download').dataset.restricted = restricted ? '1' : '0';
            $('export').closest('.nvr-export').hidden = !enabled;
            setDownload(rows[index] ?? null, group(rows), day);
          };
          document.addEventListener('episode-export', e => actions.push(e.detail));
          // Observe native links without leaving the fixture or fetching any media.
          document.addEventListener('click', e => {
            if (!e.defaultPrevented && e.target.matches('a[href]')) actions.push(e.target.getAttribute('href'));
            e.preventDefault();
          });
        }""")
        link, original = page.locator('#download'), page.locator('#original')
        day = '2026-12-20'
        parts = [dict(episode=name, start=2*i, end=2*i+2, duration=2, sequence='a', sequence_token='token',
                      part=0, final=True, closed=True, sequence_closed=True,
                      url='/camera/b.mov' if i == 1 else f'/camera/{name}.mp4')
                 for i, name in enumerate('abc')]

        def show(rows, index=0, date=day, restricted=False, enabled=True):
            page.evaluate('args => show(args)', [rows, index, date, restricted, enabled])

        def actions(*expected):
            self.assertEqual(page.evaluate('actions.splice(0)'), list(expected))

        def inactive(*anchors):
            for anchor in anchors:
                self.assertTrue(anchor.is_hidden())
                self.assertIsNone(anchor.get_attribute('href'))
                anchor.evaluate('a => a.click()')
            actions()

        for i in range(3):
            show(parts, i)
            self.assertIn('0 – 6', link.get_attribute('title'))
            link.click()
            actions(dict(sequence='token', day=day))
        show(parts, 1, date='2026-12-21')
        self.assertTrue(original.is_visible())
        self.assertEqual(original.get_attribute('href'), '/camera/b.mov?download=1')
        link.press('Enter')
        actions(dict(sequence='token', day='2026-12-21'))

        show([dict(p, sequence_closed=False) for p in parts], 1)
        inactive(original)
        self.assertTrue(link.is_visible())
        self.assertIsNone(link.get_attribute('href'))
        self.assertEqual(link.get_attribute('aria-disabled'), 'true')
        self.assertEqual(link.get_attribute('title'), 'sequence_pending')
        page.locator('#before').press('Tab')
        self.assertTrue(link.evaluate('a => a === document.activeElement'))
        page.keyboard.press('Enter')
        actions('sequence_pending')
        page.keyboard.press('Space')
        actions('sequence_pending')
        link.click(force=True)
        actions('sequence_pending')

        show(parts, 1)
        show(parts, 1, restricted=True)
        inactive(link, original)
        show(parts, 1)
        show(parts, enabled=False)
        inactive(link, original)
        # Even one visible part can belong to a whole episode spanning midnight.
        tail = dict(url='/tail.mp4', episode='midnight', part=1, duration=5, closed=True, final=True)
        show([tail])
        self.assertIsNone(link.get_attribute('aria-disabled'))
        self.assertIsNone(link.get_attribute('tabindex'))
        link.press('Enter')
        actions(dict(episode='midnight'))
        show([dict(tail, part=0, split_episode=True, sequence_size=2, sequence_token='split')])
        link.press('Enter')
        actions(dict(sequence='split', day=day))
        # A duplicate still contributes to the server token despite being skipped by the player.
        only = dict(parts[0], sequence_size=2, sequence_token='with-copy')
        show([only, dict(only, sequence_duplicate=True, sequence_skip=2)])
        link.click()
        actions(dict(sequence='with-copy', day=day))
        show([dict(tail, deleted=True)])
        inactive(link, original)
        show(parts, 1)
        show([])
        inactive(link, original)

        show(parts, 1)
        show([dict(url='/single.mov', id='file', duration=2)])
        original.click()
        link.press('Enter')
        actions('/single.mov?download=1', '/single.mov?compatible=1&download=1')
        show([dict(url='/single.mp4', id='file', duration=2)])
        inactive(original)
        link.click()
        actions('/single.mp4?download=1')
        # A deleted single file still has its original, permission-checked route.
        show([dict(url='/deleted.mp4', id='hidden', duration=2, deleted=True)])
        link.press('Enter')
        actions('/deleted.mp4?download=1')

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
