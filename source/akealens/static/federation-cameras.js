'use strict';
// The local player is usable immediately, even on a cold inventory or a slow VPN.
((endpoint) => {
  const select = document.getElementById('nvr-camera');
  let timer, busy = false;

  function update({cameras, pending}) {
    if (!select) {
      // A viewer with only remote grants initially has no player markup.
      if (cameras.length) location.reload();
      return;
    }
    const groups = new Map(Array.from(select.querySelectorAll('optgroup[data-site]'),
      group => [group.dataset.site, group]));
    const previous = new Map(Array.from(select.querySelectorAll('option[data-site]'),
      option => [option.value, option]));
    const current = select.selectedOptions[0];
    let changed = false, toolsChanged = false;
    for (const camera of cameras) {
      const {site, id} = camera;
      const key = site + '.' + id;
      let group = groups.get(site);
      if (!group) {
        group = document.createElement('optgroup');
        group.dataset.site = site;
        groups.set(site, group);
        select.append(group);
      }
      group.label = camera.siteName;
      let option = previous.get(key);
      if (!option) {
        option = new Option('', key);
        const base = '/federation/' + encodeURIComponent(site);
        const live = base + '/cameras/' + encodeURIComponent(id);
        Object.assign(option.dataset, {
          site, offline: '0', timeline: base + '/api/timeline/' + id,
          export: base + '/api/export/' + id, start: live + '/live/start',
          webrtc: live + '/webrtc', ptz: live + '/live/ptz',
        });
        group.append(option);
      }
      previous.delete(key);
      const grants = camera.grants.join(' ');
      const files = camera.files ? '1' : '0';
      const exportEnabled = camera.exportEnabled === false ? '0' : '1';
      const exportHours = String(camera.exportHours || '');
      if (current === option && (option.dataset.exportEnabled !== exportEnabled ||
          option.dataset.exportHours !== exportHours)) changed = true;
      option.dataset.exportEnabled = exportEnabled;
      option.dataset.exportHours = exportHours;
      const managed = camera.managed ? '1' : '0';
      const enabled = camera.enabled ? '1' : '0';
      if (current === option && (enabled !== option.dataset.enabled || managed !== (option.dataset.managed || '0'))) {
        changed = true;
      }
      if (current === option && (grants !== option.dataset.grants || option.dataset.files !== files)) {
        const playback = value => value.split(' ').filter(k => k !== 'delete' && k !== 'purge').sort().join(' ');
        if (playback(grants) !== playback(option.dataset.grants)) changed = true;
        else toolsChanged = true;
      }
      option.dataset.files = files;
      option.dataset.grants = grants;
      option.dataset.enabled = enabled;
      option.dataset.managed = managed;
      option.textContent = camera.siteName + ' · ' + camera.name;
    }
    for (const option of previous.values()) {
      if (option === current) {
        // Do not replace an active remote selection during its refresh.
        if (pending) continue;
        // Drop the old player and its cached metadata after loss of access.
        location.reload();
        return;
      }
      option.remove();
    }
    for (const group of groups.values()) if (!group.children.length) group.remove();
    if (changed) select.dispatchEvent(new Event('change'));
    else if (toolsChanged) select.dispatchEvent(new Event('archive-rights'));
  }

  async function poll() {
    clearTimeout(timer);
    if (document.hidden || busy) return;
    busy = true;
    let wait = 30000;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 7000);
    try {
      const response = await fetch(endpoint, {
        credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      });
      if (response.redirected || response.status === 401) {
        location.assign('/login');
        return;
      }
      if (!response.ok) return;
      const inventory = await response.json();
      update(inventory);
      if (inventory.pending) wait = 1000;
      if (!inventory.active) wait = 0;
    } catch (_) {
      // The active player's own authorization and retry handling stay independent.
    } finally {
      clearTimeout(timeout);
      busy = false;
      if (wait && !document.hidden) timer = setTimeout(poll, wait);
    }
  }

  document.addEventListener('visibilitychange', poll);
  window.addEventListener('pageshow', event => { if (event.persisted) poll(); });
  poll();
})(document.currentScript.dataset.inventory);
