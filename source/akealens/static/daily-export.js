'use strict';
document.addEventListener('DOMContentLoaded', () => {
  const button = document.getElementById('nvr-export');
  if (!button) return;
  const root = document.getElementById('timeline-app'), camera = document.getElementById('nvr-camera'),
    day = document.getElementById('nvr-date'), status = document.getElementById('nvr-export-status'),
    download = document.getElementById('nvr-export-download'),
    confirm = document.getElementById('nvr-export-confirm'),
    progress = document.getElementById('nvr-export-progress');
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function json(url, options={}) {
    const resp = await fetch(url, {cache:'no-store', credentials:'same-origin', ...options});
    let data; try { data = await resp.json(); } catch (_) { throw new Error(window.akealensT('Exportantwort nicht verfügbar. Bitte erneut anmelden oder Seite aktualisieren.')); }
    if (!resp.ok) throw new Error(data.error || window.akealensT('Tagesexport fehlgeschlagen.'));
    return data;
  }
  function showProgress(job) {
    const p = job.progress;
    if (!p || p.phase !== 'preparing') {
      if (p?.phase === 'finishing') {
        progress.removeAttribute('value');
        status.textContent = window.akealensT('export_phase_finishing');
      } else if (Number.isInteger(p?.percent)) {
        progress.max = 100;
        progress.value = p.percent;
        status.textContent = window.akealensT('export_phase_merging_percent', {percent:p.percent});
      } else {
        progress.removeAttribute('value');
        status.textContent = window.akealensT('export_phase_merging');
      }
      return;
    }
    progress.max = p.total || 1;
    progress.value = p.completed;
    status.textContent = window.akealensT('export_phase_preparing', {done:p.completed, count:p.total});
    if (p.validating) status.textContent += ' · ' + window.akealensT('export_phase_validating');

  }
  const from=document.getElementById('export-start'), to=document.getElementById('export-end');
  const summary=document.getElementById('export-summary'), panel=button.closest('.nvr-export');
  let hours=Number(panel.dataset.hours);
  const initialStatus=status.textContent;
  let zone, format, busy=false, generation=0;
  function hideDownload(){
    download.hidden=true;download.removeAttribute('href');
  }
  function clearResult(){
    generation++;
    busy=false;
    status.textContent=initialStatus;
    progress.hidden=true;
    confirm.closest('label').hidden=true;
    confirm.checked=false;
    confirm.onchange=null;
    hideDownload();
  }
  function reset(){
    clearResult();
    format=null;summary.textContent='';button.disabled=true;
  }
  document.addEventListener('archive-reset',reset);
  function local(seconds){
    const parts=Object.fromEntries(format.formatToParts(seconds*1000).map(p=>[p.type,p.value]));
    return [parts.year,parts.month,parts.day].join('-')+'T'+[parts.hour,parts.minute,parts.second].join(':');
  }
  function instant(value){
    const stamp=Date.parse(value+'Z')/1000;
    if(!Number.isFinite(stamp))return NaN;
    const offsets=new Set([-86400,0,86400].map(n=>Date.parse(local(stamp+n)+'Z')/1000-stamp-n));
    const matches=[...offsets].map(offset=>stamp-offset).filter(at=>Date.parse(local(at)+'Z')===stamp*1000);
    return matches.length===1?matches[0]:NaN;
  }
  function validate(){
    if(!format){button.disabled=true;return false;}
    const start=instant(from.value), end=instant(to.value), length=end-start;
    const error=length>hours*3600?window.akealensT('export_limit',{hours}):
      !(length>0 && end<=Date.now()/1000)?window.akealensT('export_invalid'):'';
    summary.textContent=zone+' · '+(error||new Date(length*1000).toISOString().slice(11,19).replace(/^00:00:00$/,'24:00:00'));
    button.disabled=busy || !!error;
    return !error;
  }
  document.addEventListener('archive-day',({detail:data})=>{
    reset();
    const selected=camera.selectedOptions[0]?.dataset;
    hours=Number(selected?.exportHours || (selected?.site ? 24 : panel.dataset.hours));
    const limit=document.getElementById('export-limit');
    if(limit)limit.textContent=selected?.site && !selected.exportHours ? '' : window.akealensT('export_limit',{hours});
    zone=data.timezone;
    format=new Intl.DateTimeFormat('en-GB',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',
      hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
    const end=Math.floor(Math.min(data.now,data.end,(data.events[0]?.start??data.start)+hours*3600));
    from.value=local(Math.max(data.start,end-hours*3600));to.value=local(end);
    validate();
  });
  function changed(){clearResult();validate();}
  for(const input of [from,to]){
    input.addEventListener('input',changed);
    input.addEventListener('change',changed);
  }
  document.addEventListener('akealens-recording-changed',changed);
  day.addEventListener('input',changed);
  button.addEventListener('click',()=>{
    if(validate())run({start:from.value,end:to.value});
  });
  document.addEventListener('episode-export',event=>run(event.detail));
  const endpoint=()=>camera.selectedOptions[0]?.dataset.export||`/api/export/${encodeURIComponent(camera.value)}`;
  function ready(job, name, requested, current){
    const c=job.coverage;
    const interval=pair=>Array.isArray(pair) && pair.length===2 && pair.every(Number.isFinite) && pair[0]<pair[1];
    if(!job.download || !Number.isFinite(job.seconds) || job.seconds<=0 || !interval(c?.requested) || !interval(c?.source) ||
       (requested && requested.some((t,i)=>t!==c.requested[i]))){
      throw new Error(window.akealensT('recording_export_changed'));
    }
    function stamp(t){
      const wall=local(t), offset=Date.parse(wall+'Z')/1000-Math.floor(t);
      const utc=new Date(Math.abs(offset)*1000).toISOString().slice(11,offset%60?19:16);
      return wall.replace('T',' ')+'.'+String(Math.floor(t*1000)%1000).padStart(3,'0')+
        ' UTC'+(offset<0?'-':'+')+utc;
    }
    function span(pair){
      const [start,end]=pair.map(stamp);
      return start+' – '+(start.slice(0,10)===end.slice(0,10)?end.slice(11):end);
    }
    // Older federated sites do not flag incomplete time mappings.
    const unmapped=c.unmapped ?? (!c.overlap && job.seconds>c.source[1]-c.source[0]+.001);
    const extra=unmapped || c.source[0]<c.requested[0] || c.source[1]>c.requested[1];
    progress.max=100;progress.value=100;
    status.textContent=window.akealensT('export_ready',{camera:name,count:job.count,minutes:job.remaining_minutes});
    status.textContent+=' · '+zone+'\n'+window.akealensT('export_coverage',{
      requested:span(c.requested),source:span(c.source),seconds:job.seconds,missing:c.missing});
    if(c.estimated || unmapped)status.textContent+=window.akealensT(' · Zeit geschätzt');
    if(c.overlap)status.textContent+=' · '+window.akealensT('export_overlap');
    if(job.skipped)status.textContent+=' · '+window.akealensT('recording_export_skipped',{count:job.skipped});
    function reveal(){
      if(!current() || (extra && !confirm.checked))return hideDownload();
      download.href=job.download;download.hidden=false;
    }
    if(extra){
      const warning=document.createElement('strong');
      warning.textContent=window.akealensT(unmapped?'export_unmapped':'export_extra');
      status.prepend(warning);
      confirm.closest('label').hidden=false;
      confirm.onchange=reveal;
    }else reveal();
  }
  async function run(payload){
    if(!format||panel.hidden)return;
    clearResult();
    const cid=camera.value, date=day.value, url=endpoint(), token=generation;
    if (!cid || !date) {status.textContent=window.akealensT('Bitte zuerst ein Datum auswählen.'); return;}
    const requested=payload.start?[instant(payload.start),instant(payload.end)]:null;
    const name=camera.selectedOptions[0].textContent+(requested?'':' · '+window.akealensT('export_sequence'));
    // Bind each reply to its submission, including after an edit back to the same times.
    const current=()=>token===generation && cid===camera.value && date===day.value && url===endpoint() &&
      !panel.hidden && (!requested || (from.value===payload.start && to.value===payload.end));
    busy=true;button.disabled=true;
    progress.hidden=false;progress.max=100;progress.removeAttribute('value');
    status.textContent = window.akealensT('export_preparing',{camera:name});
    try {
      const start = await json(url, {method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':root.dataset.csrf}, body:JSON.stringify(payload)});
      const end = Date.now() + 31 * 60 * 1000;
      while (current()) {
        if(Date.now()>=end)throw new Error(window.akealensT('Zeitlimit erreicht. Bitte erneut versuchen.'));
        const job = await json(start.status_url);
        if(!current())return;
        if (job.status === 'ready') {
          return ready(job,name,requested,current);
        }
        if (job.status === 'error') throw new Error(job.error || window.akealensT('Tagesexport fehlgeschlagen.'));
        showProgress(job);
        await delay(2000);
      }
    } catch (err) {if(current()){progress.hidden=true;status.textContent=err.message;}}
    finally {
      if(token===generation){
        if(!current())clearResult();
        busy=false;validate();
      }
    }
  }
});
