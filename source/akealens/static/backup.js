(() => {
  const dialog = document.querySelector('#backup-warning');
  const schedule = document.querySelector('[data-auto]');
  const restore = document.querySelector('#backup-restore');
  const language = document.documentElement.dataset.uiLocale;
  const weekday = new Intl.DateTimeFormat(language, {weekday: 'long', timeZone: 'UTC'});
  for (const item of schedule.elements.weekday.options) {
    item.textContent = weekday.format(Date.UTC(2024, 0, 1 + Number(item.value)));
  }
  const update = () => {
    const reuse = Boolean(schedule.elements.reuse?.checked);
    const group = schedule.querySelector('[data-destination]');
    group.hidden = reuse;
    for (const input of group.querySelectorAll('input')) input.disabled = reuse;
    schedule.elements.folder.required = reuse;
    schedule.querySelector('[data-day]').hidden = schedule.elements.frequency.value !== 'weekly';
  };
  update();
  schedule.addEventListener('change', update);
  for (const toggle of document.querySelectorAll('[data-show]')) {
    toggle.addEventListener('change', () => {
      for (const field of toggle.closest('.backup-passwords').querySelectorAll('input[name=backup_password], input[name=confirmation]')) {
        field.type = toggle.checked ? 'text' : 'password';
      }
    });
  }
  for (const form of document.querySelectorAll('[data-backup]')) {
    form.addEventListener('submit', async event => {
      const fields = form.elements;
      if (event.submitter?.value === 'test') {
        event.preventDefault();
        const status = form.querySelector('output');
        const data = new FormData(form);
        data.set('action', 'test');
        data.delete('backup_password');
        data.delete('confirmation');
        event.submitter.disabled = true;
        status.textContent = '…';
        try {
          const response = await fetch(form.action, {method:'POST', body:data, headers:{Accept:'application/json'}});
          status.textContent = (await response.json()).message;
        } catch {
          status.textContent = window.akealensT('nas_offline');
        } finally {
          event.submitter.disabled = false;
        }
        return;
      }
      const encrypted = fields.disable_encryption && !fields.disable_encryption.checked;
      if (!encrypted && !fields.backup_password.value && !fields.confirmation.value && !fields.confirm_clear.value) {
        event.preventDefault();
        dialog.querySelector('[data-auto-note]').hidden = form !== schedule;
        dialog.returnValue = '';
        dialog.addEventListener('close', () => {
          if (dialog.returnValue === 'accept') {
            fields.confirm_clear.value = '1';
            form.requestSubmit(event.submitter);
            fields.confirm_clear.value = '';
          } else if (fields.admin_confirm_password) {
            fields.admin_confirm_password.value = '';
          }
        }, {once:true});
        dialog.showModal();
      } else if (form !== schedule) {
        setTimeout(() => {
          form.reset();
          fields.backup_password.type = fields.confirmation.type = 'password';
        }, 0);
      }
    });
  }

  // Never put a large multipart body in the server's small /tmp RAM disk.
  const file = restore.querySelector('[type=file]');
  const status = restore.querySelector('output');
  const button = restore.querySelector('button[type=submit]');
  const password = restore.elements.backup_password;
  file.addEventListener('change', async () => {
    button.disabled = true;
    status.textContent = '';
    password.value = '';
    password.disabled = true;
    password.closest('.backup-passwords').hidden = true;
    const selected = file.files[0];
    if (!selected) return;
    try {
      const bytes = new Uint8Array(await selected.slice(0,8).arrayBuffer());
      if (selected !== file.files[0]) return;
      if (selected.size > Number(restore.dataset.limit) || String.fromCharCode(...bytes.slice(0,7)) !== 'AKEABK1' || ![0,1].includes(bytes[7])) throw Error();
      password.required = Boolean(bytes[7]);
      password.disabled = !password.required;
      password.closest('.backup-passwords').hidden = password.disabled;
      status.textContent = password.required ? status.dataset.encrypted : status.dataset.plain;
      button.disabled = false;
    } catch {
      status.textContent = status.dataset.invalid;
    }
  });
  restore.addEventListener('submit', async event => {
    event.preventDefault();
    const selected = file.files[0];
    if (!selected || button.disabled) return;
    file.disabled = button.disabled = true;
    let id = '';
    const chunk = 512 * 1024;
    try {
      for (let offset = 0; offset < selected.size; offset += chunk) {
        status.textContent = Math.floor(100 * offset / selected.size) + '%';
        const response = await fetch(restore.dataset.upload, {
          method:'POST', body:selected.slice(offset, offset+chunk),
          headers:{'Content-Type':'application/octet-stream', 'X-CSRF-Token':restore.elements.csrf_token.value,
            'X-Upload-Size':String(selected.size),'X-Upload-Offset':String(offset),'X-Upload-Id':id}
        });
        const result = await response.json();
        if (!response.ok || !result.id) {
          status.textContent = result.error || status.dataset.invalid;
          file.disabled = button.disabled = false;
          return;
        }
        id = result.id;
      }
      restore.elements.upload.value = id;
      status.textContent = '100%';
      restore.submit();
    } catch {
      status.textContent = status.dataset.invalid;
      file.disabled = button.disabled = false;
    }
  });
})();
