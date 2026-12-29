(() => {
  const {tools, storage} = document.currentScript.dataset;
  // The URL fragment stays client-side. Preserve previously bookmarked editors.
  function storageBookmark() {
    if (storage && ['#nas', '#local-policy', '#settings_category_retention', '#settings_category_storage_protection',
                    '#local_keep_days', '#local_quota_gb', '#disk_min_free_gb'].includes(location.hash)) {
      location.replace(storage + location.hash);
    }
  }
  storageBookmark();
  window.addEventListener('hashchange', storageBookmark);
  if (tools && ['#ping_history', '#recorder-diagnostics'].includes(location.hash))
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
