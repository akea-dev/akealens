// Native forms omit both unchecked and unavailable controls. Only send
// an explicit off for a rendered, editable checkbox that was switched off.
for (const form of document.querySelectorAll('form.settings-form, #advanced-diagnostics')) {
  form.addEventListener('formdata', ({formData}) => {
    for (const input of form.querySelectorAll('input[name], select[name]')) {
      if (input.type === 'hidden') continue;
      if (input.matches(':disabled') || input.closest('[hidden]')) {
        formData.delete(input.name);
      } else if (input.type === 'checkbox' && input.defaultChecked && !input.checked) {
        formData.set(input.name, '0');
      }
    }
  });
}

for (const form of document.querySelectorAll('.settings-form')) {
  const field = key => form.querySelector('[data-option="' + key + '"]');
  function hide(keys, hidden) {
    for (const key of keys) {
      const container = field(key);
      if (!container) continue;
      container.hidden = hidden;
      const input = form.elements.namedItem(key);
      if (!input.dataset.savedDisabled) input.dataset.savedDisabled = input.disabled ? 'yes' : 'no';
      input.disabled = hidden || input.dataset.savedDisabled === 'yes';
    }
  }
  function refresh() {
    const f = form.elements;
    if (f.motion_events) {
      const continuous = f.motion_events.value === 'Continuous';
      form.querySelector('[data-when="continuous"]').hidden = !continuous;
      hide(['motion_pre_seconds', 'motion_post_seconds'], continuous);
    }
    if (f.ram_buffer_enabled) hide(['ram_buffer_mib'], !f.ram_buffer_enabled.checked);
    if (f.turn_enabled) hide(['turn_ttl_seconds', 'turn_tls_enabled'], !f.turn_enabled.checked);
    if (f.go2rtc_enabled) hide(['go2rtc_lan_ip'], !f.go2rtc_enabled.checked);
    if (f.max_export_hours) hide(['max_export_hours', 'daily_export_retention_minutes'],
      form.querySelector('[data-saved-export]').value === '0');
  }
  form.addEventListener('change', refresh);
  refresh();
}
