(() => {
  const policy = document.getElementById('motion_events');
  if (!policy) return;
  const form = policy.form;
  const help = form.querySelector('[data-help-key="motion_events"]');
  const original = help?.dataset.helpText;
  const hint = form.querySelector('[data-continuous-hint]');
  const f = JSON.parse(hint?.dataset.forecast || '{}');
  function forecast() {
    if (!help || !hint) return;
    if (policy.value !== 'Continuous') {
      help.dataset.helpText = [original, hint.dataset.policyImpact].filter(Boolean).join('\n\n');
      return;
    }
    const format = new Intl.NumberFormat(window.akealensLocale, {maximumFractionDigits: 1});
    const estimates = [];
    if (Number.isFinite(f.daily) && f.daily > 0) {
      estimates.push(window.akealensT('forecast_growth', {daily:format.format(f.daily)}));
      const {quota, age} = f;
      if (!f.network && [f.archive, f.work, quota, age].every(v => Number.isFinite(v) && v >= 0)) {
        const days = f.work > 0 ? Math.min(age || Infinity, Math.min(f.archive, quota || Infinity)/f.daily) : 0;
        estimates.push(window.akealensT('forecast_days', {days:format.format(days)}));
      }
    }
    help.dataset.helpText = [hint.dataset.summary, hint.dataset.policyImpact, estimates.join(' · ')].filter(Boolean).join('\n\n');
  }
  form.addEventListener('input', forecast);
  function showPolicy() {
    forecast();
    const continuous = policy.value === 'Continuous';
    const hint = form.querySelector('[data-motion-hint]');
    if (hint) hint.hidden = continuous;
    for (const timing of form.querySelectorAll('[data-motion-timing]')) timing.hidden = continuous;
  }
  form.querySelector('[data-inherit-recording]')?.addEventListener('click', () => {
    policy.value = '';
    policy.dispatchEvent(new Event('change', {bubbles:true}));
    for (const inherit of form.querySelectorAll('[name^="inherit_"]')) {
      if (!inherit.checked) inherit.click();
    }
  });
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
    const help=clip.form.querySelector('[data-help-key="max_clip_seconds"]');
    let range='';
    if(segment.validity.valid){
      clip.min=5*s;clip.max=Math.floor(1800/s)*s;clip.step=s;
      range=count.dataset.range+' '+
        clip.min+'–'+clip.max+' · '+window.akealensT('setting_step')+' '+s;
      suggest.value=Math.min(+clip.max,Math.max(+clip.min,Math.ceil((c||Number(clip.defaultValue))/s)*s));
      suggest.textContent=window.akealensT('clip_use',{seconds:suggest.value});
    }
    for(const input of [clip,segment])input.setAttribute('aria-invalid',String(!valid));
    clip.setCustomValidity(error);
    count.textContent=error;
    count.hidden=valid;
    help.dataset.helpExtra=[count.dataset.note, range, valid ? window.akealensT('clip_count',{count:c/s}) : error]
      .filter(Boolean).join('\n');
    suggest.hidden=valid || !segment.validity.valid;
    clip.form.querySelector('[value="save"]').disabled=!valid;
  }
  suggest.addEventListener('click',()=>{clip.value=suggest.value;validate();});
  for(const input of [segment,clip])input.addEventListener('input',validate);
  validate();
})();
