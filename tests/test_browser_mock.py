import json,mimetypes
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright
import os
from unittest.mock import patch
from test_i18n import environment, i18n, base
from akealens import __version__, __build__
from akealens.runtime_settings import FACTORY
from akealens.archive_detections import visible_detections
lang=os.environ.get('TEST_LANG','de')
remote=os.environ.get('TEST_TURN')=='1'
with patch.object(i18n,'language',return_value=lang):
 e=environment(lang)
 url_for=e.globals['url_for']
 e.globals['url_for']=lambda name,**kw: '/static/'+kw['filename'] if name=='static' else url_for(name,**kw)
 e.globals['turn_shared']=lambda:True
 e.globals['preferences']=lambda:dict(advanced_diagnostics=True)
 if remote:e.globals['turn_remote']=lambda:True
 if os.environ.get('TEST_ROLE')=='user':
  e.globals['current_user']=lambda:dict(id=2,role='user',display_name='Viewer')
 grants=['archive','delete','export','live','ptz','talk']
 if os.environ.get('TEST_ROLE')!='user':grants.append('purge')
 html=e.get_template('timeline.html').render(cameras=[{'id':1,'name':'Test Camera','grants':grants}],can_add_camera=False,settings=FACTORY)
# Load the real rendered asset URLs; only the media stack is simulated.
setup=r'''
const nativeInterval = window.setInterval;
window.setInterval = (fn, delay, ...args) => {
  if(delay===10000)window.testTimelinePoll=fn;
  if(delay===1000 && fn.name==='tickClock')window.testClock=fn;
  return nativeInterval(fn, delay, ...args);
};
window.testPlayCalls=0;window.testOffers=[];window.ptzRequests=[];window.turnRequests=0;window.micTracks=[];window.peers=[];window.hlsStarts=0;window.recordingRequests=[];window.recordingStates={};
class FakeTrack extends EventTarget {constructor(kind){super();this.kind=kind;this.muted=false;this.readyState='live';}stop(){this.readyState='ended';}}
class FakeMedia {constructor(ts=[]){this.ts=ts;}getTracks(){return this.ts;}getVideoTracks(){return this.ts.filter(t=>t.kind==='video');}getAudioTracks(){return this.ts.filter(t=>t.kind==='audio');}addTrack(t){this.ts.push(t);}}
window.MediaStream=FakeMedia;
Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async()=>{const t=new FakeTrack('audio');window.micTracks.push(t);return new FakeMedia([t]);}}});
window.RTCPeerConnection=class {
 getConfiguration(){return this.config;}
 async getStats(){return new Map([['v',{type:'inbound-rtp',kind:'video',framesDecoded:Math.floor(performance.now()/50)}],['t',{type:'transport',selectedCandidatePairId:'p'}],['p',{localCandidateId:'l'}],['l',this.config.iceTransportPolicy==='relay'?{candidateType:'relay',protocol:'udp',relayProtocol:window.fakeTransport||'udp'}:{candidateType:'host'}]]);}
 constructor(config){this.config=config;this.iceGatheringState='complete';this.connectionState='new';this.trans=[];window.peers.push(this);}addTransceiver(k,o){let kind=typeof k==='string'?k:k.kind;let t={kind,direction:o.direction,currentDirection:o.direction};this.trans.push(t);return t;}async createOffer(){return {type:'offer',sdp:'v=0\r\n'+this.trans.map(t=>`m=${t.kind} 9 UDP/TLS/RTP/SAVPF 8\r\na=${t.direction}\r\n`).join('')+(this.config.iceTransportPolicy==='relay'?'a=candidate:1 1 UDP 1234 172.30.85.3 49160 typ relay\r\n':'')};}async setLocalDescription(v){
 if(this.config.iceTransportPolicy==='relay'&&(window.peers.length<=2||window.singleTalk)&&!window.iceFault)this.iceGatheringState='gathering';
 if(window.iceFault){
   v.sdp=v.sdp.replace(/^a=candidate:.*$/gm,'');
   if(window.iceFault==='timeout')this.iceGatheringState='gathering';
   if(window.iceFault===486)this.onicecandidateerror?.({errorCode:486,address:'hidden'});
 }
 this.localDescription=v;
}async setRemoteDescription(){this.connectionState='connected';this.iceConnectionState='connected';if(this.trans.some(t=>t.kind==='audio'&&t.direction==='sendonly')){this.trans.filter(t=>t.kind==='video').forEach(t=>t.currentDirection='inactive');}else if(this.trans.some(t=>t.kind==='video')){this.ontrack?.({track:new FakeTrack('video')});if(this.trans.some(t=>t.kind==='audio'))this.ontrack?.({track:new FakeTrack('audio')});}}close(){this.connectionState='closed';}};
Object.defineProperty(HTMLMediaElement.prototype,'srcObject',{get(){return this._obj||null;},set(v){this._obj=v;},configurable:true});
// Keep the actual element at preload=none. A 204 mock response is not
// decodable media and must not emit an unrelated asynchronous error.
Object.defineProperty(HTMLMediaElement.prototype,'preload',{get(){return this._preload||'none';},set(v){this._preload=v;}});
HTMLMediaElement.prototype.play=async function(){window.testPlayCalls++;};HTMLMediaElement.prototype.pause=function(){};HTMLMediaElement.prototype.load=function(){};HTMLMediaElement.prototype.canPlayType=function(){return 'probably';};
window.fetch=async(url,opts={})=>{
 const u=String(url);const ok=data=>new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}});
 if(u==='/access_mode'){
   if(opts.cache!=='no-store')throw Error('cached access');
   return ok({remote:window.testPath??!!document.getElementById('timeline-app').dataset.turnUrl});
 }
 if(u==='/turn_credentials'){window.turnRequests++;return ok({iceServers:[{urls:(window.turnRequests===1||window.singleTalk)?['turn:turn.example.test:443?transport=udp']:['turn:turn.example.test:443?transport=udp','turns:turn.example.test:443?transport=tcp'],username:'123:1',credential:'test'}],iceTransportPolicy:'relay'});}
 if(u==='/recording_buffer_status')return ok({used:10485760,memory:{percent:94.9},mode:'ram'});
 if(u.includes('/live_ptz/')){
   const data=new URLSearchParams(opts.body);
   const action=data.get('action');
   (window.ptzCommands??=[]).push(Object.fromEntries(data));
   if(action==='move'||action==='begin')window.ptzRequests.push(data.get('direction'));
   if(action==='stop')window.stoppedPTZ=data.get('token');
   if(action==='home')window.ptzHomeRequests=(window.ptzHomeRequests||0)+1;
   if(action==='begin' && window.delayBegin)await new Promise(resolve=>window.resolveBegin=resolve);
   if(action==='keep' && window.denyKeep)return new Response('{}',{status:403});
   if(['begin','keep'].includes(action))return ok({ok:true,running:true});
   if(action==='save')window.ptzPresets={gate:{name:data.get('name'),uses:[]}};
   if(action==='set_home')window.fixedHome=true;
   return ok({ok:true,editor:true,revision:1,ready:!!window.hasHome,mode:window.fixedHome?'fixed':'camera',presets:window.ptzPresets||{},delay:0,interval:60,timezone:'Europe/Paris',sources:{2:'Entrance'},trigger:0});
 }
 if(u.includes('/webrtc_offer/')){const p=new URLSearchParams(opts.body);window.testOffers.push({quality:p.get('quality'),offer:p.get('sdp')});return ((window.rejectRTC&&p.get('quality')!=='talk')||(window.rejectTalk&&p.get('quality')==='talk'))?new Response(JSON.stringify({error:'test fallback'}),{status:503}):ok({sdp:'v=0\r\n'});}
 if(u.startsWith('/api/recordings/')){
   const id=u.split('/').pop(), request=JSON.parse(opts.body);
   const grants=document.getElementById('nvr-camera').selectedOptions[0].dataset.grants.split(' ');
   const actions=window.recordingStates[id]==='hidden'?['restore','purge']:['delete','purge'].filter(m=>grants.includes(m));
   if(request.action==='scope')return ok({token:'scope-'+id,camera:'Test Camera',actions,count:1,start:'2026-12-05 02:00',end:'2026-12-05 02:01'});
   window.recordingRequests.push({id,...request,csrf:opts.headers['X-CSRF-Token']});
   if(request.action==='delete')window.recordingStates[id]='hidden';
   if(request.action==='restore')delete window.recordingStates[id];
   if(request.action==='purge')window.recordingStates[id]='purged';
   return ok({ok:true});
 }
 if(u.startsWith('/api/timeline/')){const response={day:'2026-12-05',today:'2026-12-05',days:['2026-12-05'],timezone:'Europe/Zurich',camera:{id:1,name:'Test Camera',status:window.fixtureStatus??'online',enabled:window.fixtureEnabled??true},start:1796425200,end:1796511600,now:1796450000,events:[{id:"a",start:1796428800,end:1796428860,duration:60,offset:0,url:"/media/test-a.mp4",preview:"/media/test-a.jpg",approx:false},{id:"b",start:1796432400,end:1796432460,duration:60,offset:0,url:"/media/test-b.mp4",preview:"/media/test-b.jpg",approx:false}],unplaced:[],indexing:0,errors:0};
   response.camera.offline_ids=window.offlineIds||[];
   response.camera.grants=window.updatedGrants;
   response.remote_access=window.testPath;
   if(window.testContinuous){
     response.events[0].continuous=true;
     response.detections=[[1796428803,1796428840,'motion'],[1796428812,1796428816,'person']];
   }
   if(window.nativeRows){
     const a=response.events[0], start=a.start;
     Object.assign(a,{url:'/media/a.mov',duration:240,end:start+240,continuous:true});
     response.detections=nativeRows.map(([left,right,kind])=>[start+left,start+right,kind]);
     if(window.growing){
       const closed=window.growing===2;
       Object.assign(a,{episode:'growing',sequence:'growing',part:0,closed,final:false});
       if(closed)response.events.splice(1,0,{...a,id:'c',part:1,url:'/media/c.mov',
                                          start:a.end,end:a.end+240,final:true});
     }
   }
   const admin=document.getElementById('timeline-app')?.dataset.admin==='1';
   response.events=response.events.map(e=>({...e,identity:'identity-'+e.id,action_url:'/api/recordings/'+e.id,deleted:window.recordingStates[e.id]==='hidden'}))
     .filter(e=>window.recordingStates[e.id]!=='purged'&&(admin||!e.deleted));
   const stage=window.testPublication;
   response.revision=stage==='ready'?'fixture-ready':'fixture-base';
   response.provisional=stage&&stage!=='ready'?[{id:'motion-test',start:1796449950,end:1796450000,status:stage}]:[];
   if(stage==='ready')response.events.push({id:'new',start:1796449950,end:1796450000,duration:50,offset:0,url:'/media/new.mp4',identity:'identity-new'});
   if(stage && new URL(u,location.href).searchParams.get('known')===response.revision)
     return ok({day:response.day,today:response.today,now:response.now,camera:response.camera,revision:response.revision,provisional:response.provisional});
   if(window.testUnplaced)response.unplaced=[{title:'Invalid archive',url:'/media/invalid.mp4',identity:'identity-invalid',action_url:'/api/recordings/invalid',reason:'recording_invalid',invalid:true}];
   return ok(response);}

 if(u.startsWith('/api/export/status/')){
   const step=window.exportStep||0;
   if(step===0)return ok({status:'running',count:2,progress:{phase:'preparing',completed:1,total:2}});
   if(step===1)return ok({status:'running',count:2,progress:{phase:'preparing',completed:2,total:2,validating:true}});
   if(step===2)return ok({status:'running',count:2,progress:{phase:'merging',percent:null}});
   if(step===3)return ok({status:'running',count:2,progress:{phase:'merging',percent:54}});
   if(step===4)return ok({status:'running',count:2,progress:{phase:'finishing',percent:null}});
   return ok({status:'ready',count:2,remaining_minutes:180,download:'/api/export/download/test',seconds:120,
     coverage:{requested:[1796425200,1796450000],source:[1796428800,1796432460],missing:24680}});
 }
 if(u.startsWith('/api/export/')){window.exportRequest=JSON.parse(opts.body);return ok({status_url:'/api/export/status/test'});}
 if(u.includes('/live_start/')){window.hlsStarts++;if(window.acceptHLS)return ok({playlist:'/mock-playlist.m3u8',profile:'HD'});return new Response(JSON.stringify({error:'test HLS requested'}),{status:503});}
 if(u.includes('/mock-playlist.m3u8'))return new Response('#EXTM3U\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts');
 return new Response('',{status:404});
};
'''
def check_short_recording_hits(page, mobile):
 previews=[]
 def preview_image(route):
  previews.append(urlsplit(route.request.url).path)
  route.fulfill(content_type='image/svg+xml',body='<svg xmlns="http://www.w3.org/2000/svg" width="96" height="54"/>')
 page.route('**/media/*.jpg',preview_image)
 # On a 300px day track the first minute-long clip starts at x=20.5 and ends before x=21.
 canvas=page.locator('#nvr-canvas')
 canvas.evaluate("c=>c.style.width='316px'")
 page.locator('.nvr-zoom[data-hours="24"]').evaluate('e=>e.click()')
 activate=canvas.tap if mobile else canvas.click
 point={'x':22,'y':45}
 preview=page.locator('#nvr-preview')
 if not mobile:
  canvas.hover(position=point)
  assert page.locator('#nvr-hover-note').evaluate("e=>e.textContent.startsWith(akealensT('Nächste Aufnahme: '))")
  assert preview.is_hidden() and not preview.get_attribute('src')
 activate(position=point)
 assert page.locator('#nvr-video').get_attribute('src')=='/media/test-b.mp4'
 assert page.locator('#nvr-seek').input_value()=='7200'

 # The same point is inside the wider event bar. Move one pixel vertically to renew hover.
 page.evaluate('window.testContinuous=false;testTimelinePoll()')
 page.wait_for_function("document.querySelector('#nvr-detections').hidden")
 if not mobile:
  canvas.hover(position={'x':22,'y':44})
  preview.wait_for(state='visible',timeout=3000)
  assert preview.get_attribute('src')=='/media/test-a.jpg'
 activate(position=point)
 assert page.locator('#nvr-video').get_attribute('src')=='/media/test-a.mp4'
 assert page.locator('#nvr-seek').input_value()=='3600'
 canvas.evaluate("c=>c.style.removeProperty('width')")
 page.unroute('**/media/*.jpg',preview_image)
 assert previews==([] if mobile else ['/media/test-a.jpg']),previews
 assert page.evaluate('recordingRequests.length')==0

