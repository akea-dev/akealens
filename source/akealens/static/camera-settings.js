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
  }

  for (const select of page.querySelectorAll('[data-credential-target], [data-profile-edit] select[name=source]')) {
    const fields = select.dataset.credentialTarget ? document.getElementById(select.dataset.credentialTarget)
                                                  : select.form.querySelector('fieldset');
    function update() {
      fields.hidden = fields.disabled = select.dataset.credentialTarget ? select.value !== 'individual' : !!select.value;
    }
    select.addEventListener('change', update);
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
      if (input.type === 'checkbox') return input.checked !== input.defaultChecked;
      if (input.tagName === 'SELECT') {
        const initial = Array.from(input.options).findIndex(option => option.defaultSelected);
        return input.selectedIndex !== Math.max(0, initial);
      }
      return input.tagName === 'INPUT' && input.value !== input.defaultValue;
    });
    if (edited) dirty.add(form);
    else dirty.delete(form);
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
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (Array.from(dirty).some(other => form !== other) && !confirm(window.akealensT('camera_discard'))) {
      event.preventDefault();
      return;
    }
    if (!form.matches('[data-connection-review], [data-recording-review]')) {
      window.removeEventListener('beforeunload', guard);
      return;
    }
    event.preventDefault();
    if (form.inert) return;
    const data = new FormData(form);
    const send = async () => {
      const response = await fetch(form.action, {method:'POST', body:data, headers:{'X-Review':'camera'}});
      if (response.redirected) throw Error();
      if (response.status === 409) return {error:window.akealensT('camera_edit_stale')};
      if (!response.ok) {
        const error = new DOMParser().parseFromString(await response.text(), 'text/html')
          .querySelector('#manage-detail > .alert-danger');
        if (error) return {error:error.textContent.trim()};
        throw Error();
      }
      return response.json();
    };
    form.inert = true;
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
      const target = new URL(result.target || form.action + '#connection', location.href);
      if (location.pathname === target.pathname) {
        history.replaceState(null, '', target);
        location.reload();
      } else location.assign(target);
    } catch {
      alert(window.akealensT('settings_invalid'));
    } finally {
      form.inert = false;
    }
  });
})();
