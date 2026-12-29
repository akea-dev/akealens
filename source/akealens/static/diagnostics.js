(() => {
  const health = document.querySelector('[data-diagnostics-health]');
  const historyPanel = document.getElementById('live-history');
  const preference = document.getElementById('advanced-diagnostics');
  if (preference?.dataset.enabled === '0') {
    try { sessionStorage.removeItem('live-path-' + preference.dataset.viewer); } catch {}
    if ('BroadcastChannel' in window) {
      const channel = new BroadcastChannel('akealens-diagnostics-' + preference.dataset.viewer);
      channel.postMessage('off');
      channel.close();
    }
  }
  if (!health) return;
  if (historyPanel) {
    try {
      const rows = JSON.parse(sessionStorage.getItem('live-path-' + historyPanel.dataset.viewer) || '[]');
      for (const row of rows.slice(-16).reverse()) {
        const item = document.createElement('li');
        item.textContent = row;
        historyPanel.querySelector('ol').append(item);
        historyPanel.hidden = false;
      }
    } catch {} // Storage may be disabled.
  }
  const revealAnchor = () => {
    const id = location.hash.slice(1);
    if (id === 'advanced-diagnostics' && health.dataset.profileUrl) {
      location.replace(health.dataset.profileUrl);
      return;
    }
    if (id === 'system-performance' && !health.hidden) {
      const target = new URL(location.href);
      target.searchParams.set('tab', 'performance');
      location.replace(target);
      return;
    }
    let node = document.getElementById(id);
    while (node && node !== health) {
      if (node.tagName === 'DETAILS') node.open = true;
      node = node.parentElement;
    }
  };
  revealAnchor();
  window.addEventListener('hashchange', revealAnchor);
  if (health.hidden) return;
  const refresh = async () => {
    if (document.hidden) return;
    try {
      const response = await fetch(health.dataset.diagnosticsHealth, {cache: 'no-store'});
      if (!response.ok || response.redirected) return;
      const update = new DOMParser().parseFromString(await response.text(), 'text/html');
      for (const incoming of update.querySelectorAll('[data-health-live]')) {
        const current = health.querySelector(`[data-health-live="${CSS.escape(incoming.dataset.healthLive)}"]`);
        if (current && !current.contains(document.activeElement)) {
          current.replaceChildren(...incoming.childNodes);
          window.akealensLocalTimes?.(current);
        }
      }
    } catch {
      // Retain the previous snapshot timestamp during network interruptions.
    }
  };
  window.setInterval(refresh, 30000);
})();
