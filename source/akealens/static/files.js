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
  async function api(op, fields={}) {
    const res = await fetch('/api/files', {
      method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':document.documentElement.dataset.csrf},
      body:JSON.stringify({op, key:state?.key, version:state?.version, sort:el('sort').value,
                           page:state?.page || 0, ...fields})
    });
    if (!res.ok) throw Error(String(res.status));
    return res.json();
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
      result.textContent += ' ' + (['400','413'].includes(error.message)?root.dataset.range:root.dataset.error);
    } finally { root.inert=false; dialog.inert=false; busy=false; }
  }
  function reset(){
    state=null;
    el('rows').replaceChildren();
    el('page').textContent=el('total').textContent='';
    el('visible').checked=el('visible').indeterminate=false;
    for(const id of ['manage','prev','next','visible','all','none','sort'])el(id).disabled=true;
  }
  function render(data) {
    state=data;
    const {page,total:count,limit,rows}=data;
    el('rows').replaceChildren();
    el('prev').disabled=!page;
    el('next').disabled=(page+1)*limit>=count;
    el('manage').disabled=el('none').disabled=!data.count;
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
      Object.assign(card.dataset,{kind:'file',ref:row.url,title:row.name});
      const buttons=element('div','','file-line');
      const play=element('button',root.dataset.play,'btn btn-sm btn-primary');
      play.dataset.watch='';
      const link=element('a',root.dataset.download,'btn btn-sm btn-neutral');
      link.href=row.url+'?download=1';link.download='';
      const trash=element('button','','btn btn-sm btn-neutral');
      trash.append(element('span',form.elements.deleted?.checked?'restore':'delete','mi'));
      trash.setAttribute('aria-label',root.dataset.manage+' · '+row.name);
      trash.onclick=()=>manage(row.id);
      buttons.append(play);
      if(row.export!==false)buttons.append(link);
      if (row.export!==false && row.url.endsWith('.mov')) {
        link.textContent=window.akealensT('download_mov');
        const mp4=element('a',window.akealensT('MP4 herunterladen'),'btn btn-sm btn-neutral');
        mp4.href=row.url+'?compatible=1&download=1';
        mp4.download='';
        buttons.append(mp4);
      }
      buttons.append(trash);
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
    render(await api('open',{camera:Number(form.elements.camera.value)||null,
      start:boundary('start'),end:boundary('end'),hidden:!!form.elements.deleted?.checked}));
  }
  form.oninput=reset;
  form.onsubmit=e=>{e.preventDefault();result.textContent='';run(open);};
  el('sort').onchange=()=>run(async()=>render(await api('page',{page:0})));
  el('prev').onclick=()=>run(async()=>render(await api('page',{page:state.page-1})));
  el('next').onclick=()=>run(async()=>render(await api('page',{page:state.page+1})));
  el('visible').onchange=e=>select(state.rows.map(r=>r.id),e.target.checked);
  el('all').onclick=()=>select('all',true);
  el('none').onclick=()=>select('all',false);
  el('manage').onclick=()=>manage();
  function manage(id){
    single=id;ticket=null;
    el('apply').hidden=true;
    el('choices').hidden=false;
    el('warning').textContent=el('summary').textContent='';
    el('scope').replaceChildren();
    if(el('danger')){
      el('danger').hidden=true;
      el('danger').querySelector('input').checked=false;
    }
    for(const b of dialog.querySelectorAll('[data-choice]')){
      b.hidden=b.dataset.choice===(form.elements.deleted?.checked?'delete':'restore');
    }
    dialog.showModal();
  }
  el('cancel').onclick=()=>dialog.close();
  dialog.onclose=()=>{if(ticket&&!busy)run(async()=>render(await api('cancel')));ticket=null;};
  for(const b of dialog.querySelectorAll('[data-choice]'))b.onclick=()=>run(async()=>{
    action=b.dataset.choice;
    const preview=await api('prepare',{action,id:single});
    ticket=preview.ticket;
    el('choices').hidden=true;
    el('summary').textContent=total(preview);
    el('warning').textContent=b.dataset.warning;
    for(const s of preview.scope)el('scope').append(element('li',s.camera+' · '+s.count+' · '+s.start+' – '+s.end));
    if(el('danger'))el('danger').hidden=action!=='purge';
    el('apply').hidden=false;
    el('apply').textContent=b.textContent;
    el('apply').disabled=action==='purge';
    requestAnimationFrame(()=>el('cancel').focus());
  });
  if(el('danger'))el('danger').onchange=e=>{el('apply').disabled=!e.target.checked;};
  el('apply').onclick=()=>run(async()=>{
    const permanent=!!el('danger')?.querySelector('input').checked;
    let next=ticket;ticket=null;
    dialog.close();
    while(next){
      const r=await api('execute',{ticket:next,confirm:true,permanent,action});
      result.textContent=['done','skipped','failed'].map(k=>result.dataset[k]+' '+r[k]).join(' · ');
      next=r.ticket;
    }
    await open();
  });
  run(open);
})();
