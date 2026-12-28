'use strict';
// New archive parts already contain fragmented MP4. Feed their original authenticated
// responses into one decoder, with backpressure and a sliding buffer around playback.
window.episodeStream = function(video, first, parts, onPart, fallback, growing=()=>false, seek=0) {
  const Source = window.MediaSource || window.ManagedMediaSource;
  const type = 'video/mp4; codecs="avc1.42E01E,mp4a.40.2"';
  // MOV/PCMA needs the normal file player and its AAC fallback.
  if (!Source?.isTypeSupported(type) || first.url.endsWith('.mov')) return null;
  const source = new Source(), url = URL.createObjectURL(source);
  const controller = new AbortController(), signal = controller.signal;
  let current = first, start = 0;
  function stop() {
    controller.abort();
    URL.revokeObjectURL(url);
  }
  function transition() {
    if (signal.aborted) return;
    while (appended.length > 1 && video.currentTime >= appended[1].at) {
      appended.shift();
      current = appended[0].item;
      start = appended[0].at-appended[0].skip;
      onPart(current);
    }
  }
  const appended = [];
  video.addEventListener('timeupdate', transition, {signal});
  const delay = () => new Promise(resolve=>setTimeout(resolve,250));
  function successor(item) {
    const list=parts();
    // Timeline membership is computed server-side, including cross-episode joins.
    if (item.sequence) {
      const i=list.findIndex(p=>p.id===item.id && p.identity===item.identity);
      return i<0 ? null : list[i+1];
    }
    return list.find(p=>p.part===item.part+1);
  }
  async function fill() {
    const buffer = source.addSourceBuffer(type);
    // A fragmented MP4 initially reports only the buffered prefix. Give the
    // browser the known first-part duration before it handles the initial seek.
    if (seek > 0 && Number.isFinite(first.duration)) source.duration = first.duration;
    function update(write) {
      return new Promise((resolve,reject)=>{
        function cleanup() {
          buffer.removeEventListener('updateend', done);
          buffer.removeEventListener('error', fail);
          signal.removeEventListener('abort', fail);
        }
        function done(){cleanup();resolve();}
        function fail(){cleanup();reject(Error('append'));}
        signal.addEventListener('abort', fail);
        buffer.addEventListener('updateend', done);
        buffer.addEventListener('error', fail);
        write();
      });
    }
    let item = first, at = 0;
    while (item && !signal.aborted) {
      const response = await fetch(item.url,{signal,credentials:'same-origin',cache:'no-store'});
      if (!response.ok || response.redirected) throw Error('media');
      const reader = response.body.getReader();
      const skip=item===first?0:(item.sequence_skip||0);
      // Clip repeated pre-roll at the evidenced segment boundary on both tracks.
      buffer.appendWindowStart=skip?at:0;
      buffer.timestampOffset=at-skip;
      appended.push({item,at,skip});
      for (;;) {
        const {done,value} = await reader.read();
        if (done) break;
        while (!signal.aborted && buffer.buffered.length &&
               buffer.buffered.end(buffer.buffered.length-1) > Math.max(video.currentTime,seek)+30) await delay();
        if (signal.aborted) return;
        if (buffer.buffered.length && video.currentTime-buffer.buffered.start(0)>30)
          await update(()=>buffer.remove(0,video.currentTime-15));
        await update(()=>buffer.appendBuffer(value));
      }
      at += item.duration-skip;
      let next = successor(item);
      // At high playback rates the decoder can stall before the exact end.
      // Allow one timeline refresh at the tail, longer only while recording
      // activity confirms this episode. Never fetch provisional media.
      let waitingSince;
      while (!next && !item.final && !item.closed && !item.interrupted && !signal.aborted) {
        if (video.currentTime >= at-1 || (video.currentTime > 0 && video.readyState < 3)) {
          waitingSince ??= performance.now();
          const waited = performance.now()-waitingSince;
          if (waited >= 1830000 || (waited >= 12000 && !growing(item))) break;
        }
        await delay();
        const visible = parts();
        next = successor(item);
        if (!next && !visible.some(p=>p.episode===item.episode && p.part===item.part && !p.deleted && !p.closed)) break;
      }
      if (!next || next.url.endsWith('.mov') || next.deleted || next.gapped || next.interrupted || next.offset>0.001 || (item.sequence && next.sequence!==item.sequence) || item.interrupted) break;
      // A negative wall-clock residual alone is not evidence of repeated frames.
      // Keep each encoded sample exactly once on the continuous media clock.
      item=next;
    }
    if (!signal.aborted && source.readyState==='open') source.endOfStream();
  }
  source.addEventListener('sourceopen',()=>fill().catch(()=>{if(!signal.aborted)fallback(current);}),{once:true,signal});
  if (!window.MediaSource) video.disableRemotePlayback=true;
  video.src=url;
  return {stop, elapsed:()=>video.currentTime-start, transition};
};
