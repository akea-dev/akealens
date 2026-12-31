(() => {
  const form = document.getElementById('nas-form');
  const fields = form.elements;
  const output = form.querySelector('output');
  const overflow = form.querySelector('[data-nas-overflow]');
  const descriptions = overflow.querySelectorAll('[data-overflow-mode]');
  const confirmation = form.querySelector('[data-confirm]');
  const savedMode = fields.mode.value;
  function update() {
    const mode = fields.mode.value;
    form.querySelector('[data-nas-fields]').hidden = mode === 'local';
    overflow.hidden = mode !== 'backup' && mode !== 'archive';
    for (const input of form.querySelectorAll('[data-nas-fields] input')) {
      input.disabled = !!input.closest('[hidden]');
    }
    const risk = mode !== 'local' && (mode !== savedMode ||
      fields.days.valueAsNumber < Number(fields.days.defaultValue) ||
      (!overflow.hidden && fields.overflow.checked && !fields.overflow.defaultChecked) ||
      ['host', 'share', 'folder'].some(k => fields[k].value !== fields[k].defaultValue));
    confirmation.hidden = !risk;
    fields.confirm.required = risk;
    fields.confirm.checked = false;
    for (const text of descriptions) {
      text.hidden = text.dataset.overflowMode !== mode;
      if (text.hidden) continue;
      const help = overflow.querySelector('[data-help-key=nas_overflow]');
      help.dataset.helpTitle = text.textContent;
      help.dataset.helpText = text.dataset.description;
      help.setAttribute('aria-label', text.dataset.label);
    }
    output.textContent = '';
  }
  form.addEventListener('input', event => { if (event.target !== fields.confirm) update(); });
  form.addEventListener('formdata', ({formData}) => {
    for (const input of [fields.overflow, fields.require_encryption]) {
      if (!input.disabled && !input.checked && input.defaultChecked) formData.set(input.name, '0');
    }
  });
  update();
  form.addEventListener('submit', async event => {
    if (event.submitter?.value !== 'test') return;
    event.preventDefault();
    const body = new FormData(form);
    body.set('action', 'test');
    event.submitter.disabled = true;
    output.textContent = '…';
    try {
      const response = await fetch(form.getAttribute('action'), {method: 'POST', body, headers: {Accept: 'application/json'}});
      const result = await response.json();
      output.textContent = result.message;
      output.classList.toggle('alert-warning', !result.security?.encrypted);
    } catch {
      output.textContent = output.dataset.error;
    } finally {
      event.submitter.disabled = false;
    }
  });
})();
