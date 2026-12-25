(() => {
  const tools = document.currentScript.dataset.tools;
  if (['#ping_history', '#recorder-diagnostics'].includes(location.hash))
    location.replace(tools + location.hash);
  for (const field of document.querySelectorAll('.settings-field')) {
    const input = field.querySelector('select,input:not([type=hidden])');
    const hint = field.querySelector('[data-impact]');
    if (!input || !hint) continue;
    const value = () => input.type === 'checkbox' ? input.checked :
      input.type === 'number' ? input.valueAsNumber : input.value;
    const initial = value();
    const refresh = () => { hint.hidden = initial === value(); };
    field.addEventListener('input', refresh);
    field.addEventListener('change', refresh);
    field.addEventListener('click', () => queueMicrotask(refresh));
  }
})();