def check_export_selection(page):
 # Hold status responses independently of the server's one-running-job limit.
 page.evaluate("""()=>{
   const original=window.fetch;
   window.restoreFetch=()=>{window.fetch=original};
   window.pendingExports=[];
   window.fetch=(url,opts)=>{
     if(!url.startsWith('/api/export/'))return original(url,opts);
     if(opts?.method==='POST'){
       const id=pendingExports.length;
       pendingExports.push({request:JSON.parse(opts.body)});
       return Response.json({status_url:'/api/export/status/'+id});
     }
     const id=url.split('/').pop();
     return new Promise(resolve=>pendingExports[id].finish=(length,extra,fields={})=>resolve(Response.json({
       status:'ready',count:1,remaining_minutes:180,download:'/api/export/download/'+id,seconds:extra?120:length,
       coverage:{requested:[1796425200,1796425200+length],
                 source:[1796425200,1796425200+(extra?120.04:length)],missing:0},...fields
     })));
   };
 }""")
 page.locator('.export-range summary').click()
 end=page.locator('#export-end')
 button=page.locator('#nvr-export')
 download=page.locator('#nvr-export-download')
 confirm=page.locator('#nvr-export-confirm')
 status=page.locator('#nvr-export-status')
 def start(index,until):
  end.fill('2026-12-05T'+until)
  assert button.is_enabled() and download.get_attribute('href') is None
  button.click()
  page.wait_for_function("i=>!!pendingExports[i]?.finish",arg=index)
  assert page.evaluate('i=>pendingExports[i].request.end',index)=='2026-12-05T'+until
 start(0,'01:00')
 end.fill('2026-12-05T00:00:08')
 page.evaluate('pendingExports[0].finish(3600)')
 assert page.locator('#export-summary').text_content().endswith('00:00:08')
 assert download.is_hidden() and download.get_attribute('href') is None
 assert status.text_content()==i18n.CATALOGS[lang]['range_hint']
 start(1,'01:00')
 start(2,'00:00:08')
 page.evaluate('pendingExports[2].finish(8,true)')
 confirm.wait_for(state='visible')
 assert download.is_hidden() and download.get_attribute('href') is None
 assert status.locator('strong').text_content()==i18n.CATALOGS[lang]['export_extra']
 assert '00:00:08.000' in status.text_content() and '00:02:00.040' in status.text_content()
 assert page.locator('.nvr-export').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
 confirm.check()
 assert download.get_attribute('href')=='/api/export/download/2'
 result=status.text_content()
 page.evaluate('pendingExports[1].finish(3600)')
 assert status.text_content()==result and download.get_attribute('href')=='/api/export/download/2'
 confirm.uncheck()
 assert download.is_hidden() and download.get_attribute('href') is None
 confirm.check()
 page.locator('#export-start').fill('2026-12-05T00:00:01')
 assert confirm.is_hidden() and not confirm.is_checked() and download.get_attribute('href') is None
 # A current response with the wrong requested interval must also fail closed.
 start(3,'00:00:09')
 page.evaluate('pendingExports[3].finish(8)')
 assert status.text_content()==i18n.CATALOGS[lang]['recording_export_changed']
 assert download.get_attribute('href') is None
 page.locator('#export-start').fill('2026-12-05T00:00')
 start(4,'00:00:08')
 page.evaluate("document.dispatchEvent(new Event('akealens-recording-changed'));pendingExports[4].finish(8)")
 assert status.text_content()==i18n.CATALOGS[lang]['range_hint']
 assert download.get_attribute('href') is None
 # An older edge can report just eight seconds of known timestamps for a two-minute file.
 start(5,'00:00:08')
 page.evaluate('pendingExports[5].finish(8,false,{seconds:120})')
 assert download.get_attribute('href') is None and confirm.is_visible()
 assert status.locator('strong').text_content()==i18n.CATALOGS[lang]['export_unmapped']
 assert '00:02:00' not in status.text_content()
 confirm.check()
 assert download.get_attribute('href')=='/api/export/download/5'
 # A wider window can conceal a partial mapping in one of several files.
 start(6,'01:00')
 page.evaluate("""pendingExports[6].finish(3600,false,{seconds:120,coverage:{requested:[1796425200,1796428800],
   source:[1796425200,1796428800],missing:3492,unmapped:true,estimated:true}})""")
 assert not confirm.is_checked() and confirm.is_visible() and download.get_attribute('href') is None
 assert status.locator('strong').text_content()==i18n.CATALOGS[lang]['export_unmapped']
 # Both ends of a Zurich recording can lie in the repeated hour in reverse wall-clock order.
 page.locator('#export-start').fill('2026-10-25T01:55')
 end.fill('2026-10-25T03:05')
 button.click()
 page.wait_for_function('!!pendingExports[7]?.finish')
 page.evaluate("""pendingExports[7].finish(7800,false,{seconds:1800,coverage:{requested:[1792886100,1792893900],
   source:[1792889100,1792890900],missing:6000}})""")
 assert '02:45:00.000 UTC+02:00 – 02:15:00.000 UTC+01:00' in status.text_content()
 assert download.is_visible() and confirm.is_hidden()
 assert page.locator('.nvr-export').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
 page.locator('#export-start').fill('2026-12-05T00:00')
 end.fill('2026-12-05T00:00:08')
 # A verified mapping takes precedence over small mux timing differences.
 start(8,'00:00:08')
 page.evaluate("""pendingExports[8].finish(8,false,{seconds:8.032,coverage:{requested:[1796425200,1796425208],
   source:[1796425200,1796425208],missing:0,unmapped:false}})""")
 assert download.is_visible() and confirm.is_hidden()
 page.evaluate("document.dispatchEvent(new Event('akealens-recording-changed'))")
 page.evaluate('window.restoreFetch()')
 page.locator('.export-range summary').click()
 print('Edited selection, reversed responses and extra footage confirmation')

