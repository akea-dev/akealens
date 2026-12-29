'use strict';

// The rights matrix uses multiple checkboxes with the same name.
for (const form of document.querySelectorAll('[data-site-share]')) {
  form.addEventListener('formdata', ({formData}) => {
    for (const input of form.querySelectorAll('[data-right]')) {
      if (input.defaultChecked && !input.checked && !input.matches(':disabled') && !input.closest('[hidden]')) {
        formData.append('off-' + input.name, input.value);
      }
    }
  });
}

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

for (const ip of document.querySelectorAll('[data-private-ip]')) {
  ip.addEventListener('input', () => {
    const octets = ip.value.trim().split('.');
    const [a, b] = octets.map(Number);
    const valid = octets.length === 4 && octets.every(v => /^(0|[1-9]\d{0,2})$/.test(v) && +v <= 255)
      && (a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168));
    ip.setCustomValidity(valid ? '' : 'IPv4 · 10.x.x.x / 172.16–31.x.x / 192.168.x.x');
  });
}

for (const port of document.querySelectorAll('[data-https-port]')) {
  port.addEventListener('input', () => {
    const valid = !port.value || port.value === '443' ||
      (/^[0-9]+$/.test(port.value) && port.valueAsNumber >= 1024 && port.valueAsNumber <= 65535);
    port.setCustomValidity(valid ? '' : 'HTTPS · TCP · 443 / 1024–65535');
  });
}
