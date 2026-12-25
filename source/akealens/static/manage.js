'use strict';

document.querySelectorAll('[data-manage-open]').forEach(button => {
  button.addEventListener('click', () => {
    const dialog = document.getElementById(button.dataset.manageOpen);
    const form = button.closest('[data-manage-last]');
    if (form && !form.querySelector('input[name="allowed"]:checked')) {
      const first = form.querySelector('input[name="allowed"]');
      first.setCustomValidity(form.dataset.manageLast);
      first.reportValidity();
      first.setCustomValidity('');
      return;
    }
    dialog.showModal();
  });
});

document.querySelectorAll('.manage-dialog').forEach(dialog => {
  dialog.querySelector('[data-manage-close]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    dialog.querySelectorAll('input[type="password"]').forEach(field => { field.value = ''; });
  });
});
