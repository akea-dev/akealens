"""Deterministic watchdog and limited report tests. No real network."""
from pathlib import Path
import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'requires Chromium')
class LiveMonitor(unittest.TestCase):
    def test_diagnostic_preference_and_history_across_tabs(self):
        from playwright.sync_api import sync_playwright
        scripts = Path(__file__).resolve().parents[1] / "source/akealens/static"
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            context = browser.new_context()
            context.route("http://akealens.test/**", lambda route: route.fulfill(
                status=200, content_type="text/html", body="<body></body>"))
            live, tools = context.new_page(), context.new_page()
            live.goto("http://akealens.test/")
            live.set_content('<div><button id="nvr-report"></button><button id="nvr-save-report"></button></div>')
            live.add_script_tag(path=scripts / "live-monitor.js")
            live.evaluate("""() => {
              window.akealensT = key => key;
              const video = {paused:false, currentTime:1};
              window.monitor = liveMonitor(video, {dataset:{admin:'1',viewer:'7'}}, () => ({camera:3}));
              window.requests = 0;
              window.fetch = async () => {requests++; return {ok:false}};
              window.setInterval = fn => {window.tick = fn; return 1};
              monitor.watch(null, () => {}, () => {});
            }""")
            tools.goto("http://akealens.test/diagnostics?tab=tools")
            tools.set_content('<form id="advanced-diagnostics" data-enabled="1" data-viewer="7"></form>'
                              '<div data-diagnostics-health hidden></div>')
            tools.evaluate("""() => {
              sessionStorage.setItem('live-path-7','["sample"]');
              window.polls = 0;
              window.setInterval = () => polls++;
            }""")
            tools.add_script_tag(path=scripts / 'diagnostics.js')
            self.assertIsNotNone(tools.evaluate("sessionStorage.getItem('live-path-7')"))
            self.assertEqual(live.evaluate('() => {tick(); return [monitor.enabled(), requests]}'), [False, 0])
            live.click('#nvr-report')
            self.assertEqual(live.evaluate('() => {tick(); return [monitor.enabled(), requests]}'), [True, 1])
            tools.evaluate("document.getElementById('advanced-diagnostics').dataset.enabled='0'")
            tools.add_script_tag(path=scripts / 'diagnostics.js')
            live.wait_for_function('!monitor.advanced()')
            self.assertEqual(live.evaluate('() => {tick(); return [monitor.enabled(), requests]}'), [False, 1])
            self.assertIsNone(tools.evaluate("sessionStorage.getItem('live-path-7')"))
            self.assertEqual(tools.evaluate("polls"), 0)
            browser.close()

    def test_suspension_freezes_and_report(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.set_content('<button id="nvr-report"></button><button id="nvr-save-report"></button>')
            page.add_script_tag(path=Path(__file__).resolve().parents[1]/'source/akealens/static/live-monitor.js')
            page.evaluate("""()=>{
              window.t=0;window.requests=0;window.stalls=[];
              performance.now=()=>t;
              window.setInterval=fn=>{window.tick=fn;return 1;};
              window.clearInterval=()=>{window.tick=null;};
              window.fetch=async()=>{requests++;return {ok:true,json:async()=>({busy:3,secret:'hidden'})}};
              window.akealensT=k=>k;
              URL.createObjectURL=blob=>{blob.text().then(s=>window.report=s);return 'about:blank'};
              HTMLAnchorElement.prototype.click=()=>{};
              window.v={paused:false,requestVideoFrameCallback(fn){window.frame=fn;return 1;}};
              window.pc={connectionState:'connected',iceConnectionState:'connected',getStats:async()=>new Map([
                ['rtp',{type:'inbound-rtp',kind:'video',bytesReceived:t,framesDecoded:0,ip:'192.0.2.1'}]])};
              window.monitor=liveMonitor(v,{dataset:{admin:'1',version:'test'}},()=>({camera:'secret-name'}));
              window.advance=async n=>{for(let i=0;i<n;i++){t+=1000;tick?.();await Promise.resolve();}};
              monitor.watch(pc,r=>stalls.push(r),()=>{});
            }""")
            page.evaluate('async()=>{await advance(4);v.paused=true;await advance(20);v.paused=false;}')
            self.assertEqual(page.evaluate('[requests,stalls]'),[0,[]])
            self.assertFalse(page.evaluate('monitor.enabled()'))
            page.click('#nvr-report')
            self.assertTrue(page.evaluate('monitor.enabled()'))
            page.evaluate('async()=>{await advance(5);frame(0,{presentedFrames:1});await advance(8);}')
            self.assertEqual(page.evaluate('stalls'),[])
            page.evaluate('advance(5)')
            self.assertEqual(page.evaluate('stalls'),['no-decode'])
            page.evaluate("""()=>{for(let i=0;i<500;i++)monitor.record('event');
                             t+=301000;monitor.record('expired')}""")
            self.assertFalse(page.evaluate('monitor.enabled()'))
            page.click('#nvr-save-report')
            page.wait_for_function("!!window.report")
            self.assertEqual(page.evaluate("JSON.parse(report).events.length"),360)
            for forbidden in ('secret-name','192.0.2.1','expired','hidden'):
                self.assertNotIn(forbidden,page.evaluate('report'))
            page.evaluate('''async()=>{
              stalls=[]; t=0;
              pc.getStats=async()=>new Map([['v',{type:'inbound-rtp',kind:'video',
                  bytesReceived:Math.min(t,7000),framesDecoded:Math.min(t,9000)}]]);
              monitor.watch(pc,r=>stalls.push(r),()=>{});
              for(let i=1;i<=9;i++){frame(0,{presentedFrames:i});await advance(1);}
              await advance(6);
            }''')
            self.assertEqual(page.evaluate('stalls'),[])
            page.evaluate('advance(2)')
            self.assertEqual(page.evaluate('stalls'),['no-rtp'])
            browser.close()
