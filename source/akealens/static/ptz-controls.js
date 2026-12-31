'use strict';
(() => {
  const t = key => window.akealensT(key);
  const el = id => document.getElementById('nvr-' + id);
  const report = error => t(error.auth ? 'ptz_denied' :
    error.status === 502 ? 'ONVIF-Steuerung fehlgeschlagen. Firmware bzw. PTZ-Unterstützung prüfen.' :
    error.name === 'AbortError' ? 'ONVIF antwortet nicht.' :
    /^ptz_\w+$/.test(error.message) ? error.message : error.status === 429 ? 'ptz_busy' : error.status === 400 ? 'ptz_invalid' : 'ptz_unconfirmed');
  function choices(input, items, selected, empty) {
    input.replaceChildren();
    if (empty) input.add(new Option(empty, ''));
    for (const [key,item] of Object.entries(items || {})) input.add(new Option(item.name || item, key));
    if (selected) input.value = selected;
  }
  function ordered(data) {
    if (data.presets && data.preset_order) {
      const keys = new Set([...data.preset_order, ...Object.keys(data.presets)]);
      data.presets = Object.fromEntries([...keys].filter(k => Object.hasOwn(data.presets, k))
        .map(k => [k, data.presets[k]]));
    }
    return data;
  }

  // The camera editor and delegated Live View managers share the same
  // confirmation dialog, revision check and reasons for protected presets.
  const dialog = el('save-position');
  function saveDialog(cfg, action, submit, preset = '', maySetHome = true) {
    if (dialog.open) return;
    const choice = el('preset-id'), name = el('preset-name'), title = el('save-title');
    const note = el('save-note'), error = el('save-error'), confirm = el('save-confirm');
    const menu = el('preset-menu'), fields = el('preset-fields');
    const names = {save:'ptz_set_preset', set_home:'ptz_set_home', rename:'ptz_rename', remove:'ptz_remove'};
    const mode = t('ptz_' + cfg.mode);
    const presets = cfg.presets || {};
    function display(command) {
      action = command;
      const item = presets[preset], menuOpen = action === 'menu';
      title.textContent = menuOpen ? item.name : t(names[action]);
      fields.hidden = name.disabled = !['save','rename'].includes(action);
      choice.hidden = action !== 'save' || !Object.keys(presets).length;
      name.value = item?.name || '';
      menu.hidden = !menuOpen;
      confirm.hidden = menuOpen;
      confirm.disabled = false;
      confirm.classList.toggle('btn-danger', action === 'remove');
      confirm.classList.toggle('btn-primary', action !== 'remove');
      confirm.textContent = t(action === 'save' ? 'ptz_save' : names[action] || 'Save');
      note.textContent = error.textContent = '';
      if (menuOpen && item.uses?.length) {
        const usage = {home:'ptz_home_mode', patrol:'ptz_patrol', trigger:'ptz_event'};
        note.textContent = t('ptz_in_use') + ' ' + item.uses.map(k => t(usage[k])).join(' · ');
      }
      el('remove').disabled = !!item?.uses?.length;
      if (action === 'set_home') note.textContent = cfg.mode === 'fixed' ? t('ptz_change_home') :
        mode + ' → ' + t('ptz_fixed') + '. ' + t('ptz_change_home');
      if (action === 'remove') note.textContent = t('ptz_remove') + ' · ' + item.name + '?';
      if (action === 'save' && item) {
        const home = item.uses?.includes('home');
        confirm.disabled = item.protected || home && !maySetHome;
        note.textContent = item.protected ? t('ptz_hidden_rule') : confirm.disabled ? t('ptz_denied') + ' · ' + t('ptz_home') :
          t('ptz_replace') + ' · ' + item.name + (home ? ' · ' + t('ptz_home') : '');
      }
      if (action === 'rename') note.textContent = item.name;
      if (!dialog.open) dialog.showModal();
      if (menuOpen) el('rename').focus();
      else if (!name.disabled) name.select();
      else el('save-cancel').focus();
    }
    choices(choice, presets, preset, t('ptz_new'));
    choice.onchange = () => {preset = choice.value; display('save');};
    el('rename').onclick = () => display('rename');
    el('remove').onclick = () => display('remove');
    el('save-cancel').onclick = () => dialog.close();
    el('save-form').onsubmit = async event => {
      event.preventDefault();
      if (confirm.disabled || confirm.hidden) return;
      const data = {action, revision:cfg.revision};
      if (preset) data.preset = preset;
      if (action === 'set_home') data.mode = cfg.mode;
      if (!name.disabled) {
        data.name = name.value.trim();
        if (!data.name) {name.focus(); return;}
      }
      confirm.disabled = true;
      error.textContent = '…';
      const current = event.currentTarget.onsubmit;
      try {
        await submit(data);
        if (current === el('save-form').onsubmit) dialog.close();
      } catch (err) {
        if (current !== el('save-form').onsubmit) return;
        error.textContent = report(err);
        confirm.disabled = false;
      }
    };
    display(action);
  }
  function menuButton(item, open) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ptz-more';
    button.textContent = '⋮';
    button.setAttribute('aria-label', t('ptz_manage') + ' · ' + item.name);
    button.setAttribute('aria-haspopup', 'dialog');
    button.onclick = open;
    return button;
  }
  window.ptzEditorTools = {choices, menuButton, saveDialog, report, ordered};

  window.setupPTZ = (root, livePost, allowed) => {
    const edges = el('ptz-edges'), dial = el('dial'), switcher = el('pad-toggle');
    const video = el('video'), pad = el('ptz-pad'), toggle = el('ptz-toggle'), lens = el('lens');
    const zoom = el('magnify'), state = el('ptz-state'), camera = el('camera');
    const can = key => root.dataset.mode === 'live' && allowed(key) &&
      camera.selectedOptions[0]?.dataset.enabled !== '0' && camera.selectedOptions[0]?.dataset.fixed !== '1';
    const endpoint = () => camera.selectedOptions[0]?.dataset.ptz;
    const settings = el('ptz-settings'), options = document.getElementById('ptz-editor');
    const management = ['live','ptz','ptz_home','ptz_recall','ptz_manage','ptz_patrol','ptz_settings'];
    let epoch = 0, sequence = 0, active, model = {}, countdown, origin = [50,50], pan;
    let showPad = true, permissions;
    const request = async (body, run = epoch, timeout = 20000) => {
      if (run !== epoch || pad.hidden) throw Error('ptz_denied');
      const ctrl = new AbortController(), timer = setTimeout(() => ctrl.abort(), timeout);
      try {
        const reply = await livePost(endpoint(), body, ctrl.signal);
        if (run !== epoch) throw Error('ptz_denied');
        return ordered(reply);
      } finally { clearTimeout(timer); }
    };
    function availability() {
      const move = can('ptz');
      dial.hidden = !move || !showPad;
      switcher.hidden = !move;
      switcher.setAttribute('aria-expanded', String(showPad));
      el('go-home').setAttribute('aria-disabled', String(!model.ready));
      el('go-home').setAttribute('tabindex', model.ready ? '0' : '-1');
      el('set-home').hidden = !can('ptz_home');
      el('set-preset').hidden = !can('ptz_manage');
      el('set-home').disabled = el('set-preset').disabled = model.revision == null;
      el('temporary-label').hidden = !move || model.mode !== 'last' || !can('ptz_home');
      el('tour').textContent = t(model.touring ? 'ptz_stop' : 'ptz_patrol');
      el('tour').hidden = !can('ptz_patrol') || !(model.touring || model.has_route);
      settings.hidden = !model.editor || !management.every(can);
    }
    function render(cfg) {
      const views = el('views'), manage = can('ptz_manage'), recall = can('ptz_recall');
      const previous = model;
      if (cfg.editor == null) cfg.editor = previous.editor;
      model = cfg;
      availability();
      clearTimeout(countdown);
      state.textContent = cfg.mode === 'fixed' && !cfg.ready ? t('ptz_missing_home') :
        cfg.status ? t(cfg.status) : '';
      if (cfg.remaining != null || cfg.touring) {
        if (cfg.remaining != null) state.textContent = t('ptz_return') + ' · ' + cfg.remaining + ' s';
        refreshAfter(Math.max(2000, Math.min(10000, (cfg.remaining || 5)*1000)));
      }
      if (!recall && !manage) { views.replaceChildren(); return; }
      const focus = document.activeElement.closest('.ptz-view-card');
      const more = focus && document.activeElement.classList.contains('ptz-more');
      views.replaceChildren();
      for (const [preset, item] of Object.entries(cfg.presets || {})) {
        const before = previous.presets?.[preset];
        if (before && !item.preview && String(before.position) === String(item.position)) item.preview = before.preview;
        const card = document.createElement('div');
        card.className = 'ptz-view-card';
        card.dataset.preset = preset;
        const view = document.createElement(recall ? 'button' : 'span');
        view.className = 'ptz-view';
        view.textContent = item.name;
        view.title = item.name;
        if (recall) {
          view.type = 'button';
          if (item.preview) {
            const image = new Image();
            image.src = 'data:image/jpeg;base64,' + item.preview;
            image.alt = ''; view.prepend(image);
          }
          view.onclick = () => command({action:'recall',preset});
        }
        card.append(view);
        if (manage) card.append(menuButton(item, () => save('menu', preset)));
        views.append(card);
        if (focus?.dataset.preset === preset) (more ? card.lastChild : view).focus({preventScroll:true});
      }
    }
    async function refresh(previews = false) {
      const current = ++sequence, run = epoch;
      try {
        const result = await request({action:'state', previews:Number(previews)}, run);
        if (current === sequence && !active) render(result);
      } catch (err) {
        if (run === epoch && current === sequence) state.textContent = report(err);
      }
    }
    function refreshAfter(delay) {
      clearTimeout(countdown);
      const run = epoch;
      countdown = setTimeout(() => {
        if (run === epoch && !document.hidden && !pad.hidden && !active && !dialog.open && !options.open) refresh();
      }, delay);
    }
    function save(action, id) {
      release(true);
      const run = epoch;
      saveDialog(model, action, async body => {
        const current = ++sequence;
        const result = await request(body, run);
        if (current !== sequence) return;
        render(result);
        if (body.action === 'save' && can('ptz_recall')) await refresh(true);
      }, id, can('ptz_home'));
    }
    async function command(body) {
      if (active || dialog.open) return;
      const run = epoch, current = ++sequence;
      clearTimeout(countdown);
      state.textContent = t('Kamera wird bewegt …');
      try {
        const result = await request(body, run);
        if (current !== sequence) return;
        render(result);
        if (body.action === 'move' && !result.status) state.textContent = t('Bewegung gesendet.');
      } catch (err) {
        if (run === epoch && current === sequence) state.textContent = err.status === 429 ? t('Kamera wird bereits gesteuert.') :
          err.status === 400 && body.action === 'move' ? t('Ungültige Richtung.') : report(err);
        if (run === epoch && current === sequence && body.action === 'move' && err.status === 409) refreshAfter(600);
      }
    }
    // A press owns one token. Keep renews an existing movement only. Stop
    // can overtake Begin, including when the browser is closing the page.
    function release(cancel) {
      const job = active;
      if (!job) return;
      active = null;
      clearTimeout(job.timer);
      job.button.classList.remove('is-pressed');
      el('ptz-stop').hidden = true;
      if (job.holding) {
        const body = new URLSearchParams({action:'stop',token:job.token});
        if (cancel) body.set('cancel', '1');
        fetch(job.url, {method:'POST', keepalive:true, credentials:'same-origin',
          headers:{'X-CSRF-Token':root.dataset.csrf},body}).catch(()=>{});
        state.textContent = '';
        if (job.run === epoch && !cancel) refreshAfter(1000);
      } else if (!cancel && valid(job)) command({action:'move',...job.params});
    }
    const token = () => [...crypto.getRandomValues(new Uint8Array(16))].map(n=>n.toString(16).padStart(2,'0')).join('');
    const valid = job => job.run === epoch && job.url === endpoint() && !document.hidden &&
      !pad.hidden && !dialog.open && can('ptz');
    async function hold(job) {
      if (active !== job) return;
      if (!valid(job)) { release(true); return; }
      const started = performance.now();
      const body = job.holding ? {action:'keep',token:job.token} : {action:'begin',...job.params};
      job.holding = true;
      el('ptz-stop').hidden = false;
      state.textContent = t('Kamera wird bewegt …');
      try {
        const result = await request(body, job.run, 800);
        if (active !== job) return;
        if (!result.running || !valid(job)) throw Error('ptz_unconfirmed');
        job.timer = setTimeout(() => hold(job), Math.max(0, 250 - (performance.now()-started)));
      } catch (err) {
        if (active !== job) return;
        release(true);
        state.textContent = report(err);
        if (err.status === 429) refreshAfter(600);
      }
    }
    function start(button, input) {
      if (active || !button || pad.hidden || !can('ptz') || dialog.open || options.open || document.hidden) return;
      const direction = button.dataset.ptzEdge || button.dataset.direction;
      const job = active = {button, token:token(), url:endpoint(), run:epoch, ...input};
      job.params = {direction, token:job.token, fine:Number(button.hasAttribute('data-fine')),
        temporary:Number(el('temporary').checked)};
      ++sequence;
      clearTimeout(countdown);
      button.classList.add('is-pressed');
      job.timer = setTimeout(() => hold(job), 300);
    }
    for (const button of root.querySelectorAll('[data-ptz-edge],.ptz-sector[data-direction]')) {
      button.onpointerdown = event => {
        if (event.button || !event.isPrimary || active) return;
        event.preventDefault();
        button.setPointerCapture(event.pointerId);
        start(button, {pointerId:event.pointerId});
      };
      button.onpointerup = event => { if (active?.pointerId === event.pointerId) release(false); };
      button.onpointercancel = button.onlostpointercapture = event => {
        if (active?.pointerId === event.pointerId) release(true);
      };
      button.onclick = event => {
        // Screen reader activation has no preceding pointer event.
        if (!event.detail && !active) {start(button); release(false);}
      };
      button.oncontextmenu = event => event.preventDefault();
    }
    const keys = {ArrowLeft:'left',ArrowRight:'right',ArrowUp:'up',ArrowDown:'down'};
    edges.onkeydown = pad.onkeydown = event => {
      if (event.target === zoom || !can('ptz') || event.altKey || event.ctrlKey || event.metaKey) return;
      const dir = keys[event.key];
      let target;
      if (dir) {
        const size = event.shiftKey || event.target.hasAttribute('data-fine') ? '[data-fine]' : ':not([data-fine])';
        target = dial.hidden ? edges.querySelector('[data-ptz-edge='+dir+']') :
          dial.querySelector('[data-direction='+dir+']'+size);
      } else if (event.key === ' ' || event.key === 'Enter') {
        target = event.target.closest('[data-ptz-edge],.ptz-sector');
      }
      if (!target) return;
      event.preventDefault(); event.stopPropagation();
      if (event.repeat) return;
      if (target === el('go-home')) target.onclick();
      else start(target, {key:event.key});
    };
    document.addEventListener('keyup', event => {
      if (active?.key === event.key) {event.preventDefault(); release(false);}
    });
    root.addEventListener('focusout', () => { if (active?.key) release(true); });
    el('ptz-stop').onpointerdown = event => {event.preventDefault(); release(true);};
    el('ptz-stop').onclick = () => release(true);
    el('go-home').onclick = () => { if (model.ready && can('ptz')) command({action:'home'}); };
    el('tour').onclick = () => command({action:'patrol',start:model.touring?'0':'1',revision:model.revision});
    el('set-home').onclick = () => save('set_home');
    el('set-preset').onclick = () => save('save');
    settings.onclick = () => {
      if (settings.hidden || !management.every(can) || options.open) return;
      release(true);
      ++sequence;
      clearTimeout(countdown);
      const run = epoch, selected = camera.selectedOptions[0], target = endpoint();
      const admin = root.dataset.admin === '1' && (!selected.dataset.site || selected.dataset.managed === '1');
      const base = target.replace(/\/live\/ptz$/, '').replace(/(\/federation\/[^/]+)\/cameras\//, '$1/manage/cameras/');
      window.ptzEditorTools.open({
        endpoint:target, csrf:root.dataset.csrf, name:selected.textContent,
        device:admin ? base + '#features' : null,
        valid:() => run === epoch && endpoint() === target && management.every(can),
        closed:() => { if (run === epoch && !pad.hidden) refresh(true); }
      });
    };
    switcher.onclick = () => { release(true); showPad = !showPad; availability(); };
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
      edges.style.inset = dy+'px '+dx+'px';
    }
    const observer = new ResizeObserver(fitEdges);
    video.addEventListener('resize',fitEdges);
    function rights() {
      const granted = management.slice(1).filter(can).join(' ');
      const changed = permissions !== granted;
      permissions = granted;
      if (!pad.hidden && changed) {
        ++epoch; ++sequence;
        release(true);
        clearTimeout(countdown);
        if (dialog.open) dialog.close();
        if (options.open) options.close();
        el('views').replaceChildren();
        model = {};
        state.textContent = '';
        if (granted) refresh(true);
      }
      edges.hidden = pad.hidden || !can('ptz');
      if (edges.hidden) { observer.disconnect(); release(true); }
      else { observer.observe(video); fitEdges(); }
      toggle.hidden = !granted;
      lens.hidden = !!granted;
      availability();
    }
    function exit() {
      ++epoch; ++sequence;
      release(true); clearTimeout(countdown);
      if (dialog.open) dialog.close();
      if (options.open) options.close();
      pad.hidden = true;
      root.classList.remove('ptz-open');
      for (const trigger of [toggle,lens]) trigger.setAttribute('aria-expanded','false');
      el('views').replaceChildren(); state.textContent = '';
      model = {}; scale(1); rights();
    }
    function open() {
      if (!pad.hidden) {exit();return;}
      ++epoch;
      rights();
      pad.hidden = false;
      root.classList.add('ptz-open');
      rights();
      el('temporary').checked = false;
      (toggle.hidden ? lens : toggle).setAttribute('aria-expanded','true');
      pad.focus({preventScroll:true});
      if (!toggle.hidden) refresh(true);
    }
    toggle.onclick = lens.onclick = open;
    el('ptz-close').onclick = () => {exit(); (toggle.hidden ? lens : toggle).focus();};
    root.addEventListener('ptz-rights', rights);
    root.addEventListener('ptz-exit', exit);
    camera.addEventListener('change', () => { if (!pad.hidden) exit(); });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !dialog.open && !options.open && !pad.hidden) el('ptz-close').click();
    });
    for (const key of ['blur','pagehide']) window.addEventListener(key,()=>release(true));
    document.addEventListener('visibilitychange',()=>{if(document.hidden)release(true);});
    document.addEventListener('fullscreenchange',()=>release(true));
  };
})();