def check_abandoned_hls(browser, viewer, serve):
 # The second viewer stays on WebRTC. Two more pages exercise a stalled
 # manifest and an unresolved play() promise in parallel, with real deadlines.
 pages = []
 errors = []
 for stalled in ('manifest', 'play'):
  page = browser.new_page()
  pages.append(page)
  page.on('pageerror', lambda err: errors.append(str(err)))
  page.route('**/*', serve)
  page.add_init_script(setup)
  page.goto('http://akealens.test/')
  page.wait_for_function("document.querySelector('#nvr-transport').textContent.startsWith('WebRTC')")
  page.evaluate("""stalled => {
    window.acceptHLS=true;
    window.hlsLoads=window.hlsDestroyed=window.hlsPlays=0;
    const timer=window.setTimeout;
    // Accelerate only LAN probe scheduling. Keep the actual 12 s deadline.
    window.setTimeout=(fn,ms,...args)=>timer(fn,ms===60000?250:ms,...args);
    const post=window.fetch;
    window.conflicts=0;
    window.fetch=(u,o)=>{
      if(String(u).includes('/webrtc_offer/')&&conflicts++<2)
        return Promise.resolve(new Response(JSON.stringify({error:'stream_changed'}),{status:409}));
      return post(u,o);
    };
    const play=HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play=function(){
      if(!this.srcObject){
        hlsPlays++;
        return new Promise((resolve,reject)=>window.cancelPlay=()=>reject(new DOMException('cancelled','AbortError')));
      }
      return play.call(this);
    };
    window.Hls=class {
      static isSupported(){return true;}
      static Events={ERROR:'err',MEDIA_ATTACHED:'attach',MANIFEST_PARSED:'manifest'};
      constructor(){window.abandoned=this;this.callbacks={};}
      on(k,fn){this.callbacks[k]=fn;}
      attachMedia(){this.callbacks.attach();}
      loadSource(){hlsLoads++;if(stalled==='play')this.callbacks.manifest();}
      destroy(){hlsDestroyed++;}
    };
  }""",stalled)
  page.select_option('#nvr-quality','sd')
 for page in pages:
  page.wait_for_function("hlsDestroyed===1 && document.querySelector('#nvr-transport').textContent.startsWith('WebRTC · SD')", timeout=6000)
  page.evaluate("""() => {
    window.recovered=peers.at(-1);window.playCount=testPlayCalls;
    window.cancelPlay?.();
  }""")
 viewer.wait_for_timeout(15500)
 assert viewer.evaluate('peers.length===1 && peers[0].connectionState==="connected" && !hlsStarts')
 for page in pages:
  page.evaluate("""() => {
    abandoned.callbacks.attach();
    abandoned.callbacks.manifest();
    abandoned.callbacks.err('err',{fatal:true,response:{code:403}});
  }""")
  actual = page.evaluate("""() => [hlsStarts,hlsLoads,hlsDestroyed,testPlayCalls-playCount,
    recovered.connectionState,peers.filter(p=>p.connectionState!=='closed').length]""")
  assert actual == [1,1,1,0,'connected',1], actual
  assert page.evaluate("conflicts===3")
  page.close()
 assert not errors, errors
 print('Recovered WebRTC survived stale HLS timer, promise and callbacks for 15 s alongside a second viewer')


