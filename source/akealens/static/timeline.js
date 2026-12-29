'use strict';
// Timeline clock is the server's configured timezone, not the browser's timezone.
document.addEventListener('DOMContentLoaded', () => {
  const $ = id => document.getElementById('nvr-' + id);
  if (!$('camera')) return;
  const video = $('video'), canvas = $('canvas'), seek = $('seek');
  const failedClips = new Set();
  let data = null, selected = null, unplacedSelected = null, playToken = 0, requestToken = 0, controller = null;
  let hours = 24, viewStart = 0, cursor = 0, month = null, fetching = false;
  let previewTimer = null, previewId = '', previewRequest = 0, autoNext = true;
  let clockFormat, dateFormat, lastEventSignature = '', lastCalendarSignature = '';
  let day = '', playbackPending = false, dragging = false;
  let mode = 'live', liveRun = 0, liveHls = null, liveController = null;
  let liveActive = false, liveWanted = true, pendingDayPlay = false, ptzBusy = false;
  let peer = null, microphone = null, micPending = false, liveTransport = '', micRequest = 0, rtcLossTimer = null;
  let talkPeer = null, talkController = null, talkLossTimer = null;
  let rtcRetryTimer = null, attemptController = null, failures=0, retryAt=0, quotaUntil=0, lanRetryAt=0;
  function closePeer(pc){
    if(!pc)return;
    pc.ontrack=pc.onicecandidateerror=pc.oniceconnectionstatechange=pc.onconnectionstatechange=null;
    clearTimeout(pathTimers.get(pc));
    pc.close();
  }
  function backoff(error){
    if(!remoteAccess){lanRetryAt=performance.now()+(error.retryAfter||0);return;}
    const now=performance.now();
    if(error.quota)quotaUntil=now+600000;
    const wait=Math.min(300000,30000*2**Math.min(failures++,4));
    retryAt=Math.max(quotaUntil,now+wait*(1+Math.random()*.15),now+(error.retryAfter||0));
  }
  function failureText(error){
    if(remoteAccess&&(error.quota||performance.now()<quotaUntil))return window.akealensT('turn_quota');
    return admin?error.message:window.akealensT('rtc_reconnecting');
  }
  const root = document.getElementById('timeline-app');
  const admin = root.dataset.admin === '1';
  let remoteAccess = !!root.dataset.turnUrl;
  let pathRevision = 0, networkTimer, resumeLive = false, lastLoss = -Infinity, lanProbePending = false;
  let firstPlayTimer, unwatch, hlsRoute='', hlsProfile='', retryTimer, hlsFailures=0, upgradeTimer, upgradeController;
  let rtcAttempt=0;
  const monitor=window.liveMonitor(video,root,()=>({camera:$('camera').value,
    run:liveRun,rtcAttempt,ingress:remoteAccess?'relay':'lan',transport:liveTransport,
    requested:$('quality').value,route:hlsRoute||null,profile:hlsProfile||null,attempt:hlsFailures}));
  function trace(stage, details={}) {
    monitor.record(stage,details);
    if(monitor.advanced())console.debug('Akealens RTC', {stage, run:liveRun, path:remoteAccess?'relay':'direct', ...details});
  }
  const pathTimers=new WeakMap();
  function recordPath(label,ms){
    if(!monitor.advanced())return;
    try{
      const key='live-path-'+root.dataset.viewer;
      const rows=JSON.parse(sessionStorage.getItem(key)||'[]').slice(-15);
      rows.push([new Date().toLocaleString(),label,ms==null?'':ms+' ms'].filter(Boolean).join(' · '));
      sessionStorage.setItem(key,JSON.stringify(rows));
    }catch{} // Never require browser storage for playback.
  }
  function selectedPath(stats){
    for(const report of stats.values()){
      if(report.type!=='transport'||!report.selectedCandidatePairId)continue;
      const pair=stats.get(report.selectedCandidatePairId);
      const local=stats.get(pair?.localCandidateId);
      if(local?.candidateType==='relay'){
        if(local.relayProtocol==='tls'||local.url?.startsWith('turns:'))return 'TURN/TLS';
        if(local.relayProtocol==='udp')return 'TURN/UDP';
      }else if(['host','srflx','prflx'].includes(local?.candidateType)){
        return window.akealensT('rtc_direct');
      }
    }
    return window.akealensT('integrity_unknown');
  }
  function watchPath(pc,label,started,talk=false){
    const active=()=>talk?talkPeer===pc:peer===pc&&liveTransport==='webrtc';
    let previous;
    const setup=Math.round(performance.now()-started);
    async function sample(snapshot){
      if(!active())return;
      let path=window.akealensT('integrity_unknown');
      try{
        const stats=snapshot || await pc.getStats();
        path=selectedPath(stats);
        if(talk&&active()&&monitor.enabled()){
          const out=[...stats.values()].find(r=>r.type==='outbound-rtp'&&(r.kind||r.mediaType)==='audio');
          monitor.record('talk-rtp',{talkId:micRequest,path,bytes:out?.bytesSent??null,
            packets:out?.packetsSent??null,ice:pc.iceConnectionState});
        }
      }catch{}
      if(!active())return;
      if(path!==previous){
        if(!talk){$('transport').textContent=label+' · '+path;monitor.record('selected',{path,setup});}
        else $('talk-state').title=path;
        recordPath(label+' · '+path,previous?null:setup);
        previous=path;
      }
      if(talk && monitor.advanced())pathTimers.set(pc,setTimeout(sample,5000));
    }
    sample();
    return sample;
  }
  function setIngress(remote){
    if(!root.dataset.accessModeUrl || typeof remote!=='boolean' || remote===remoteAccess)return;
    remoteAccess=remote;
    // A fallback or a credentials recheck can discover the new LAN before
    // the timeline poll. Carry one prompt retry across those transitions.
    lanProbePending=!remote;
    lastLoss=-Infinity;
    ++pathRevision;
    trace('access changed');

    stopTalk();
    if(liveTransport==='hls'){
      $('talk').disabled=true;
      turnState(remote?window.akealensT('turn_hls_no_talk'):'');
    }
  }
  function pathChanged(remote, revision){
    if(revision!==pathRevision || !root.dataset.accessModeUrl || typeof remote!=='boolean' || remote===remoteAccess)return;
    if(document.hidden)return;
    setIngress(remote);
    if(!liveWanted || mode!=='live')return;
    if(liveTransport==='hls'){
      attemptController?.abort();
      scheduleRTCRecovery(liveRun);
    }else if(liveActive)startLive(false,{force:true,muted:video.muted});
  }
  async function checkIngress(signal){
    if(!root.dataset.accessModeUrl)return;
    const revision=pathRevision;
    const result=await fetch(root.dataset.accessModeUrl,{credentials:'same-origin',cache:'no-store',signal});
    if(!result.ok||result.redirected){
      const err=Error(window.akealensT('Aktualisierung fehlgeschlagen'));
      err.auth=result.redirected||[401,403,404].includes(result.status);
      throw err;
    }
    const {remote}=await result.json();
    if(signal.aborted||revision!==pathRevision)throw new DOMException('Aborted','AbortError');
    if(typeof remote!=='boolean')throw Error(window.akealensT('Aktualisierung fehlgeschlagen'));
    if(liveTransport==='webrtc' && remote!==remoteAccess){
      // A talkback check may observe a switch before the timeline poll.
      pathChanged(remote,revision);
      throw new DOMException('Access changed','AbortError');
    }
    setIngress(remote);
    trace('access confirmed');
  }
  const turnState = text => { $('turn-state').textContent=text; };
  const ptzButtons = [...root.querySelectorAll('[data-nvr-ptz]')];
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  function placeholder(title, note) {
    $('empty-title').textContent=title; $('empty-note').textContent=note; $('empty').hidden=false;
  }
  function controlIcon(id, key, glyph) {
    const b=$(id), label=window.akealensT(key);
    b.title=label;b.setAttribute('aria-label',label);b.querySelector('.mi').textContent=glyph;
  }
  function showMode(nextMode) {
    mode=nextMode;root.dataset.mode=mode;
    $('ptz-pad').hidden=true;$('ptz-toggle').setAttribute('aria-expanded','false');
    const live=mode==='live';
    $('mode-label').textContent=live?window.akealensT('LIVEANSICHT'):window.akealensT('ARCHIVWIEDERGABE');
    $('clock-label').textContent=live?window.akealensT('LIVE'):window.akealensT('WIEDERGABEZEIT');
    $('live-tools').hidden=!live; $('archive-tools').hidden=live;
  }
  function stopTalk(text='') {
    if(microphone||micPending)monitor.record('talk-stop',{talkId:micRequest});
    ++micRequest;micPending=false;
    clearTimeout(talkLossTimer);talkLossTimer=null;
    if(talkController){talkController.abort();talkController=null;}
    $('talk-state').title='';
    if(talkPeer){const old=talkPeer;talkPeer=null;closePeer(old);}
    if(microphone){const old=microphone;microphone=null;old.getTracks().forEach(t=>t.stop());}
    controlIcon('talk','Sprechen','mic_off');$('talk').setAttribute('aria-pressed','false');
    $('talk').disabled=!liveActive||liveTransport!=='webrtc';
    $('talk-state').textContent=text;
  }
  let clockTimer, sampleAt, sampleTime, lastPosition;
  function resetClock(){
    clearInterval(clockTimer);
    clockTimer=null;sampleAt=null;lastPosition=null;
    if(mode==='live')$('time').textContent='--:--:--';
  }
  function tickClock(){
    const elapsed=(performance.now()-sampleAt)/1000;
    if(!liveActive||mode!=='live'||document.hidden||sampleAt===null||elapsed>22){
      resetClock();return;
    }
    if(dragging)return;
    const progressing=!video.paused && !video.ended && video.readyState>=2 &&
      ['webrtc','hls'].includes(liveTransport) && video.currentTime!==lastPosition;
    lastPosition=video.currentTime;
    $('time').textContent=progressing?time(sampleTime+elapsed):'--:--:--';
  }
  function syncClock(){
    if(!liveActive||document.hidden||!Number.isFinite(data.now))return resetClock();
    sampleTime=data.now;sampleAt=performance.now();
    if(clockTimer==null){tickClock();clockTimer=setInterval(tickClock,1000);}
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden)resetClock();});
  for(const name of ['waiting','pause','stalled','emptied'])video.addEventListener(name,()=>{
    if(mode==='live')$('time').textContent='--:--:--';
  });
  function stopLive() {
    waitingForCamera=false;
    unwatch?.();unwatch=null;clearTimeout(firstPlayTimer);clearTimeout(retryTimer);clearTimeout(upgradeTimer);
    upgradeController?.abort();upgradeController=null;
    hlsRoute=hlsProfile='';
    resetClock();
    clearTimeout(networkTimer);resumeLive=false;
    ++liveRun;liveActive=false;stopTalk();attemptController?.abort();attemptController=null;
    clearTimeout(rtcLossTimer);rtcLossTimer=null;
    clearTimeout(rtcRetryTimer);rtcRetryTimer=null;
    if(peer){const old=peer;peer=null;closePeer(old);}
    video.srcObject=null;liveTransport='';
    $('transport').textContent='';$('transport').title='';$('turn-state').title='';turnState('');
    if(liveController)liveController.abort();liveController=null;
    if(liveHls){const old=liveHls;liveHls=null;old.destroy();}
    video.pause();video.removeAttribute('src');video.load();video.playbackRate=1;
    $('live').setAttribute('aria-pressed','false');$('live-stop').disabled=true;
  }
  function enterArchive() {
    liveWanted=false;pendingDayPlay=false;
    if(mode==='live'){
      showMode('archive');stopLive();stopPlayer();
      placeholder(window.akealensT('Wähle einen Zeitpunkt'),window.akealensT('Klicke auf die Zeitachse oder ein Ereignis.'));
    }
  }
  async function livePost(url, form, signal) {
    const response=await fetch(url,{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'X-CSRF-Token':root.dataset.csrf},body:new URLSearchParams(form),signal});
    if(form.diagnostics==='1'&&!signal.aborted){
      const ms=name=>response.headers.has(name)?Number(response.headers.get(name)):null;
      monitor.record('signal-result',{quality:form.quality,talkId:form.quality==='talk'?micRequest:null,
        status:response.status,waitMs:ms('X-Live-Wait-Ms'),workMs:ms('X-Live-Work-Ms')});
    }
    if(response.redirected||response.status===401||response.status===403){
      const err=Error(window.akealensT('Sitzung abgelaufen. Bitte neu anmelden.'));
      err.auth=true;if(!response.redirected)err.status=response.status;throw err;
    }
    const value=await response.json();
    if(!response.ok){const error=Error(value.error||window.akealensT('Anfrage fehlgeschlagen.'));error.status=response.status;
      const hint=response.headers.get('Retry-After');
      if(hint)error.retryAfter=Math.max(0,Number.isFinite(+hint)?+hint*1000:Date.parse(hint)-Date.now());
      if(response.status===404)error.auth=true;
      throw error;}
    return value;
  }
  function watchLive(token,pc,onPath){
    unwatch?.();
    const active=()=>token===liveRun&&liveWanted&&
      (pc?peer===pc&&liveTransport==='webrtc':liveTransport==='hls');
    unwatch=monitor.watch(pc,reason=>{
      if(!active())return;
      stopTalk();
      if(pc){
        backoff({});
        startLive(false,{force:true,hls:true,retry:true});
      }else retryHls(token,window.akealensT('live_stall'));
    },()=>{if(active())hlsFailures=0;},onPath);
  }
  function retryHls(token,text,error={}){
    if(token!==liveRun||!liveWanted||mode!=='live'||!['hls','hls-starting'].includes(liveTransport))return;
    if(error.auth)return liveFailure(token,error.message||text);
    if(selectedOffline())return waitForCamera();
    const sd=hlsProfile==='HD'||hlsProfile==='SD';
    trace('retry',{status:error.status??null});
    stopLive();
    const run=liveRun;
    $('live-stop').disabled=false;
    placeholder(window.akealensT('Livebild nicht verfügbar'),window.akealensT('rtc_reconnecting'));
    message(text);
    const ms=Math.max(error.retryAfter||0,Math.min(30000,1000*2**Math.min(5,hlsFailures++))*(1+Math.random()*.2));
    retryTimer=setTimeout(()=>{
      if(run!==liveRun||!liveWanted||mode!=='live')return;
      if(document.hidden||navigator.onLine===false){resumeLive=true;return;}
      startLive(false,{force:true,hls:true,retry:true,sd});
    },ms);
  }
  function liveFailure(token, text) {
    if(token!==liveRun||mode!=='live')return;
    if(selectedOffline())return waitForCamera();
    stopLive();liveWanted=false;placeholder(window.akealensT('Livebild nicht verfügbar'),window.akealensT('Mit LIVE erneut verbinden.'));message(text);
  }
  async function boundedPeer(ctrl,ms,connect){
    // Native offer/description promises cannot be aborted. Release ownership
    // immediately and let the generation check discard a late completion.
    let abort;
    const cancelled=new Promise((_,reject)=>{
      abort=()=>reject(new DOMException('Aborted','AbortError'));
      ctrl.signal.addEventListener('abort',abort,{once:true});
    });
    const timer=setTimeout(()=>ctrl.abort(),ms);
    try{return await Promise.race([connect(),cancelled]);}
    finally{clearTimeout(timer);ctrl.signal.removeEventListener('abort',abort);}
  }
  function gatheringSnapshot(pc){
    if(!pc)return {};
    const relays=(pc.localDescription?.sdp||'').match(/^a=candidate:.* typ relay(?: |\r?$)/gm)?.length||0;
    return {relays,code:pc.lastIceCode||null};
  }
  async function attemptRTC(current,quality,probe=false){
    // The attempt owns its signalling requests. Aborting a probe must leave
    // both the HLS player and its parent live generation intact.
    const ctrl=new AbortController();
    attemptController=ctrl;
    ++rtcAttempt;
    trace(probe?'probe':'connect');
    const active=()=>current()&&!ctrl.signal.aborted;
    try{
      await boundedPeer(ctrl,probe?32000:remoteAccess?12000:10000,
                        ()=>startRTC(active,ctrl.signal,quality,probe));
    }catch(error){
      if(current())trace(error.auth?'authorization':error.quota?'quota':error.status?'signalling':ctrl.signal.aborted?'cancelled or timeout':'transport failure',
        {status:error.status, ice:peer?.iceConnectionState, gathering:peer?.iceGatheringState,...gatheringSnapshot(peer)});
      if(ctrl.signal.aborted && current() && !document.hidden){
        if(peer?.quotaReached)throw Object.assign(Error(window.akealensT('turn_quota')),{quota:true});
        throw Error(window.akealensT(peer?.iceGatheringState==='gathering'?'turn_deadline':'turn_connection_failed'));
      }
      throw error;
    }finally{
      if(ctrl===attemptController){
        attemptController=null;
        if(liveTransport!=='webrtc'){
          ctrl.abort();
          closePeer(peer);peer=null;
        }
      }
    }
  }
  function scheduleRTCRecovery(token){
    clearTimeout(rtcRetryTimer);rtcRetryTimer=null;
    const current=()=>token===liveRun&&mode==='live'&&liveWanted;
    if(selectedOffline()||!current()||document.hidden||attemptController||upgradeController||liveTransport!=='hls'||$('quality').value==='hls')return;
    rtcRetryTimer=setTimeout(async()=>{
      rtcRetryTimer=null;
      if(selectedOffline()||!current()||document.hidden||upgradeController||liveTransport!=='hls'||attemptController)return;
      if(microphone||micPending){scheduleRTCRecovery(token);return;}
      const revision=pathRevision;
      try{
        await attemptRTC(current,$('quality').value,true);
      }catch(e){
        if(!current())return;
        if(e.auth){liveFailure(token,e.message);return;}
        if(!document.hidden&&revision===pathRevision){
          backoff(e);
          if(remoteAccess)turnState(failureText(e)+' · '+window.akealensT('turn_hls_no_talk'));
        }
      }finally{
        if(current()&&liveTransport==='hls')scheduleRTCRecovery(token);
      }
    // A TURN cooldown follows WAN, never a newly confirmed direct LAN path.
    },remoteAccess?Math.max(1000,retryAt-performance.now()):Math.max(lanProbePending?1000:60000,lanRetryAt-performance.now()));
  }
  const selection = () => $('camera').selectedOptions[0].dataset;
  const permitted = key => !selection().grants || selection().grants.split(' ').includes(key);
  const playbackGrants = value => (value || '').split(' ').filter(k=>k!=='delete' && k!=='purge').join(' ');
  let localQuality=$('quality').value;
  function cameraTools(){
    const selected=selection();
    $('quality').value=selected.site?'sd':localQuality;
    $('talk').hidden=!permitted('talk');
    $('ptz-toggle').hidden=!permitted('ptz');
    $('download').dataset.restricted=permitted('export')?'0':'1';
    const panel=$('export')?.closest('.nvr-export');
    if(panel)panel.hidden=!permitted('export') || (!selected.site && panel.dataset.local==='0');
    for(const area of root.querySelectorAll('[data-archive-panel]'))area.hidden=!permitted('archive');
    $('quality').disabled=!permitted('live');
    $('live').disabled=!permitted('live');
  }
  function clearCamera(){
    hidePreview();data=null;day='';month=null;regroup();
    lastEventSignature='';lastCalendarSignature='';
    if(actionDialog.open)actionDialog.close();
    for(const id of ['camera-status','summary','index-status','events','unplaced','calendar','date-title','month-title','sync']){
      $(id).replaceChildren();
    }
    for(const id of ['legacy','files','motion-state','recorder-status','archive-status']){
      if($(id))$(id).hidden=true;
    }
    $('download').removeAttribute('href');
    $('original').removeAttribute('href');
    $('original').hidden=true;
    $('files')?.removeAttribute('href');
    $('date').value='';
    renderDetections(true);renderProvisional();
    canvas.getContext('2d').clearRect(0,0,canvas.width,canvas.height);
    document.dispatchEvent(new Event('archive-reset'));
  }
  let offlineTimer, waitingForCamera = false;
  function disabledCamera(){
    return $('camera').selectedOptions[0].dataset.enabled==='0';
  }
  function selectedOffline(){
    return disabledCamera() || $('camera').selectedOptions[0].dataset.offline==='1';
  }
  function inactiveLabel(){
    const status = $('camera').selectedOptions[0].dataset.status;
    return {disabled:'camera_disabled', changed:'camera_changed', new:'camera_unconfigured'}[status] || 'Nicht aktiv';
  }
  function waitForCamera(){
    stopLive();
    waitingForCamera=true;
    placeholder(window.akealensT(disabledCamera()?inactiveLabel():'camera_offline'),$('camera-title').textContent);
    $('live-stop').disabled=false;
    message('');
  }
  function updateOutages(ids){
    const choices=Array.from($('camera').options);
    clearTimeout(offlineTimer);
    if(ids)for(const option of choices){
      if(option.dataset.site!==selection().site)continue;
      option.dataset.offline=ids.includes(Number(option.value.split('.').pop()))?'1':'0';
    }
    const names=choices.filter(o=>o.dataset.offline==='1').map(o=>o.textContent);
    $('offline').hidden=!names.length;
    $('offline').textContent=names.length ? window.akealensT('offline')+' ('+names.length+') · '+names.join(', ') : '';
    if(names.length)offlineTimer=setTimeout(()=>updateOutages([]),15000);
    if(mode!=='live'||!liveWanted||document.hidden)return;
    if(selectedOffline()){
      if(liveActive && (disabledCamera() || !['webrtc','hls'].includes(liveTransport)))waitForCamera();
      else if(waitingForCamera && disabledCamera())$('empty-title').textContent=window.akealensT(inactiveLabel());
    }else if(waitingForCamera)startLive(false);
  }
  // A blocked audible autoplay should still leave a usable picture.
  const unmute=$('unmute');
  unmute.addEventListener('click',()=>{
    video.muted=false;
    video.play().catch(()=>message(window.akealensT('Wiedergabe mit der Play-Taste starten.')));
  });
  video.addEventListener('volumechange',()=>{if(!video.muted)unmute.hidden=true;});
  async function playLive(current){
    try{await video.play();}
    catch(err){
      if(!current()||err.name!=='NotAllowedError'||video.muted)throw err;
      video.muted=true;
      unmute.hidden=false;
      await video.play();
    }
  }
  async function startLive(resetDay=true, options={}) {
    pendingDayPlay=false;liveWanted=true;hidePreview();
    if(!options.retry)hlsFailures=0;
    if(mode==='live'&&liveActive&&!resetDay&&!options.force)return;
    // Start with the profile preference, then retain the
    // native playback audio choice when the shared player changes sources.
    const muted=options.muted??video.muted;
    // Invalidate archive callbacks before resetting the shared video element.
    showMode('live');stopLive();stopPlayer();
    $('camera-title').textContent=$('camera').selectedOptions[0].textContent;
    if(!permitted('live'))enterArchive();
    if(resetDay){day='';data=null;renderDetections(true);lastEventSignature='';lastCalendarSignature='';renderProvisional();refresh(true);}
    if(!permitted('live'))return;
    video.muted=muted;video.playbackRate=1;video.preload='none';
    $('time').textContent=window.akealensT('LIVE');$('playing').textContent='';$('ptz-state').textContent='';
    if(selectedOffline())return waitForCamera();
    placeholder(window.akealensT('Livebild wird geladen …'),window.akealensT('Verbindung zur Kamera'));message(window.akealensT('Verbindung wird aufgebaut …'));
    liveActive=true;$('live').setAttribute('aria-pressed','true');$('live-stop').disabled=false;
    const token=++liveRun, ctrl=new AbortController();liveController=ctrl;
    const current=()=>token===liveRun&&mode==='live';
    const quality=$('quality').value;
    const started=performance.now();
    let fallbackReason='',failure=options.hls?'WebRTC':'Retry';
    const access=new AbortController(), cancelAccess=()=>access.abort();
    ctrl.signal.addEventListener('abort',cancelAccess,{once:true});
    const ingressTimer=setTimeout(cancelAccess,9000);
    try{await checkIngress(access.signal);}
    catch(e){
      if(!current())return;
      if(e.auth){liveFailure(token,window.akealensT('Aktualisierung fehlgeschlagen'));return;}
      // A network error cannot authorize a direct offer. HLS has its own
      // authenticated same-origin request and can recover independently.
      failure='HTTP';
      trace('access unavailable');
      fallbackReason=window.akealensT('rtc_reconnecting');
      backoff(e);
    }finally{
      clearTimeout(ingressTimer);
      ctrl.signal.removeEventListener('abort',cancelAccess);
    }
    if(!current())return;
    if(quality!=='hls'&&!options.hls&&!fallbackReason){
      if(remoteAccess&&(document.hidden||performance.now()<retryAt)){
        fallbackReason=window.akealensT(performance.now()<quotaUntil?'turn_quota':'rtc_reconnecting');
      }else{
        try{
          await attemptRTC(current,quality);
          if(!current()||liveTransport==='webrtc')return;
        }catch(e){
          if(!current())return;
          video.srcObject=null;video.pause();
          if(e.auth){liveFailure(token,e.message);return;}
          failure=e.quota?'486':e.status?'HTTP':'WebRTC';
          backoff(e);fallbackReason=failureText(e);
        }
      }
      $('transport').textContent=window.akealensT('HLS · Rückfalloption');
      message(window.akealensT(admin?'WebRTC nicht verfügbar. HLS wird gestartet.':'normal_fallback'));
    }
    if(!current())return;
    if(!video.canPlayType('application/vnd.apple.mpegurl')&&!(window.Hls&&Hls.isSupported())){
      liveFailure(token,window.akealensT('Dieser Browser unterstützt HLS nicht.'));return;
    }
    trace('HLS');
    liveTransport='hls-starting';$('transport').textContent='HLS';$('transport').title=fallbackReason;$('talk').disabled=true;
    turnState([fallbackReason,window.akealensT('turn_hls_no_talk')].filter(Boolean).join(' · '));
    hlsProfile=options.sd?'SD':'';
    const timer=setTimeout(()=>ctrl.abort(),20000);
    try{
      // An idle camera can free a slot without interrupting other viewers.
      let result;
      const endpoint=$('camera').selectedOptions[0].dataset.start;
      for(let i=0;i<4&&current();i++){
        try{result=await livePost(endpoint,options.sd?{profile:'SD'}:{},ctrl.signal);break;}
        catch(e){if(e.status!==409||i===3)throw e;message(window.akealensT('Warte auf Freigabe des vorherigen Live-Streams …'));await delay(2000);}
      }
      if(!current())return;
      hlsProfile=result.profile==='HD'?'HD':'SD';
      hlsRoute=result.route==='emergency'?'emergency':'shared';
      const label=hlsRoute==='emergency'?window.akealensT('live_emergency',{profile:hlsProfile}):
        (quality==='hls'?'HLS · '+hlsProfile:window.akealensT(hlsProfile==='HD'?'HLS · HD (Fallback)':'HLS · SD (Fallback)'))+
          ' · '+window.akealensT('live_shared');
      $('transport').textContent=label;
      trace('hls-source',{ms:Math.round(performance.now()-started)});
      const url=new URL(result.playlist,location.href);
      if(url.origin!==location.origin)throw Error(window.akealensT('Ungültige Stream-Adresse.'));
      let ready=false;
      for(let i=0;i<75&&current();i++){
        const response=await fetch(url,{credentials:'same-origin',cache:'no-store',signal:ctrl.signal});
        if(response.status===200&&!response.redirected){const manifest=await response.text();if(manifest.startsWith('#EXTM3U')&&(manifest.match(/#EXTINF:/g)||[]).length>=2){ready=true;break;}}
        else if(response.status!==202)throw Object.assign(Error(window.akealensT('Kamera liefert keinen Live-Stream.')),
          {status:response.status,auth:response.redirected||[401,403,404].includes(response.status)});
        await delay(400);
      }
      if(!current())return;
      if(!ready)throw Error(window.akealensT('Kein Livebild empfangen. Bitte erneut versuchen.'));
      $('empty').hidden=true;message(window.akealensT('Livebild wird geladen …'));
      // An RTC probe takes over within the same live run. Late HLS callbacks
      // and rejected play() promises must also check transport ownership.
      liveTransport='hls';
      const playingHls=()=>current()&&liveTransport==='hls';
      // Manifest loading can stall before play() and leave the element paused.
      firstPlayTimer=setTimeout(()=>{if(playingHls()&&!document.hidden)retryHls(token,window.akealensT('live_stall'));},12000);
      const play=()=>{
        if(!playingHls())return;
        clearTimeout(firstPlayTimer);
        playLive(playingHls).catch(e=>{
          if(!playingHls())return;
          if(e.name==='NotAllowedError')message(window.akealensT('Wiedergabe mit der Play-Taste starten.'));
          else retryHls(token,window.akealensT('live_stall'));
        });
      };
      watchLive(token,null);
      recordPath($('transport').textContent+(quality==='hls'?'':' · '+failure),Math.round(performance.now()-started));
      if(window.Hls&&Hls.isSupported()){
        const player=new Hls({enableWorker:false,lowLatencyMode:true,liveSyncDurationCount:2,liveMaxLatencyDurationCount:4,liveSyncOnStallIncrease:0.5,maxLiveSyncPlaybackRate:1.25,maxBufferLength:4,maxMaxBufferLength:6,maxBufferSize:2*1024*1024,backBufferLength:3});
        liveHls=player;
        player.on(Hls.Events.ERROR,(_event,d)=>{if(d.fatal&&playingHls()&&liveHls===player)retryHls(token,window.akealensT('Live-Stream unterbrochen: ')+window.akealensT('rtc_reconnecting'),{status:d.response?.code,auth:[401,403].includes(d.response?.code)});});
        player.on(Hls.Events.MEDIA_ATTACHED,()=>{if(playingHls())player.loadSource(url.href);});
        player.on(Hls.Events.MANIFEST_PARSED,play);player.attachMedia(video);
      }else{video.src=url.href;play();}
      if(quality!=='hls'&&current())scheduleRTCRecovery(token);
      if(hlsRoute==='emergency'&&current())scheduleShared(token);
    }catch(e){if(current())retryHls(token,e.name==='AbortError'?window.akealensT('Zeitüberschreitung beim Live-Stream.'):e.message,e);}
    finally{clearTimeout(timer);}
  }
  // Only probe a shared source while the independent emergency picture remains visible.
  // Never run a WebRTC and an HLS recovery probe concurrently.
  function scheduleShared(token){
    clearTimeout(upgradeTimer);
    const current=()=>token===liveRun&&liveWanted&&hlsRoute==='emergency';
    upgradeTimer=setTimeout(async()=>{
      if(!current())return;
      if(document.hidden||attemptController||upgradeController){scheduleShared(token);return;}
      const ctrl=upgradeController=new AbortController();
      const timer=setTimeout(()=>ctrl.abort(),18000);
      let player, test;
      try{
        const endpoint=$('camera').selectedOptions[0].dataset.start;
        const result=await livePost(endpoint,{probe:'shared'},ctrl.signal);
        if(!current()||result.route!=='shared')return;
        const url=new URL(result.playlist,location.href);
        if(url.origin!==location.origin)return;
        for(let i=0;i<28;i++){
          const r=await fetch(url,{signal:ctrl.signal,redirect:'error',cache:'no-store'});
          if(r.ok&&r.status===200&&((await r.text()).match(/#EXTINF:/g)||[]).length>=2)break;
          if(!current()||i===27||![200,202].includes(r.status))return;
          await delay(400);
        }
        if(!current()||ctrl.signal.aborted)return;
        test=document.createElement('video');test.muted=true;test.playsInline=true;
        if(window.Hls&&Hls.isSupported()){
          player=new Hls({enableWorker:false,maxBufferLength:4,backBufferLength:1});
          player.loadSource(url.href);player.attachMedia(test);
        }else test.src=url.href;
        test.play().catch(()=>{});
        await waitUntil(()=>test.readyState>=2 && (test.getVideoPlaybackQuality?.().totalVideoFrames??0)>=3,
          ctrl.signal,6500,'probe');
        if(current()&&!document.hidden)startLive(false,{force:true,hls:true,retry:true,sd:result.profile==='SD'});
      }catch(e){if(current()&&e.auth)liveFailure(token,e.message);}
      finally{
        clearTimeout(timer);player?.destroy();
        if(test){test.pause();test.removeAttribute('src');test.load();}
        if(upgradeController===ctrl)upgradeController=null;
        if(current()){scheduleShared(token);if(!rtcRetryTimer)scheduleRTCRecovery(token);}
      }
    },40000+Math.random()*5000);
  }
  function waitUntil(test, signal, timeout, reason){
    return new Promise((resolve,reject)=>{
      let timer=null, tick=null;
      const done=err=>{clearTimeout(timer);clearInterval(tick);signal.removeEventListener('abort',abort);err?reject(err):resolve();};
      const abort=()=>done(new DOMException('Aborted','AbortError'));
      if(signal.aborted){abort();return;}
      signal.addEventListener('abort',abort,{once:true});
      const check=()=>{try{if(test())done();}catch(e){done(e);}};
      timer=setTimeout(()=>done(Error(reason)),timeout);tick=setInterval(check,100);check();
    });
  }
  async function rtcConfig(signal){
    if(!window.RTCPeerConnection)throw Error(window.akealensT('WebRTC wird vom Browser nicht unterstützt.'));
    const previous=remoteAccess;
    await checkIngress(signal);
    const remote=remoteAccess;
    if(!previous && remote && performance.now()<retryAt)throw Error(window.akealensT('rtc_reconnecting'));
    if(!remote)return {remote,config:{iceServers:[]}};
    const credCtrl=new AbortController(),cancel=()=>credCtrl.abort();
    if(signal.aborted)throw new DOMException('Aborted','AbortError');
    signal.addEventListener('abort',cancel,{once:true});
    const timeout=setTimeout(cancel,10000);
    try{
      const config=await livePost(root.dataset.relayUrl||root.dataset.turnUrl,{},credCtrl.signal);
      if(!config.iceServers?.length)throw Error(window.akealensT('turn_credentials_failed'));
      trace('fresh relay credentials');
      return {remote,config:{iceServers:config.iceServers,iceTransportPolicy:'relay'}};
    }catch(e){
      trace('credentials failed',{status:e.status});
      // The shared-host TURN endpoint rejects a request that now arrives
      // over LAN. Only a fresh authenticated path check can permit direct ICE.
      if(e.status===403&&root.dataset.accessModeUrl&&!credCtrl.signal.aborted){
        try{await checkIngress(credCtrl.signal);}catch{throw e;}
        if(!remoteAccess)return {remote:false,config:{iceServers:[]}};
      }
      if(e.auth||e.status)throw e;
      throw Error(window.akealensT('turn_credentials_failed'));
    }
    finally{clearTimeout(timeout);signal.removeEventListener('abort',cancel);}
  }
  async function rtcSignal(pc,quality,remote,signal,current){
    const scope={quality,talkId:quality==='talk'?micRequest:null};
    monitor.record('offer-start',scope);
    let code=0, quota=false;
    const began=performance.now();
    pc.onicecandidateerror=event=>{
      if(!current()||!remote)return;
      if(Number.isInteger(event.errorCode))code=pc.lastIceCode=event.errorCode;
      if(code===486)pc.quotaReached=quota=true;
    };
    try{
      const offer=await pc.createOffer();
      if(!current()||signal.aborted)return;
      await pc.setLocalDescription(offer);
    }
    catch(e){if(remote)throw Error(window.akealensT('turn_invalid_offer'));throw e;}
    // One SDP, no trickle. Even one TURN URL can leave other interfaces
    // gathering. Allow late candidates briefly once a relay is available.
    let readyAt;
    function ready(){
      if(pc.iceGatheringState==='complete')return true;
      if(!remote||!/^a=candidate:.* typ relay(?: |\r?$)/m.test(pc.localDescription?.sdp||''))return false;
      readyAt??=performance.now()+500;
      return performance.now()>=readyAt;
    }
    try{await waitUntil(ready,signal,remote?27000:6000,
      window.akealensT(remote?'turn_deadline':'ICE-Kandidaten konnten nicht gesammelt werden.'));
    }catch(error){error.quota=quota;throw error;}
    finally{
      pc.onicecandidateerror=null;
      if(remote&&admin&&current()){
        const {relays}=gatheringSnapshot(pc);
        monitor.record('relay-gather',{...scope,relays,code:code||null,ice:pc.iceGatheringState});
        $('turn-state').title='ICE '+pc.iceGatheringState+' · '+Math.round(performance.now()-began)+' ms · relay '+relays+' · '+(quota?486:code||'–');
      }
    }
    if(!current()||signal.aborted)return;
    if(remote&&!/^a=candidate:.* typ relay(?: |\r?$)/m.test(pc.localDescription.sdp))throw Object.assign(Error(window.akealensT(quota?'turn_quota':'turn_no_relay')),{quota});
    trace('gathered',{...scope,ms:Math.round(performance.now()-began),code:code||null});
    const endpoint=$('camera').selectedOptions[0].dataset.webrtc;
    const offerCtrl=new AbortController(),cancel=()=>offerCtrl.abort();
    signal.addEventListener('abort',cancel,{once:true});
    const timeout=setTimeout(cancel,32000);
    let result;
    try{result=await livePost(endpoint,{quality,sdp:pc.localDescription.sdp,...(monitor.enabled()?{diagnostics:'1'}:{})},offerCtrl.signal);}catch(e){if(remote&&!e.auth&&!e.status)throw Error(window.akealensT('turn_signal_failed'));throw e;}finally{clearTimeout(timeout);signal.removeEventListener('abort',cancel);}
    if(!current()||signal.aborted)return;
    trace('answer',{...scope,ms:Math.round(performance.now()-began)});
    try{await pc.setRemoteDescription({type:'answer',sdp:result.sdp});}
    catch(e){if(remote)throw Error(window.akealensT('turn_signal_failed'));throw e;}
  }
  function reconnectAfterLoss(reason){
    if(document.hidden){resumeLive=true;return;}
    const now=performance.now(), repeated=now-lastLoss<15000;
    lastLoss=now;
    if(repeated)backoff({});
    const talking=!!microphone;
    startLive(false,{force:true,muted:video.muted,hls:repeated});
    if(talking)$('talk-state').textContent=window.akealensT(reason);
  }
  function waitRTC(pc,remote,signal){
    return waitUntil(()=>{if(pc.connectionState==='failed'||pc.iceConnectionState==='failed')throw Error(window.akealensT(remote?'turn_connection_failed':'WebRTC-Medienverbindung fehlgeschlagen (Port 8555).'));return pc.connectionState==='connected'||['connected','completed'].includes(pc.iceConnectionState);},signal,remote?20000:10000,window.akealensT(remote?'turn_connection_failed':'Keine WebRTC-Medienverbindung (Port 8555 prüfen).'));
  }
  async function startRTC(current,signal,quality,probe=false){
    const started=performance.now();
    const {remote,config}=await rtcConfig(signal);
    if(!current()||signal.aborted)return;
    if(probe&&!remote)lanProbePending=false;
    let pc;try{pc=new RTCPeerConnection(config);}catch(e){if(remote)throw Error(window.akealensT('turn_credentials_failed'));throw e;}peer=pc;if(!probe)liveTransport='webrtc-connecting';
    const media=new MediaStream();
    pc.oniceconnectionstatechange=()=>{if(current()&&peer===pc)trace('ice',{ice:pc.iceConnectionState});};
    pc.addTransceiver('video',{direction:'recvonly'});
    pc.addTransceiver('audio',{direction:'recvonly'});
    pc.ontrack=e=>{if(!current()||peer!==pc)return;if(!media.getTracks().includes(e.track))media.addTrack(e.track);if(e.track.kind==='video'&&video.srcObject===media)playLive(current).catch(()=>{});};
    if(!probe){
      if(remote)turnState(window.akealensT('Verbindung wird aufgebaut …'));
      video.srcObject=media;
    }
    await rtcSignal(pc,quality,remote,signal,()=>current()&&peer===pc);
    if(!current()||peer!==pc)return;
    // play() can be blocked by iOS. In that case a decoded frame is not required until user presses Play.
    if(!probe)playLive(current).catch(()=>{if(current())message(window.akealensT('Wiedergabe mit der Play-Taste starten.'));});
    await waitRTC(pc,remote,signal);
    await waitUntil(()=>media.getVideoTracks().some(t=>!t.muted&&t.readyState==='live'),signal,10000,window.akealensT('Kein WebRTC-Videobild empfangen.'));
    if(!current()||peer!==pc)return;
    // A connected ICE pair or unmuted track alone does not prove video.
    // Read decoder counters without a second decoder. On browsers with no
    // counters use a muted element for the probe only.
    let initial, advancing=false, checking=false, preview;
    async function progress(){
      if(checking)return;
      checking=true;
      try{
        let decoded;
        try{
          const stats=await pc.getStats();
          decoded=[...stats.values()].find(s=>s.type==='inbound-rtp'&&(s.kind||s.mediaType)==='video')?.framesDecoded;
        }catch{}
        if(!current()||peer!==pc)return;
        if(!Number.isFinite(decoded)){
          if(probe&&!preview){
            preview=document.createElement('video');preview.muted=true;preview.playsInline=true;
            preview.srcObject=media;preview.play().catch(()=>{});
          }
          const target=preview||video;
          if(!probe&&target.paused){advancing=true;return;}
          decoded=target.getVideoPlaybackQuality?.().totalVideoFrames||target.currentTime;
        }
        initial??=decoded;
        advancing=decoded>initial;
      }finally{checking=false;}
    }
    try{
      await waitUntil(()=>{if(!advancing)progress();return advancing;},signal,7500,window.akealensT('live_stall'));
    }finally{if(preview){preview.pause();preview.srcObject=null;}}
    if(!current()||peer!==pc)return;
    trace('advancing',{ms:Math.round(performance.now()-started)});
    if(probe){
      if(document.hidden||microphone||micPending)return;
      unwatch?.();clearTimeout(firstPlayTimer);clearTimeout(upgradeTimer);hlsRoute=hlsProfile='';
      liveTransport='webrtc-switching';
      if(liveHls){const old=liveHls;liveHls=null;old.destroy();}
      video.pause();video.removeAttribute('src');video.load();video.playbackRate=1;
      video.srcObject=media;playLive(current).catch(()=>{});
    }
    if(remote){failures=0;retryAt=0;quotaUntil=0;}else{lanRetryAt=0;lanProbePending=false;}
    liveTransport='webrtc';
    const label=quality==='sd'?'WebRTC · SD':'WebRTC · HD';
    $('transport').textContent=label;
    watchLive(liveRun,pc,watchPath(pc,label,started));
    turnState('');$('talk').disabled=false;
    $('empty').hidden=true;message(window.akealensT('LIVE · WebRTC'));
    pc.oniceconnectionstatechange=pc.onconnectionstatechange=()=>{
      if(!current()||peer!==pc)return;
      trace('peer',{ice:pc.iceConnectionState,state:pc.connectionState});
      clearTimeout(rtcLossTimer);
      if([pc.connectionState,pc.iceConnectionState].some(s=>['failed','disconnected','closed'].includes(s))){
        rtcLossTimer=setTimeout(()=>{if(!current()||peer!==pc||pc.connectionState==='connected'&&!['failed','disconnected'].includes(pc.iceConnectionState))return;reconnectAfterLoss('Mikrofon wegen Verbindungsabbruch beendet.');},3000);
      }
    };
  }
  $('quality').addEventListener('change',()=>{if(!selection().site)localQuality=$('quality').value;if(mode==='live')startLive(false,{force:true,muted:video.muted});});
  async function startTalk(stream,requestId,signal){
    const started=performance.now();
    const current=()=>requestId===micRequest&&mode==='live'&&liveActive&&!document.hidden&&!signal.aborted;
    const {remote,config}=await rtcConfig(signal);
    if(!current())return;
    let pc;try{pc=new RTCPeerConnection(config);}catch(e){if(remote)throw Error(window.akealensT('turn_credentials_failed'));throw e;}talkPeer=pc;
    // go2rtc classifies an audio-only sendonly offer as a producer.
    // A recvonly video m-line selects the consumer path; the Tapo source is audio-only.
    pc.addTransceiver('video',{direction:'recvonly'});
    const audio=pc.addTransceiver(stream.getAudioTracks()[0],{direction:'sendonly',streams:[stream]});
    // Tapo's backchannel is G.711 A-law. Offer only PCMA when supported.
    if(audio.setCodecPreferences&&window.RTCRtpSender){
      const caps=RTCRtpSender.getCapabilities('audio');
      const codecs=caps?.codecs.filter(c=>c.mimeType.toLowerCase()==='audio/pcma')||[];
      if(codecs.length)audio.setCodecPreferences(codecs);
    }
    await rtcSignal(pc,'talk',remote,signal,()=>current()&&talkPeer===pc);
    if(!current()||talkPeer!==pc)return;
    monitor.record('talk-direction',{talkId:requestId,direction:audio.currentDirection});
    if(!['sendonly','sendrecv'].includes(audio.currentDirection))throw Error(window.akealensT('Die Kamera akzeptiert keinen Mikrofonkanal.'));
    await waitRTC(pc,remote,signal);
    if(!current()||talkPeer!==pc)return;
    controlIcon('talk','Mikrofon aktiv · Beenden','mic');$('talk-state').textContent=window.akealensT('Mikrofon aktiv · Zum Beenden erneut tippen.');
    watchPath(pc,'🎙 WebRTC',started,true);
    const lost=()=>{
      if(!current()||talkPeer!==pc)return;
      clearTimeout(talkLossTimer);
      if(['failed','closed'].includes(pc.connectionState)||['failed','closed'].includes(pc.iceConnectionState)){
        stopTalk(window.akealensT('Mikrofon wegen Verbindungsabbruch beendet.'));return;
      }
      if(pc.connectionState==='disconnected'||pc.iceConnectionState==='disconnected'){
        talkLossTimer=setTimeout(()=>{if(current()&&talkPeer===pc&&(pc.connectionState==='disconnected'||pc.iceConnectionState==='disconnected'))stopTalk(window.akealensT('Mikrofon wegen Verbindungsabbruch beendet.'));},3000);
      }
    };
    pc.onconnectionstatechange=lost;pc.oniceconnectionstatechange=lost;lost();
  }
  $('talk').addEventListener('click',async()=>{
    if(mode!=='live'||!liveActive||liveTransport!=='webrtc')return;
    if(microphone||micPending){stopTalk(window.akealensT('Mikrofon beendet.'));return;}
    if(remoteAccess&&performance.now()<quotaUntil){$('talk-state').textContent=window.akealensT('turn_quota');return;}
    if(!navigator.mediaDevices?.getUserMedia){$('talk-state').textContent=window.akealensT('Mikrofonzugriff benötigt HTTPS und einen unterstützten Browser.');return;}
    micPending=true;const requestId=++micRequest;const ctrl=new AbortController();talkController=ctrl;
    monitor.record('mic-request',{talkId:requestId,secure:window.isSecureContext});
    controlIcon('talk','Mikrofon wird verbunden · Abbrechen','mic');$('talk').setAttribute('aria-pressed','true');
    $('talk-state').textContent=window.akealensT('Mikrofonzugriff wird angefordert …');
    let granted=false;
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
      if(requestId!==micRequest||mode!=='live'||!liveActive||document.hidden){stream.getTracks().forEach(t=>t.stop());return;}
      granted=true;microphone=stream;
      stream.getAudioTracks().forEach(t=>t.addEventListener('ended',()=>{if(microphone===stream)stopTalk(window.akealensT('Mikrofonzugriff beendet.'));},{once:true}));
      $('talk-state').textContent=window.akealensT('Gegensprechverbindung wird aufgebaut …');
      monitor.record('mic-granted',{talkId:requestId});
      await boundedPeer(ctrl,32000,()=>startTalk(stream,requestId,ctrl.signal));
    }catch(e){
      if(requestId===micRequest)monitor.record('talk-failed',{talkId:requestId,
        stageCause:!granted?'permission':ctrl.signal.aborted?'timeout':e.auth?'authorization':e.quota?'quota':'connection',
        status:e.status??null,ice:talkPeer?.iceConnectionState,gathering:talkPeer?.iceGatheringState,...gatheringSnapshot(talkPeer)});
      if(requestId===micRequest&&e.quota)backoff(e);
      if(requestId===micRequest)stopTalk(granted?window.akealensT('Gegensprechen fehlgeschlagen: ')+(admin||remoteAccess?e.message:window.akealensT('normal_talk_error')):window.akealensT('Mikrofon nicht verfügbar: ')+e.name);}
    finally{if(requestId===micRequest)micPending=false;}
  });
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden){
      upgradeController?.abort();clearTimeout(rtcRetryTimer);rtcRetryTimer=null;
      if(liveTransport==='hls')attemptController?.abort();
    }else if(resumeLive&&liveWanted&&mode==='live'){
      startLive(false,{force:true,muted:video.muted});
    }else if(!attemptController)scheduleRTCRecovery(liveRun);
    if(document.hidden&&(microphone||micPending))stopTalk(window.akealensT('Mikrofon beim Verlassen der Seite beendet.'));});
  function networkHint(){
    if(!liveWanted||document.hidden)return;
    if(resumeLive&&navigator.onLine!==false){startLive(false,{force:true,retry:true});return;}
    clearTimeout(networkTimer);
    // Hints may only reflect bandwidth changes. Confirm the path with the
    // server, leaving healthy playback and TURN cooldowns alone.
    networkTimer=setTimeout(()=>{if(liveWanted&&!document.hidden)refresh(fetching);},750);
  }
  window.addEventListener('offline',()=>{if(liveWanted&&mode==='live'){stopTalk();resumeLive=true;}});
  window.addEventListener('online',networkHint);
  navigator.connection?.addEventListener?.('change',networkHint);
  $('live').addEventListener('click',()=>{if(mode!=='live'||!liveActive)startLive();});
  $('live-stop').addEventListener('click',()=>{liveWanted=false;stopLive();placeholder(window.akealensT('Livebild beendet'),window.akealensT('Mit LIVE wieder starten.'));message(window.akealensT('Livebild beendet. Die Aufzeichnung läuft weiter.'));});
  video.addEventListener('playing',()=>{if(mode==='live'&&liveActive&&!microphone)message(window.akealensT('LIVE · Kalender oder Zeitachse wählen für Aufzeichnungen.'));});
  video.addEventListener('waiting',()=>{if(mode==='live'&&liveActive&&!microphone)message(window.akealensT('Livebild puffert …'));});
  ptzButtons.forEach(button=>button.addEventListener('click',async()=>{
    if(mode!=='live'||ptzBusy)return;
    ptzBusy=true;ptzButtons.forEach(b=>b.disabled=true);
    const camera=$('camera').value, endpoint=$('camera').selectedOptions[0].dataset.ptz;
    const ctrl=new AbortController(), timer=setTimeout(()=>ctrl.abort(),24000);
    $('ptz-state').textContent=window.akealensT('Kamera wird bewegt …');
    try{await livePost(endpoint,{direction:button.dataset.nvrPtz},ctrl.signal);if(mode==='live'&&$('camera').value===camera)$('ptz-state').textContent=window.akealensT('Bewegung gesendet.');}
    catch(e){if(mode==='live'&&$('camera').value===camera)$('ptz-state').textContent=e.name==='AbortError'?window.akealensT('ONVIF antwortet nicht.'):e.message;}
    finally{clearTimeout(timer);ptzBusy=false;ptzButtons.forEach(b=>b.disabled=false);}
  }));
  window.addEventListener('pagehide',()=>{if(mode==='live')stopLive();});
  window.addEventListener('pageshow',e=>{if(e.persisted&&mode==='live'&&liveWanted&&!liveActive)startLive(false);});
  const time = t => clockFormat ? clockFormat.format(new Date(t * 1000)) : '--:--:--';
  const message = s => { $('message').textContent = s; };
  const clip = (x, a, b) => Math.max(a, Math.min(b, x));
  const durationUnits=['hour','minute','second'].map(unit=>
    new Intl.NumberFormat(window.akealensLocale,{style:'unit',unit,unitDisplay:'short'}));
  function durationText(value) {
    const n=Math.max(0,Math.round(value));
    return [Math.floor(n/3600),Math.floor(n/60)%60,n%60]
      .map((amount,i)=>amount || (!n && i===2) ? durationUnits[i].format(amount) : '')
      .filter(Boolean).join(' ');
  }
  let customSpan=null, manualWindow=false, frameRequest=0;
  const span = () => !data ? 86400 : customSpan!==null ? customSpan : hours === 24 ? data.end - data.start : Math.min(hours * 3600, data.end - data.start);
  const setWindow = t => { if (data) viewStart = clip(t, data.start, data.end - span()); };
  const dateObj = s => new Date(s + 'T12:00:00Z');
  const fmtDate = d => d.toISOString().slice(0,10);
  const localDate = s => dateFormat.format(dateObj(s));
  const getEvent = t => data && (data.events.find(e => e.start <= t && e.end > t) || playableEvents().find(e => e.start >= t));
  function currentEvents() { return data ? data.events : []; }
  let stream=null, groups=new Map();
  const groupKey=e=>e.sequence || e.episode || e.id;
  const openSequence=e=>e.episode && !(e.sequence_closed ?? e.closed);
  function regroup(){
    groups=new Map();
    for(const item of currentEvents()){
      if(item.sequence_duplicate)continue;
      const id=groupKey(item);
      if(!groups.has(id))groups.set(id,[]);
      const parts=groups.get(id);
      item.elapsedBefore=parts.total||0;
      parts.total=item.elapsedBefore+item.duration-(item.sequence_skip||0);
      parts.push(item);
    }
  }
  const members=e=>groups.get(groupKey(e))||[e];
  function episodeTime(e,elapsed){
    const parts=members(e);
    const pos=e.elapsedBefore+elapsed-(e.sequence_skip||0);
    $('playing').textContent=durationText(pos)+' / '+durationText(parts.total);
  }
  const provisionalEvents = () => data?.provisional || [];
  const provisionalAt = t => provisionalEvents().find(e => e.start <= t && e.end > t);
  const provisionalLabels = {recording: 'timeline_provisional_recording', processing: 'timeline_provisional_processing', delayed: 'timeline_provisional_delayed'};
  const provisionalLabel = state => window.akealensT(provisionalLabels[state]);
  let provisionalSignature = '';
  function renderProvisional() {
    const list = $('provisional-events');
    if (!list) return;
    const events = [...new Map(provisionalEvents().filter(e=>!groups.has(groupKey(e)) && !(e.episode && currentEvents().some(p=>p.episode===e.episode))).map(e=>[groupKey(e),e])).values()];
    const signature = JSON.stringify(events.map(e => [e.id, e.start, e.status]));
    if (signature !== provisionalSignature) {
      provisionalSignature = signature;
      list.replaceChildren(...events.map(e => {
        const row = document.createElement('div');
        row.className = 'nvr-provisional-event';
        row.dataset.recordingId = e.id;
        const start = document.createElement('strong');
        start.textContent = time(e.start);
        const label = document.createElement('small');
        label.textContent = provisionalLabel(e.status);
        row.append(start, label);
        return row;
      }));
    }
    list.hidden = !events.length;
    const count = $('count');
    count.textContent = groups.size + events.length;
    count.classList.toggle('nvr-count-provisional', !!events.length);
    if (events.length) count.setAttribute('aria-label', window.akealensT('timeline_provisional') + ' · ' + events.length);
    else count.removeAttribute('aria-label');
    const empty = $('events').querySelector('[data-empty-events]');
    if (empty) empty.hidden = !!events.length;
  }

  function playableEvents() { return currentEvents().filter(e=>!e.sequence_duplicate&&!e.deleted&&!failedClips.has(e.url)); }
  const actionDialog=$('recording-dialog');
  let actionBusy=false, actionItem=null;
  function recordingMethods(item) {
    if(!permitted('archive'))return [];
    if(item.deleted)return admin&&!selection().site?['restore','purge']:[];
    const grants=selection().grants?.split(' ') || [];
    return ['delete','purge'].filter(action=>grants.includes(action));
  }
  function actionable(item) {
    return !!(item?.action_url && (!item.episode || item.closed) && item.identity && recordingMethods(item).length);
  }
  function updateRecordingActions(item) {
    $('recording-trash').hidden=mode!=='archive'||!actionable(item);
    $('recording-trash').disabled=actionBusy;
    const label=window.akealensT(admin||selection().site?'recording_actions':'recording_user_delete');
    $('recording-trash').title=label;
    $('recording-trash').setAttribute('aria-label',label);
    if(actionDialog.open && actionItem?.player &&
       (!item || item.identity!==actionItem.recording.identity || item.url!==actionItem.recording.url ||
        !!item.deleted!==!!actionItem.recording.deleted)) actionDialog.close();
  }
  async function openRecordingActions(item, player=false) {
    if(actionBusy||!actionable(item)||actionDialog.open)return;
    const methods=recordingMethods(item);
    actionItem={recording:item,player,methods,remote:!!selection().site};
    if(player)video.pause();
    const choice=methods.length>1;
    $('recording-dialog-title').textContent=window.akealensT(choice?'recording_actions':
      actionItem.remote?'recording_delete':'recording_user_delete');
    $('recording-dialog-note').textContent=window.akealensT(actionItem.remote?'remote_hide':
      choice?(item.deleted?'recording_confirm_restore':'recording_confirm_delete'):'recording_user_confirm');
    $('recording-delete').textContent=window.akealensT(choice||actionItem.remote?'recording_delete':'recording_user_delete');
    $('recording-delete').hidden=!methods.includes('delete');
    if(admin)$('recording-restore').hidden=!methods.includes('restore');
    $('recording-purge').hidden=!methods.includes('purge');
    $('recording-purge-confirm').hidden=true;
    const review=actionItem;
    const buttons=['delete','restore','purge','purge-confirm'].map(key=>$('recording-'+key)).filter(Boolean);
    buttons.forEach(button=>button.disabled=true);
    if(!choice && methods.includes('purge'))confirmPurge();
    const scope=$('recording-scope');
    scope.textContent='…';
    actionDialog.showModal();
    $('recording-cancel').focus();
    try {
      const response=await fetch(item.action_url,{method:'POST',cache:'no-store',
        headers:{'Content-Type':'application/json','X-CSRF-Token':root.dataset.csrf},
        body:JSON.stringify({action:'scope',identity:item.identity,episode:item.episode})});
      if(!response.ok || response.redirected)throw Error();
      const details=await response.json();
      if(!details.token || !Array.isArray(details.actions) || details.actions.length!==methods.length ||
         !methods.every(method=>details.actions.includes(method)))throw Error();
      if(actionItem!==review || !actionDialog.open)return;
      review.token=details.token;
      const range=details.start?(details.approximate?'≈ ':'')+details.start+' – '+details.end:
        details.title+' · '+window.akealensT('integrity_unknown');
      review.camera=details.camera;
      scope.textContent=details.camera+' · '+range+' · × '+details.count+
        (review.remote && details.timezone?' · '+details.timezone:'');
      buttons.forEach(button=>button.disabled=false);
    } catch {
      if(actionItem===review)scope.textContent=window.akealensT('recording_action_failed');
    }
  }
  function confirmPurge() {
    if(!actionItem?.methods.includes('purge'))return;
    $('recording-dialog-title').textContent=window.akealensT('recording_purge');
    $('recording-dialog-note').textContent=window.akealensT('recording_confirm_purge');
    $('recording-delete').hidden=true;
    if(admin)$('recording-restore').hidden=true;
    $('recording-purge').hidden=true;
    $('recording-purge-confirm').hidden=false;
    $('recording-cancel').focus();
  }
  async function mutateRecording(action) {
    const item=actionItem?.recording;
    if(actionBusy||!actionItem?.token||!actionable(item)||!actionDialog.open)return;
    const {token,remote,camera}=actionItem;
    if(!actionItem.methods.includes(action) || !recordingMethods(item).includes(action))return;
    if(action==='purge'&&$('recording-purge-confirm').hidden)return;
    if(action==='restore'&&(!admin||!item.deleted))return;
    if(action==='delete'&&item.deleted)return;
    actionBusy=true;actionDialog.close();
    updateRecordingActions(selected||unplacedSelected);
    try {
      const result=await window.recordingOutcome(check=>fetch(item.action_url,{method:'POST',credentials:'same-origin',cache:'no-store',
        headers:{'Content-Type':'application/json','X-CSRF-Token':root.dataset.csrf},
        body:JSON.stringify({action,identity:item.identity,episode:item.episode,scope_token:token,confirm:true,
          permanent:action==='purge',status:check})}),remote);
      if(result.ok!==true) {
        await refresh(true);
        const outcome=window.recordingTotals(result);
        message(remote?camera+' · '+(outcome||window.akealensT('recording_action_failed')):window.akealensT('recording_action_failed'));
        return;
      }
      if(selected?.url===item.url||video.getAttribute('src')===item.url)stopPlayer();
      document.dispatchEvent(new Event('akealens-recording-changed'));
      await refresh(true);
      message((remote?camera+' · ':'')+window.akealensT(admin||remote?'recording_action_ok':'recording_user_deleted'));
    } catch(_){await refresh(true);message(window.akealensT('recording_action_failed'));}
    finally{actionBusy=false;updateRecordingActions(selected||unplacedSelected);}
  }
  actionDialog.addEventListener('close',()=>{if(!actionDialog.open)actionItem=null;});
  $('recording-trash').addEventListener('click',()=>openRecordingActions(selected||unplacedSelected,true));
  $('recording-delete').addEventListener('click',()=>mutateRecording('delete'));
  $('recording-restore')?.addEventListener('click',()=>mutateRecording('restore'));
  $('recording-purge')?.addEventListener('click',confirmPurge);
  $('recording-purge-confirm')?.addEventListener('click',()=>mutateRecording('purge'));
  $('recording-cancel').addEventListener('click',()=>actionDialog.close());
  function draw() {
    if (!data) return;
    const width = canvas.clientWidth;
    if (!width) return;
    const dpr = Math.min(3, window.devicePixelRatio || 1), height = 92;
    const W = Math.round(width * dpr), H = Math.round(height * dpr);
    if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
    const ctx = canvas.getContext('2d'); ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,width,height);
    const css = getComputedStyle(canvas), color = n => css.getPropertyValue(n).trim();
    const pad = 8, track = width - 16, end = viewStart + span();
    if (track <= 0) return;
    const x = t => pad + (t - viewStart) / span() * track;
    ctx.fillStyle = color('--nvr-track'); ctx.fillRect(pad,32,track,28);
    const tickCount = Math.max(2,Math.min(10,Math.floor(track/(span()<900?95:75))));
    ctx.font = '11px system-ui'; ctx.fillStyle = color('--nvr-tick'); ctx.strokeStyle = color('--nvr-tick'); ctx.lineWidth = .6;
    for(let i=0;i<=tickCount;i++) {
      const t = viewStart + span()*i/tickCount, px = x(t);
      ctx.beginPath();ctx.moveTo(px,25);ctx.lineTo(px,65);ctx.stroke();
      ctx.textAlign = i===0?'left':i===tickCount?'right':'center';
      const label = customSpan===null && hours===24 && i===tickCount && data.end-data.start===86400 ? '24:00' : span()<900?time(t):time(t).slice(0,5);
      ctx.fillText(label, px, 17);
    }
    // Batch only the paint geometry. A fractional shared edge painted twice
    // blends the track into the recording, even when there is no time gap.
    let run=null;
    function paint({e,left,right}) {
      const w=right-left;
      ctx.fillStyle=color(e.deleted?'--nvr-deleted':e.continuous?'--nvr-continuous':'--nvr-record');ctx.globalAlpha=e.approx?.64:1;ctx.fillRect(left,32,w,28);ctx.globalAlpha=1;
      if (e.approx && w>5) {ctx.save();ctx.beginPath();ctx.rect(left,32,w,28);ctx.clip();ctx.strokeStyle='#ffffff55';for(let j=left-28;j<left+w;j+=6){ctx.beginPath();ctx.moveTo(j,60);ctx.lineTo(j+28,32);ctx.stroke();}ctx.restore();}
    }
    for(const e of currentEvents()) {
      if(e.end<=viewStart || e.start>=end)continue;
      const left=x(Math.max(viewStart,e.start)), edge=x(Math.min(end,e.end));
      const right=Math.min(x(Math.min(end,data.now)),track+pad,e.continuous?edge:Math.max(left+2,edge));
      if(right<=left)continue;
      const prev=run?.e;
      const gap=run ? (left-run.edge)*dpr : Infinity;
      if(prev && gap<=0 && prev.continuous===e.continuous && prev.sequence && prev.sequence===e.sequence && !prev.gapped && !e.gapped){
        run.right=Math.max(run.right,right);
        run.edge=edge;
        run.e=e;
      } else if(prev && prev.url && prev.url===e.url && prev.identity===e.identity &&
         prev.recording_id===e.recording_id && prev.approx===e.approx &&
         !prev.deleted && !e.deleted && !prev.interrupted && !e.interrupted &&
         !prev.outage && !e.outage && !e.continuous && gap>=0 && gap<Math.min(dpr,2)) {
        run.right=Math.max(run.right,right);
        run.edge=edge;
      } else {
        if(run)paint(run);
        run={e,left,right,edge};
      }
    }
    if(run)paint(run);
    // Group subpixel detections into separated ticks. Keep the middle of
    // the recording bar clear, including at overlapping detections.
    for(const kind of ['motion','person']){
      ctx.fillStyle=color('--nvr-'+kind);
      let lastTick=-Infinity;
      for(const [a,b,k] of data.visibleDetections || []){
        if(k!==kind || b<=viewStart || a>=end)continue;
        const left=x(Math.max(a,viewStart));
        const right=x(Math.min(b,data.now,end));
        const y=kind==='person'?54:32;
        if(right-left>=1)ctx.fillRect(left,y,right-left,6);
        else if(right>left && left-lastTick>=4){
          ctx.fillRect(Math.floor(left),y,1.5,6);
          lastTick=left;
        }
      }
    }
    ctx.save();
    ctx.strokeStyle = color('--accent');
    ctx.lineWidth = 1.5;
    ctx.setLineDash([4, 3]);
    for (const e of provisionalEvents()) {
      const left = x(Math.max(viewStart, e.start));
      const right = x(Math.min(end, data.now, e.end));
      if (right - left >= 2) ctx.strokeRect(left, 34, right - left, 24);
      else if (right > left) {
        ctx.beginPath();
        ctx.moveTo(right, 34);
        ctx.lineTo(right, 58);
        ctx.stroke();
      }
    }
    ctx.restore();
    if(cursor >= viewStart && cursor <= end){const px=x(cursor);ctx.strokeStyle=color('--nvr-marker');ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(px,24);ctx.lineTo(px,72);ctx.stroke();ctx.fillStyle=color('--nvr-marker');ctx.beginPath();ctx.moveTo(px-5,72);ctx.lineTo(px+5,72);ctx.lineTo(px,79);ctx.fill();}
    if(data.day===data.today && data.now>=viewStart && data.now<=end){ctx.fillStyle='#20a878';ctx.fillRect(x(data.now),26,2,5);}
    seek.max=Math.max(1,Math.floor(span()-1));seek.value=Math.round(clip(cursor-viewStart,0,Number(seek.max)));
    seek.setAttribute('aria-valuetext',time(viewStart+Number(seek.value)));
    $('pan-left').disabled=viewStart<=data.start;$('pan-right').disabled=viewStart+span()>=data.end-.01;
  }
  function updateNav() {
    const events=playableEvents(), idx=selected ? events.findIndex(e=>e.id===selected.id) : -1;
    $('prev').disabled=!events.length || (selected && idx===0);
    $('next').disabled=!events.length || (selected && !events.some(e=>e.start>=selected.end || e.end>selected.end+.1));
    for (const b of $('events').querySelectorAll('button')) b.classList.toggle('selected', !!selected && b.dataset.eventId===groupKey(selected));
  }
  function setCursor(t, follow=false) {
    cursor=t;$('time').textContent=time(t);
    if(follow && !manualWindow && data && (t<viewStart || t>viewStart+span()))setWindow(t-span()/2);
    draw();
  }
  let stopArchive;
  function stopPlayer() {
    stopArchive?.();stopArchive=null;$('original').hidden=true;
    stream?.stop();stream=null;
    playToken++;playbackPending=false;dragging=false;selected=null;unplacedSelected=null;video.pause();video.removeAttribute('src');video.load();$('empty').hidden=false;
    $('download').hidden=true;$('playing').textContent='';updateRecordingActions(null);updateNav();
  }
  function setDownload(e){
    const link=$('download'), original=$('original'), mov=e.url.endsWith('.mov');
    original.hidden=true;
    original.removeAttribute('href');
    link.onclick=null;
    if(link.dataset.restricted==='1'){link.hidden=true;link.removeAttribute('href');return;}
    link.href=mov?e.url+'?compatible=1&download=1':e.url+'?download=1';
    link.hidden=false;
    link.removeAttribute('aria-disabled');
    link.removeAttribute('tabindex');
    link.title=window.akealensT(mov?'MP4 herunterladen':'Download');
    link.setAttribute('aria-label',link.title);
    const parts=members(e);
    if(parts.length>1 && parts.some(p=>p.episode!==e.episode)){
      link.title+=' · '+time(parts[0].start)+' – '+time(parts.at(-1).end);
      link.setAttribute('aria-label',link.title);
    }
    if(!e.deleted && openSequence(e)){
      link.removeAttribute('href');
      link.setAttribute('aria-disabled','true');
      link.tabIndex=0;
      link.onclick=()=>message(window.akealensT('sequence_pending'));
      link.title=window.akealensT('sequence_pending');
      link.setAttribute('aria-label',link.title);
      return;
    }
    if(mov){
      original.href=e.url+'?download=1';
      original.hidden=false;
    }
    const multipart=e.sequence_size>1 || parts.length>1 || (!e.split_episode && (e.part!==0 || !e.final));
    if(e.episode && multipart){
      link.hidden=e.deleted || !e.closed || !$('export') || Boolean($('export').closest('.nvr-export')?.hidden);
      link.href='#nvr-export-status';
      link.onclick=ev=>{
        ev.preventDefault();
        const scope=e.split_episode || e.sequence_size>parts.length || parts.some(p=>p.episode!==e.episode)
          ? {sequence:e.sequence_token,day:data.day} : {episode:e.episode};
        document.dispatchEvent(new CustomEvent('episode-export',{detail:scope}));
        $('export-status').scrollIntoView({block:'nearest'});
      };
    }
  }
  // Segment anchors live on the wall clock. The video element runs on the
  // concatenated media clock, which excludes absent source files.
  function positionAt(e,t) {
    if(!e.mapping)return e.offset+(t-e.start);
    for(const [at,len,pos] of e.mapping)if(t<at+len)return pos+Math.max(0,t-at);
    return e.offset+e.duration;
  }
  function wallAt(e,elapsed) {
    if(!e.mapping)return e.start+elapsed;
    const t=e.offset+elapsed;
    for(const [at,len,pos] of e.mapping)if(t<pos+len)return at+Math.max(0,t-pos);
    return e.end;
  }
  function triggerText(event) {
    const triggers = event?.triggers;
    if (!Array.isArray(triggers)) return '';
    return triggers.slice(0, 16).filter(item => Array.isArray(item) && Number.isFinite(item[0]) && typeof item[1] === 'string')
      .map(([at, label]) => ' \u00b7 ' + time(at) + ' ' + label.slice(0, 64)).join('');
  }
  function playEvent(e, t, native=false) {
    stopArchive?.();stopArchive=null;
    stream?.stop();stream=null;
    if(!e) return;
    enterArchive();
    autoNext=!e.deleted;
    const desired=Math.max(e.start,Math.min(t,e.end-.05)), pos=positionAt(e,desired);
    const token=++playToken;selected=e;unplacedSelected=null;playbackPending=true;updateRecordingActions(e);
    $('empty').hidden=true;setDownload(e);
    $('playing').textContent=`${time(e.start)} – ${time(e.end)}${e.deleted?' · '+window.akealensT('recording_deleted'):''}${e.approx?window.akealensT(' · Zeit geschätzt'):''}`;
    $('playing').textContent += triggerText(e);
    manualWindow=false;setCursor(desired,true);updateNav();
    const startPlayback=(resume)=>{
      if(token!==playToken)return;
      try{video.currentTime=Math.min(Number.isFinite(resume)?resume:pos,Math.max(0,video.duration-.05));video.playbackRate=Number($('speed').value);}catch(_){message(window.akealensT('Die gewählte Wiedergabegeschwindigkeit wird vom Browser nicht unterstützt.'));}
      playbackPending=false;
      video.play().catch(()=>{if(token===playToken&&mode==='archive')message(window.akealensT('Wiedergabe mit der Play-Taste starten.'));});
    };
    if(e.episode){
      if(!native && !e.deleted && (openSequence(e) || members(e).length>1) && e.offset<.001 && !e.gapped && !e.interrupted){
        video.pause();
        stream=window.episodeStream?.(video,e,()=>members(e),part=>{
          selected=members(part).find(p=>p.id===part.id && p.identity===part.identity) || part;
          setDownload(selected);updateRecordingActions(selected);updateNav();
        },part=>playEvent(part,Math.max(part.start,cursor),true),
          current=>provisionalEvents().some(p=>p.episode===current.episode && p.status!=='delayed'),pos);
        if(stream){
          video.addEventListener('loadedmetadata',startPlayback,{once:true});
          message(window.akealensT('Archivwiedergabe · Leere Zeitabschnitte werden automatisch übersprungen.'));
          return;
        }
      }
    }
    stopArchive=window.archiveSource(video,e.url,startPlayback);
    message(window.akealensT(e.episode && (!e.final || native) ? 'episode_fallback' : 'Archivwiedergabe · Leere Zeitabschnitte werden automatisch übersprungen.'));
  }
  function jump(t) {
    if(!data)return;
    t=clip(t,data.start,data.end-.01);
    const e=getEvent(t);
    const provisional = provisionalAt(t);
    if (provisional && (!e || e.start > t)) {
      message(provisionalLabel(provisional.status));
      return;
    }
    enterArchive();
    if(!e){stopPlayer();placeholder(window.akealensT('Keine Aufnahme'),window.akealensT('Wähle einen anderen Zeitpunkt.'));setCursor(t);message(window.akealensT('Nach diesem Zeitpunkt gibt es keine weitere Aufnahme an diesem Tag.'));return;}
    playEvent(e,Math.max(t,e.start));
    if(t<e.start && !members(e).some(p=>p.end<=t))message(window.akealensT("jump_gap", {time:time(t),next:time(e.start)}));
  }
  function advanceArchive() {
    // File playback cannot append an open MOV through MediaSource. Let the
    // ordinary timeline refresh reveal its successor without polling the API.
    const token=playToken, since=performance.now();
    function advance(){
      if(token!==playToken || !selected || !autoNext || playbackPending || !video.ended)return;
      const elapsed=performance.now()-since;
      const growing=provisionalEvents().some(p=>p.episode===selected.episode && p.status!=='delayed');
      if(selected.url.endsWith('.mov') && !selected.final && !selected.interrupted && openSequence(selected)
         && members(selected).at(-1)?.id===selected.id && elapsed<1830000 && (elapsed<12000 || growing)){
        setTimeout(advance,500);
        return;
      }
      next();
    }
    advance();
  }
  function next() {
    if(!data)return;
    if(!selected){jump(cursor);return;}
    // Skip repeated pre-roll in overlapping clips, including adjacent segments of merged files.
    const parts=members(selected), index=parts.findIndex(p=>p.id===selected.id);
    const successor=index>=0 && parts[index+1];
    if(successor && !successor.deleted && !failedClips.has(successor.url) && !selected.gapped){playEvent(successor,successor.sequence_start??Math.max(successor.start,selected.end));return;}
    const t=selected.end, e=playableEvents().find(x=>x.id!==selected.id && x.end>t+.1);
    if(e){playEvent(e,Math.max(e.start,t));return;}
    video.pause();autoNext=false;setCursor(Math.min(t,data.end),true);message(window.akealensT('Letzte Aufnahme des ausgewählten Tages erreicht.'));
  }
  function previous(){const events=playableEvents();if(!events.length)return;const idx=selected?events.findIndex(e=>e.id===selected.id):-1;const e=idx>0?events[idx-1]:idx===0?null:events.filter(e=>e.start<cursor).pop()||events[0];if(e)playEvent(e,Math.max(e.sequence_start??e.start,data.start));}
  const detectionLabels={motion:'timeline_motion',person:'timeline_person'};
  let detectionPage=0;
  function renderDetections(reset=false){
    if(reset)detectionPage=0;
    const events=currentEvents(), continuous=events.some(e=>e.continuous);
    document.getElementById('timeline-app').classList.toggle('has-continuous',continuous);
    for(const el of document.querySelectorAll('[data-continuous-legend]'))el.hidden=!continuous;
    canvas.setAttribute('aria-label',window.akealensT(continuous?'Zeitachse':'Zeitachse: rote Bereiche sind Aufnahmen'));
    $('standard-legend').hidden=continuous && !events.some(e=>!e.continuous);
    const rows=data?.detections || [];
    $('detections').hidden=!rows.length;
    $('detection-link').hidden=!rows.length;
    $('detection-link-count').textContent=rows.length;
    const enabled=new Set(['motion','person'].filter(k=>$('show-'+k).checked));
    const filtered=rows.filter(row=>enabled.has(row[2]));
    if(data)data.visibleDetections=filtered;
    const size=50, count=filtered.length;
    detectionPage=Math.min(detectionPage,Math.max(0,Math.ceil(count/size)-1));
    $('detection-count').textContent=count;
    $('detection-pages').hidden=count<=size;
    $('earlier').disabled=detectionPage===0;
    $('later').disabled=(detectionPage+1)*size>=count;
    const list=$('detection-list'), frag=document.createDocumentFragment();
    const stop=count-size*detectionPage;
    for(const [a,b,kind] of filtered.slice(Math.max(0,stop-size),stop).reverse()){
      const button=document.createElement('button');
      button.type='button';button.className=kind;
      const label=document.createElement('strong'), detail=document.createElement('small');
      label.textContent=time(a);
      detail.textContent=window.akealensT(detectionLabels[kind])+' · '+durationText(b-a);
      button.append(label,detail);
      button.addEventListener('click',()=>jump(a));
      frag.append(button);
    }
    list.replaceChildren(frag);
    if(reset)list.scrollTop=0;
  }
  $('detection-link').addEventListener('click',()=>{
    const panel=$('detections');
    panel.open=true;
    panel.querySelector('summary').focus({preventScroll:true});
    panel.scrollIntoView({block:'start'});
  });
  for(const kind of ['motion','person']){
    $('show-'+kind).addEventListener('change',()=>{renderDetections(true);draw();});
  }
  for(const [id,step] of [['earlier',-1],['later',1]]){
    $(id).addEventListener('click',()=>{detectionPage+=step;renderDetections();$('detection-list').scrollTop=0;});
  }
  function renderEvents() {
    const events=currentEvents(), signature=JSON.stringify(events.map(e=>[e.id,e.start,e.end,e.approx,e.deleted,e.identity,e.closed,e.sequence_token]));
    $('count').textContent=groups.size;
    // Union of recorded intervals, rather than summing overlapping pre-roll.
    let sum=0,last=data.start;for(const e of events){const a=Math.max(data.start,e.start,last),b=Math.min(data.end,e.end);if(b>a)sum+=b-a;last=Math.max(last,b);}
    const plural=new Intl.PluralRules(window.akealensLocale).select(groups.size);
    const key=plural==='one'?'period_one':plural==='few'?'period_few':'summary_events';
    $('summary').textContent=window.akealensT(key,{duration:durationText(sum),count:groups.size});
    if(signature!==lastEventSignature){
      lastEventSignature=signature;
      const list=$('events'), focused=list.contains(document.activeElement) ? document.activeElement.dataset.eventId : null;
      const scroll=list.scrollTop, frag=document.createDocumentFragment();
      for(const parts of [...groups.values()].reverse()){
        const e=parts[0];
        const b=document.createElement('button');b.type='button';b.dataset.eventId=groupKey(e);b.classList.toggle('recording-deleted',!!e.deleted);
        const label=document.createElement('strong');label.textContent=time(Math.max(e.start,data.start))+(e.approx?' ≈':'');
        const length=document.createElement('small');length.textContent=durationText(parts.total)+(openSequence(e)?' · '+provisionalLabel(provisionalEvents().find(p=>p.episode===e.episode)?.status||'processing'):'')+(e.deleted?' · '+window.akealensT('recording_deleted'):'');b.append(label,length);b.addEventListener('click',()=>{const current=currentEvents().find(x=>x.id===e.id);if(current)playEvent(current,Math.max(current.start,data.start));});frag.append(b);
      }
      if(!events.length){const p=document.createElement('p');p.className='nvr-hint';p.dataset.emptyEvents='';p.textContent=window.akealensT('Keine zeitlich zugeordneten Aufnahmen.');frag.append(p);}
      list.replaceChildren(frag);
      list.scrollTop=scroll;
      if(focused) list.querySelector(`[data-event-id="${CSS.escape(focused)}"]`)?.focus({preventScroll:true});
    }
    updateNav();
    $('index-status').textContent=data.indexing ? window.akealensT("indexing_count", {count:data.indexing}) : data.errors ? window.akealensT("index_errors", {count:data.errors}) : '';
    const unplaced=$('unplaced');unplaced.replaceChildren();$('legacy').hidden=!data.unplaced.length;
    for(const item of data.unplaced){
      const row=document.createElement('div');row.className='nvr-unplaced-row';
      const title=document.createElement('div');title.textContent=item.title;
      const reason=document.createElement('small');reason.textContent=window.akealensT(item.reason)+(item.deleted?' · '+window.akealensT('recording_deleted'):'');
      row.append(title,reason);
      const tools=document.createElement('div');tools.className='nvr-recording-actions';
      function button(label,handler){const b=document.createElement('button');b.className='btn btn-neutral btn-sm';b.type='button';b.textContent=window.akealensT(label);b.addEventListener('click',handler);tools.append(b);}
      if(!item.invalid)button('Datei abspielen',()=>{enterArchive();stopPlayer();unplacedSelected=item;updateRecordingActions(item);autoNext=false;$('empty').hidden=true;setDownload(item);$('playing').textContent=item.title;message(window.akealensT('Datei ohne verlässliche Zeitzuordnung.'));stopArchive=window.archiveSource(video,item.url,offset=>{if(offset)video.currentTime=offset;video.play().catch(()=>message(window.akealensT('Wiedergabe mit der Play-Taste starten.')));});});
      if(actionable(item)){
        const b=document.createElement('button'), glyph=document.createElement('span');
        b.type='button';b.className='nvr-icon';b.title=window.akealensT(admin||selection().site?'recording_actions':'recording_user_delete');
        b.setAttribute('aria-label',b.title);b.setAttribute('aria-haspopup','dialog');b.setAttribute('aria-controls',actionDialog.id);
        glyph.className='mi';glyph.setAttribute('aria-hidden','true');glyph.textContent='delete_outline';
        b.append(glyph);b.addEventListener('click',()=>openRecordingActions(item));tools.append(b);
      }
      row.append(tools);unplaced.append(row);
    }
  }
  function renderCalendar(force=false) {
    if(!data || !month)return;
    const sig=month.toISOString()+data.day+data.today+data.days.join(',');if(!force&&sig===lastCalendarSignature)return;lastCalendarSignature=sig;
    const year=month.getUTCFullYear(), m=month.getUTCMonth();$('month-title').textContent=new Intl.DateTimeFormat(window.akealensLocale,{month:'long',year:'numeric',timeZone:'UTC',calendar:'gregory'}).format(month);
    const frag=document.createDocumentFragment();for(const name of [window.akealensT('Mo'),window.akealensT('Di'),window.akealensT('Mi'),window.akealensT('Do'),window.akealensT('Fr'),window.akealensT('Sa'),window.akealensT('So')]){const e=document.createElement('span');e.className='weekday';e.textContent=name;frag.append(e);}
    const start=new Date(Date.UTC(year,m,1,12)), shift=(start.getUTCDay()+6)%7;
    for(let i=0;i<shift;i++)frag.append(document.createElement('span'));
    const count=new Date(Date.UTC(year,m+1,0)).getUTCDate(), days=new Set(data.days);
    for(let n=1;n<=count;n++){const ds=fmtDate(new Date(Date.UTC(year,m,n,12))), b=document.createElement('button');b.type='button';b.textContent=n;b.classList.toggle('has-video',days.has(ds));b.classList.toggle('today',ds===data.today);b.classList.toggle('selected',ds===data.day);b.setAttribute('aria-label',localDate(ds)+(days.has(ds)?window.akealensT(', Aufzeichnungen vorhanden'):''));if(ds===data.day)b.setAttribute('aria-current','date');b.addEventListener('click',()=>changeDay(ds));frag.append(b);}
    $('calendar').replaceChildren(frag);
  }
  function renderCameraStatus() {
    $('camera-title').textContent=data.camera.name;const online=data.camera.status==='online'&&data.camera.enabled;$('camera-status').textContent=online?window.akealensT('Online'):data.camera.enabled?window.akealensT(data.camera.status):window.akealensT(inactiveLabel());$('camera-status').classList.toggle('online',online);
    const recorder = data.camera.recorder;
    const badge = $('recorder-status');
    if (badge) {
      const recent = recorder?.state === 'recording' && recorder.age !== null && recorder.age < 90;
      badge.hidden = !data.camera.enabled || recent || !permitted('archive');
      badge.textContent = recorder?.state === 'disk_low' ? window.akealensT('recorder_disk_low')
        : window.akealensT('recorder_waiting');

    }
    const archive = $('archive-status');
    if (archive) {
      archive.hidden = !data.camera.enabled || data.camera.archive_state !== 'error';
      archive.textContent = window.akealensT('archive_write_error');
    }
    if ($('motion-state')) $('motion-state').hidden=data.camera.motion_state!=='active';
  }
  function fileLink(){
    const link=$('files');
    if(!link)return;
    link.hidden=!data||!permitted('archive')||!!selection().site&&selection().files!=='1';
    if(link.hidden)link.removeAttribute('href');
    else link.href='/?'+new URLSearchParams({view:'list',camera:$('camera').value,day:data.day});
  }
  $('camera').addEventListener('archive-rights',()=>{
    if(actionDialog.open)actionDialog.close();
    updateRecordingActions(selected||unplacedSelected);
    fileLink();
    if(data){
      renderEvents();
      // The old payload omitted action URLs when neither method was granted.
      if(recordingMethods({}).length)refresh(true);
    }
  });
  function render(newDay) {
    renderCameraStatus();
    if(selected){
      const current=currentEvents().find(e=>e.id===selected.id&&e.identity===selected.identity);
      if(!current)stopPlayer();
      else{selected=current;setDownload(current);if(current.deleted)autoNext=false;updateRecordingActions(selected);}
    }
    if(unplacedSelected){
      const current=data.unplaced.find(e=>e.url===unplacedSelected.url&&e.identity===unplacedSelected.identity);
      if(!current)stopPlayer();
      else{unplacedSelected=current;updateRecordingActions(current);}
    }
    if(actionDialog.open && actionItem){
      const item=actionItem.recording;
      const current=[...currentEvents(),...data.unplaced].find(e=>e.url===item.url&&e.identity===item.identity);
      if(!current||!!current.deleted!==!!item.deleted)actionDialog.close();
    }
    fileLink();
    $('date-title').textContent=localDate(data.day)+(selection().site?' · '+data.timezone:'');$('date').value=data.day;
    if(newDay){customSpan=null;manualWindow=false;cancelGesture();month=dateObj(data.day.slice(0,7)+'-01');cursor=data.events.length?Math.max(data.start,data.events[0].start):data.day===data.today?clip(data.now,data.start,data.end):data.start;hours=Number(document.getElementById('timeline-app').dataset.zoom)||24;setWindow(cursor-span()/2);$('time').textContent=mode==='live'?window.akealensT('LIVE'):time(cursor);setZoomButtons();if(mode==='archive')message(data.events.length?window.akealensT('Klicke auf die Zeitachse oder ein Ereignis.'):data.indexing?window.akealensT('Aufnahmen werden indiziert.'):window.akealensT('Noch keine Aufnahmen an diesem Tag.'));}
    else if(mode==='archive' && !selected && video.getAttribute('src')===null && data.events.length && $('message').textContent===window.akealensT('Aufnahmen werden indiziert.'))message(window.akealensT('Klicke auf die Zeitachse oder ein Ereignis.'));
    if(mode==='live'&&!dragging){cursor=clip(data.now,data.start,data.end);syncClock();}
    if(newDay)document.dispatchEvent(new CustomEvent('archive-day',{detail:data}));
    renderEvents();renderProvisional();renderCalendar();draw();
    if(mode==='archive'&&pendingDayPlay){
      if(playableEvents().length){pendingDayPlay=false;const first=playableEvents()[0];playEvent(first,Math.max(data.start,first.start));}
      else if(!data.indexing){pendingDayPlay=false;placeholder(window.akealensT('Keine Aufnahmen'),window.akealensT('An diesem Tag gibt es keine zeitlich zugeordneten Aufnahmen.'));}
    }
  }
  async function refresh(force=false) {
    if(!force&&(document.hidden||fetching))return;
    if(controller)controller.abort();controller=new AbortController();const active=controller, token=++requestToken, revision=pathRevision;fetching=true;
    const timeout=setTimeout(()=>active.abort(),9000);
    try{
      const url=(selection().timeline||`/api/timeline/${encodeURIComponent($('camera').value)}`)+`${mode==='archive'&&day?'?day='+encodeURIComponent(day):''}`;
      const known=!force && data?.revision ? (url.includes('?')?'&':'?')+'known='+encodeURIComponent(data.revision) : '';
      const r=await fetch(url+known,{credentials:'same-origin',cache:'no-store',signal:active.signal});
      if(token!==requestToken)return;
      if(r.status===404&&!selection().site){
        liveWanted=false;stopLive();stopPlayer();clearCamera();
        placeholder(window.akealensT('Aktualisierung fehlgeschlagen'),'');
        message(window.akealensT('Archiv nicht erreichbar. Bitte aktualisieren.'));
        return;
      }
      if(r.redirected||r.status===401||r.status===403){
        liveWanted=false;stopLive();stopPlayer();
        if(!r.redirected&&r.status===403&&selection().site){
          clearCamera();
          placeholder(window.akealensT('Aktualisierung fehlgeschlagen'),'');
          message(window.akealensT('Archiv nicht erreichbar. Bitte aktualisieren.'));
        }else window.location.assign('/login');
        return;
      }
      if(!r.ok)throw Error('HTTP');const fresh=await r.json();if(token!==requestToken)return;
      if(!selection().site && Array.isArray(fresh.camera.grants)){
        const grants=fresh.camera.grants.join(' ');
        if(selection().grants!==grants){
          const changedPlayback=playbackGrants(selection().grants)!==playbackGrants(grants);
          selection().grants=grants;
          if(changedPlayback){
            $('camera').dispatchEvent(new Event('change'));
            return;
          }
          // A deletion-only change invalidates confirmations but must not
          // disconnect a live viewer or move the archive playhead.
          if(actionDialog.open)actionDialog.close();
          updateRecordingActions(selected||unplacedSelected);
          if(data)renderEvents();
        }
      }
      if(typeof fresh.camera.enabled==='boolean'){
        $('camera').selectedOptions[0].dataset.enabled=fresh.camera.enabled?'1':'0';
        $('camera').selectedOptions[0].dataset.status=fresh.camera.status || '';
      }
      updateOutages(fresh.camera.offline_ids||[]);
      pathChanged(fresh.remote_access,revision);
      if(fresh.revision && data?.revision===fresh.revision && !fresh.events){
        Object.assign(data,fresh);
        renderCameraStatus();
        renderProvisional();
        if(mode==='live'&&!dragging){cursor=clip(data.now,data.start,data.end);syncClock();}
        draw();
        $('sync').textContent=window.akealensT('Aktuell · ')+time(data.now);
        return;
      }
      const newDay=!data||data.day!==fresh.day||data.camera.id!==fresh.camera.id;
      data=fresh;regroup();day=data.day;clockFormat=new Intl.DateTimeFormat(window.akealensLocale,{timeZone:data.timezone,hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});dateFormat=new Intl.DateTimeFormat(window.akealensLocale,{weekday:'long',day:'numeric',month:'long',year:'numeric',timeZone:'UTC',calendar:'gregory'});
      renderDetections(newDay);render(newDay);$('sync').textContent=window.akealensT('Aktuell · ')+time(data.now);
    }catch(e){if(token===requestToken){$('sync').textContent=window.akealensT('Aktualisierung fehlgeschlagen');if(!data&&mode==='archive')message(window.akealensT('Archiv nicht erreichbar. Bitte aktualisieren.'));}}
    finally{clearTimeout(timeout);if(token===requestToken)fetching=false;}
  }
  function changeDay(ds){
    hidePreview();if($('files'))$('files').hidden=true;if(!/^\d{4}-\d{2}-\d{2}$/.test(ds))return;
    document.dispatchEvent(new Event('archive-reset'));
    enterArchive();pendingDayPlay=true;day=ds;data=null;regroup();renderDetections(true);renderProvisional();lastEventSignature='';lastCalendarSignature='';stopPlayer();placeholder(window.akealensT('Archiv wird geladen …'),window.akealensT('Aufzeichnungen des gewählten Tages'));$('events').replaceChildren();$('calendar').replaceChildren();canvas.getContext('2d').clearRect(0,0,canvas.width,canvas.height);message(window.akealensT('Die Zeitachse wird geladen.'));refresh(true);
  }
  function setZoomButtons(){for(const b of document.querySelectorAll('.nvr-zoom')){const active=customSpan===null && Number(b.dataset.hours)===hours;b.classList.toggle('active',active);b.setAttribute('aria-pressed',String(active));}}
  for(const b of document.querySelectorAll('.nvr-zoom'))b.addEventListener('click',()=>{customSpan=null;manualWindow=false;hours=Number(b.dataset.hours);setZoomButtons();setWindow(cursor-span()/2);draw();});
  $('pan-left').addEventListener('click',()=>{manualWindow=true;setWindow(viewStart-span()*.75);draw();});$('pan-right').addEventListener('click',()=>{manualWindow=true;setWindow(viewStart+span()*.75);draw();});
  function pointerTime(e){const r=canvas.getBoundingClientRect();return viewStart+clip((e.clientX-r.left-8)/Math.max(1,r.width-16),0,1)*span();}
  function snapTime(t){const r=canvas.getBoundingClientRect(), tolerance=span()*2/Math.max(1,r.width-16);const e=currentEvents().find(e=>e.start<=t&&e.end>t);if(e)return t;const painted=currentEvents().find(e=>e.end-e.start<tolerance&&t>=e.start&&t<=e.start+tolerance);return painted?painted.start:t;}
  const pointers=new Map();
  let gesture=null, suppressClick=false;
  function fraction(x){
    const rect=canvas.getBoundingClientRect();
    return clip((x-rect.left-8)/Math.max(1,rect.width-16),0,1);
  }
  function viewport(seconds,anchor,ratio){
    const dayLength=data.end-data.start;
    customSpan=clip(seconds,60,dayLength);
    if(customSpan===dayLength){customSpan=null;hours=24;}
    manualWindow=true;
    setWindow(anchor-ratio*span());
    hidePreview();
    if(!frameRequest)frameRequest=requestAnimationFrame(()=>{
      frameRequest=0;setZoomButtons();draw();
    });
  }
  canvas.addEventListener('wheel',e=>{
    if(!data||!e.deltaY||e.ctrlKey||e.metaKey||e.shiftKey||Math.abs(e.deltaX)>Math.abs(e.deltaY))return;
    const delta=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?400:1);
    const length=clip(span()*Math.exp(clip(delta*.002,-1,1)),60,data.end-data.start);
    if(length===span())return;
    e.preventDefault();
    viewport(length,pointerTime(e),fraction(e.clientX));
  },{passive:false});
  function baseline(){
    const [a,b]=pointers.values();
    if(!a||!data){gesture=null;return;}
    const x=b?(a.x+b.x)/2:a.x;
    gesture={x,y:a.y,anchor:viewStart+fraction(x)*span(),length:span(),
      distance:b?Math.max(1,Math.hypot(a.x-b.x,a.y-b.y)):0};
  }
  function cancelGesture(){pointers.clear();gesture=null;suppressClick=false;}
  canvas.addEventListener('pointerdown',e=>{
    if(!data||e.button!==0||pointers.size>=2)return;
    suppressClick=pointers.size>0;
    pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
    canvas.setPointerCapture(e.pointerId);baseline();
  });
  canvas.addEventListener('pointermove',e=>{
    if(!gesture||!pointers.has(e.pointerId)||!data)return;
    pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
    const [a,b]=pointers.values();
    if(!b&&!suppressClick&&Math.hypot(a.x-gesture.x,a.y-gesture.y)<6)return;
    suppressClick=true;
    const distance=b?Math.max(1,Math.hypot(a.x-b.x,a.y-b.y)):1;
    viewport(b?gesture.length*gesture.distance/distance:gesture.length,
             gesture.anchor,fraction(b?(a.x+b.x)/2:a.x));
  });
  for(const name of ['pointerup','pointercancel','lostpointercapture']){
    canvas.addEventListener(name,e=>{
      if(!pointers.delete(e.pointerId))return;
      if(name!=='pointerup')suppressClick=true;
      baseline();
    });
  }
  function detectionAt(t){
    let hit=null;
    for(const row of data.visibleDetections || []){
      if(row[0]>t)break;
      if(t<row[1] && row[1]>viewStart){
        if(row[2]==='person')return row;
        hit=row;
      }
    }
    return hit;
  }
  canvas.addEventListener('click',e=>{
    if(!data || suppressClick)return;
    const t=pointerTime(e);
    jump(snapTime(t));
  });
  seek.addEventListener('input',()=>{if(data){dragging=true;cursor=viewStart+Number(seek.value);$('time').textContent=time(cursor);draw();}});seek.addEventListener('change',()=>{dragging=false;jump(viewStart+Number(seek.value));});seek.addEventListener('blur',()=>{dragging=false;});
  function hidePreview(){clearTimeout(previewTimer);previewId='';previewRequest++;$('hover').hidden=true;$('preview').hidden=true;$('preview').removeAttribute('src');}
  canvas.addEventListener('pointerleave',hidePreview);
  canvas.addEventListener('pointermove',e=>{if(!data||pointers.size||e.pointerType==='touch')return;const t=pointerTime(e), marker=detectionAt(t), at=snapTime(t), event=currentEvents().find(x=>x.start<=at&&x.end>at);const nextEvent=getEvent(t), provisional=provisionalAt(t);$('hover').hidden=false;$('hover-time').textContent=time(t);$('hover-note').textContent=marker?window.akealensT(detectionLabels[marker[2]])+' · '+time(marker[0]):event?window.akealensT(event.continuous?'recording_policy_continuous':'Aufzeichnung')+(event.deleted?' · '+window.akealensT('recording_deleted'):event.approx?window.akealensT(' · geschätzt'):''):provisional?provisionalLabel(provisional.status):nextEvent?window.akealensT('Nächste Aufnahme: ')+time(nextEvent.start):window.akealensT('Keine weitere Aufnahme');$('hover-note').textContent+=triggerText(event);const rect=canvas.getBoundingClientRect();$('hover').style.left=clip(e.clientX-rect.left-80,0,Math.max(0,rect.width-220))+'px';const id=event?event.id:'';if(id===previewId)return;clearTimeout(previewTimer);previewId=id;const token=++previewRequest;$('preview').hidden=true;$('preview').removeAttribute('src');if(event)previewTimer=setTimeout(()=>{if(token!==previewRequest)return;const img=$('preview');img.onload=()=>{if(token===previewRequest)img.hidden=false;};img.onerror=()=>{img.hidden=true;};img.src=event.preview;},300);});
  video.addEventListener('timeupdate',()=>{if(!selected||!data||playbackPending||dragging)return;stream?.transition();const elapsed=stream?stream.elapsed():video.currentTime-selected.offset;if(selected.episode)episodeTime(selected,elapsed);setCursor(clip(wallAt(selected,elapsed),data.start,data.end),true);if(!stream&&autoNext&&elapsed>=selected.duration&&!(selected.url.endsWith('.mov')&&openSequence(selected)&&!selected.final&&!selected.gapped))next();});
  video.addEventListener('ended',advanceArchive);video.addEventListener('error',()=>{if(mode==='live'){if(liveActive&&video.error){if(liveTransport==='webrtc-switching')return;if(liveTransport.startsWith('webrtc')){reconnectAfterLoss('Mikrofon wegen Wiedergabefehler beendet.');}else retryHls(liveRun,window.akealensT('Live-Wiedergabe fehlgeschlagen (MediaError ')+video.error.code+').');}return;}if(stream&&selected){playEvent(selected,Math.max(selected.start,cursor),true);return;}if(video.getAttribute('src')){playbackPending=false;if(selected&&autoNext){failedClips.add(selected.url);const following=playableEvents().find(e=>e.start>=selected.start&&e.end>selected.end+.1);if(following){playEvent(following,following.start);return;}}autoNext=false;message(window.akealensT(selected?.remote?'nas_offline':'Video konnte nicht geladen werden. Wähle eine andere Aufnahme.'));}});
  $('prev').addEventListener('click',previous);$('next').addEventListener('click',next);$('speed').addEventListener('change',()=>{try{video.playbackRate=Number($('speed').value);}catch(_){message(window.akealensT('Diese Geschwindigkeit wird vom Browser nicht unterstützt.'));}});
  $('camera').addEventListener('change',()=>{clearCamera();cameraTools();startLive();});$('date').addEventListener('change',()=>changeDay($('date').value));$('today').addEventListener('click',()=>{if(data)changeDay(data.today);});
  $('month-prev').addEventListener('click',()=>{if(month){month.setUTCMonth(month.getUTCMonth()-1);renderCalendar(true);}});$('month-next').addEventListener('click',()=>{if(month){month.setUTCMonth(month.getUTCMonth()+1);renderCalendar(true);}});
  $('refresh').addEventListener('click',()=>refresh(true));document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
  document.addEventListener('keydown',e=>{if(actionDialog.open||document.getElementById('app-menu')?.open||e.ctrlKey||e.metaKey||e.altKey||/^(INPUT|SELECT|BUTTON|A|VIDEO|TEXTAREA|SUMMARY)$/.test(e.target.tagName)||e.target.isContentEditable)return;if(e.key==='ArrowRight'){e.preventDefault();next();}else if(e.key==='ArrowLeft'){e.preventDefault();previous();}else if(e.code==='Space'&&(liveActive||video.getAttribute('src'))){e.preventDefault();if(video.paused)video.play().catch(()=>{});else video.pause();}});
  if(window.ResizeObserver)new ResizeObserver(draw).observe(canvas);else window.addEventListener('resize',draw);
  new MutationObserver(draw).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  cameraTools();updateOutages();setInterval(()=>refresh(),10000);startLive();
});
