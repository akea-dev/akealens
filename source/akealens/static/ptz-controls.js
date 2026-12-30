'use strict';
(() => {
  const t = key => window.akealensT(key);
  const field = id => document.getElementById('ptz-' + id);
  const dialog = field('editor');
  if (!dialog) return;
  const report = error => t(error.auth ? 'ptz_denied' :
    error.status === 502 ? 'ONVIF-Steuerung fehlgeschlagen. Firmware bzw. PTZ-Unterstützung prüfen.' :
    error.name === 'AbortError' ? 'ONVIF antwortet nicht.' :
    /^ptz_\w+$/.test(error.message) ? error.message : error.status === 429 ? 'ptz_busy' : error.status === 400 ? 'ptz_invalid' : 'ptz_unconfirmed');
  const choices = (input, items, selected = '', empty = '') => {
    input.replaceChildren();
    if (empty) input.add(new Option(empty, ''));
    for (const [key,item] of Object.entries(items || {})) input.add(new Option(item.name || item, key));
    if (selected) input.value = selected;
  };
  function dependencies() {
    const mode = field('mode').value;
    field('note').hidden = mode !== 'camera';
    field('link-box').hidden = mode !== 'preset';
    field('return-options').hidden = mode === 'camera';
    field('trigger-options').hidden = !field('trigger').value;
  }
  field('mode').onchange = field('trigger').onchange = dependencies;
  dialog.querySelector('[data-ptz-close]').onclick = () => dialog.close();
  async function edit(post, can, refresh) {
    let cfg;
    const buttons = [...dialog.querySelectorAll('[data-command]')];
    const busy = value => buttons.forEach(b => b.disabled = value);
    const status = field('result');
    const remove = dialog.querySelector('[data-command="remove"]');
    function display(data, preserve = false) {
      const selected = id => field(id).value;
      const stops = [...field('stops').querySelectorAll(':checked')].map(c => c.value);
      cfg = data;
      const presets = cfg.presets || {};
      choices(field('edit-view'), presets, '', t('ptz_new'));
      field('name').value = '';
      remove.hidden = true;
      field('edit-view').onchange = () => {
        remove.hidden = !field('edit-view').value;
        field('name').value = presets[field('edit-view').value]?.name || '';
      };
      if (!preserve) {
        for (const id of ['mode','delay','interval','schedule','event']) field(id).value = cfg[id] ?? '';
        field('reconnect').checked = !!cfg.reconnect;
      }
      field('mode').disabled = field('linked').disabled = !can('ptz_home');
      choices(field('linked'), presets, preserve ? selected('linked') : cfg.linked);
      field('stops').replaceChildren();
      for (const [key,item] of Object.entries(presets)) {
        const label = document.createElement('label'), check = document.createElement('input');
        label.className = 'settings-check';
        check.type = 'checkbox'; check.value = key; check.checked = (preserve ? stops : cfg.patrol)?.includes(key);
        label.append(check, item.name); field('stops').append(label);
      }
      choices(field('trigger'), cfg.sources, preserve ? selected('trigger') : cfg.trigger, '–');
      choices(field('target'), presets, preserve ? selected('target') : cfg.target);
      field('patrol-settings').hidden = !can('ptz_patrol') || !can('ptz_recall');
      field('events').hidden = !can('ptz_recall') || !Object.keys(cfg.sources || {}).length;
      dependencies();
      busy(false);
    }
    for (const part of dialog.querySelectorAll('[data-access]')) part.hidden = !can(part.dataset.access);
    busy(true);
    status.textContent = '…';
    if (!dialog.open) dialog.showModal();
    try {
      display(await post({action:'state'}));
      status.textContent = '';
    } catch (err) { status.textContent = report(err); return; }
    for (const button of buttons) button.onclick = async () => {
      const action = button.dataset.command;
      const body = {action, revision:cfg.revision};
      if (action === 'save' || action === 'remove') {
        body.preset = field('edit-view').value;
        body.name = field('name').value.trim();
        if (body.preset && !window.confirm(button.textContent + ' · ' + cfg.presets[body.preset].name + '?')) return;
      } else if (action === 'configure') {
        for (const id of ['mode','delay','interval','schedule','event']) body[id] = field(id).value;
        if (body.mode === 'preset') body.linked = field('linked').value;
        body.reconnect = Number(field('reconnect').checked);
        body.patrol = [...field('stops').querySelectorAll(':checked')].map(c => c.value).join(',');
        if (!field('events').hidden) {
          body.trigger = field('trigger').value || '0';
          body.target = field('target').value;
        }
      }
      busy(true);
      status.textContent = '…';
      try {
        const result = await post(body);
        refresh?.(result);
        if (action === 'configure') dialog.close();
        else {
          const updated = await post({action:'state',previews:'1'});
          display(updated, true); refresh?.(updated);
          status.textContent = t('ptz_confirmed');
        }
      } catch (err) { status.textContent = report(err); busy(false); }
    };
  }
  const editor = document.getElementById('edit-ptz');
  if (editor) editor.onclick = () => edit(async body => {
    const res = await fetch(editor.dataset.endpoint, {method:'POST',body:new URLSearchParams(body),
      headers:{'X-CSRF-Token':editor.dataset.csrf},cache:'no-store'});
    const result = await res.json();
    if (!res.ok) throw Object.assign(Error(result.error), {status:res.status, auth:[403,404].includes(res.status)});
    return result;
  }, () => true);

  window.setupPTZ = (root, livePost, allowed) => {
    const el = id => document.getElementById('nvr-' + id);
    const edges = el('ptz-edges');
    const video = el('video'), pad = el('ptz-pad'), toggle = el('ptz-toggle'), lens = el('lens');
    const zoom = el('magnify'), state = el('ptz-state'), camera = el('camera');
    const live = () => root.dataset.mode === 'live';
    const can = key => live() && allowed(key) && camera.selectedOptions[0]?.dataset.enabled !== '0'
      && camera.selectedOptions[0]?.dataset.fixed !== '1';
    const endpoint = () => camera.selectedOptions[0]?.dataset.ptz;
    let epoch = 0, active, model = {}, countdown, origin = [50,50], pan;
    const request = async (body, run = epoch) => {
      if (run !== epoch) throw Error('ptz_denied');
      const ctrl = new AbortController(), timer = setTimeout(() => ctrl.abort(), 20000);
      try {
        const reply = await livePost(endpoint(), body, ctrl.signal);
        if (run !== epoch) throw Error('ptz_denied');
        return reply;
      } finally { clearTimeout(timer); }
    };
    function centerButton() {
      el('ptz-stop').hidden = !active?.holding;
      el('go-home').hidden = !!active?.holding || !model.ready;
    }
    function render(cfg) {
      for (const [key,item] of Object.entries(cfg.presets || {})) {
        const before = model.presets?.[key];
        if (before && !item.preview && String(before.position) === String(item.position)) item.preview = before.preview;
      }
      model = cfg;
      const position = el('position');
      position.textContent = cfg.position ? cfg.position.map(x => Number(x).toFixed(3)).join(' / ') : '';
      centerButton();
      el('temporary-label').hidden = cfg.mode !== 'last' || !can('ptz_home');
      el('tour').textContent = t(cfg.touring ? 'ptz_stop' : 'ptz_patrol');
      el('tour').hidden = !can('ptz_patrol') || !(cfg.touring || cfg.has_route);
      clearTimeout(countdown);
      if (cfg.status) state.textContent = t(cfg.status);
      else if (cfg.ok) state.textContent = '';
      if (cfg.remaining != null || cfg.touring) {
        const run = epoch;
        if (cfg.remaining != null) state.textContent = t('ptz_return') + ' · ' + cfg.remaining + ' s';
        countdown = setTimeout(async () => {
          if (run !== epoch || document.hidden || pad.hidden || active) return;
          try { render(await request({action:'state'},run)); }
          catch (err) { if (run === epoch) state.textContent = report(err); }
        }, Math.max(2000, Math.min(10000, (cfg.remaining || 5)*1000)));
      }
      const views = el('views');
      views.replaceChildren();
      if (can('ptz_recall')) for (const [preset, item] of Object.entries(cfg.presets || {})) {
        const button = document.createElement('button');
        button.type = 'button'; button.className = 'btn btn-neutral ptz-view';
        button.textContent = item.name;
        if (item.preview) {
          const image = new Image();
          image.src = 'data:image/jpeg;base64,' + item.preview;
          image.alt = ''; button.prepend(image);
        }
        button.onclick = () => command({action:'recall',preset});
        views.append(button);
      }
    }
    async function command(body) {
      const run = epoch;
      state.textContent = t(body.action === 'probe' ? 'Bitte kurz warten.' : 'Kamera wird bewegt …');
      try {
        const result = await request(body,run);
        state.textContent = '';
        render(result);
        if (body.action === 'move' && !result.released && !result.status) state.textContent = t('Bewegung gesendet.');
        return true;
      } catch (err) {
        if (run === epoch) state.textContent = err.status === 429 ? t('Kamera wird bereits gesteuert.') :
          err.status === 400 && body.action === 'move' ? t('Ungültige Richtung.') : report(err);
        return false;
      }
    }
    function release(stop = false) {
      if (!active) return;
      const job = active;
      clearTimeout(job.timer);
      active = null;
      centerButton();
      if (job.token && (stop || job.holding)) {
        fetch(job.url, {method:'POST', keepalive:true, credentials:'same-origin',
          headers:{'X-CSRF-Token':root.dataset.csrf},body:new URLSearchParams({action:'stop',token:job.token})}).catch(()=>{});
      }
    }
    const token = () => [...crypto.getRandomValues(new Uint8Array(16))].map(n=>n.toString(16).padStart(2,'0')).join('');
    function start(direction) {
      if (active || pad.hidden || !can('ptz') || dialog.open) return;
      const job = active = {direction,url:endpoint(),run:epoch};
      job.timer = setTimeout(async function repeat() {
        if (active !== job || job.run !== epoch || document.hidden || pad.hidden) return;
        const started = performance.now();
        job.holding = true; job.token = token();
        centerButton();
        const ok = await command({action:'move',direction,token:job.token,hold:'1',
          temporary:Number(el('temporary').checked),fine:Number(el('fine').checked)});
        if (active !== job) return;
        if (!ok) { release(true); return; }
        job.timer = setTimeout(repeat,Math.max(150, 510 - (performance.now()-started)));
      },300);
    }
    function end() {
      const job = active;
      if (!job) return;
      release();
      if (!job.holding && job.run === epoch && can('ptz') && !pad.hidden) {
        command({action:'move',direction:job.direction,token:token(),fine:Number(el('fine').checked),
          temporary:Number(el('temporary').checked)});
      }
    }
    for (const button of root.querySelectorAll('[data-nvr-ptz],[data-ptz-edge]')) {
      const direction = button.dataset.nvrPtz || button.dataset.ptzEdge;
      button.onpointerdown = event => {
        if (event.button || !event.isPrimary || active) return;
        if (button.dataset.ptzEdge) event.preventDefault();
        button.setPointerCapture(event.pointerId);
        start(direction);
        if (active) active.pointerId = event.pointerId;
      };
      button.onpointerup = event => { if (active?.pointerId === event.pointerId) end(); };
      button.onpointercancel = button.onlostpointercapture = event => {
        if (active?.pointerId === event.pointerId) release(true);
      };
      button.onclick = event => { if (!event.detail && !active) { start(direction); end(); } };
      button.oncontextmenu = event => event.preventDefault();
    }
    const keys = {ArrowLeft:'left',ArrowRight:'right',ArrowUp:'up',ArrowDown:'down'};
    pad.onkeydown = event => {
      if (!keys[event.key] || event.target === zoom || !can('ptz')) return;
      event.preventDefault(); event.stopPropagation();
      if (!event.repeat) start(keys[event.key]);
    };
    document.addEventListener('keyup', event => { if (active && active.pointerId == null && keys[event.key] === active.direction) end(); });
    el('ptz-stop').onpointerdown = event => { event.preventDefault(); release(true); };
    el('ptz-stop').onclick = () => release(true);
    el('probe').onclick = () => command({action:'probe'});
    el('go-home').onclick = () => command({action:'home'});
    el('tour').onclick = () => command({action:'patrol',start:model.touring?'0':'1',revision:model.revision});
    el('ptz-settings').onclick = () => {
      const run = epoch;
      release(true);
      edit(body => request(body,run), can, render);
    };
    function scale(value) {
      zoom.value = value;
      if (+zoom.value === 1) origin = [50,50];
      video.style.transformOrigin = origin.map(p=>p+'%').join(' ');
      video.style.transform = +zoom.value === 1 ? '' : 'scale('+zoom.value+')';
      video.classList.toggle('ptz-magnified',+zoom.value > 1);
      el('magnify-reset').textContent = zoom.value + '×';
    }
    zoom.oninput = () => scale(zoom.value);
    el('magnify-reset').onclick = () => scale(1);
    video.addEventListener('pointerdown', event => {
      if (+zoom.value <= 1) return;
      pan = {x:event.clientX,y:event.clientY,start:[...origin]};
      video.setPointerCapture(event.pointerId);
    });
    video.addEventListener('pointermove', event => {
      if (!pan || +zoom.value <= 1) return;
      origin = [pan.x-event.clientX,pan.y-event.clientY].map((d,i) =>
        Math.min(100,Math.max(0,pan.start[i]+100*d/((i?video.clientHeight:video.clientWidth)*(+zoom.value-1)))));
      scale(zoom.value);
    });
    video.addEventListener('lostpointercapture',()=>{pan=null;});
    // Keep the four touch zones on the picture when object-fit adds bars.
    // Leave the middle available for playback and dragging a magnified image.
    function fitEdges() {
      if (edges.hidden) return;
      const ratio = video.videoWidth && video.videoHeight ? video.videoWidth/video.videoHeight : 16/9;
      const w = video.clientWidth, h = video.clientHeight;
      const dx = Math.max(0, (w-h*ratio)/2);
      const dy = Math.max(0, (h-w/ratio)/2);
      edges.style.inset = dy+'px '+dx+'px '+Math.max(dy,video.controls ? 44 : 0)+'px';
    }
    const observer = new ResizeObserver(fitEdges);
    video.addEventListener('resize',fitEdges);
    function rights() {
      const physical = ['ptz','ptz_recall','ptz_manage','ptz_patrol','ptz_settings','ptz_home'].some(can);
      edges.hidden = pad.hidden || !can('ptz');
      if (edges.hidden) { observer.disconnect(); release(true); }
      else { observer.observe(video); fitEdges(); }
      toggle.hidden = !physical;
      lens.hidden = physical;
      for (const part of pad.querySelectorAll('[data-right-ptz]')) part.hidden = !can(part.dataset.rightPtz);
      el('ptz-settings').hidden = !['ptz_manage','ptz_settings','ptz_home'].some(can);
    }
    function exit() {
      ++epoch;
      release(true); clearTimeout(countdown);
      if (dialog.open) dialog.close();
      pad.hidden = true;
      root.classList.remove('ptz-open');
      for (const trigger of [toggle,lens]) trigger.setAttribute('aria-expanded','false');
      el('views').replaceChildren(); el('position').textContent = state.textContent = '';
      model = {}; scale(1); rights();
    }
    async function open() {
      if (!pad.hidden) {exit();return;}
      const run = ++epoch;
      pad.hidden = false;
      root.classList.add('ptz-open');
      rights();
      el('temporary').checked = false;
      render({});
      (toggle.hidden ? lens : toggle).setAttribute('aria-expanded','true');
      pad.focus({preventScroll:true});
      if (pad.getBoundingClientRect().top > innerHeight - 180) {
        pad.scrollIntoView({block:'nearest'});
      }
      if (!toggle.hidden) {
        try { render(await request({action:'state',previews:'1'},run)); }
        catch(err) { if(run===epoch) state.textContent=report(err); }
      }
    }
    toggle.onclick = lens.onclick = open;
    el('ptz-close').onclick = () => {exit(); (toggle.hidden ? lens : toggle).focus();};
    root.addEventListener('ptz-rights',rights);
    root.addEventListener('ptz-exit',exit);
    document.addEventListener('keydown', event => {
      if (event.key==='Escape' && !dialog.open && !pad.hidden) el('ptz-close').click();
    });
    for (const key of ['blur','pagehide']) window.addEventListener(key,()=>release(true));
    document.addEventListener('visibilitychange',()=>{if(document.hidden)release(true);});
    document.addEventListener('fullscreenchange',()=>release(true));
  };
})();
