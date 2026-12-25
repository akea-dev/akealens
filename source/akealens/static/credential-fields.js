'use strict';

document.querySelectorAll('[data-credential-target]').forEach(select => {
  const fields = document.getElementById(select.dataset.credentialTarget);
  function update() {
    fields.hidden = fields.disabled = select.value === 'default';
  }
  select.addEventListener('change', update);
  update();
});
