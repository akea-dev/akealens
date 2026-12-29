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
