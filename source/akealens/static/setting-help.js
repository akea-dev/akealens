/* Accessible, tap-friendly contextual explanations; never changes form values. */
(() => {
  'use strict';
  const dialog = document.getElementById('setting-help-dialog');
  if (!dialog) return;
  let opener = null;
  const close = () => { if (dialog.open) dialog.close(); };
  document.addEventListener('click', event => {
    const trigger = event.target.closest('.setting-help-trigger');
    if (!trigger) return;
    if (typeof dialog.showModal !== 'function') {
      window.alert(trigger.dataset.helpTitle + '\n\n' + trigger.dataset.helpText);
      return;
    }
    opener = trigger;
    dialog.querySelector('#setting-help-title').textContent = trigger.dataset.helpTitle;
    dialog.querySelector('#setting-help-text').textContent = trigger.dataset.helpText;
    if (!dialog.open) dialog.showModal();
    dialog.querySelector('.setting-help-close').focus();
  });
  dialog.querySelector('.setting-help-close').addEventListener('click', close);
  dialog.querySelector('.setting-help-done').addEventListener('click', close);
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
  });
  dialog.addEventListener('close', () => {
    if (opener && opener.isConnected) opener.focus();
    opener = null;
  });
})();
