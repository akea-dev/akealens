"""Opt-in Linux loopback test. Run only in an isolated lab with no gateway."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from playwright.sync_api import sync_playwright
from benchmark_hls import producer_stats
from rtsp.run import camera, wait_for
from camera_context import CameraContext
from akealens.gateway import Gateway, api
from akealens.live import LiveManager
from akealens.live_source import RecorderFeed, emergency_profile


def run():
    with ExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        _, port = camera(stack, 0)
        copy = '--copy' in sys.argv
        recorded = 'SD' if '--sd' in sys.argv else 'HD'
        other = 'HD' if recorded == 'SD' else 'SD'
        ctx = CameraContext(name='fixture', host='127.0.0.1', port=port, stream='stream2' if recorded=='SD' else 'stream1',live_video_copy=True)
        config = work/'private.json'
        feed = RecorderFeed.reserve(ctx) if copy else None
        config.write_text(json.dumps(dict(streams={f'recorder_{feed.slot}':None} if feed else {},api=dict(listen='127.0.0.1:1984'),
            rtsp=dict(listen='127.0.0.1:8554'), rtmp=dict(listen=''),
            webrtc=dict(listen='10.55.0.1:8555',candidates=['10.55.0.1:8555'],ice_servers=[]))))
        gw = Gateway()
        gw.enabled = True
        def start(args):
            p = subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            stack.callback(p.wait,timeout=6)
            stack.callback(p.terminate)
            return p
        gw.proc = start([os.getenv('GO2RTC','go2rtc'),'-config',str(config)])
        recorder = start(['ffmpeg','-nostdin','-rtsp_transport','tcp','-i',ctx.rtsp_url(),
                          '-c','copy','-f','mpegts',str(work/'record.ts')]+(feed.output() if copy else []))
        if copy:
            feed.publish(ctx)
            stack.callback(feed.retire,ctx)
        time.sleep(1)
        assert gw.proc.poll() is None
        before_source = time.monotonic()
        name = gw.source(ctx,1,recorded.lower())
        print('publisher and registration s',round(time.monotonic()-before_source,3))
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(args=['--no-sandbox','--allow-loopback-in-peer-connection'])
        stack.callback(browser.close)
        page = browser.new_page()
        page.set_content('<video muted autoplay></video>')
        def connect(page,verbose=False):
            page.evaluate("v=>window.waitIce=v",'--browser-ice' in sys.argv)
            started = time.monotonic()
            offer = page.evaluate("""async()=>{
              const pc=window.pc=new RTCPeerConnection(), v=document.querySelector('video');
              v.srcObject=new MediaStream();
              pc.ontrack=e=>v.srcObject.addTrack(e.track);
              for(const kind of ['video','audio'])pc.addTransceiver(kind,{direction:'recvonly'});
              await pc.setLocalDescription(await pc.createOffer());
              if(window.waitIce){
                const end=performance.now()+6000;
                while(pc.iceGatheringState!=='complete'){
                  if(performance.now()>end)throw Error('ICE gathering timeout');
                  await new Promise(r=>setTimeout(r,100));
                }
              }else await new Promise(r=>setTimeout(r,600));
              return pc.localDescription.sdp;
            }""")
            answer = api('/api/webrtc','POST',[('src',name)],offer.encode()).decode()
            page.evaluate("sdp=>pc.setRemoteDescription({type:'answer',sdp})",answer)
            page.wait_for_function("document.querySelector('video').getVideoPlaybackQuality().totalVideoFrames>3",timeout=12000)
            if verbose: print('peer',page.evaluate("""async()=>[pc.connectionState,document.querySelector('video').currentTime,
                ...[...((await pc.getStats()).values())].filter(s=>s.type==='inbound-rtp').map(s=>[s.kind,s.bytesReceived,s.framesDecoded])]"""))
            page.wait_for_function("document.querySelector('video').currentTime>.2",timeout=6000)
            elapsed = time.monotonic()-started
            page.wait_for_function("""async()=>{
                const tracks=[...(await pc.getStats()).values()].filter(s=>s.type==='inbound-rtp');
                return ['audio','video'].every(k=>tracks.some(s=>s.kind===k&&s.bytesReceived>0))
            }""",timeout=4000)
            return elapsed
        print('RTC first frames s',round(connect(page,True),2))
        manager = LiveManager(root=work/'live')
        stack.callback(manager.close)
        def count():
            return producer_stats(recorder.pid,port)['rtsp_connections']
        print('recorder + RTC', count())
        if '--cycles' in sys.argv:
            # Leave the first viewer running, reload a second one repeatedly.
            def consumers():
                return len(json.loads(api('/api/streams'))[name]['consumers'])
            initial = consumers()
            samples = []
            viewer = browser.new_page()
            for i in range(50):
                viewer.reload()
                viewer.set_content('<video muted autoplay></video>')
                samples.append(connect(viewer))
                viewer.evaluate('pc.close()')
                if i%10==9:
                    print(i+1,'warm joins, consumers',consumers(),'RTSP',count())
            viewer.close()
            wait_for(lambda: consumers()==initial,15,'second viewer released')
            assert page.evaluate('pc.connectionState')=='connected'
            print('50 warm LAN joins p50/p95 s',*[round(sorted(samples)[i],3) for i in (24,47)])
        if '--netem' in sys.argv:
            from live_netem import exercise
            exercise(page)
        def hls(profile, emergency=False):
            opts = {} if '--baseline' in sys.argv else dict(gateway=gw)
            t=time.monotonic()
            tokens = {manager.start(1,ctx,profile,**opts) for _ in range(10)}
            assert len(tokens)==1 and None not in tokens
            token=tokens.pop()
            wait_for(lambda: (manager.get(1,token,'index.m3u8')[0] or b'').count(b'#EXTINF')>=2,15,'HLS')
            stream=next(s for s in manager._streams.values() if s.token==token)
            info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',
                str(sorted(stream.directory.glob('*.ts'))[-1])]))
            tracks=info['streams']
            print(profile, 'emergency' if emergency else 'normal', 'playlist s',round(time.monotonic()-t,2),
                  'sockets',count(),[(s['codec_name'],s.get('width')) for s in tracks])
            assert tracks[0]['width']==(640 if profile=='HD' else 320)
            assert [s['codec_name'] for s in tracks]==['h264','aac']
            return token
        # Without a gateway the only supported route is opposite-profile emergency.
        baseline = '--baseline' in sys.argv
        primary=hls(other if baseline else recorded, baseline)
        status=json.loads(api('/api/streams'))[name]
        print('go2rtc',len(status['producers']),len(status['consumers']))
        if baseline:
            assert count()==(2 if copy else 3)
            return
        assert count()==(1 if copy else 2)
        secondary=hls(other)
        for i in range(50):
            assert manager.start(1,ctx,other if i%2 else recorded,gateway=gw)==(secondary if i%2 else primary)
        assert count()==(2 if copy else 3)
        assert gw.proc.poll() is None
        gw.proc.terminate()
        gw.proc.wait(timeout=5)
        hls(emergency_profile(ctx),True)
        assert count()==2 and recorder.poll() is None
        manager.close()
        wait_for(lambda: count()==1,5,'recorder alone')
        print('50 switches, gateway failure, emergency and cleanup OK')


if __name__=='__main__':
    run()
