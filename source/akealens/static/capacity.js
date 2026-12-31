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
  if (!section.querySelector('[data-capacity-result]')) return;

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

  function fragmentUrl() {
    const oldResult = section.querySelector('[data-capacity-result]');
    const quality = oldResult.querySelector('select[name="quality"]')?.value || oldResult.dataset.quality;
    const url = new URL(section.dataset.fragment, location.href);
    if (quality) url.searchParams.set('quality', quality);
    return url;
  }

  function focusSelector(old) {
    const active = document.activeElement;
    if (!old.contains(active)) return;
    if (active.matches('select')) return 'select[name="quality"]';
    if (active.matches('summary')) {
      const key = active.parentElement.dataset.capacityDetails;
      return '[data-capacity-details="' + CSS.escape(key) + '"] > summary';
    }
    if (active.matches('[data-help-key]')) return '[data-help-key="' + CSS.escape(active.dataset.helpKey) + '"]';
    if (active.matches('a')) return 'a[href="' + CSS.escape(active.getAttribute('href')) + '"]';
    if (active.matches('button')) return 'button[value="' + CSS.escape(active.value) + '"]';
  }

  // A hidden tab may defer the first read after a POST. Keep the form locked
  // until that read succeeds or reports a failure, even across tab switches.
  let lockedControls = null;
  function finishSubmission() {
    if (!lockedControls) return;
    for (const control of lockedControls) {
      if (control.isConnected) control.disabled = false;
    }
    lockedControls = null;
    show(pending);
  }

  function render(fragment) {
    const result = fragment.querySelector('[data-capacity-result]');
    const old = section.querySelector('[data-capacity-result]');
    if (!result || !old) throw new Error('capacity fragment missing');
    const focused = focusSelector(old);
    result.querySelectorAll('[data-capacity-details]').forEach(detail => {
      const previous = old.querySelector('[data-capacity-details="' + detail.dataset.capacityDetails + '"]');
      if (previous) detail.open = previous.open;
    });
    old.replaceWith(result);
    window.akealensLocalTimes?.(result);
    if (focused) result.querySelector(focused)?.focus({preventScroll: true});
    const overview = document.querySelector('[data-capacity-overview]');
    if (overview) overview.textContent = result.dataset.overview;
    show(refreshError);
    finishSubmission();
  }

  const status = window.akealensStatus.watch(section, {
    interval: 3000,
    running: () => section.querySelector('[data-running="yes"]'),
    url: fragmentUrl,
    render,
    onError() {
      show(refreshError, window.akealensT('capacity_refresh_error'));
      finishSubmission();
    },
    onDenied(response) {
      finishSubmission();
      show(refreshError, response.status === 403
        ? window.akealensT('Aktualisierung fehlgeschlagen') + ' (HTTP 403)'
        : window.akealensT('Sitzung abgelaufen. Bitte neu anmelden.'));
      for (const control of section.querySelectorAll('[data-capacity-form] :is(button, select)')) {
        control.disabled = true;
      }
    }
  });

  section.addEventListener('change', event => {
    if (!lockedControls && event.target.matches('[data-capacity-form] select[name="quality"]')) status.refresh();
  });

  section.addEventListener('submit', async event => {
    const form = event.target.closest('[data-capacity-form]');
    if (!form) return;
    event.preventDefault();
    if (!event.submitter || lockedControls || status.stopped) return;
    status.pause();
    show(actionError);
    show(pending, window.akealensT('capacity_submitting'));
    lockedControls = form.querySelectorAll('button:enabled, select:enabled, input[type=checkbox]:enabled');
    try {
      const payload = new FormData(form, event.submitter);
      for (const control of lockedControls) control.disabled = true;
      // Named submit controls ("action") shadow the native form.action property.
      const {response, denied} = await window.akealensStatus.request(form.getAttribute('action'), {
        method: 'POST', headers: { Accept: 'application/json' }, body: payload
      });
      if (denied) return status.stop(response);
      if (!response.ok) {
        show(actionError, window.akealensT('capacity_action_error') + ' (HTTP ' + response.status + ')');
      }
    } catch {
      show(actionError, window.akealensT('capacity_action_error'));
    } finally {
      // Never automatically repeat a POST: the server may already have accepted it.
      // Reconcile with the actual run state, including after an ambiguous failure.
      if (!status.stopped) status.refresh();
    }
  });
})();
