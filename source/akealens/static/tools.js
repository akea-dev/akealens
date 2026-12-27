(() => {
  const $ = id => document.getElementById(id);
  const t = window.akealensT;
  const out = $('collection');
  const panel = $('app-logs');
  const text = $('log-text'), status = $('log-status');
  let waiting = out?.dataset.pending === '1' ? 5 : 0, collecting = false;
  let timer, polling = false, previous = '', collectionStopped = false;
  async function poll() {
    clearTimeout(timer);
    if (document.hidden || polling || collectionStopped) return;
    polling = true;
    let again = false;
    try {
      const response = await fetch(out.dataset.url, {cache:'no-store'});
      if (response.redirected || [401,403,409].includes(response.status)) {
        collectionStopped = true;
        out.textContent = t('integrity_unavailable');
        return;
      }
      if (!response.ok) throw Error();
      const data = await response.json();
      const active = Object.entries(data.progress);
      // Refresh on a newly persisted checkpoint and when collection ends.
      const revision = JSON.stringify(data.reports.map(r => [r.camera,r.started,r.complete]));
      const refresh = (collecting && !active.length) ||
        (revision !== previous && (collecting || waiting) && data.reports.length);
      if (active.length) {
        collecting = again = true;
        waiting = 0;
        out.textContent = active.map(([id,[,left,failed]]) =>
          '#' + id + ' · ' + t('integrity_pending') + ' · ' + (failed ? t('integrity_partial') : left + ' s')).join(' / ');
      } else if (waiting > 0) {
        waiting--;
        out.textContent = t(waiting ? 'integrity_pending' : 'rec_loss');
        again = !!waiting;
      }
      if (refresh) {
        const page = await fetch(location.pathname + '?tab=recorder', {cache:'no-store'});
        if (!page.ok || page.redirected) throw Error();
        const list = new DOMParser().parseFromString(await page.text(),'text/html').getElementById('report-list');
        if (!list) throw Error();
        $('report-list').replaceWith(list);
        window.akealensLocalTimes?.(list);
        if (!active.length) {
          collecting = false;
          out.textContent = '';
        }
      }
      previous = revision;
      if (data.errors) out.textContent += ' · ' + t('rec_loss') + ' ' + data.errors;
    } catch {
      out.textContent = t('rec_loss');
      again = collecting || waiting > 0;
    } finally {
      polling = false;
      if (again) timer = setTimeout(poll, 3000);
    }
  }
  if (waiting) out.textContent = t('integrity_pending');
  if (out) {
    poll();
    document.addEventListener('visibilitychange', poll);
  }
  if (!panel) {
    if (!out && (location.hash==='#app-logs' || (location.hash==='#recorder-diagnostics' && $('recorder-diagnostics')?.dataset.enabled==='1')))
      location.replace('?tab=' + (location.hash === '#app-logs' ? 'logs' : 'recorder'));
    return;
  }
  let rows = [], cursor = 0, instance, paused = false, stopped = false, busy = false;
  let generation = 0;
  const component = $('log-component');
  const filters = () => new URLSearchParams({
    q:$('log-search').value, severity:$('log-level').value,
    component:component.value, camera:$('log-camera').value
  });
  let summary = '';
  const stamp = new Intl.DateTimeFormat(undefined, {
    year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit',
    second:'2-digit', fractionalSecondDigits:3, hourCycle:'h23'
  });
  function render() {
    text.replaceChildren(...rows.map(r => {
      const line = document.createElement('span');
      line.className = ['ERROR','CRITICAL'].includes(r[2]) ? 'text-danger' : r[2]==='WARN' ? 'text-warning' : '';
      const camera = r[4] ? ['#'+r[4],r[7]].filter(Boolean).join(' ') : '';
      line.textContent = [stamp.format(r[1]*1000),r[2].padEnd(8),r[3].padEnd(9),camera,r[5]]
        .filter(Boolean).join(' ')+'\n';
      return line;
    }));
    status.textContent = rows.length + summary;
    if ($('log-follow').checked) text.scrollTop = text.scrollHeight;
  }
  function clear() {
    rows = [];
    summary = '';
    generation++;
    render();
  }
  const inactive = () => !panel.open || document.hidden || paused || stopped;
  async function update() {
    if (inactive() || busy) return;
    busy = true;
    const version = generation;
    try {
      const response = await fetch(panel.dataset.url + '?after=' + cursor + '&' + filters(), {cache:'no-store'});
      if (response.redirected || [401,403].includes(response.status)) {
        clear();
        stopped = true;
        $('log-stop').textContent = t('range_start');
        status.dataset.error = '1';
        const link = document.createElement('a');
        link.href = location.href;
        link.textContent = t('log_login');
        status.replaceChildren(link);
        return;
      }
      if (!response.ok) throw Error();
      const data = await response.json();
      if (inactive() || version !== generation) return;
      if (instance && instance !== data.instance) {
        clear();
        cursor = 0;
        instance = data.instance;
        setTimeout(update,0);
        return;
      }
      instance = data.instance;
      const before = rows.length;
      rows = rows.filter(r => r[0]>=data.first && data.first);
      summary = ' / '+data.matching+' · '+data.mode+' · '+t('log_entries',{used:data.count,limit:data.capacity})+
        ' · '+data.span.map(ts => new Date(ts*1000).toLocaleString()).join(' – ')+
        (data.dropped ? ' · '+t('log_lost')+' '+data.dropped : '');
      for (const name of data.components)
        if (![...component.options].some(o => o.value === name)) component.add(new Option(name));
      for (const r of data.rows) {
        cursor = r[0];
        rows.push([...r,data.camera_names?.[r[4]]]);
      }
      if (data.rows.length || before !== rows.length) render();
      else status.textContent = rows.length + summary;
      delete status.dataset.error;
    } catch { status.dataset.error = '1'; if (version === generation) status.textContent = t('log_retry'); }
    finally { busy = false; }
  }
  panel.addEventListener('toggle', update);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { update(); } });
  setInterval(update, 3000);
  let debounce;
  function search() {
    clear();
    cursor = 0;
    clearTimeout(debounce);
    debounce = setTimeout(update,300);
  }
  const controls = ['log-search','log-level','log-component','log-camera'].map($);
  controls.forEach(el => el.addEventListener('input',search));
  $('log-reset').onclick = () => {
    controls.forEach(el => el.value = '');
    search();
  };
  $('log-clear').onclick = clear;
  $('log-stop').onclick = e => {
    stopped = !stopped;
    e.target.textContent = t(stopped ? 'range_start' : 'rec_stop');
    if (stopped) clear();
    else { cursor = 0; update(); }
  };
  $('log-pause').onclick = e => {
    paused = !paused;
    e.target.textContent = t(paused ? 'log_resume' : 'log_pause');
    update();
  };
  $('log-expand').onclick = e => e.target.setAttribute('aria-pressed', panel.classList.toggle('expanded'));
  $('log-copy').onclick = async () => {
    try { await navigator.clipboard.writeText(text.textContent); status.textContent = '✓'; }
    catch {
      const range = document.createRange();
      range.selectNodeContents(text);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      status.textContent = 'Ctrl+C / ⌘C';
    }
  };
  $('log-download').onclick = () => {
    location.href = panel.dataset.url + '?txt=1&' + filters();
  };
})();
