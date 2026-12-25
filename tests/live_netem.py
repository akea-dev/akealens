"""Opt-in Linux netem in the private network namespace created by live_lab.sh."""
import json
import os
from pathlib import Path
import subprocess
import socket


def exercise(page):
    if (os.readlink('/proc/self/ns/net') == os.environ['LIVE_PARENT_NET']
            or {name for _,name in socket.if_nameindex()} != {'lab0','lo'}):
        raise RuntimeError('requires disposable two-interface test namespace')
    def tc(*args):
        return subprocess.check_output(['tc', *args],text=True)
    tc('qdisc','add','dev','lo','root','handle','1:','prio','bands','3','priomap',*['0']*16)
    try:
        for i,side in enumerate(('sport','dport'),2):
            tc('filter','add','dev','lo','parent','1:','protocol','ip','prio',str(i),'u32',
               'match','ip','protocol','17','0xff','match','ip',side,'8555','0xffff','flowid','1:'+str(i))
        page.add_script_tag(path=Path(__file__).resolve().parents[1]/'source/akealens/static/live-monitor.js')
        page.evaluate("""()=>{
          window.stalls=[];
          const monitor=liveMonitor(document.querySelector('video'),{},()=>({}));
          window.stopWatch=monitor.watch(pc,reason=>stalls.push([reason,pc.connectionState,performance.now()]),()=>{});
          window.measure=async()=>{
            const s=await pc.getStats();
            const t=[...s.values()].find(x=>x.type==='transport');
            const r=[...s.values()].find(x=>x.type==='inbound-rtp'&&x.kind==='video');
            return [s.get(t?.selectedCandidatePairId)?.currentRoundTripTime,r?.framesDecoded,r?.packetsLost];
          };
        }""")
        def shape(i,params):
            tc('qdisc','replace','dev','lo','parent',f'1:{i}','handle',f'{i}0:','netem',*params.split())
        for params in ['delay 20ms','delay 75ms 25ms loss 3%','delay 200ms 75ms loss 10%']:
            for i in (2,3):
                shape(i,params)
            page.wait_for_timeout(6500)
            stats=json.loads(tc('-j','-s','qdisc','show','dev','lo'))
            measured=[(s['packets'],s['drops']) for s in stats if s['kind']=='netem']
            assert len(measured)==2 and all(n for n,_ in measured), measured
            print(params, 'packets and drops', measured, 'RTT seconds, frames, lost',page.evaluate('measure()'))
        for i in (2,3):
            shape(i,'delay 1ms')
        page.wait_for_timeout(3500)
        assert not page.evaluate('stalls')
        # Drop only RTP/RTCP on the IPv4 downlink. Keep ICE consent checks flowing.
        tc('filter','del','dev','lo','parent','1:','protocol','ip','prio','2')
        tc('filter','add','dev','lo','parent','1:','protocol','ip','prio','2','u32',
           'match','ip','protocol','17','0xff','match','ip','sport','8555','0xffff',
           'match','u8','0x80','0xc0','at','28','flowid','1:2')
        began=page.evaluate('performance.now()')
        shape(2,'loss 100%')
        page.wait_for_function('stalls.length>0',timeout=17000)
        reason,state,at=page.evaluate('stalls[0]')
        print('downlink outage',reason,state,round((at-began)/1000,2))
        assert state=='connected' and 8 < (at-began)/1000 < 16
        frames=page.evaluate('measure()')[1]
        shape(2,'delay 1ms')
        page.wait_for_function('async n=>(await measure())[1]>n+5',arg=frames,timeout=15000)
        print('advancing after restoration')
    finally:
        tc('qdisc','del','dev','lo','root')
