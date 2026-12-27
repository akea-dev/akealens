'use strict';
document.addEventListener('DOMContentLoaded', () => {
  const button = document.getElementById('nvr-export');
  if (!button) return;
  const root = document.getElementById('timeline-app'), camera = document.getElementById('nvr-camera'),
    day = document.getElementById('nvr-date'), status = document.getElementById('nvr-export-status'),
    download = document.getElementById('nvr-export-download'),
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
  document.addEventListener('akealens-recording-changed',()=>{download.hidden=true;download.removeAttribute('href');});
  const from=document.getElementById('export-start'), to=document.getElementById('export-end');
  const summary=document.getElementById('export-summary'), hours=Number(button.closest('.nvr-export').dataset.hours);
  const initialStatus=status.textContent;
  let zone, format, busy=false, generation=0;
  function reset(){
    generation++;
    busy=false;format=null;
    status.textContent=initialStatus;summary.textContent='';
    progress.hidden=true;button.disabled=true;
    download.hidden=true;download.removeAttribute('href');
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
    zone=data.timezone;
    format=new Intl.DateTimeFormat('en-GB',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',
      hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
    const end=Math.floor(Math.min(data.now,data.end,(data.events[0]?.start??data.start)+hours*3600));
    from.value=local(Math.max(data.start,end-hours*3600));to.value=local(end);
    validate();
  });
  for(const input of [from,to])input.addEventListener('input',()=>{download.hidden=true;validate();});
  button.addEventListener('click',()=>{
    if(validate())run({start:from.value,end:to.value});
  });
  document.addEventListener('episode-export',event=>run(event.detail));
  async function run(payload){
    if(busy||button.closest('.nvr-export').hidden)return;
    const current=generation;
    const cid = camera.value, date = day.value;
    if (!cid || !date) {status.textContent=window.akealensT('Bitte zuerst ein Datum auswählen.'); return;}
    busy=true;button.disabled = true; download.hidden = true; download.removeAttribute('href');
    progress.hidden=false;progress.max=100;progress.removeAttribute('value');
    status.textContent = window.akealensT("export_preparing", {date});
    try {
      const start = await json(camera.selectedOptions[0].dataset.export||`/api/export/${encodeURIComponent(cid)}`, {method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':root.dataset.csrf}, body:JSON.stringify(payload)});
      const end = Date.now() + 31 * 60 * 1000;
      while (current===generation && Date.now() < end) {
        const job = await json(start.status_url);
        if(current!==generation)return;
        if (job.status === 'ready') {
          download.href=job.download;download.hidden=false;progress.max=100;progress.value=100;
          status.textContent=window.akealensT("export_ready", {date,count:job.count,minutes:job.remaining_minutes});
          const c=job.coverage;
          if(c?.source){
            const stamp=t=>local(t).replace('T',' ')+'.'+String(Math.floor(t*1000)%1000).padStart(3,'0');
            const span=pair=>pair.map(stamp).join(' – ');
            status.textContent+=' · '+zone+' · '+window.akealensT('export_coverage',{
              requested:span(c.requested),source:span(c.source),seconds:job.seconds,missing:c.missing});
            if(c.estimated)status.textContent+=window.akealensT(' · Zeit geschätzt');
            if(c.overlap)status.textContent+=' · '+window.akealensT('export_overlap');
          }
          if(job.skipped)status.textContent+=' · '+window.akealensT('recording_export_skipped',{count:job.skipped});
          return;
        }
        if (job.status === 'error') throw new Error(job.error || window.akealensT('Tagesexport fehlgeschlagen.'));
        showProgress(job);
        await delay(2000);
      }
      throw new Error(window.akealensT('Zeitlimit erreicht. Bitte erneut versuchen.'));
    } catch (err) {if(current===generation){progress.hidden=true;status.textContent=err.message;}}
    finally {if(current===generation){busy=false;validate();}}
  }
});
