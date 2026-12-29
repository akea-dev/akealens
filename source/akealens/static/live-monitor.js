'use strict';
// One progress observer for the visible live element. Never inspect pixel content.
window.liveMonitor=function(video,root,context){
  const start=document.getElementById('nvr-report'), save=document.getElementById('nvr-save-report');
  const now=()=>performance.now();
  let report, until=0, expiry, running=false, lastServer=-Infinity, fetching=false;
  const cameras=new Map();
  const samples=new Set(['media','rtp','talk-rtp','server']);
  const elapsed=()=>Math.min(300000,Math.round(now()-until+300000));
  function trim({events,coverage}){
    if(events.length<=360)return;
    // Thin dense telemetry first. Keep a sample of each kind per five-second
    // window where space allows, leaving recent detail and transitions intact.
    const seen=new Map();
    let firstSample=-1;
    let index=events.findIndex(({stage,elapsedMs},i)=>{
      if(!samples.has(stage))return false;
      if(firstSample<0)firstSample=i;
      if(i===events.length-1)return false;
      const windowId=Math.floor(elapsedMs/5000);
      if(seen.get(stage)===windowId)return true;
      seen.set(stage,windowId);
      return false;
    });
    if(index<0)index=firstSample;
    if(index>=0)coverage.omittedSamples++;
    else{
      // Even a continuous error storm must fit. Preserve the initial
      // negotiation and the most recent events, with visible sequence gaps.
      index=12;
      coverage.omittedEvents++;
    }
    events.splice(index,1);
  }
  function record(stage,fields={}){
    if(!running||now()>=until)return;
    try{
      const {camera,...safe}=context();
      if(!cameras.has(camera))cameras.set(camera,cameras.size+1);
      report.events.push({utc:new Date().toISOString(),elapsedMs:elapsed(),
        camera:cameras.get(camera),stage,...safe,...fields,sequence:++report.coverage.observed});
      trim(report);
    }catch{} // Diagnostic storage never participates in playback decisions.
  }
  function finish(){
    if(running)report.coverage.durationMs=elapsed();
    running=false;clearTimeout(expiry);
    start.textContent=window.akealensT('live_report');
  }
  let advanced=!!(start && save && root.dataset.admin==='1');
  function disable(){
    if(!advanced)return;
    advanced=false;
    finish();
    cameras.clear();
    report=null;
    start.parentElement.hidden=true;
    start.onclick=save.onclick=null;
    try{sessionStorage.removeItem('live-path-'+root.dataset.viewer);}catch{}
  }
  if(advanced && 'BroadcastChannel' in window){
    const channel=new BroadcastChannel('akealens-diagnostics-'+root.dataset.viewer);
    channel.onmessage=event=>{if(event.data==='off'){disable();channel.close();}};
  }
  if(advanced){
    start.onclick=()=>{
      if(running){finish();return;}
      cameras.clear();
      report={version:root.dataset.version,build:root.dataset.build,
        coverage:{durationMs:0,observed:0,omittedSamples:0,omittedEvents:0},
        browser:navigator.userAgent.match(/(?:Edg|Firefox|Chrome|Version)\/\d+/)?.[0]||null,events:[]};
      running=true;until=now()+300000;lastServer=-Infinity;
      expiry=setTimeout(finish,300000);save.hidden=false;
      start.textContent=window.akealensT('live_report_stop');
      record('start');
    };
    save.onclick=()=>{
      if(running)report.coverage.durationMs=elapsed();
      const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));
      const link=document.createElement('a');link.href=url;link.download='akealens-live.json';link.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    };
  }
  async function server(){
    if(!running||now()>=until||fetching||now()-lastServer<10000)return;
    lastServer=now();fetching=true;
    const ctrl=new AbortController(), timer=setTimeout(()=>ctrl.abort(),3000);
    try{
      const camera=context().camera, session=report;
      const res=await fetch('/api/live/diagnostics/'+encodeURIComponent(camera),{signal:ctrl.signal,cache:'no-store',redirect:'error'});
      if(res.status===403)disable();
      if(!res.ok)return;
      const stats=await res.json(), fields={};
      for(const k of ['signals','busy','active','errors','lock_ms','upstream_ms','hls_slots','copy_generation','queue_warnings','writer_errors'])
        fields[k]=Number.isFinite(stats[k])?stats[k]:null;
      if(['HD','SD'].includes(stats.copy_profile))fields.copy_profile=stats.copy_profile;
      if(session===report&&context().camera===camera)record('server',fields);
    }catch{}finally{fetching=false;clearTimeout(timer);}
  }
  function watch(pc,onStall,onStable,onPath){
    let lastPath=now();
    let stopped=false,pending=false,frames=0,callback,previous,prevStats,stable=false;
    let last=now(),since=last,tickAt=last,lastPacket=last,lastDecode=last;
    function frame(_,meta){
      if(stopped)return;
      frames=meta.presentedFrames??frames+1;
      callback=video.requestVideoFrameCallback(frame);
    }
    if(video.requestVideoFrameCallback)callback=video.requestVideoFrameCallback(frame);
    async function sample(){
      if(!pc||pending)return;
      pending=true;
      try{
        const stats=await pc.getStats();
        if(stopped)return;
        if(onPath && now()-lastPath>=4500){
          lastPath=now();
          onPath(stats);
        }
        const inbound=[...stats.values()].find(v=>v.type==='inbound-rtp'&&(v.kind||v.mediaType)==='video');
        if(!inbound)return;
        const t=now(), prior=prevStats?.inbound, dt=t-prevStats?.t;
        const delta=k=>Number.isFinite(inbound[k]-prior?.[k])?inbound[k]-prior[k]:null;
        if(delta('bytesReceived')>0||delta('packetsReceived')>0)lastPacket=t;
        if(delta('framesDecoded')>0)lastDecode=t;
        if(running){
          const transport=[...stats.values()].find(v=>v.type==='transport'&&v.selectedCandidatePairId);
          const pair=stats.get(transport?.selectedCandidatePairId);
          const relay=stats.get(pair?.localCandidateId);
          record('rtp',{ice:pc.iceConnectionState,peer:pc.connectionState,
            protocol:relay?.protocol??null,relay:relay?.relayProtocol??null,
            rtt:pair?.currentRoundTripTime??null,jitter:inbound.jitter??null,
            packets:delta('packetsReceived'),lost:delta('packetsLost'),decoded:delta('framesDecoded'),
            kbps:dt>0&&delta('bytesReceived')!==null?Math.round(8*delta('bytesReceived')/dt):null});
        }
        prevStats={inbound,t};
      }catch{}finally{pending=false;}
    }
    const timer=setInterval(()=>{
      const t=now(), suspended=document.hidden||video.paused||video.seeking||t-tickAt>4500;
      tickAt=t;
      if(suspended&&!video.ended){
        // The visible transport may change even while autoplay is blocked.
        if(!document.hidden && onPath && t-lastPath>=4500){lastPath=t;onPath();}
        since=last=lastPacket=lastDecode=t;previous=undefined;return;
      }
      const count=video.requestVideoFrameCallback?frames:video.getVideoPlaybackQuality?.().totalVideoFrames||video.currentTime;
      if(count!==previous&&previous!==undefined){
        last=t;
        if(!stable&&t-since>=6000){stable=true;onStable();}
      }
      if(running){
        record('media',{rendered:previous===undefined||(!video.requestVideoFrameCallback&&!video.getVideoPlaybackQuality)?null:count-previous,
          width:video.videoWidth||null,height:video.videoHeight||null,
          silentMs:Math.round(t-last),ready:video.readyState});
        server();
      }
      previous=count;
      sample();
      // After an established peer stops receiving packets the decoder may
      // still present buffered frames for another second or two.
      const silentPeer=pc && stable && prevStats && t-prevStats.t<2500 &&
        t-lastPacket>=9000 && t-last>=7500;
      if(silentPeer || t-last>=9500){
        const reason=!pc?'hls-stall':!prevStats||t-prevStats.t>4000?'unknown-stall':
          t-lastPacket>=8000?'no-rtp':t-lastDecode>=8000?'no-decode':'no-render';
        record(reason,{silentMs:Math.round(t-last)});
        stop();onStall(reason);
      }
    },1000);
    function stop(){
      stopped=true;clearInterval(timer);
      if(callback!==undefined)video.cancelVideoFrameCallback?.(callback);
    }
    return stop;
  }
  return {watch,record,advanced:()=>advanced,enabled:()=>running&&now()<until};
};
