(() => {
  const section = document.querySelector('[data-capacity]');
  if (!section) return;
  function revealDetails() {
    const target = location.hash.slice(1);
    if (/^(camera-\d+|remote-access)$/.test(target)) {
      const detail = document.getElementById(target);
      if (detail instanceof HTMLDetailsElement) detail.open = true;
    }
  }
  revealDetails();
  window.addEventListener('hashchange', revealDetails);

  function message(role, name) {
    const node = document.createElement('p');
    node.setAttribute('role', role);
    node.dataset[name] = '';
    node.hidden = true;
    if (role === 'alert') node.className = 'check-error';
    section.prepend(node);
    return node;
  }
  const refreshError = message('alert', 'capacityRefreshError');
  const actionError = message('alert', 'capacityActionError');
  const pending = message('status', 'capacityPending');
  function show(node, text = '') {
    node.textContent = text;
    node.hidden = !text;
  }

  let timer;
  let revision = 0;
  let submitting = false;
  let retry = false;
  function schedule() {
    clearTimeout(timer);
    if (!submitting && (retry || section.querySelector('[data-running="yes"]'))) {
      timer = setTimeout(refresh, 3000);
    }
  }

  async function refresh() {
    const request = ++revision;
    clearTimeout(timer);
    const oldResult = section.querySelector('[data-capacity-result]');
    const quality = oldResult.querySelector('select[name="quality"]')?.value || oldResult.dataset.quality;
    const url = new URL(section.dataset.fragment, location.href);
    if (quality) url.searchParams.set('quality', quality);
    try {
      const response = await fetch(url, {
        cache: 'no-store', signal: AbortSignal.timeout(15000)
      });
      if (!response.ok || response.redirected) throw new Error('capacity fragment response');
      const documentFragment = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (request !== revision) return;
      const result = documentFragment.querySelector('[data-capacity-result]');
      const old = section.querySelector('[data-capacity-result]');
      if (!result || !old) throw new Error('capacity fragment missing');
      const focused = section.contains(document.activeElement) && document.activeElement;
      const focusedAction = focused instanceof HTMLButtonElement && focused.value;
      // Keep the opt-in across a resolution change, never apply it to another run.
      const sizing = result.querySelector('input[name="size_ram"]');
      if (sizing && !sizing.disabled && !submitting) sizing.checked = !!old.querySelector('input[name="size_ram"]:checked');
      result.querySelectorAll('[data-capacity-details]').forEach(detail => {
        const previous = old.querySelector('[data-capacity-details="' + detail.dataset.capacityDetails + '"]');
        if (previous) detail.open = previous.open;
      });
      old.replaceWith(result);
      window.akealensLocalTimes?.(result);
      if (focused instanceof HTMLSelectElement) result.querySelector('select[name="quality"]')?.focus();
      if (focused instanceof HTMLInputElement && focused.name === 'size_ram') sizing?.focus();
      if (focusedAction) result.querySelector('button[value="' + CSS.escape(focusedAction) + '"]')?.focus();
      const overview = document.querySelector('[data-capacity-overview]');
      if (overview) overview.textContent = result.dataset.overview;
      retry = false;
      show(refreshError);
    } catch {
      if (request !== revision) return;
      retry = true;
      show(refreshError, window.akealensT('capacity_refresh_error'));
    } finally {
      if (request === revision) schedule();
    }
  }

  section.addEventListener('change', event => {
    if (event.target.matches('[data-capacity-form] select[name="quality"]')) refresh();
  });

  section.addEventListener('submit', async event => {
    const form = event.target.closest('[data-capacity-form]');
    if (!form || !event.submitter) return;
    event.preventDefault();
    if (submitting) return;
    submitting = true;
    ++revision; // discard an in-flight poll from before this action
    clearTimeout(timer);
    show(actionError);
    show(pending, window.akealensT('capacity_submitting'));
    const controls = Array.from(form.querySelectorAll('button, select, input[type=checkbox]'), control => [control, control.disabled]);
    try {
      const payload = new FormData(form, event.submitter);
      controls.forEach(([control]) => { control.disabled = true; });
      // Named submit controls ("action") shadow the native form.action property.
      const response = await fetch(form.getAttribute('action'), {
        method: 'POST', headers: { Accept: 'application/json' }, body: payload,
        signal: AbortSignal.timeout(15000)
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok) {
        show(actionError, window.akealensT('capacity_action_error') + ' (HTTP ' + response.status + ')');
      }
    } catch {
      show(actionError, window.akealensT('capacity_action_error'));
    } finally {
      // Never automatically repeat a POST: the server may already have accepted it.
      // Reconcile with the actual run state, including after an ambiguous failure.
      await refresh();
      controls.forEach(([control, disabled]) => { if (control.isConnected) control.disabled = disabled; });
      show(pending);
      submitting = false;
      schedule();
    }
  });

  schedule();
})();
