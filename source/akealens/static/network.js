(() => {
  const form = document.getElementById('nas-form');
  const fields = form.elements;
  const output = form.querySelector('output');
  function update() {
    form.querySelector('[data-nas-fields]').hidden = fields.mode.value === 'local';
    fields.overflow.parentElement.hidden = fields.mode.value === 'primary';
    output.textContent = '';
  }
  form.addEventListener('input', update);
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
