'use strict';
(() => {
  const {choices, menuButton, saveDialog, report, ordered} = window.ptzEditorTools;
  const t = key => window.akealensT(key);
  const field = id => document.getElementById('ptz-' + id);
  const dialog = field('editor'), editor = document.getElementById('edit-ptz');
  if (!dialog) return;
  const form = field('options'), result = field('result');
  let cfg, route, tracking, kept, context, watcher, controller, generation = 0;

  async function post(body, camera = false) {
    const run = generation;
    if (!dialog.open || !context.valid() || camera && !context.tracking) throw Error('ptz_denied');
    const headers = {'X-CSRF-Token': context.csrf};
    if (camera) headers['X-Review'] = 'tracking';
    const response = await fetch(camera ? context.tracking : context.endpoint, {
      method:'POST', cache:'no-store', headers, signal:controller.signal,
      body:new URLSearchParams({...body, ...(!camera && {editor:1}), csrf_token:context.csrf})
    });
    if (response.redirected || [401,403,404].includes(response.status)) throw Error('ptz_denied');
    const value = await response.json();
    if (run !== generation || !dialog.open || !context.valid()) throw Error('ptz_denied');
    if (!response.ok) throw Object.assign(Error(value.error), {status:response.status, detail:camera && value.error});
    if (body.action === 'state' && !value.editor) throw Error('ptz_denied');
    if (camera && value.next_edit) {
      context.tracking = value.next_edit;
      if (editor) editor.dataset.tracking = value.next_edit;
    }
    return ordered(value);
  }
  function dependencies() {
    const mode = field('mode').value, trigger = field('trigger').value;
    field('note').hidden = mode !== 'camera';
    field('link-box').hidden = mode !== 'preset';
    field('set-home').hidden = mode !== 'fixed';
    field('missing-home').hidden = mode !== 'fixed' || cfg?.mode !== 'fixed' || cfg.ready;
    field('linked').required = mode === 'preset';
    field('return-options').hidden = mode === 'camera';
    field('delay').disabled = mode === 'camera';
    field('trigger-options').hidden = !trigger;
    field('target').required = !!trigger;
    const enabled = tracking === 'on';
    field('conflict-home').hidden = !enabled || mode === 'camera' ||
      !(+field('delay').value || field('reconnect').checked);
    field('conflict-patrol').hidden = !enabled || !route.length;
    field('conflict-event').hidden = !enabled || !trigger;
    field('tracking-actions').hidden = !context.tracking || tracking !== 'on' || kept;
  }
  async function readTracking(action) {
    const run = generation;
    const controls = ['refresh','disable','keep'].map(field);
    if (action === 'disable' && !window.confirm(t('ptz_disable') + '? ' + t('camera_physical'))) return;
    for (const control of controls) control.disabled = true;
    field('tracking-error').textContent = '';
    field('tracking-value').textContent = '…';
    try {
      const body = action === 'disable' ? {action,confirm:'yes'} : {action};
      const {status, checked, html} = context.tracking ? await post(body, true) : cfg.tracking || {};
      if (html) document.dispatchEvent(new CustomEvent('akealens:tapo', {detail:html}));
      tracking = status;
      const key = {on:'cam_on', off:'cam_off', stale:'ptz_stale', unsupported:'ptz_unsupported'}[status];
      field('tracking-value').textContent = t(key || 'ptz_unknown');
      const time = field('checked');
      time.dateTime = checked || '';
      time.textContent = checked ? t('integrity_checked') + ' · ' + new Date(checked).toLocaleString(document.documentElement.lang) : '';
      kept = false;
    } catch (err) {
      if (run !== generation) return;
      field('tracking-error').textContent = err.detail || t('Aktualisierung fehlgeschlagen');
      field('tracking-value').textContent = t('ptz_unknown');
      tracking = 'unknown';
    } finally {
      if (run === generation) {
        for (const control of controls) control.disabled = false;
        dependencies();
      }
    }
  }

  // Keep selection order independent from the stable list of stored views.
  function sequence() {
    const list = field('sequence');
    list.replaceChildren();
    field('route-hint').hidden = route.length > 0;
    route.forEach((id, index) => {
      const item = document.createElement('li'), remove = document.createElement('button');
      const badge = document.createElement('b'), name = cfg.presets[id].name;
      badge.textContent = index + 1;
      remove.type = 'button';
      remove.setAttribute('aria-label', t('ptz_unlink') + ' · ' + name);
      remove.append(badge, name, ' ×');
      remove.onclick = () => {
        route.splice(index, 1);
        const check = [...field('stops').querySelectorAll('input')].find(input => input.value === id);
        check.checked = route.includes(id);
        sequence();
        (list.children[index]?.firstChild || list.lastChild?.firstChild || check).focus();
      };
      item.append(remove);
      list.append(item);
    });
    dependencies();
  }
  function views(preserve) {
    const presets = cfg.presets;
    field('route-hint').textContent = Object.keys(presets).length ? t('ptz_route') :
      t('LIVEANSICHT') + ' → ' + t('ptz_set_preset');
    for (const id of ['linked','target']) choices(field(id), presets, preserve ? field(id).value : cfg[id]);
    field('stops').replaceChildren();
    for (const [id,item] of Object.entries(presets)) {
      const row = document.createElement('div');
      const label = document.createElement('label'), check = document.createElement('input');
      label.className = 'settings-check';
      check.type = 'checkbox'; check.value = id; check.checked = route.includes(id);
      check.onchange = () => {
        if (check.checked) route.push(id);
        else route = route.filter(key => key !== id);
        sequence();
      };
      label.append(check, item.name);
      if (item.preview) {
        const image = new Image();
        image.src = 'data:image/jpeg;base64,' + item.preview;
        image.alt = '';
        row.append(image);
      }
      row.append(label, menuButton(item, () => editPosition('menu', id)));
      field('stops').append(row);
    }
    sequence();
  }
  function editPosition(action, preset = '') {
    if (!dialog.open || !cfg || !context.valid()) return;
    saveDialog(cfg, action, async body => {
      const updated = await post(body);
      if (body.action === 'set_home') {
        field('mode').value = updated.mode;
        // Reflect the owner's first-Home defaults without losing unsaved edits.
        if (field('delay').value === String(cfg.delay)) field('delay').value = updated.delay;
        if (field('reconnect').checked === cfg.reconnect) field('reconnect').checked = updated.reconnect;
      }
      for (const [key, item] of Object.entries(updated.presets)) {
        if (key !== body.preset || body.action !== 'save') item.preview = cfg.presets[key]?.preview;
      }
      cfg = {...cfg, ...updated};
      route = route.filter(key => key in cfg.presets);
      views(true);
      if (body.action === 'save') {
        const fresh = await post({action:'state',previews:1});
        if (fresh.revision === cfg.revision) {
          cfg.presets = fresh.presets;
          views(true);
        }
      }
    }, preset);
  }
  field('add').onclick = () => editPosition('save');
  field('set-home').onclick = () => editPosition('set_home');
  form.oninput = dependencies;
  form.onsubmit = async event => {
    event.preventDefault();
    const body = {action:'configure', revision:cfg.revision, patrol:route.join(',')};
    for (const id of ['mode','interval','schedule']) body[id] = field(id).value;
    if (body.mode !== 'camera') {
      body.delay = field('delay').value;
      body.reconnect = Number(field('reconnect').checked);
    }
    if (body.mode === 'preset') body.linked = field('linked').value;
    if (!field('events').hidden && (+field('trigger').value !== cfg.trigger ||
        cfg.trigger && (field('event').value !== cfg.event || field('target').value !== cfg.target))) {
      body.trigger = field('trigger').value || '0';
      body.target = field('target').value;
      body.event = field('event').value;
    }
    const run = generation;
    form.inert = true;
    result.textContent = '…';
    try {
      await post(body);
      dialog.close();
    } catch (err) {
      if (run !== generation) return;
      if (err.message === 'ptz_denied') form.hidden = true;
      result.textContent = report(err);
    }
    finally { if (run === generation) form.inert = false; }
  };
  field('probe').onclick = async () => {
    const run = generation;
    field('probe').disabled = true;
    field('position').textContent = '…';
    try {
      const data = await post({action:'probe'});
      field('position').textContent = data.position.map(x => Number(x).toFixed(3)).join(' / ');
    } catch (err) { if (run === generation) field('position').textContent = report(err); }
    finally { if (run === generation) field('probe').disabled = false; }
  };
  field('keep').onclick = () => { kept = true; dependencies(); field('refresh').focus(); };
  field('refresh').onclick = () => readTracking('refresh');
  field('disable').onclick = () => readTracking('disable');
  for (const button of dialog.querySelectorAll('[data-ptz-close]')) button.onclick = () => dialog.close();
  function clearForm() {
    form.hidden = true;
    for (const id of ['trigger','linked','target','stops','sequence']) field(id).replaceChildren();
  }
  function watch(run) {
    clearTimeout(watcher);
    watcher = setTimeout(async () => {
      if (run !== generation || !dialog.open || document.hidden) return;
      const revision = cfg.revision;
      try {
        const fresh = await post({action:'state'});
        if (revision === cfg.revision && (fresh.revision !== revision ||
            JSON.stringify(fresh.sources) !== JSON.stringify(cfg.sources) || !!fresh.hidden_rule !== !!cfg.hidden_rule)) {
          throw Error('ptz_busy');
        }
      } catch (err) {
        if (run !== generation) return;
        document.getElementById('nvr-save-position').close();
        clearForm();
        result.textContent = report(err);
        return;
      }
      watch(run);
    }, 15000);
  }
  document.addEventListener('visibilitychange', () => {
    clearTimeout(watcher);
    if (dialog.open && !document.hidden && !form.hidden) watch(generation);
  });
  dialog.onclose = () => {
    ++generation;
    clearTimeout(watcher);
    controller.abort();
    clearForm();
    context.closed?.();
    cfg = null;
  };
  window.ptzEditorTools.open = async options => {
    if (dialog.open) return;
    const run = ++generation;
    context = options;
    controller = new AbortController();
    clearForm();
    form.inert = false;
    result.textContent = '…';
    field('camera').textContent = options.name || '';
    field('device').hidden = !options.device;
    if (options.device) field('device').href = options.device;
    else field('device').removeAttribute('href');
    field('refresh').hidden = !options.tracking;
    dialog.showModal();
    try {
      cfg = await post({action:'state', previews:1});
      tracking = null;
      field('timezone').textContent = cfg.timezone || '';
      route = [...(cfg.patrol || [])];
      for (const id of ['mode','delay','interval','schedule','event']) field(id).value = cfg[id] ?? '';
      field('reconnect').checked = !!cfg.reconnect;
      choices(field('trigger'), cfg.sources, cfg.trigger, '–');
      // The source can disappear between checking the rule and building its
      // choices. An empty select must never become an implicit unlink.
      const unavailable = cfg.hidden_rule || (cfg.trigger && !field('trigger').value);
      field('events').hidden = !!unavailable || !Object.keys(cfg.sources || {}).length;
      field('hidden-rule').hidden = !unavailable;
      field('events').open = !!cfg.trigger;
      field('position').textContent = field('checked').textContent = '';
      field('probe').disabled = false;
      views(false);
      form.hidden = false;
      result.textContent = '';
      dialog.scrollTop = 0;
      readTracking('status');
      watch(run);
    } catch (err) { if (run === generation) result.textContent = report(err); }
  };
  if (editor) editor.onclick = () => window.ptzEditorTools.open({...editor.dataset, valid:() => true});
})();
