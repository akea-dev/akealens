'use strict';

// Preserve the previous checkmarks if sharing is switched off and back on
// before submitting. Unsharing still removes every grant on the server.
for (const camera of document.querySelectorAll('[data-share-camera]')) {
  const monitor = camera.querySelector('[data-monitor]');
  const scopes = camera.querySelector('[data-scopes]');
  const revoke = camera.querySelector('[data-revoke]');
  function refresh() {
    scopes.hidden = scopes.disabled = !monitor.checked;
    scopes.querySelector('[data-policy-warning]').hidden = !scopes.querySelector('[name^="control-"]').checked;
    if (revoke) revoke.hidden = monitor.checked;
  }
  camera.addEventListener('change', refresh);
  refresh();
}

for (const port of document.querySelectorAll('[data-https-port]')) {
  port.addEventListener('input', () => {
    const valid = !port.value || port.value === '443' ||
      (/^[0-9]+$/.test(port.value) && port.valueAsNumber >= 1024 && port.valueAsNumber <= 65535);
    port.setCustomValidity(valid ? '' : 'HTTPS · TCP · 443 / 1024–65535');
  });
}
