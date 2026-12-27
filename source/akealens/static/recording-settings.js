(() => {
  const policy = document.getElementById('motion_events');
  if (!policy) return;
  const form = policy.form;
  const output = form.querySelector('[data-forecast]');
  function forecast() {
    if (!output || policy.value !== 'Continuous') return;
    const f = JSON.parse(output.dataset.forecast), t = window.akealensT;
    const format = new Intl.NumberFormat(window.akealensLocale, {maximumFractionDigits:2});
    const number = n => n == null ? t('integrity_unknown') : format.format(n);
    const quota = form.elements.local_quota_gb?.valueAsNumber ?? f.quota;
    const age = form.elements.local_keep_days?.valueAsNumber ?? f.age;
    let days = null;
    if (f.daily && !f.network && f.archive != null && f.work != null && isFinite(quota) && isFinite(age)) {
      days = f.work > 0 ? Math.min(age || Infinity, Math.min(f.archive,quota || Infinity)/f.daily) : 0;
    }
    output.textContent = ' ' + t('Kameras') + ' (' + f.names.length + ') · ' + f.names.join(', ') +
      ' · ' + t('forecast_growth',{daily:number(f.daily),days:number(days)}) +
      ' · ' + t('forecast_space',{archive:number(f.archive),work:number(f.work),reserve:number(f.reserve)}) +
      ' · ' + t('setting_local_quota_gb') + ' ' + (quota ? number(quota) : t('unbegrenzt')) +
      ' · ' + t('forecast_sample',{count:f.assumed}) + (f.network ? ' · ' + t('nas_title') : '');
  }
  form.addEventListener('input', forecast);
  function showPolicy() {
    forecast();
    const continuous = policy.value === 'Continuous';
    form.querySelector('[data-continuous-hint]').hidden = !continuous;
    const hint = form.querySelector('[data-motion-hint]');
    if (hint) hint.hidden = continuous;
  }
  policy.addEventListener('change', showPolicy);
  showPolicy();
  for (const key of ['motion_pre_seconds', 'motion_post_seconds']) {
    const input = form.elements[key], inherit = form.elements['inherit_' + key];
    let custom = input.value;
    function update() {
      const continuous = policy.value === 'Continuous';
      input.disabled = continuous || !!inherit?.checked;
      if (inherit) inherit.disabled = continuous;
    }
    inherit?.addEventListener('change', () => {
      if (inherit.checked) custom = input.value;
      input.value = inherit.checked ? input.dataset.default : custom;
      update();
    });
    policy.addEventListener('change', update);
    update();
  }
})();

(() => {
  const enabled = document.getElementById('ram_buffer_enabled');
  const size = document.getElementById('ram_buffer_mib');
  if (!enabled || !size) return;
  function update() {
    size.disabled = !enabled.checked;
  }
  enabled.addEventListener('change', update);
  update();
})();

(() => {
  const segment=document.getElementById('buffer_segment_seconds');
  const clip=document.getElementById('max_clip_seconds');
  if(!segment || !clip)return;
  const suggest=document.getElementById('clip-suggest'), count=document.getElementById('clip-count');
  function validate(){
    const s=segment.valueAsNumber, c=clip.valueAsNumber;
    const valid=segment.validity.valid && Number.isInteger(c) && c>=5*s && c<=1800 && c%s===0;
    const error=valid?'':window.akealensT('clip_dependency');
    if(segment.validity.valid){
      clip.min=5*s;clip.max=Math.floor(1800/s)*s;clip.step=s;
      document.getElementById('range-max_clip_seconds').textContent =
        clip.min+'–'+clip.max+' · '+window.akealensT('setting_step')+' '+s;
      suggest.value=Math.min(+clip.max,Math.max(+clip.min,Math.ceil((c||Number(clip.defaultValue))/s)*s));
      suggest.textContent=window.akealensT('clip_use',{seconds:suggest.value});
    }
    for(const input of [clip,segment])input.setAttribute('aria-invalid',String(!valid));
    clip.setCustomValidity(error);
    count.textContent=error || window.akealensT('clip_count',{count:c/s});
    suggest.hidden=valid || !segment.validity.valid;
    clip.form.querySelector('[value="save"]').disabled=!valid;
  }
  suggest.addEventListener('click',()=>{clip.value=suggest.value;validate();});
  for(const input of [segment,clip])input.addEventListener('input',validate);
  validate();
})();
