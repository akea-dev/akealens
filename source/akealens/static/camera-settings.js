'use strict';

(() => {
  const page = document.querySelector('[data-edit-guard]');
  if (!page) return;
  const nav = page.querySelector('.camera-tabs');
  if (nav) {
    const links = Array.from(nav.querySelectorAll('a'));
    const panels = links.map(link => document.getElementById(link.getAttribute('aria-controls')));
    const picker = page.querySelector('.camera-picker');
    nav.setAttribute('role', 'tablist');
    links.forEach(link => link.setAttribute('role', 'tab'));
    panels.forEach(panel => panel.setAttribute('role', 'tabpanel'));

    function show() {
      // Older links can point to controls inside a tab, e.g. #talk or #network.
      const target = document.getElementById(location.hash.slice(1));
      const current = target?.closest('[data-camera-panel]') || panels[0];
      panels.forEach((panel, i) => {
        panel.hidden = panel !== current;
        links[i].setAttribute('aria-selected', String(!panel.hidden));
        links[i].tabIndex = panel.hidden ? -1 : 0;
      });
      if (target?.tagName === 'DETAILS') target.open = true;
      if (target?.id === 'network') target.querySelector('.setting-help-trigger')?.click();
      for (const camera of picker?.querySelectorAll('a') || []) {
        camera.setAttribute('href', camera.pathname + '#' + current.id);
      }
      const next = document.querySelector('.language-form input[name="next"]');
      if (next) next.value = nav.dataset.cameraUrl + '#' + current.id;
    }
    function activate(link) {
      if (location.hash !== link.hash) history.pushState(null, '', nav.dataset.cameraUrl + link.hash);
      show();
      link.focus();
    }
    nav.addEventListener('keydown', event => {
      const index = links.indexOf(event.target);
      if (index < 0) return;
      const move = {ArrowRight:index + 1, ArrowLeft:index - 1, Home:0, End:links.length - 1, ' ':index};
      if (!Object.hasOwn(move, event.key)) return;
      event.preventDefault();
      activate(links[(move[event.key] + links.length) % links.length]);
    });
    nav.addEventListener('click', event => {
      const link = event.target.closest('a');
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      activate(link);
    });
    picker?.addEventListener('click', event => {
      if (event.target.closest('a[aria-current]')) {
        event.preventDefault();
        picker.open = false;
      }
    });
    window.addEventListener('hashchange', show);
    show();
    // Wrapped tabs and long site names can push the pause notice below
    // the fold. Scroll only as far as needed to show it beside the retry.
    if (location.hash === '#overview') {
      const notice = page.querySelector('[data-camera-paused]');
      if (notice) window.addEventListener('pageshow', () => notice.scrollIntoView({block: 'nearest'}), {once: true});
    }
  }

  for (const select of page.querySelectorAll('[data-credential-target], [data-profile-edit] select[name=source]')) {
    const fields = select.dataset.credentialTarget ? document.getElementById(select.dataset.credentialTarget)
                                                  : select.form.querySelector('fieldset');
    const copy = select.closest('[data-source]')?.querySelector('[data-copy-consent]');
    function update() {
      fields.hidden = fields.disabled = select.dataset.credentialTarget ? select.value !== 'individual' : !!select.value;
      if (copy) {
        const token = select.selectedOptions[0]?.dataset.consent;
        const box = copy.querySelector('input');
        copy.hidden = box.disabled = !token;
        box.checked = false;
        box.value = token || '';
      }
    }
    select.addEventListener('change', update);
    if (copy) {
      for (const target of ['host', 'name']) select.form.elements[target].addEventListener('input', update);
      window.addEventListener('pageshow', update);
    }
    update();
  }

  const audio = page.querySelector('#native_audio');
  if (audio) {
    const effective = () => audio.value === 'inherit' ? audio.dataset.default : audio.value;
    const initial = effective();
    audio.addEventListener('change', () => {
      page.querySelector('[data-audio-change]').hidden = initial === effective();
    });
  }

  const forecast = page.querySelector('[data-camera-forecast]');
  if (forecast) {
    const data = JSON.parse(forecast.dataset.cameraForecast);
    const stream = page.querySelector('#stream');
    const policy = page.querySelector('#motion_events');
    const number = new Intl.NumberFormat(window.akealensLocale, {maximumFractionDigits:1});
    function updateGrowth() {
      forecast.hidden = forecast.dataset.continuous !== '1' && policy?.value !== 'Continuous';
      if (forecast.hidden) return;
      const changed = stream.value !== data.stream;
      const own = changed ? data.fallback_daily : data.camera_daily;
      const total = data.daily - data.camera_daily + own;
      const valid = [own, total, data.daily, data.camera_daily].every(v => Number.isFinite(v) && v > 0);
      const history = !changed && data.historical;
      forecast.querySelector('[data-camera-growth]').textContent = !valid ?
        window.akealensT('capacity_unavailable') : window.akealensT('camera_daily', {size:number.format(own)});
      forecast.querySelector('[data-combined-growth]').textContent = valid ?
        window.akealensT('camera_combined', {size:number.format(total),
          count:data.assumed + (changed && data.historical ? 1 : 0)}) : '';
      forecast.querySelector('[data-growth-source]').textContent = valid ?
        window.akealensT(history ? 'camera_history' : 'camera_assumption') : '';
    }
    stream.addEventListener('change', updateGrowth);
    policy?.addEventListener('change', updateGrowth);
    updateGrowth();
  }

  // Switching tabs preserves the DOM. Leaving the page or saving another form
  // needs confirmation. Do not store edits in web storage or send a preview.
  const dirty = new Set();
  function guard(event) {
    event.preventDefault();
    event.returnValue = true;
  }
  function track(event) {
    const form = event.target.form;
    if (!form) return;
    const edited = Array.from(form.elements).some(input => {
      if (input.matches(':disabled')) return false;
      if (input.type === 'checkbox' || input.type === 'radio') return input.checked !== input.defaultChecked;
      if (input.tagName === 'SELECT') {
        const initial = Array.from(input.options).findIndex(option => option.defaultSelected);
        return input.selectedIndex !== Math.max(0, initial);
      }
      return input.tagName === 'INPUT' && input.value !== input.defaultValue;
    });
    for (const old of dirty) if (!old.isConnected) dirty.delete(old);
    if (edited) dirty.add(form);
    else dirty.delete(form);
    if (form.closest('[data-camera-panel]') || form.hasAttribute('data-camera-create')) {
      let notice = form.querySelector('[data-form-dirty]');
      if (!notice) {
        notice = document.createElement('span');
        notice.dataset.formDirty = '';
        notice.setAttribute('role', 'status');
        (form.querySelector('.tapo-save') || form).append(notice);
      }
      notice.textContent = edited ? window.akealensT('camera_unsaved') : '';
      notice.hidden = !edited;
      for (const tag of page.querySelectorAll('[data-panel-dirty]')) {
        const panel = document.getElementById(tag.parentElement.getAttribute('aria-controls'));
        tag.hidden = !Array.from(dirty).some(other => panel.contains(other));
      }
    }
    if (dirty.size) window.addEventListener('beforeunload', guard);
    else window.removeEventListener('beforeunload', guard);
  }
  page.addEventListener('input', track);
  page.addEventListener('change', track);
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!dirty.size || !link || event.defaultPrevented || link.getAttribute('href').startsWith('#') ||
        event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (!confirm(window.akealensT('camera_discard'))) event.preventDefault();
    else window.removeEventListener('beforeunload', guard);
  });
  // A successful response reloads the entire editor, including the other
  // panels. Leave the tab links usable but freeze every editable form until
  // navigation commits or the request can be retried.
  let saving = false;
  document.addEventListener('submit', async event => {
    if (event.defaultPrevented) return;
    if (saving) {
      event.preventDefault();
      return;
    }
    const form = event.target;
    if (Array.from(dirty).some(other => form !== other) && !confirm(window.akealensT('camera_discard'))) {
      event.preventDefault();
      return;
    }
    if (!form.matches('[data-connection-review], [data-recording-review], [data-camera-create], [data-camera-local], [data-camera-write]')) {
      window.removeEventListener('beforeunload', guard);
      return;
    }
    event.preventDefault();
    if (form.inert) return;
    const data = new FormData(form, event.submitter);
    const orientation = form.elements.ptz_inverted;
    if (orientation && !orientation.disabled && !orientation.checked) data.set('ptz_inverted', '0');
    // Named controls (the device's "action" button) shadow form.action.
    const endpoint = form.getAttribute('action');
    const send = async () => {
      const response = await fetch(endpoint, {method:'POST', body:data, headers:{'X-Review':'camera'}});
      if (response.redirected) throw Error();
      if (!response.ok) {
        if (response.headers.get('content-type')?.includes('application/json')) return response.json();
        if (response.status === 409) return {error:window.akealensT('camera_edit_stale')};
        const error = new DOMParser().parseFromString(await response.text(), 'text/html')
          .querySelector('main .alert-danger');
        if (error) return {error:error.textContent.trim()};
        throw Error();
      }
      return response.json();
    };
    const controls = page.querySelectorAll('form :is(input, select, textarea, button):enabled');
    saving = true;
    page.setAttribute('aria-busy', 'true');
    controls.forEach(control => { control.disabled = true; });
    function unlock() {
      controls.forEach(control => { control.disabled = false; });
      page.removeAttribute('aria-busy');
      saving = false;
    }
    let leaving = false;
    try {
      let result = await send();
      if (result.review) {
        if (!confirm(result.warning)) return;
        data.set('review', result.review);
        result = await send();
      }
      if (result.error) return alert(result.error);
      if (!result.saved) throw Error();
      window.removeEventListener('beforeunload', guard);
      // A hash-only change does not fetch the saved values or retry notice.
      const target = new URL(result.target || endpoint + '#connection', location.href);
      // Even a rename can leave a previous connection failure unresolved.
      if (form.matches('[data-connection-review]') && page.querySelector('[data-camera-paused]')) {
        target.hash = 'overview';
      }
      if (location.pathname === target.pathname) {
        // Restoring the submit button's scroll position can hide the retry action.
        if (target.hash === '#overview') history.scrollRestoration = 'manual';
        history.replaceState(null, '', target);
        location.reload();
      } else location.assign(target);
      leaving = true;
      window.addEventListener('pageshow', unlock, {once: true});
    } catch {
      alert(window.akealensT('settings_invalid'));
    } finally {
      if (!leaving) unlock();
    }
  });
})();
