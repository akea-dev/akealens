(() => {
  const form = document.getElementById('nas-form');
  const fields = form.elements;
  const output = form.querySelector('output');
  const overflow = form.querySelector('[data-nas-overflow]');
  const descriptions = overflow.querySelectorAll('[data-overflow-mode]');
  function update() {
    const mode = fields.mode.value;
    form.querySelector('[data-nas-fields]').hidden = mode === 'local';
    overflow.hidden = mode !== 'backup' && mode !== 'archive';
    for (const text of descriptions) text.hidden = text.dataset.overflowMode !== mode;
    output.textContent = '';
  }
  fields.mode.addEventListener('change', update);
  form.addEventListener('input', () => { output.textContent = ''; });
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
