(() => {
  const el = id => document.getElementById('file-' + id);
  const root = el('browser'), form = el('filters'), dialog = el('confirm'), result = el('result');
  const number = n => n.toLocaleString(document.documentElement.lang);
  const total = r => number(r.count) + ' · ' + number(r.bytes) + ' B';
  let state, single, ticket, action, busy = false;
  function element(tag, text, style) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (style) node.className = style;
    return node;
  }
  function request(op, fields) {
    return fetch('/api/files', {
      method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':document.documentElement.dataset.csrf},
      body:JSON.stringify({op, key:state?.key, version:state?.version, sort:el('sort').value,
                           page:state?.page || 0, ...fields})
    });
  }
  async function api(op, fields={}) {
    const res = await request(op, fields);
    if (!res.ok || res.redirected) throw Error(String(res.status));
    return res.json();
  }
  const remote = () => form.elements.camera.value === 'all' || form.elements.camera.value.includes('.');
  function cameraFilter() {
    const deleted = form.elements.deleted;
    if (deleted) {
      deleted.disabled = remote();
      deleted.closest('label').hidden = remote();
    }
    el('remote-help').hidden = !remote();
    el('recent').hidden = remote();
  }
  async function run(fn) {
    if (busy) return;
    busy=true;
    root.inert=true;
    dialog.inert=true;
    try { await fn(); }
    catch (error) {
      dialog.close();
      reset();
      let reason = ['400','413'].includes(error.message) ? root.dataset.range : root.dataset.error;
      if (remote() && error.message === '503') reason = window.akealensT('remote_files_unavailable');
      if (remote() && error.message === '413') reason = window.akealensT('remote_files_range');
      result.textContent += ' ' + reason;
    } finally {
      root.inert=false;
      dialog.inert=false;
      busy=false;
      // Restore focus before the next input, even when painting is delayed.
      if(dialog.open && ticket)el('cancel').focus();
    }
  }
  function reset(){
    state=null;
    el('rows').replaceChildren();
    el('page').textContent=el('total').textContent='';
    el('visible').checked=el('visible').indeterminate=false;
    el('manage').hidden=el('mixed').hidden=true;
    for(const id of ['manage','prev','next','visible','all','none','sort'])el(id).disabled=true;
  }
  function render(data) {
    state=data;
    const {page,total:count,limit,rows}=data;
    el('rows').replaceChildren();
    el('prev').disabled=!page;
    el('next').disabled=(page+1)*limit>=count;
    el('manage').disabled=el('none').disabled=!data.count;
    el('manage').hidden=!data.actions.length;
    el('mixed').hidden=!data.count || !!data.actions.length;
    el('manage').textContent=data.actions.length>1||remote()?window.akealensT('recording_actions'):root.dataset.manage;
    el('visible').disabled=el('all').disabled=!rows.length;
    el('sort').disabled=false;
    el('page').textContent=(count?page*limit+1:0)+'–'+(page*limit+rows.length)+' / '+number(count);
    el('total').textContent=total(data);
    const selected=rows.filter(r=>r.selected).length;
    el('visible').checked=!!selected && selected===rows.length;
    el('visible').indeterminate=!!selected && selected<rows.length;
    for (const row of rows) {
      const entry=element('div','','file-entry'), card=element('div','','video-card');
      const check=element('input'), label=element('label',row.camera+' · '+row.start+'\n'+row.name+' · '+number(row.size)+' B','file-label');
      check.type='checkbox';check.checked=row.selected;
      check.id=label.htmlFor='clip-'+row.id;
      check.onchange=()=>select([row.id],check.checked);
      Object.assign(card.dataset,{kind:'file',ref:row.url,title:row.site ? row.camera+' · '+row.name : row.name});
      const buttons=element('div','','file-line');
      const play=element('button',root.dataset.play,'btn btn-sm btn-primary');
      play.dataset.watch='';
      const link=element('a',root.dataset.download,'btn btn-sm btn-neutral');
      link.href=row.url+'?download=1';link.download='';
      const trash=element('button','','btn btn-sm btn-neutral');
      trash.append(element('span',!remote()&&form.elements.deleted?.checked?'restore':'delete','mi'));
      trash.setAttribute('aria-label',(row.site?window.akealensT('recording_actions'):root.dataset.manage)+' · '+row.camera+' · '+row.name);
      trash.onclick=()=>manage(row.id,row.actions);
      buttons.append(play);
      if(row.export!==false)buttons.append(link);
      if (row.export!==false && row.url.endsWith('.mov')) {
        link.textContent=window.akealensT('download_mov');
        const mp4=element('a',window.akealensT('MP4 herunterladen'),'btn btn-sm btn-neutral');
        mp4.href=row.url+'?compatible=1&download=1';
        mp4.download='';
        buttons.append(mp4);
      }
      if(row.actions.length)buttons.append(trash);
      card.append(label,buttons);entry.append(check,card);el('rows').append(entry);
    }
  }
  function select(ids,value){
    const focus=document.activeElement.id;
    run(async()=>{
      render(await api('select',{ids,value}));
      requestAnimationFrame(()=>document.getElementById(focus)?.focus({preventScroll:true}));
    });
  }
  function boundary(name){
    const d=form.elements[name].value, t=form.elements[name+'Time'].value;
    if(t&&!d)throw Error();
    return t?d+'T'+t:d;
  }
  async function open(){
    reset();
    cameraFilter();
    render(await api('open',{camera:remote()?form.elements.camera.value:Number(form.elements.camera.value)||null,
      start:boundary('start'),end:boundary('end'),hidden:!remote()&&!!form.elements.deleted?.checked}));
  }
  form.oninput=()=>{reset();cameraFilter();};
  form.onsubmit=e=>{e.preventDefault();result.textContent='';run(open);};
  el('sort').onchange=()=>run(async()=>render(await api('page',{page:0})));
  el('prev').onclick=()=>run(async()=>render(await api('page',{page:state.page-1})));
  el('next').onclick=()=>run(async()=>render(await api('page',{page:state.page+1})));
  el('visible').onchange=e=>select(state.rows.map(r=>r.id),e.target.checked);
  el('all').onclick=()=>select('all',true);
  el('none').onclick=()=>select('all',false);
  el('manage').onclick=()=>manage(undefined,state.actions);
  function manage(id,methods){
    if(!methods.length || busy)return;
    single=id;ticket=null;
    const choice=methods.length>1;
    el('title').textContent=choice||remote()?window.akealensT('recording_actions'):root.dataset.manage;
    el('scope-help').hidden=!choice;
    el('apply').hidden=true;
    el('choices').hidden=!choice;
    el('warning').textContent=el('summary').textContent='';
    if(id!=null)el('summary').textContent=state.rows.find(row=>row.id===id)?.camera||'';
    el('scope').replaceChildren();
    el('danger').hidden=true;
    el('danger').querySelector('input').checked=false;
    for(const b of dialog.querySelectorAll('[data-choice]')){
      b.hidden=!methods.includes(b.dataset.choice);
    }
    dialog.showModal();
    if(!choice)prepare(methods[0],false);
  }
  el('cancel').onclick=()=>dialog.close();
  dialog.onclose=()=>{if(ticket&&!busy)run(async()=>render(await api('cancel')));ticket=null;};
  for(const b of dialog.querySelectorAll('[data-choice]'))b.onclick=()=>prepare(b.dataset.choice,true);
  function prepare(method,choice){return run(async()=>{
    action=method;
    const preview=await api('prepare',{action,id:single});
    if(!dialog.open)return;
    ticket=preview.ticket;
    el('choices').hidden=true;
    el('summary').textContent=total(preview);
    const includesRemote=preview.scope.some(s=>s.site);
    const softOnly=action==='delete'&&!choice&&!includesRemote;
    const warning=softOnly?(preview.count>1?'files_confirm_delete':'recording_user_confirm'):'recording_confirm_'+action;
    el('warning').textContent=action==='purge'?'':window.akealensT(
      action==='delete'&&includesRemote?'remote_hide':warning);
    for(const s of preview.scope)el('scope').append(element('li',s.camera+' · '+s.count+' · '+s.start+' – '+s.end));
    el('danger').hidden=action!=='purge';
    el('apply').hidden=false;
    el('apply').textContent=window.akealensT(softOnly?'recording_user_delete':'recording_'+action);
    el('apply').disabled=action==='purge';
  });}
  el('danger').onchange=e=>{el('apply').disabled=!e.target.checked;};
  el('apply').onclick=()=>run(async()=>{
    const permanent=el('danger').querySelector('input').checked;
    let next=ticket;ticket=null;
    dialog.close();
    result.textContent='';
    const seen=new Set();
    while(next){
      if(seen.has(next))throw Error();
      seen.add(next);
      const fields={ticket:next,confirm:true,permanent,action};
      const r=await window.recordingOutcome(check=>request(check?'status':'execute',fields),remote());
      if(r.rejected)throw Error();
      const summary=window.recordingTotals(r);
      if(!summary)throw Error();
      if(r.uncertain && result.textContent)result.textContent+=' · '+summary;
      else result.textContent=summary;
      if(r.unknown||r.uncertain){reset();return;}
      next=r.ticket;
    }
    await open();
  });
  run(open);
})();
