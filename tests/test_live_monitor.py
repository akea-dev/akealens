"""Deterministic watchdog and limited report tests. No real network."""
from pathlib import Path
import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'requires Chromium')
class LiveMonitor(unittest.TestCase):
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
