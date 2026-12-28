'use strict';

document.querySelectorAll('[data-manage-open]').forEach(button => {
  button.addEventListener('click', () => {
    const dialog = document.getElementById(button.dataset.manageOpen);
    dialog.showModal();
  });
});

document.querySelectorAll('.manage-dialog').forEach(dialog => {
  dialog.querySelector('[data-manage-close]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    dialog.querySelectorAll('input[type="password"]').forEach(field => { field.value = ''; });
  });
});
