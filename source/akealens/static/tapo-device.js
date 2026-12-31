'use strict';

(() => {
  const page = document.querySelector('[data-edit-guard]');
  if (!page) return;
  const t = window.akealensT;
  const pending = new Map();
  const controls = form => Array.from(form.querySelectorAll('[name^=set-], [name^=level-]'));
  const original = input => input.tagName === 'SELECT' ?
    Array.from(input.options).find(option => option.defaultSelected)?.value : input.defaultValue;
  const changed = input => input.type === 'radio' ? input.checked !== input.defaultChecked :
    original(input) !== input.value;

  function update(form) {
    let confirm = false;
    for (const row of form.querySelectorAll('[data-tapo-detector]')) {
      const off = row.querySelector('input[value=off]');
      if (!off) continue;
      if (off.checked && !off.defaultChecked) confirm = true;
      const level = row.querySelector('.tapo-level');
      if (level) level.hidden = level.querySelector('select').disabled = off.checked;
    }
    for (const row of form.querySelectorAll('[data-dependent]')) {
      row.hidden = row.dataset.dependent === 'mic' ?
        form.elements['set-mic_mute']?.value === 'on' : form.elements['set-day_night']?.value === 'off';
      for (const field of controls(row)) field.disabled = row.hidden;
    }
    for (const row of form.querySelectorAll('.tapo-row')) {
      const previous = controls(row).filter(el => !el.matches(':disabled') && changed(el) &&
        (el.type !== 'radio' || el.defaultChecked)).map(el => {
        if (el.type === 'radio') return el.labels[0].textContent.trim();
        if (el.options) return Array.from(el.options).find(option => option.defaultSelected)?.textContent;
        return el.defaultValue;
      });
      let hint = row.querySelector('[data-tapo-current]');
      if (previous.length) {
        if (!hint) {
          hint = document.createElement('small');
          hint.dataset.tapoCurrent = '';
          row.append(hint);
        }
        hint.textContent = [t('settings_current'), ...previous].join(' · ');
      } else hint?.remove();
    }
    const active = controls(form).filter(el => !el.matches(':disabled') && changed(el));
    const sensitive = active.filter(el => el.closest('[data-sensitive]'));
    const messages = confirm ? [t('camera_info_confirm')] : [];
    if (sensitive.length) {
      messages.push(t('tapo_consent') + ' · ' + form.dataset.cameraLabel);
      for (const row of form.querySelectorAll('[data-sensitive]')) {
        if (!sensitive.some(el => row.contains(el) || (row.closest('[data-plan]')?.contains(el)))) continue;
        const chosen = row.querySelector('input:checked');
        const value = chosen?.labels[0].textContent.trim() || row.querySelector('option:checked')?.textContent ||
          row.querySelector('[data-fixed]')?.textContent || row.querySelector('input')?.value;
        messages.push(row.querySelector('.settings-label').textContent + ' · ' + value);
      }
    }
    const warning = form.querySelector('[data-tapo-confirm]');
    const box = warning.querySelector('input');
    const summary = warning.querySelector('[data-consent-text]');
    if (summary.textContent !== messages.join('\n')) box.checked = false;
    summary.textContent = messages.join('\n');
    warning.hidden = box.disabled = !messages.length;
    box.required = !!messages.length;
    form.querySelector('[value=apply]').disabled = !active.length;
  }

  function bind(panel) {
    const form = panel.querySelector('[data-tapo]');
    if (!form) return;
    for (const name of ['input', 'change']) form.addEventListener(name, () => update(form));
    update(form);
  }
  const start = page.querySelector('#camera-controls');
  if (start) bind(start);

  // Keep edits in the browser across a manual read. A changed camera value
  // becomes the new baseline. A failed save never navigates away from a draft.
  function replace(panel, html, verified, focus) {
    const editor = panel.querySelector('[data-tapo]');
    const draft = editor ? controls(editor).filter(el => changed(el) && (el.type !== 'radio' || el.checked))
      .map(el => [el.name, el.value]) : [];
    const next = new DOMParser().parseFromString(html, 'text/html').querySelector('#camera-controls');
    const fresh = next.querySelector('[data-tapo]');
    if (!fresh) throw Error();
    for (const [name, value] of draft) {
      if (!verified) pending.set(name, value);
      else pending.delete(name);
    }
    if (pending.size) {
      for (const [name, value] of pending) {
        const field = fresh.elements.namedItem(name);
        if (field && (!field.options || Array.from(field.options).some(option => option.value === value))) {
          field.value = value;
          if (field.value === value) pending.delete(name);
        }
      }
      if (pending.size) {
        const warning = document.createElement('p');
        warning.className = 'alert alert-warning';
        warning.setAttribute('role', 'status');
        warning.textContent = t('tapo_pending');
        fresh.prepend(warning);
      }
    }
    panel.replaceWith(next);
    bind(next);
    fresh.querySelector('[name=checked]').dispatchEvent(new Event('change', {bubbles:true}));
    const feedback = next.querySelector('[role=status].alert') || next.querySelector('[value=read]');
    if (focus && feedback) {
      if (feedback.tagName !== 'BUTTON') feedback.tabIndex = -1;
      feedback.focus();
    }
  }
  document.addEventListener('akealens:tapo', event => {
    const panel = page.querySelector('#camera-controls');
    if (panel && !panel.inert) replace(panel, event.detail, false, false);
  });

  async function send(panel, form, data, sweep=false) {
    if (panel.inert || page.hasAttribute('aria-busy')) return;
    let focused = document.activeElement;
    const action = data.get('action');
    const maintenance = action === 'restart' || action === 'recovery';
    panel.inert = true;
    panel.setAttribute('aria-busy', 'true');
    const failed = message => {
      if (maintenance) {
        panel.querySelector('[data-recovery-panel]').hidden = false;
        panel.querySelector('[data-restart-result]').textContent = message;
        return;
      }
      if (!sweep && message !== t('camera_info_busy') && panel.querySelector('[data-tapo]')) {
        const stamp = panel.querySelector('.tapo-stamp');
        stamp.classList.remove('alert', 'alert-success');
        stamp.textContent = t('setup_stale') + ' · ' + message;
        panel.querySelector('.tapo-groups').disabled = true;
        panel.querySelector('[value=apply]').disabled = true;
      }
      alert(message);
    };
    try {
      const response = await fetch(form.getAttribute('action'), {
        method:'POST', body:data, headers:{'X-Review':'device'}
      });
      if (response.redirected || !response.headers.get('content-type')?.includes('application/json')) throw Error();
      const result = await response.json();
      if (result.error) return failed(result.error);
      if (!response.ok) throw Error();
      if (action === 'apply' && result.verified === true && result.read_required === true) {
        // The receipt verifies the submitted draft, not the old form or its
        // revision. Only an explicit read can supply a new editable snapshot.
        form.reset();
        form.hidden = true;
        form.querySelector('.tapo-groups').disabled = true;
        form.elements.checked.dispatchEvent(new Event('change', {bubbles:true}));
        panel.querySelector('.tapo-head [role=status]')?.remove();
        const stamp = panel.querySelector('.tapo-stamp');
        stamp.classList.add('alert', 'alert-success');
        stamp.setAttribute('role', 'status');
        stamp.textContent = result.message;
        stamp.tabIndex = -1;
        focused = stamp;
        return;
      }
      if (result.next_edit) form.setAttribute('action', result.next_edit);
      if (maintenance) {
        panel.querySelector('[data-recovery-panel]').hidden = false;
        panel.querySelector('[data-restart-result]').textContent = result.message;
        return;
      }
      if (sweep) {
        panel.querySelector('[data-sweep-feedback]').textContent = result.message;
        return;
      }
      replace(panel, result.html, result.verified, true);
    } catch {
      failed(t(action === 'restart' ? 'tapo_uncertain' : action === 'apply' ? 'tapo_pending' : 'camera_info_failed'));
    } finally {
      panel.inert = false;
      panel.removeAttribute('aria-busy');
      if (panel.contains(focused)) focused.focus({preventScroll:true});
    }
  }

  page.addEventListener('submit', event => {
    const form = event.target;
    if (!form.matches('[data-tapo], [data-tapo-read]')) return;
    event.preventDefault();
    if (!event.submitter) return;
    send(form.closest('#camera-controls'), form, new FormData(form, event.submitter));
  });
  page.addEventListener('click', event => {
    const maintenance = event.target.closest('[data-restart], [data-recovery]');
    if (maintenance && !maintenance.disabled) {
      const form = maintenance.form;
      const data = new FormData();
      data.set('csrf_token', form.elements.csrf_token.value);
      if (maintenance.hasAttribute('data-restart')) {
        if (!confirm([form.dataset.cameraLabel, t('tapo_restart'), t('tapo_maintenance_help')].join('\n'))) return;
        maintenance.disabled = true;
        data.set('ticket', maintenance.dataset.restart);
        data.set('checked', form.elements.checked.value);
        data.set('confirm', 'yes');
        data.set('action', 'restart');
      } else data.set('action', 'recovery');
      send(form.closest('#camera-controls'), form, data);
      return;
    }
    const button = event.target.closest('[data-sweep]');
    if (!button || button.disabled) return;
    const form = button.form;
    const direction = button.dataset.sweep;
    if (direction !== 'stop' && !confirm([form.dataset.cameraLabel, t('tapo_confirm_move')].join('\n'))) return;
    const data = new FormData();
    data.set('csrf_token', form.elements.csrf_token.value);
    data.set('checked', form.elements.checked.value);
    data.set('direction', direction);
    data.set('confirm', 'yes');
    data.set('action', 'sweep');
    send(form.closest('#camera-controls'), form, data, true);
  });
})();