with sync_playwright() as p:
 b=p.chromium.launch(executable_path=os.getenv('CHROMIUM_EXECUTABLE'),args=['--no-sandbox','--disable-dev-shm-usage'],timeout=8000)
 mobile=os.environ.get('TEST_MOBILE')=='1'
 page=b.new_page(viewport={'width':375 if mobile else 1280,'height':800},has_touch=mobile,is_mobile=mobile);errors=[];page.on('pageerror',lambda err:errors.append(str(err)))
 static_requests=[]; asset_errors=[]
 def serve(route):
  path=urlsplit(route.request.url).path
  if path=='/':
   route.fulfill(content_type='text/html',body=html)
  elif path=='/csp':
   route.fulfill(content_type='text/html',body=html,headers={
       'Content-Security-Policy':"default-src 'self'; img-src 'self' data:; frame-src 'none'; media-src 'self' blob:"})
  elif path.startswith('/static/'):
   static_requests.append(path)
   asset=base/'static'/path.removeprefix('/static/')
   # HLS.js is downloaded by the image build, not checked into source.
   # This scenario supplies FakeHls below to exercise the fallback.
   if path=='/static/vendor/hls/hls.min.js' and not asset.is_file():
    route.fulfill(content_type='application/javascript',body='/* HLS fixture */')
   elif asset.is_file():
    route.fulfill(content_type=mimetypes.guess_type(asset.name)[0] or 'application/octet-stream',body=asset.read_bytes())
   else:
    asset_errors.append(path);route.fulfill(status=404)
  else:
   # Stub media requests (no physical camera or actual playback in this test).
   route.fulfill(status=204)
 page.route('**/*',serve)
 page.on('console',lambda msg: asset_errors.append(msg.text) if msg.type=='error' else None)
 page.add_init_script(setup)
 page.goto('http://akealens.test/')
 page.evaluate('document.fonts.ready')
 assert '/static/app.css' in static_requests
 assert '/static/vendor/hls/hls.min.js' in static_requests
 assert '/static/vendor/material-icons/material-icons-outlined.woff2' in static_requests
 assert not any('now-ui-kit/' in path or 'bootstrap' in path or 'jquery' in path or 'popper' in path for path in static_requests),static_requests
 assert page.evaluate('typeof window.jQuery==="undefined" && typeof window.Popper==="undefined" && typeof window.bootstrap==="undefined"')
 page.wait_for_function("document.querySelector('#nvr-transport').textContent===expected".replace('===expected','==='+json.dumps('WebRTC · HD'+(' · TURN/UDP' if remote else ' · '+i18n.CATALOGS[lang]['rtc_direct']))),timeout=5000)
 page.locator("#nvr-files[href]").wait_for(state="attached")
 assert page.locator("#nvr-files").get_attribute("href")=="/?view=list&camera=1&day=2026-12-05"
 assert page.evaluate('window.peers[0].config.iceServers.length')==(1 if remote else 0)
 assert page.evaluate('window.turnRequests')==(1 if remote else 0)
 if remote:
  assert page.evaluate('peers[0].config.iceServers[0].urls.length===1 && peers[0].iceGatheringState==="gathering"')
  assert page.evaluate('window.peers[0].config.iceTransportPolicy')=='relay'
  for protocol,expected in [('tls','TURN/TLS'),('tcp',i18n.CATALOGS[lang]['integrity_unknown']),('udp','TURN/UDP')]:
   page.evaluate('p=>window.fakeTransport=p',protocol)
   page.wait_for_function("p=>document.querySelector('#nvr-transport').textContent.endsWith(p)",arg=expected,timeout=7500)
 else:
  if os.environ.get('TEST_ROLE')!='user':
   assert page.evaluate("JSON.stringify(sessionStorage).includes('WebRTC · HD')")
 print('Simulated WebRTC HD started'+(' through TURN' if remote else ' directly'))
 if not remote and not mobile:
  check_abandoned_hls(b,page,serve)
 # Same document and camera, changing authoritative ingress, no Network Information API required.
 page.evaluate("""() => {
   const stats=RTCPeerConnection.prototype.getStats;
   RTCPeerConnection.prototype.getStats=function(){
     // The first video sample starts the progress check. An apparently active
     // microphone button would still ignore a tap until a later sample.
     this.disabledDuringCheck ??= document.getElementById('nvr-talk').disabled;
     return stats.call(this);
   };
 }""")
 for path in (not remote, remote):
  if path==remote:
   page.evaluate('''(path)=>{
    Object.defineProperty(document,'hidden',{value:true,configurable:true});
    document.dispatchEvent(new Event('visibilitychange'));
    window.testPath=path;window.testTimelinePoll();
    delete document.hidden;
    document.dispatchEvent(new Event('visibilitychange'));
   }''',path)
  else:
   page.evaluate('(path)=>{window.testPath=path; window.testTimelinePoll();}',path)
  page.wait_for_function("""path=>document.querySelector('#nvr-transport').textContent===
      'WebRTC · HD'+(path?' · TURN/UDP':' · '+akealensT('rtc_direct'))""",arg=path,timeout=5000)
  assert page.evaluate('peers.filter(p=>p.connectionState!=="closed").length===1 && !micTracks.length')
  assert page.evaluate('peers.at(-1).config.iceServers.length')==int(path)
  assert page.evaluate('peers.at(-1).disabledDuringCheck')
  assert page.locator('#nvr-talk').is_enabled()
 assert page.evaluate('turnRequests')==int(remote)+1
 if mobile:
  assert not page.locator('#nvr-calendar-panel').evaluate('(e)=>e.open')
  assert not page.locator('#nvr-events-panel').evaluate('(e)=>e.open')
  assert page.locator('#nvr-talk').bounding_box()['width']>=44
  page.locator('#nvr-calendar-panel summary').click();assert page.locator('#nvr-calendar-panel').evaluate('(e)=>e.open')
 if mobile:page.locator('#nvr-events-panel summary').click()
 page.wait_for_function("window.testTimelinePoll && document.querySelector('#nvr-events [data-event-id=a]')")
 # Exercise the production handlers without waiting for the ten-second poll.
 page.evaluate("""async () => {
   const c=document.querySelector('#nvr-canvas'), seek=document.querySelector('#nvr-seek');
   const next=()=>new Promise(r=>requestAnimationFrame(r));
   const preset=h=>document.querySelector('.nvr-zoom[data-hours="'+h+'"]').click();
   const r=c.getBoundingClientRect(), x=f=>r.left+8+(r.width-16)*f;
   const wheel=(f,d)=>c.dispatchEvent(new WheelEvent('wheel',{clientX:x(f),deltaY:d,cancelable:true}));
   const check=(v,msg)=>{if(!v)throw Error(msg)};
   const calls=testPlayCalls;
   preset(24);const day=Number(seek.max);
   check(day===86399 && seek.getAttribute('aria-valuetext') && window.timelinePaint,'day scale');
   wheel(.25,-200);await next();
   check(Number(seek.max)<day && !document.querySelector('.nvr-zoom.active'),'intermediate zoom');
   for(let i=0;i<12;i++)wheel(.7,-500);
   await next();check(+seek.max===59,'one-minute minimum');
   preset(1);check(+seek.max===3599,'one hour');
   const capture=c.setPointerCapture;c.setPointerCapture=()=>{};
   const ptr=(type,id,f)=>c.dispatchEvent(new PointerEvent(type,{pointerType:'touch',pointerId:id,clientX:x(f)}));
   for(const finish of ['pointerup','pointercancel']){
     preset(1);
     ptr('pointerdown',2,.3);ptr('pointerdown',3,.7);ptr('pointermove',3,.9);
     ptr(finish,3,.9);ptr('pointerup',2,.3);c.click();await next();
     check(Math.abs(+seek.max-2399)<35 && testPlayCalls===calls &&
           document.querySelector('#timeline-app').dataset.mode==='live','pinch without seek');
   }
   c.setPointerCapture=capture;
   preset(.25);check(+seek.max===899,'quarter hour');preset(24);
   const v=document.querySelector('#nvr-video'),label=document.querySelector('#nvr-time');
   Object.defineProperties(v,{paused:{value:false,configurable:true},readyState:{value:4,configurable:true},
      currentTime:{value:10,writable:true,configurable:true}});
   testTimelinePoll();await next();await next();
   testClock();const first=label.textContent;
   await new Promise(r=>setTimeout(r,1100));v.currentTime=11;testClock();
   check(first!==label.textContent && label.textContent!=='--:--:--','running clock');
   testClock();check(label.textContent==='--:--:--','stalled clock');
   delete v.currentTime;delete v.paused;delete v.readyState;
 }""")
 live_play_count=page.evaluate('window.testPlayCalls')
 for stage,key in (('recording','timeline_provisional_recording'),('processing','timeline_provisional_processing')):
  page.evaluate('(stage) => {window.testPublication=stage; window.testTimelinePoll();}',stage)
  page.wait_for_function("(key) => document.querySelector('#nvr-events .nvr-provisional-event small')?.textContent === window.akealensT(key)",arg=key)
  assert page.locator('#nvr-events [data-recording-id=motion-test]').count()==1
  assert page.locator('#nvr-events .nvr-provisional-event:is(button,a)').count()==0
 page.evaluate("window.testPublication='ready';window.testTimelinePoll();")
 page.wait_for_function("document.querySelector('#nvr-events [data-event-id=new]') && !document.querySelector('#nvr-events .nvr-provisional-event')")
 assert page.evaluate('window.testPlayCalls')==live_play_count
 assert page.locator('#nvr-live').get_attribute('aria-pressed')=='true'
 page.evaluate("window.testPublication=null;window.testTimelinePoll();")
 page.wait_for_function("!document.querySelector('#nvr-events [data-event-id=new]')")
 if mobile:page.locator('#nvr-events-panel summary').click()
 page.locator('#menu-open').click();assert page.locator('#app-menu').evaluate('(e)=>e.open')
 if os.environ.get('TEST_ROLE')=='user':
  assert not page.locator('#app-menu a[href="/settings_page"]').count()
  assert not page.locator('#nvr-talk-settings').count()
  assert page.locator('#nvr-quality option').count()==2
 page.keyboard.press('Escape');page.wait_for_function("!document.querySelector('#app-menu').open")
 page.wait_for_function("document.querySelector('#menu-open').getAttribute('aria-expanded')==='false'")
 assert not page.locator('#nvr-ptz-edges').is_visible()
 before_ptz=page.evaluate('[peers.length,testOffers.length,hlsStarts,document.querySelector("#nvr-video").muted,document.querySelector("#nvr-quality").value]')
 # Opening the panel below a short landscape viewport must keep the video controls in view.
 previous_viewport=page.viewport_size
 page.set_viewport_size({'width':844,'height':390})
 page.evaluate('window.scrollTo(0,0)')
 page.locator('#nvr-ptz-toggle').click();assert page.locator('#nvr-ptz-pad').is_visible()
 assert not page.locator('.nvr-integrated-timeline').is_visible()
 for w,h in [(844,390),(667,375),(740,360)]:
  page.set_viewport_size({'width':w,'height':h})
  page.wait_for_function('''() => {
    const up=document.querySelector('[data-ptz-edge=up]').getBoundingClientRect();
    const down=document.querySelector('[data-ptz-edge=down]').getBoundingClientRect();
    return up.top>=0 && down.bottom<=innerHeight;
  }''',timeout=2500)
 page.set_viewport_size(previous_viewport)
 page.locator('[data-ptz-edge=left]').click()
 page.wait_for_function("""window.ptzRequests.length===1 && window.ptzRequests[0]==="left" && !document.querySelector('[data-ptz-edge=left]').disabled""")
 edges=page.locator('#nvr-ptz-edges')
 assert edges.is_visible() and page.locator('[data-nvr-ptz],.ptz-directions').count()==0
 assert page.locator('[data-ptz-edge=down]').evaluate('''e=>{
   const r=e.getBoundingClientRect(), v=document.querySelector('#nvr-video').getBoundingClientRect();
   const icon=parseFloat(getComputedStyle(e).paddingBottom);
   return icon<=18 && v.bottom-r.bottom<2 && document.elementFromPoint(r.x+r.width/2,r.bottom-icon-4)===e;
 }''')
 assert page.locator('#nvr-go-home').get_attribute('aria-disabled')=='true' and not page.locator('#nvr-ptz-stop').is_visible()
 for direction in ('up','down','left','right'):
  zone=page.locator(f'[data-ptz-edge="{direction}"]')
  assert zone.evaluate("""e=>{
   const r=e.getBoundingClientRect();
   return r.width>=43.9 && r.height>=43.9 && document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===e;
  }"""), direction
  zone.tap() if mobile else zone.click()
 assert page.evaluate('window.ptzRequests')==['left','up','down','left','right']
 assert edges.evaluate("""e=>{
  const r=e.getBoundingClientRect();
  return !e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
 }""")
 page.locator('#nvr-magnify').press('ArrowRight')
 assert page.locator('#nvr-video').evaluate("e=>e.style.transform==='scale(1.25)'")
 page.locator('#nvr-ptz-pad').focus()
 page.keyboard.down('ArrowUp')
 page.wait_for_function("window.ptzRequests.length>5",timeout=3000)
 assert page.locator('#nvr-ptz-stop').is_visible()
 page.locator('#nvr-ptz-stop').click()
 page.keyboard.up('ArrowUp')
 assert not page.locator('#nvr-ptz-stop').is_visible()
 page.wait_for_function("!!window.stoppedPTZ",timeout=3000)
 assert not page.locator('#nvr-ptz-settings').is_visible()
 page.evaluate('window.stoppedPTZ=null')
 zone=page.locator('[data-ptz-edge="left"]')
 zone.hover()
 page.mouse.down()
 page.wait_for_function('window.ptzRequests.length>6',timeout=3000)
 page.evaluate("window.dispatchEvent(new Event('blur'))")
 page.wait_for_function('!!window.stoppedPTZ',timeout=3000)
 page.mouse.up()
 page.locator('#nvr-ptz-toggle').click();assert not page.locator('#nvr-ptz-pad').is_visible()
 assert not edges.is_visible()
 if not remote:
  page.evaluate("""() => {
   const cam=document.querySelector('#nvr-camera').selectedOptions[0];
   window.hasHome=true;window.oldGrants=cam.dataset.grants;
   cam.dataset.grants+=' ptz_recall ptz_manage ptz_home ptz_settings ptz_patrol';
  }""")
  page.locator('#nvr-ptz-toggle').click()
  page.locator('#nvr-go-home').click()
  assert page.evaluate('window.ptzHomeRequests')==1
  from ptz_ui import check_controls
  check_controls(page,mobile)
  if page.evaluate('document.fullscreenEnabled'):
   page.locator('#nvr-fullscreen').click()
   page.wait_for_function("!!document.fullscreenElement")
   assert page.locator('#nvr-ptz-pad').evaluate('e=>document.fullscreenElement.contains(e)')
   page.locator('#nvr-fullscreen').click()
   page.wait_for_function("!document.fullscreenElement")
  page.evaluate("document.querySelector('#nvr-camera').selectedOptions[0].dataset.grants=window.oldGrants")
  page.locator('#nvr-ptz-close').click()
 assert page.locator('#nvr-video').evaluate("e=>!e.style.transform")
 page.evaluate("""() => {
   document.querySelector('#nvr-camera').selectedOptions[0].dataset.fixed='1';
   document.querySelector('#timeline-app').dispatchEvent(new Event('ptz-rights'));
 }""")
 assert not page.locator('#nvr-ptz-toggle').is_visible()
 page.locator('#nvr-lens').click()
 assert not edges.is_visible() and not page.locator('#nvr-go-home').is_visible()
 page.locator('#nvr-magnify').press('ArrowRight')
 assert page.locator('#nvr-video').evaluate("e=>e.style.transform==='scale(1.25)'")
 page.locator('#nvr-lens').click()
 page.evaluate("""() => {
   delete document.querySelector('#nvr-camera').selectedOptions[0].dataset.fixed;
   document.querySelector('#timeline-app').dispatchEvent(new Event('ptz-rights'));
 }""")
 assert before_ptz==page.evaluate('[peers.length,testOffers.length,hlsStarts,document.querySelector("#nvr-video").muted,document.querySelector("#nvr-quality").value]')
 assert page.locator('#nvr-video').evaluate('(e)=>e.controls && !e.muted && e.srcObject.getAudioTracks().length===1')
 assert page.locator('#nvr-live').count()==1
 assert not page.locator('.nvr-video-stage #nvr-live, #nvr-live-edge, #nvr-live-audio').count()
 assert page.locator('#nvr-live').get_attribute('aria-label')==page.evaluate("window.akealensT('LIVE')")
 assert page.locator('#nvr-live').get_attribute('aria-pressed')=='true'
 assert page.locator('#nvr-live-stop').is_enabled()
 assert not page.locator('#nvr-speed').is_visible()
 assert not page.locator('#nvr-recording-trash').is_visible()
 active_color=page.locator('#nvr-live').evaluate('e=>getComputedStyle(e).backgroundColor')
 def assert_live_layout():
  assert page.evaluate("""() => {
   const stage=document.querySelector('.nvr-video-stage').getBoundingClientRect();
   const live=document.querySelector('#nvr-live').getBoundingClientRect();
   const card=document.querySelector('.nvr-player-card').getBoundingClientRect();
   const floating=document.querySelector('.nvr-floating').getBoundingClientRect();
   const full=document.querySelector('#nvr-fullscreen').getBoundingClientRect();
   const bar=document.querySelector('.nvr-camera-bar');
   return bar.contains(document.getElementById('menu-open')) && bar.contains(document.getElementById('nvr-camera-status'))
    && live.width>=40 && live.top>=stage.bottom && live.left>=card.left && live.right<=card.right+1
    && floating.left>stage.left+30 && full.right<=stage.right && full.top>=stage.top
    && !!document.querySelector('.nvr-player-controls #nvr-live');
  }"""),(lang,page.viewport_size)
 if os.environ.get('TEST_ROLE')!='user':
  footer_memory = page.locator('[data-buffer-url]')
  footer_memory.scroll_into_view_if_needed()
  page.wait_for_function("document.querySelector('[data-buffer-url]').textContent.includes('94.9%')")
  assert '10.0 MiB' in footer_memory.inner_text()
  page.evaluate("window.scrollTo(0,0)")
 else:
  assert not page.locator('[data-buffer-url]').count()
 def assert_live_layout_all_widths():
  for width in (1280,768,430,375,320):
   page.set_viewport_size({'width':width,'height':800})
   assert page.locator('.app-footer span').last.inner_text() == f'Version {__version__} · Build {__build__}'
   assert page.evaluate('''() => {
    const footer = document.querySelector('.app-footer').getBoundingClientRect();
    const main = document.querySelector('main').getBoundingClientRect();
    return footer.height > 0 && footer.top >= main.bottom - 1 && footer.right <= innerWidth + 1;
   }''')
   for theme in ('light','dark'):
    page.evaluate('(theme)=>document.documentElement.dataset.theme=theme',theme)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),(lang,width,theme)
    assert_live_layout()
   if lang=='de' and width in (1280,375) and not mobile:
    page.evaluate("document.documentElement.dataset.theme='light'")
    mode=page.locator('#timeline-app').get_attribute('data-mode')
    page.screenshot(path=f'/tmp/player-17-{mode}-{width}.png',full_page=True)
  page.evaluate("document.documentElement.dataset.theme='light'")
  page.set_viewport_size({'width':1280,'height':800})

 assert page.locator('#nvr-canvas').evaluate('(e)=>e.closest(".nvr-player-card")!==null')
 assert_live_layout_all_widths()
 page.set_viewport_size({'width':1920,'height':945})
 assert page.evaluate("""() => {
  const video=document.querySelector('.nvr-video-stage').getBoundingClientRect();
  const canvas=document.querySelector('#nvr-canvas').getBoundingClientRect();
  const calendar=document.querySelector('#nvr-calendar-panel').getBoundingClientRect();
  const card=document.querySelector('.nvr-player-card').getBoundingClientRect();
  return video.top<100 && video.height>innerHeight*.56 && video.height<=innerHeight*.65+1
   && canvas.bottom<=innerHeight && Math.abs(card.top-calendar.top)<=1;
 }""")
 page.set_viewport_size({'width':1280,'height':800})
 assert page.evaluate("""() => {
  const r=id=>document.getElementById(id).getBoundingClientRect();
  return r('nvr-quality').right<=r('nvr-live').left && r('nvr-live').right<=r('nvr-live-stop').left;
 }""")
 print('Drawer, PTZ overlay and 320–1280px layout checks passed')
 if os.environ.get('TEST_ROLE')!='user':
  page.locator('#nvr-report').evaluate('(button)=>{button.click();button.click()}')
  with page.expect_download(timeout=5000) as download:
   page.locator('#nvr-save-report').evaluate('(button)=>button.click()')
  report=json.loads(download.value.path().read_text())
  assert (report['version'],report['build'])==(__version__,__build__)
 page.evaluate('window.originalVideo=document.querySelector("#nvr-video").srcObject;window.originalPeer=window.peers.at(-1)')
 def start_mic():
  page.locator('#nvr-talk').evaluate('(e)=>e.click()')
  page.wait_for_function("document.querySelector('#nvr-talk-state').textContent===window.akealensT('Mikrofon aktiv · Zum Beenden erneut tippen.')",timeout=5000)
  assert page.evaluate('window.peers.at(-1).trans.length===2 && window.peers.at(-1).trans[0].kind==="video" && window.peers.at(-1).trans[0].direction==="recvonly" && window.peers.at(-1).trans[0].currentDirection==="inactive" && window.peers.at(-1).trans[1].kind==="audio" && window.peers.at(-1).trans[1].direction==="sendonly"')
  assert page.evaluate('window.testOffers.at(-1).quality==="talk" && window.testOffers.at(-1).offer.includes("m=video") && window.testOffers.at(-1).offer.includes("a=recvonly") && window.testOffers.at(-1).offer.includes("a=sendonly")')
  assert page.evaluate('window.micTracks.at(-1).readyState==="live"')
 def assert_live_unchanged():
  assert page.evaluate('window.originalPeer.connectionState==="connected" && document.querySelector("#nvr-video").srcObject===window.originalVideo')
  assert page.locator('#nvr-transport').text_content()=='WebRTC · HD'+(' · TURN/UDP' if remote else ' · '+i18n.CATALOGS[lang]['rtc_direct'])
 page.evaluate('''()=>{
    const saved=navigator.mediaDevices.getUserMedia;
    navigator.mediaDevices.getUserMedia=async()=>{
        navigator.mediaDevices.getUserMedia=saved;
        throw new DOMException("blocked","NotAllowedError");
    };
    document.querySelector("#nvr-talk").click();
 }''')
 page.wait_for_function('document.querySelector("#nvr-talk-state").textContent.includes("NotAllowedError")',timeout=3000)
 assert_live_unchanged()
 assert page.evaluate('!micTracks.length && !testOffers.some(t=>t.quality==="talk")')
 print('Permission denial before talk offer verified')
 # A stalled native offer must not hold the microphone indefinitely.
 page.evaluate("""()=>{
   window.realOffer=RTCPeerConnection.prototype.createOffer;
   RTCPeerConnection.prototype.createOffer=()=>new Promise(r=>window.releaseOffer=r);
   window.realTimeout=window.setTimeout;
   window.setTimeout=(f,ms,...args)=>realTimeout(f,ms===32000?250:ms,...args);
 }""")
 page.locator('#nvr-talk').evaluate('(e)=>e.click()')
 page.wait_for_function('!!window.releaseOffer',timeout=3000)
 page.wait_for_function('micTracks.at(-1).readyState==="ended"',timeout=2000)
 page.evaluate("""()=>{
   window.setTimeout=realTimeout; RTCPeerConnection.prototype.createOffer=realOffer;
   releaseOffer({type:'offer',sdp:'late'});
 }""")
 assert_live_unchanged()
 for cycle in range(20):
  if remote and cycle==0:
   page.evaluate('window.singleTalk=true')
  start_mic()
  if remote and cycle==0:
   assert page.evaluate('peers.at(-1).iceGatheringState==="gathering" && peers.at(-1).config.iceServers[0].urls.length===1')
   page.evaluate('window.singleTalk=false')
  page.locator('#nvr-talk').evaluate('(e)=>e.click()')
  assert page.evaluate('micTracks.every(t=>t.readyState==="ended") && peers.filter(p=>p.connectionState!=="closed").length===1')
 assert_live_unchanged()
 # Simulate the native media controls by changing HTMLMediaElement state.
 # Browser-native controls are not application DOM buttons.
 page.locator('#nvr-video').evaluate('e=>e.volume=0.35')
 def set_audio(muted):
  page.locator('#nvr-video').evaluate('(e, muted)=>e.muted=muted',muted)
  assert_audio(muted)
 def assert_audio(muted):
  page.wait_for_function('muted=>{const video=document.querySelector("#nvr-video");return video.muted===muted && video.volume===0.35}',arg=muted,timeout=3000)
 def assert_live_noop():
  before=page.evaluate("""() => {
   const v=document.querySelector('#nvr-video');
   return [window.testOffers.length,window.peers.length,window.testPlayCalls,window.hlsStarts,window.hlsDestroyed||0,v.currentTime,v.muted,v.volume];
  }""")
  # Activate via keyboard as well as click; neither may play, seek or restart.
  page.locator('#nvr-live').focus()
  page.keyboard.press('Enter')
  page.locator('#nvr-live').click()
  after=page.evaluate("""() => {
   const v=document.querySelector('#nvr-video');
   return [window.testOffers.length,window.peers.length,window.testPlayCalls,window.hlsStarts,window.hlsDestroyed||0,v.currentTime,v.muted,v.volume];
  }""")
  assert after==before,(before,after)
  assert page.locator('#nvr-live').get_attribute('aria-pressed')=='true'
 set_audio(False)
 start_mic();assert_live_unchanged();assert_audio(False)
 assert_live_noop();assert_live_unchanged()
 assert page.evaluate('window.micTracks.at(-1).readyState==="live" && window.peers.at(-1).connectionState==="connected"')
 set_audio(True);set_audio(False);set_audio(True)
 page.locator('#nvr-talk').evaluate('(e)=>e.click()');assert_live_unchanged();assert_audio(True)
 start_mic();assert_live_unchanged();assert_audio(True)
 set_audio(False)
 page.locator('#nvr-talk').evaluate('(e)=>e.click()');assert_live_unchanged();assert_audio(False)
 print('Native audio and microphone are independent; active Live button is a no-op during talkback')
 assert page.evaluate('window.peers.at(-1).connectionState==="closed" && window.micTracks.at(-1).readyState==="ended"')
 page.evaluate('window.rejectTalk=true');page.locator('#nvr-talk').evaluate('(e)=>e.click()')
 page.wait_for_function("document.querySelector('#nvr-talk .mi').textContent==='mic_off'",timeout=5000)
 assert_live_unchanged();assert_audio(False);assert page.evaluate('window.micTracks.at(-1).readyState==="ended"')
 page.evaluate('window.rejectTalk=false');start_mic();assert_live_unchanged()
 page.evaluate('window.peers.at(-1).connectionState="failed";window.peers.at(-1).onconnectionstatechange()')
 assert_live_unchanged();assert_audio(False);assert page.evaluate('window.micTracks.at(-1).readyState==="ended"')
 start_mic();assert_live_unchanged()
 print('Separate microphone peer start, stop, rejection and disconnect preserve the live peer and media')
 page.locator('#nvr-today').evaluate('(e)=>e.click()');page.wait_for_function("document.querySelector('#nvr-mode-label').textContent===window.akealensT('ARCHIVWIEDERGABE')",timeout=3000)
 assert page.locator('#nvr-talk .mi').text_content()=='mic_off';assert not page.locator('#nvr-live-tools').is_visible();assert page.evaluate('window.micTracks.every(t=>t.readyState==="ended")');assert page.evaluate('document.querySelector("#nvr-video").srcObject===null');print('Archive transition stops mic and clears peer media')
 if not mobile:
  page.evaluate('offlineIds=[1];testTimelinePoll()')
  page.wait_for_function("!document.querySelector('#nvr-offline').hidden")
  assert page.locator('#timeline-app').get_attribute('data-mode')=='archive'
  page.evaluate('offlineIds=[];testTimelinePoll()')
 assert page.locator('#nvr-live').is_visible() and page.locator('#nvr-live').get_attribute('aria-pressed')=='false'
 assert page.locator('#nvr-live').evaluate('e=>getComputedStyle(e).backgroundColor')!=active_color
 assert page.locator('#nvr-speed').is_visible() and not page.locator('#nvr-quality').is_visible() and not page.locator('#nvr-live-stop').is_visible()
 assert page.locator('#nvr-prev').is_visible() and page.locator('#nvr-next').is_visible()
 assert_live_layout_all_widths()
 set_audio(True);set_audio(False)
 page.evaluate('window.testContinuous=true;testTimelinePoll()')
 page.wait_for_function("document.querySelectorAll('#nvr-events button:is(.motion,.person)').length===2")
 page.locator('#nvr-detection-link').click()
 assert page.evaluate("document.activeElement===document.querySelector('#nvr-events-panel summary')")
 page.locator('#nvr-show-motion').uncheck()
 assert page.locator('#nvr-events button:is(.motion,.person)').count()==1
 page.locator('#nvr-events .person').click()
 assert page.locator('#nvr-time').text_content()==page.locator('#nvr-events .person strong').text_content()
 assert page.locator('#nvr-download').get_attribute('href')=='/media/test-a.mp4?download=1'
 check_short_recording_hits(page,mobile)
 # Choose a gap between the two test recordings and ensure the next clip is selected.
 page.wait_for_function("document.querySelector('#nvr-download').getAttribute('href')==='/media/test-a.mp4?download=1'")
 # The real range control must expose the same local time as the playhead.
 page.locator('.nvr-zoom[data-hours="24"]').evaluate('e=>e.click()')
 seek=page.locator('#nvr-seek')
 seek.press('Home')
 assert seek.input_value()=='3600'
 seek.press('ArrowRight')
 assert seek.input_value()=='3601'
 assert seek.get_attribute('aria-valuetext')==page.locator('#nvr-time').text_content()
 canvas=page.locator('#nvr-canvas')
 width=canvas.bounding_box()['width']
 position={'x':8+(width-16)*5400/86400,'y':45}
 if mobile:canvas.tap(position=position)
 else:canvas.click(position=position)
 page.wait_for_function("document.querySelector('#nvr-download').getAttribute('href')==='/media/test-b.mp4?download=1'")
 assert page.locator('#nvr-video').get_attribute('src')=='/media/test-b.mp4'
 print('Archive gap selects next recording in the unified player')
 # The compact action row must work at 320px (including localized mobile UI).
 trash=page.locator('#nvr-recording-trash')
 dialog=page.locator('#nvr-recording-dialog')
 page.set_viewport_size({'width':320,'height':800})
 assert trash.is_visible() and trash.bounding_box()['width']>=40
 assert page.evaluate("""() => {
  const r=id=>document.getElementById(id).getBoundingClientRect();
  return r('nvr-recording-trash').right<=r('nvr-speed').left && r('nvr-speed').right<=r('nvr-live').left &&
         r('nvr-recording-trash').top===r('nvr-live').top;
 }""")
 assert not page.locator('#nvr-recording-actions').count()
 is_admin=os.environ.get('TEST_ROLE')!='user'
 assert trash.get_attribute('aria-label')==page.evaluate("window.akealensT("+json.dumps('recording_actions' if is_admin else 'recording_user_delete')+")")
 def open_trash():
  trash.tap() if mobile else trash.click()
  assert dialog.is_visible()
  page.wait_for_function("document.querySelector('#nvr-recording-scope').textContent.includes('Test Camera')")
  assert page.evaluate("document.activeElement.id==='nvr-recording-cancel'")
  assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
 def select_b():
  page.locator('[data-event-id=b]').evaluate('e=>e.click()')
  page.wait_for_function("document.querySelector('#nvr-download').getAttribute('href')==='/media/test-b.mp4?download=1' && !document.querySelector('#nvr-recording-trash').hidden")
 open_trash();page.locator('#nvr-recording-cancel').click()
 assert not dialog.is_visible() and page.evaluate('window.recordingRequests.length===0')
 if not is_admin:
  def set_methods(*methods):
   rights=[g for g in grants if g!='delete']+list(methods)
   page.evaluate('(value)=>{window.updatedGrants=value;testTimelinePoll()}',rights)
   page.wait_for_function("document.querySelector('#nvr-camera').selectedOptions[0].dataset.grants===updatedGrants.join(' ')")
   assert page.locator('#nvr-video').get_attribute('src')=='/media/test-b.mp4'
  open_trash()
  set_methods()
  assert not dialog.is_visible() and not trash.is_visible()
  for methods in [('purge',),('delete','purge')]:
   set_methods(*methods)
   open_trash()
   assert page.locator('#nvr-recording-delete').is_visible()==('delete' in methods)
   if len(methods)==2:
    page.locator('#nvr-recording-purge').click()
   assert page.locator('#nvr-recording-purge-confirm').is_visible()
   assert page.locator('#nvr-recording-dialog-note').text_content()==page.evaluate("window.akealensT('recording_confirm_purge')")
   page.locator('#nvr-recording-cancel').click()
   assert page.evaluate('window.recordingRequests.length===0')
  set_methods('delete')
 open_trash()
 if is_admin:
  assert page.locator('#nvr-recording-purge').is_visible()
  page.locator('#nvr-recording-purge').click()
  assert page.locator('#nvr-recording-purge-confirm').is_visible()
  assert page.evaluate('window.recordingRequests.length===0')
  page.locator('#nvr-recording-cancel').click()
  open_trash()
 else:
  assert not page.locator('#nvr-recording-restore').count()
  assert not page.locator('#nvr-recording-purge, #nvr-recording-purge-confirm').evaluate_all('buttons=>buttons.some(b=>!b.hidden)')
  assert page.locator('#nvr-recording-dialog-note').text_content()==page.evaluate("window.akealensT('recording_user_confirm')")
  assert page.locator('#nvr-recording-delete').text_content()==page.evaluate("window.akealensT('recording_user_delete')")
 page.locator('#nvr-recording-delete').click()
 page.wait_for_function("window.recordingRequests.length===1 && document.querySelector('#nvr-message').textContent===window.akealensT("+json.dumps('recording_action_ok' if is_admin else 'recording_user_deleted')+")")
 assert page.evaluate("window.recordingRequests[0].action==='delete' && window.recordingRequests[0].identity==='identity-b' && window.recordingRequests[0].confirm===true && window.recordingRequests[0].csrf==='test'")
 assert not trash.is_visible()
 if is_admin:
  assert page.locator('[data-event-id=b]').evaluate("e=>e.classList.contains('recording-deleted')")
  select_b();open_trash()
  assert not page.locator('#nvr-recording-delete').is_visible()
  assert page.locator('#nvr-recording-restore').is_visible()
  page.locator('#nvr-recording-restore').click()
  page.wait_for_function("window.recordingRequests.length===2 && !document.querySelector('[data-event-id=b]').classList.contains('recording-deleted')")
  select_b();open_trash();page.locator('#nvr-recording-purge').click()
  assert page.evaluate('window.recordingRequests.length===2')
  page.locator('#nvr-recording-purge-confirm').click()
  page.wait_for_function("window.recordingRequests.length===3 && !document.querySelector('[data-event-id=b]')")
  assert page.evaluate("window.recordingRequests.map(r=>r.action).join(',')==='delete,restore,purge'")
 else:
  assert not page.locator('[data-event-id=b]').count()
 # Invalid finalized recordings remain manageable through their compact list icon.
 page.evaluate('window.testUnplaced=true;window.recordingStates={}')
 page.locator('#nvr-refresh').evaluate('e=>e.click()')
 page.wait_for_function("document.querySelector('#nvr-unplaced .nvr-icon')!==null")
 page.locator('#nvr-unplaced .nvr-icon').evaluate('e=>e.click()')
 assert dialog.is_visible()
 page.keyboard.press('Escape');assert not dialog.is_visible()
 page.evaluate('window.testUnplaced=false')
 page.locator('#nvr-refresh').evaluate('e=>e.click()')
 page.wait_for_function("!document.querySelector('#nvr-unplaced .nvr-icon')")
 select_b()
 print('Compact recording deletion, cancel, role-specific choices, restore and destructive confirmation passed')

 # At the narrowest supported viewport the button must be reachable, not
 # just present in the DOM; exercise actual pointer/touch activation.
 page.set_viewport_size({'width':320,'height':800})
 if mobile:assert page.locator('#nvr-live').bounding_box()['width']>=44
 def activate_live():
  if mobile:page.locator('#nvr-live').tap()
  else:page.locator('#nvr-live').click()
 activate_live()
 page.wait_for_function("document.querySelector('#nvr-transport').textContent===expected".replace('===expected','==='+json.dumps('WebRTC · HD'+(' · TURN/UDP' if remote else ' · '+i18n.CATALOGS[lang]['rtc_direct']))),timeout=5000)
 if not is_admin:
  page.evaluate("window.currentPeer=peers.at(-1);updatedGrants.push('purge');testTimelinePoll()")
  page.wait_for_function("document.querySelector('#nvr-camera').selectedOptions[0].dataset.grants.includes('purge')")
  assert page.evaluate("peers.at(-1)===currentPeer && currentPeer.connectionState==='connected'")
 assert not trash.is_visible()
 print('Return to live at 320px')
 assert_audio(False)
 assert page.locator('#nvr-live').get_attribute('aria-pressed')=='true'
 assert page.evaluate('window.peers.at(-1).connectionState==="connected"')
 page.locator('#nvr-live-stop').click()
 assert page.locator('#nvr-live').is_visible() and page.locator('#nvr-live').get_attribute('aria-pressed')=='false'
 assert page.locator('#nvr-live-stop').is_disabled()
 assert page.evaluate('window.peers.at(-1).connectionState==="closed"')
 assert_audio(False)
 activate_live()
 page.wait_for_function('document.querySelector("#nvr-transport").textContent.startsWith("WebRTC · HD")')
 assert_audio(False)
 assert page.locator('#nvr-live').get_attribute('aria-pressed')=='true' and page.locator('#nvr-live-stop').is_enabled()
 print('Archive and stop both return to live without losing native mute/volume state')
 page.set_viewport_size({'width':1280,'height':800})
 # A lost peer reconnects directly before resorting to HLS.
 page.evaluate('window.beforeReconnect=window.peers.length;window.peers.at(-1).connectionState="failed";window.peers.at(-1).onconnectionstatechange()')
 page.wait_for_function('window.peers.length>window.beforeReconnect && document.querySelector("#nvr-transport").textContent.startsWith("WebRTC")',timeout=8000)
 assert page.evaluate('window.hlsStarts')==0
 assert_audio(False)
 print('WebRTC loss reconnects without HLS')
 page.evaluate(r"""() => {
   window.acceptHLS=true;window.rejectRTC=true;window.hlsDestroyed=0;
   window.retryDelays=[];
   const timer=window.setTimeout;window.setTimeout=(fn,ms,...args)=>{
     if(ms>=29000 && ![32000,75000,95000].includes(ms)){
       window.retryDelays.push(ms);ms=700;
     }
     return timer(fn,ms===27000?150:ms,...args);
   };
   window.Hls=class {static isSupported(){return true;}static Events={ERROR:'err',MEDIA_ATTACHED:'attach',MANIFEST_PARSED:'manifest'};
     constructor(){this.callbacks={};this.liveSyncPosition=90;}on(k,fn){this.callbacks[k]=fn;}attachMedia(){this.callbacks.attach();}
     loadSource(){this.callbacks.manifest();}destroy(){window.hlsDestroyed++;}};
 }""")
 page.select_option('#nvr-quality','sd');page.wait_for_function('window.hlsStarts===1',timeout=15000)
 page.wait_for_function('window.retryDelays.length>=2',timeout=5000)
 if remote:
  assert page.evaluate('retryDelays[0]>=29000 && retryDelays[1]>=59000')
  page.evaluate("window.iceFault='timeout'")
  page.wait_for_function('retryDelays.length>=3',timeout=4000)
  assert page.evaluate('retryDelays[2]>=119000 && retryDelays[2]<140000')
  page.evaluate("window.iceFault='missing'")
  page.wait_for_function('retryDelays.length>=4',timeout=4000)
  assert page.evaluate('retryDelays[3]>=239000 && retryDelays[3]<280000')
  page.evaluate('window.iceFault=486')
  page.wait_for_function('retryDelays.at(-1)>599000',timeout=4000)
  assert i18n.CATALOGS[lang]['turn_quota'] in page.locator('#nvr-turn-state').text_content()
  assert page.evaluate("peers.every(pc=>pc.connectionState==='closed'&&!pc.onicecandidateerror&&!pc.ontrack)")
  page.evaluate('window.iceFault=null')
 assert page.evaluate('window.hlsDestroyed')==0
 assert page.locator('#nvr-transport').text_content()==i18n.CATALOGS[lang]['HLS · HD (Fallback)']+' · '+i18n.CATALOGS[lang]['live_shared']
 assert_audio(False)
 # A seekable HLS fixture would have triggered the removed jump-to-live path.
 page.evaluate("""() => {
  const v=document.querySelector('#nvr-video');
  Object.defineProperties(v,{readyState:{value:4,configurable:true},
    seekable:{value:{length:1,start:()=>0,end:()=>100},configurable:true},
    currentTime:{value:12,writable:true,configurable:true}});
 }""")
 if remote:
  assert page.locator('#nvr-transport').is_visible()
  assert page.locator('#nvr-talk').is_disabled()
  assert i18n.CATALOGS[lang]['turn_hls_no_talk'] in page.locator('#nvr-turn-state').text_content()
  set_audio(True);set_audio(False);set_audio(True)
 else:
  assert page.locator('#nvr-talk').is_disabled()
  set_audio(True);set_audio(False);set_audio(True)
 assert_audio(True)
 page.evaluate("""() => {
  const v=document.querySelector('#nvr-video');
  delete v.readyState;delete v.seekable;delete v.currentTime;
 }""")
 if remote:
  # Keep the TURN quota, but retry directly after an authenticated LAN switch.
  page.evaluate('window.beforeLanDelays=retryDelays.length;window.beforeLan=turnRequests;window.testPath=false;window.testTimelinePoll()')
 page.evaluate('window.rejectRTC=false')
 page.wait_for_function('document.querySelector("#nvr-transport").textContent.startsWith("WebRTC · SD")',timeout=6000)
 if remote:
  assert page.evaluate('!retryDelays.slice(beforeLanDelays).some(ms=>ms>599000) && turnRequests===beforeLan && !peers.at(-1).config.iceServers.length && micTracks.every(t=>t.readyState==="ended")')
 assert page.evaluate('window.hlsDestroyed')==1
 assert not page.locator('#nvr-talk').is_disabled()
 assert page.locator('#nvr-turn-state').text_content()==''
 assert_audio(True)
 print('Automatic HLS fallback, failed recovery retains HLS, successful recovery returns to WebRTC')

 page.locator('#nvr-export').evaluate('(e)=>e.click()')
 phases = [('preparing',1,False),('preparing',2,True),('merging',None,False),('merging',54,False),('finishing',None,False)]
 for index,(phase,done,validating) in enumerate(phases):
  page.evaluate('(step) => { window.exportStep = step; }',index)
  page.wait_for_function("""v=>{
    const expected=v.phase==='finishing' ? window.akealensT('export_phase_finishing')
      : v.phase==='merging' ? (v.done==null ? window.akealensT('export_phase_merging')
      : window.akealensT('export_phase_merging_percent',{percent:v.done}))
      : window.akealensT('export_phase_preparing',{done:v.done,count:2})
        +(v.validating?' · '+window.akealensT('export_phase_validating'):'');
    return document.querySelector('#nvr-export-status').textContent===expected;
  }""",arg={'phase':phase,'done':done,'validating':validating},polling=100,timeout=7000)
  progress=page.locator('#nvr-export-progress')
  assert progress.is_visible()
  assert progress.get_attribute('value') == (str(done) if done is not None else None)
  assert not page.locator('#nvr-export-download').is_visible()
 page.evaluate('(step) => { window.exportStep = step; }',len(phases))
 page.wait_for_function("!document.querySelector('#nvr-export-download').hidden",polling=100,timeout=7000)
 assert page.locator('#nvr-export-progress').evaluate('e=>e.value')==100
 assert page.evaluate('window.exportRequest.start')=='2026-12-05T00:00' and page.evaluate('window.exportRequest.end')=='2026-12-05T06:53:20';assert page.locator('#nvr-export-download').get_attribute('href')=='/api/export/download/test';print('Simulated range export and download')
 assert page.locator('#nvr-camera-title').text_content()=='Test Camera'
 assert page.locator('#nvr-date').input_value()=='2026-12-05'
 assert page.locator('#nvr-export-status').text_content().startswith(page.evaluate("window.akealensT('export_ready',{camera:'Test Camera',count:2,minutes:180})"))
 assert '24680' in page.locator('#nvr-export-status').text_content()
 assert page.locator('#nvr-export-confirm').is_hidden()
 check_export_selection(page)
 assert page.locator('#nvr-calendar .weekday').first.text_content()==page.evaluate("window.akealensT('Mo')")
 # Only the latest generation owns a peer under rapid profile switching.
 for i in range(50):
  page.select_option('#nvr-quality','hd' if i%2==0 else 'sd')
 page.wait_for_function("document.querySelector('#nvr-transport').textContent.startsWith('WebRTC · SD')",timeout=6000)
 assert page.evaluate('peers.filter(p=>p.connectionState!=="closed").length')==1
 assert page.evaluate('micTracks.every(t=>t.readyState==="ended")')
 print('50 rapid selections retained a single peer')
 # A late offer may resolve after an explicit stop. It cannot replace a new peer.
 page.evaluate("""()=>{
   const original=window.fetch;
   window.fetch=async (u,o)=>{
     if(String(u).includes('/webrtc_offer/')) {
       window.fetch=original;
       return new Promise(resolve=>window.lateAnswer=()=>resolve(new Response(JSON.stringify({sdp:'late'}))));
     }
     return original(u,o);
   };
 }""")
 page.select_option('#nvr-quality','hd')
 page.wait_for_function('!!window.lateAnswer',timeout=5000)
 page.locator('#nvr-live-stop').evaluate('e=>e.click()')
 page.evaluate('lateAnswer()')
 assert page.evaluate('peers.every(p=>p.connectionState==="closed") && micTracks.every(t=>t.readyState==="ended")')
 assert not errors,errors
 assert not asset_errors,asset_errors
 # Simulate a browser that requires a user gesture for audible playback.
 setup_blocked = """() => {
   window.blockSound=true;
   const play=HTMLMediaElement.prototype.play;
   HTMLMediaElement.prototype.play=async function(){
     if(window.blockSound&&!this.muted)throw new DOMException('gesture required','NotAllowedError');
     return play.call(this);
   };
 }"""
 page.set_viewport_size({'width':375 if mobile else 1280,'height':800})
 # Use locators here. The string polling helper requires unsafe-eval,
 # which the shipped CSP deliberately excludes.
 for fallback in (False,True):
  secure=b.new_page(viewport=page.viewport_size,has_touch=mobile,is_mobile=mobile)
  secure.route('**/*',serve)
  secure.add_init_script(setup+';window.acceptHLS=true;window.rejectRTC='+json.dumps(fallback)+';('+setup_blocked+')()')
  secure.goto('http://akealens.test/csp')
  enable=secure.locator('#nvr-unmute')
  enable.wait_for(state='visible',timeout=10000)
  assert enable.bounding_box()['height']>=44 and secure.locator('#nvr-video').evaluate('e=>e.muted')
  assert secure.evaluate('!!window.hlsStarts')==fallback
  secure.evaluate('window.blockSound=false')
  if fallback:
   enable.focus()
   secure.keyboard.press('Enter')
  elif mobile: enable.tap()
  else: enable.click()
  enable.wait_for(state='hidden')
  assert not secure.locator('#nvr-video').evaluate('e=>e.muted')
  secure.close()
 page.evaluate(setup_blocked)
 page.evaluate("document.querySelector('#nvr-video').muted=false")
 page.locator('#nvr-live').evaluate('e=>e.click()')
 page.wait_for_function("!document.querySelector('#nvr-unmute').hidden && document.querySelector('#nvr-video').muted",timeout=5000)
 page.evaluate("window.blockSound=false")
 button=page.locator('#nvr-unmute')
 button.scroll_into_view_if_needed()
 assert button.is_visible() and button.bounding_box()['height']>=44
 assert button.evaluate("""el=>{const r=el.getBoundingClientRect(),p=el.parentElement.getBoundingClientRect();
   return r.left>=p.left && r.right<=p.right && r.top>=p.top && r.bottom<=p.bottom &&
     document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===el}""")
 button.tap() if mobile else button.click()
 page.wait_for_function("document.querySelector('#nvr-unmute').hidden && !document.querySelector('#nvr-video').muted")
 assert page.evaluate('micTracks.every(t=>t.readyState==="ended")')
 print('Blocked audible autoplay retained video and offered manual sound')
 if remote:
  # A fresh page restores real recovery delays after the accelerated quota tests.
  page.reload()
  page.wait_for_function("document.querySelector('#nvr-transport').textContent.endsWith('TURN/UDP')")
  page.evaluate("""()=> {
    const fetch=window.fetch;
    window.fetch=async (u,o)=>{
      if(u==='/turn_credentials'){
        window.fetch=fetch;
        window.testPath=false; // Switch after the WAN check, before the TURN POST.
        return new Response('',{status:403});
      }
      return fetch(u,o);
    };
  }""")
  page.select_option('#nvr-quality','sd')
  page.wait_for_function("document.querySelector('#nvr-transport').textContent.endsWith(akealensT('rtc_direct'))",timeout=5000)
  assert page.evaluate('!hlsStarts && testOffers.length===2 && !peers.at(-1).config.iceServers.length')
  page.evaluate('window.testPath=true;testTimelinePoll()')
  page.wait_for_function("document.querySelector('#nvr-transport').textContent.endsWith('TURN/UDP')")
  # Access check sees the new LAN before the poll. First LAN offer loses
  # the race with the changing interface. Keep HLS until a fresh peer advances.
  page.evaluate("""()=> {
    window.testPath=false;
    window.acceptHLS=true;
    window.rejectRTC=true;
    window.Hls=class {static isSupported(){return false;}};
  }""")
  page.select_option('#nvr-quality','hd')
  page.wait_for_function("hlsStarts===1 && document.querySelector('#nvr-transport').textContent.startsWith('HLS')")
  page.evaluate("window.rejectRTC=false")
  page.wait_for_function("document.querySelector('#nvr-transport').textContent.endsWith(akealensT('rtc_direct'))",timeout=5000)
  assert page.evaluate('hlsStarts===1 && peers.filter(p=>p.connectionState!=="closed").length===1')
  # Unchanged WAN or revoked access must still fail closed.
  for revoked in (False, True):
   page.evaluate("""revoked=>{
     const fetch=window.fetch;
     window.testPath=true;
     window.beforeDenied=testOffers.length;
     window.fetch=async (u,o)=>{
       if(u==='/turn_credentials'){
         window.fetch=(url,opts)=>url==='/access_mode' && revoked ?
           new Response('',{status:401}):fetch(url,opts);
         return new Response('',{status:403});
       }
       return fetch(u,o);
     };
     testTimelinePoll();
   }""",revoked)
   if revoked:
    page.locator('#nvr-live').evaluate('e=>e.click()')
   page.wait_for_function("document.querySelector('#nvr-live-stop').disabled")
   assert page.evaluate('testOffers.length===beforeDenied && hlsStarts===1 && peers.every(p=>p.connectionState==="closed")')
  assert not errors,errors
  print('TURN credential race, prompt LAN retry after HLS and authorization loss')
 page.reload()
 page.wait_for_function("document.querySelector('#nvr-transport').textContent.startsWith('WebRTC')")
 # Use real motion grouping, the rendered player and synthetic media events.
 # The two grouped intervals span 13 s and 15 s, starting 3 s into the clip.
 rows=visible_detections([dict(start=0,end=240,continuous=True)],
                         [[3+a,3+b,'motion'] for a,b in [(0,1),(2,4),(7,10),(11,13),
                                                         (178,179),(184,187),(191,193)]])
 assert rows==[[3,16,'motion'],[181,196,'motion']]
 page.evaluate("""async rows=>{
   window.nativeRows=rows;
   const v=window.nativeVideo=document.querySelector('#nvr-video');
   const remove=v.removeAttribute.bind(v), get=v.getAttribute.bind(v);
   let source=null;
   // Avoid network requests and stale browser decoder events during the mock.
   Object.defineProperties(v,{
     src:{get:()=>source,set:url=>{source=url;v.ended=false;v.currentTime=0;}},
     webkitAudioDecodedByteCount:{value:0,writable:true},
     ended:{value:false,writable:true},duration:{value:240},readyState:{value:0},
     currentTime:{value:0,writable:true}
   });
   v.getAttribute=k=>k==='src'?source:get(k);
   v.removeAttribute=k=>{if(k==='src')source=null;else remove(k);};
   window.emitVideo=type=>v.dispatchEvent(new Event(type));
   await testTimelinePoll();
 }""",rows)
 # The activity shortcut and motion filter persisted for this account.
 assert not page.locator('#nvr-show-motion').is_checked()
 assert page.locator('#nvr-detection-count').text_content()=='0 / 2'
 page.locator('#nvr-show-motion').evaluate('el=>el.click()')
 assert page.locator('#nvr-detection-count').text_content()=='2'
 buttons=page.locator('#nvr-events button.motion')
 assert buttons.count()==2
 page.locator('#nvr-speed').evaluate("e=>{e.value='2'}")
 buttons.last.evaluate('e=>e.click()')
 assert page.evaluate("nativeVideo.src==='/media/a.mov' && !nativeVideo.srcObject && nativeVideo.preload==='metadata'")
 assert page.locator('#nvr-original').get_attribute('href')=='/media/a.mov?download=1'
 assert page.locator('#nvr-download').get_attribute('href')=='/media/a.mov?compatible=1&download=1'
 page.evaluate("window.beforeFallback=testPlayCalls; emitVideo('error');emitVideo('loadedmetadata')")
 assert page.evaluate("""nativeVideo.src==='/media/a.mov?compatible=1' && testPlayCalls===beforeFallback+1
                        && nativeVideo.currentTime===3 && nativeVideo.playbackRate===2""")
 buttons.first.evaluate('e=>e.click()')
 page.evaluate("nativeVideo.webkitAudioDecodedByteCount=256;emitVideo('loadedmetadata');emitVideo('playing')")
 assert page.evaluate("nativeVideo.src==='/media/a.mov' && nativeVideo.currentTime===181")
 assert page.locator('#nvr-time').text_content()==buttons.first.locator('strong').text_content()
 page.evaluate("nativeVideo.ended=true;emitVideo('ended')")
 assert page.evaluate("nativeVideo.src==='/media/test-b.mp4' && document.querySelector('#nvr-original').hidden")
 page.locator('#nvr-activity-view button[value=all]').evaluate('el=>el.click()')
 page.evaluate("window.growing=1;testTimelinePoll()")
 page.locator('[data-event-id=growing]').evaluate('e=>e.click()')
 assert page.locator('#nvr-download').get_attribute('aria-disabled')=='true'
 assert page.locator('#nvr-download').get_attribute('href') is None
 assert page.locator('#nvr-original').get_attribute('href') is None
 assert page.locator('#nvr-original').is_hidden()
 page.evaluate("""emitVideo('loadedmetadata');emitVideo('playing');
                nativeVideo.currentTime=240;nativeVideo.ended=true;emitVideo('timeupdate');emitVideo('ended')""")
 assert page.evaluate("nativeVideo.src==='/media/a.mov'")
 page.evaluate("window.growing=2;testTimelinePoll()")
 page.wait_for_function("nativeVideo.src==='/media/c.mov'",timeout=3000)
 assert page.locator('#nvr-original').get_attribute('href')=='/media/c.mov?download=1'
 page.evaluate("""() => {
   window.episodeRequests=[];
   document.addEventListener('episode-export',e=>episodeRequests.push(e.detail));
 }""")
 page.locator('#nvr-download').press('Enter')
 assert page.evaluate('episodeRequests')==[{'episode':'growing'}]
 assert page.evaluate('exportRequest.episode')=='growing'
 page.locator('#nvr-live').evaluate('e=>e.click()')
 page.wait_for_function("!!nativeVideo.srcObject && document.querySelector('#nvr-transport').textContent.startsWith('WebRTC')")
 for anchor in ('#nvr-download','#nvr-original'):
  assert page.locator(anchor).is_hidden() and page.locator(anchor).get_attribute('href') is None
  page.locator(anchor).evaluate('e=>e.click()')
 assert page.evaluate('episodeRequests')==[{'episode':'growing'}]
 assert page.evaluate("""()=>{const count=testPlayCalls;emitVideo('loadedmetadata');emitVideo('ended');
                        return nativeVideo.src===null && count===testPlayCalls && !!nativeVideo.srcObject;}""")
 assert not errors,errors
 print('Motion grouping, native playback, compatible fallback, growing MOV sequence and live handoff')
 if not mobile:
  page.reload()
  page.wait_for_function("document.querySelector('#nvr-transport').textContent.startsWith('WebRTC')")
  page.evaluate('window.fixtureEnabled=false;testTimelinePoll()')
  page.wait_for_function("document.querySelector('#nvr-empty-title').textContent===akealensT('Nicht aktiv')")
  before=page.evaluate('[testOffers.length,hlsStarts]')
  page.evaluate('window.fixtureStatus="disabled";testTimelinePoll()')
  page.wait_for_function("document.querySelector('#nvr-empty-title').textContent===akealensT('camera_disabled')")
  page.locator('#nvr-live').evaluate('e=>e.click()')
  page.evaluate('testTimelinePoll()')
  assert page.evaluate('[testOffers.length,hlsStarts]')==before
  page.evaluate("window.fixtureStatus='online';window.fixtureEnabled=true;testTimelinePoll()")
  page.wait_for_function('n=>testOffers.length>n',arg=before[0])
  html=html.replace('data-offline="0"', 'data-offline="1"').replace(
      'Test Camera</option>', 'Test Camera</option><option value="2">Second</option>', 1)
  page.add_init_script('window.offlineIds=[1,2,999]')
  page.reload()
  page.wait_for_function("document.querySelector('#nvr-offline').textContent.includes('(2)')")
  assert page.evaluate('!testOffers.length && !hlsStarts')
  page.evaluate('offlineIds=[2];testTimelinePoll()')
  page.wait_for_function('testOffers.length===1')
  assert 'Second' in page.locator('#nvr-offline').text_content()
  page.select_option('#nvr-camera','2')
  assert page.evaluate('testOffers.length===1 && !hlsStarts')
  assert page.locator('#nvr-empty-title').text_content()==page.evaluate("akealensT('camera_offline')")
  page.select_option('#nvr-camera','1')
  page.wait_for_function('testOffers.length===2')
  page.evaluate("""()=>{
    const original=window.fetch;
    window.fetch=(u,o)=>String(u).includes('/webrtc_offer/') ?
      new Promise(resolve=>window.pendingOffer=resolve) : original(u,o);
  }""")
  page.select_option('#nvr-quality','sd')
  page.wait_for_function('!!window.pendingOffer')
  assert page.locator('#nvr-talk').is_disabled()
  page.evaluate('offlineIds=[1];testTimelinePoll()')
  page.wait_for_function("document.querySelector('#nvr-empty-title').textContent===akealensT('camera_offline')")
  page.evaluate('pendingOffer(new Response("",{status:503}))')
  assert page.evaluate('!hlsStarts')
  assert not errors,errors
 b.close()
