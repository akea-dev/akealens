// A browser peer for the lab. Never request or capture a real microphone.
async ({source, talk=false, id=source, seconds=4}) => {
  window.peers ??= {};
  const pc = window.peers[id] = new RTCPeerConnection({iceServers: []});
  const started = performance.now();
  const video = document.createElement('video');
  video.muted = true;
  video.autoplay = true;
  document.body.appendChild(video);
  pc.ontrack = ({track}) => {
    if(track.kind === 'video') video.srcObject = new MediaStream([track]);
  };
  pc.addTransceiver('video', {direction:'recvonly'});
  if(talk){
    const ctx = new AudioContext();
    pc.audio = ctx;
    const dest = ctx.createMediaStreamDestination();
    const silence = ctx.createConstantSource();
    silence.offset.value=0;
    silence.connect(dest);
    silence.start();
    await ctx.resume();
    const t = pc.addTransceiver(dest.stream.getAudioTracks()[0],
       {direction:'sendonly',streams:[dest.stream]});
    t.setCodecPreferences(RTCRtpSender.getCapabilities('audio').codecs.filter(
       c=>c.mimeType.toLowerCase()==='audio/pcma'));
  }else pc.addTransceiver('audio', {direction:'recvonly'});
  await pc.setLocalDescription(await pc.createOffer());
  const delay=ms=>new Promise(r=>setTimeout(r,ms));
  for(let i=0;i<40&&pc.iceGatheringState!=='complete';i++)await delay(50);
  const answer=await signal({source,offer:pc.localDescription.sdp});
  await pc.setRemoteDescription({type:'answer',sdp:answer});
  let first=null;
  for(let i=0;i<120;i++){
    if(talk ? pc.connectionState==='connected' : video.videoWidth && video.getVideoPlaybackQuality().totalVideoFrames>0){
      first = Math.round(performance.now()-started);
      break;
    }
    if(pc.connectionState==='failed') break;
    await delay(100);
  }
  await delay(seconds*1000);
  const result={state:pc.connectionState,first,width:video.videoWidth,tracks:[]};
  const stats=await pc.getStats();
  for(const r of stats.values()){
    if(r.type==='inbound-rtp'||r.type==='outbound-rtp'){
      result.tracks.push({kind:r.kind,codec:stats.get(r.codecId)?.mimeType,
         direction:r.type,packets:r.packetsSent??r.packetsReceived,frames:r.framesDecoded});
    }
  }
  return result;
}
