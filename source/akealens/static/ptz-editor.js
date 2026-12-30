'use strict';
(() => {
  const {choices, menuButton, saveDialog, report, ordered} = window.ptzEditorTools;
  const t = key => window.akealensT(key);
  const field = id => document.getElementById('ptz-' + id);
  const dialog = field('editor'), editor = document.getElementById('edit-ptz');
  const form = field('options'), result = field('result');
  let cfg, route, tracking, kept, generation = 0;

  async function post(body, camera = false) {
    const run = generation;
    const headers = {'X-CSRF-Token': editor.dataset.csrf};
    if (camera) headers['X-Review'] = 'tracking';
    const response = await fetch(camera ? editor.dataset.tracking : editor.dataset.endpoint, {
      method:'POST', cache:'no-store', headers, body:new URLSearchParams({...body, csrf_token:editor.dataset.csrf})
    });
    if (run !== generation) throw Error();
    if (response.redirected || [401,403,404].includes(response.status)) throw Error('ptz_denied');
    const value = await response.json();
    if (!response.ok) throw Object.assign(Error(value.error), {status:response.status, detail:camera && value.error});
    return ordered(value);
  }
  function dependencies() {
    const mode = field('mode').value, trigger = field('trigger').value;
    field('note').hidden = mode !== 'camera';
    field('link-box').hidden = mode !== 'preset';
    field('return-options').hidden = mode === 'camera';
    field('delay').disabled = mode === 'camera';
    field('trigger-options').hidden = !trigger;
    const conflicts = field('conflicts');
    conflicts.replaceChildren();
    if (tracking === 'on') {
      const explain = key => {
        const message = document.createElement('p');
        message.textContent = t(key);
        conflicts.append(message);
      };
      if (route.length) explain('ptz_tracking_patrol');
      if (mode !== 'camera' && (+field('delay').value || field('reconnect').checked)) explain('ptz_tracking_home');
      if (trigger) explain('ptz_tracking_event');
    }
    field('tracking-actions').hidden = tracking !== 'on' || kept;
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
      const {status, checked, html} = await post(body, true);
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
      row.append(label, menuButton(item, () => saveDialog(cfg, 'menu', async body => {
        const updated = await post(body);
        cfg = {...cfg, ...updated};
        route = route.filter(key => key in cfg.presets);
        views(true);
      }, id)));
      field('stops').append(row);
    }
    sequence();
  }
  form.oninput = dependencies;
  form.onsubmit = async event => {
    event.preventDefault();
    const body = {action:'configure', revision:cfg.revision, patrol:route.join(',')};
    for (const id of ['mode','interval','schedule','event']) body[id] = field(id).value;
    if (body.mode !== 'camera') {
      body.delay = field('delay').value;
      body.reconnect = Number(field('reconnect').checked);
    }
    if (body.mode === 'preset') body.linked = field('linked').value;
    if (!field('events').hidden) {
      body.trigger = field('trigger').value || '0';
      body.target = field('target').value;
    }
    const run = generation;
    form.inert = true;
    result.textContent = '…';
    try {
      await post(body);
      dialog.close();
    } catch (err) { if (run === generation) result.textContent = report(err); }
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
  dialog.onclose = () => { ++generation; };
  editor.onclick = async () => {
    const run = ++generation;
    form.hidden = true;
    form.inert = false;
    result.textContent = '…';
    dialog.showModal();
    try {
      cfg = await post({action:'state'});
      tracking = null;
      route = [...(cfg.patrol || [])];
      for (const id of ['mode','delay','interval','schedule','event']) field(id).value = cfg[id] ?? '';
      field('reconnect').checked = !!cfg.reconnect;
      choices(field('trigger'), cfg.sources, cfg.trigger, '–');
      field('events').hidden = !Object.keys(cfg.sources || {}).length && !cfg.trigger;
      field('events').open = !!cfg.trigger;
      field('position').textContent = field('checked').textContent = '';
      field('probe').disabled = false;
      views(false);
      form.hidden = false;
      result.textContent = '';
      dialog.scrollTop = 0;
      readTracking('status');
    } catch (err) { if (run === generation) result.textContent = report(err); }
  };
})();
