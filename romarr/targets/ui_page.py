"""The "Send to devices" page, appended to ui.JS.

Kept beside the targets rather than inside ui.py so the page and the engine
change together. It uses ui.py's own helpers ($, j, esc, toast, RENDER,
activePage, pageVersion) and only the /api/v1/targets routes.
"""

JS = r"""
// ---------------- send to devices ----------------
// One card per send-to target (romarr/targets). Each is a built-in plugin,
// off until switched on; a send runs on the server and this page polls it.
let ST_TIMER=null, ST_KIND='', ST_ONLY_ON=false, ST_QUERY='';
const stCur=v=>activePage==='targets'&&pageVersion===v;
const stPost=(url,body)=>fetch(url,{method:'POST',headers:{'content-type':'application/json'},
  body:JSON.stringify(body||{})}).then(async r=>{const d=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(d.error||('HTTP '+r.status)); return d;});
const stDocs=t=>'https://github.com/BlizzHacker/romarr/blob/main/'+t.docs;
const stOS={windows:'Windows',macos:'macOS',linux:'Linux',android:'Android',steamos:'SteamOS',device:'Its own hardware'};
const stSize=n=>{n=Number(n)||0; const u=['B','KB','MB','GB','TB']; let i=0; while(n>=1024&&i<u.length-1){n/=1024;i++;} return (i?n.toFixed(1):n)+' '+u[i];};
function stForm(t){
  const s=t.saved||{}, o=s.options||{}, inc=s.include||t.sends.filter(k=>k!=='saves');
  const opt=x=>{
    const v=(x.key in o)?o[x.key]:x.default, id=`st-o-${t.slug}-${x.key}`;
    if(x.kind==='bool') return `<label class="check" title="${esc(x.help)}"><input type="checkbox" id="${id}" data-st-opt="${esc(x.key)}"${v?' checked':''}> ${esc(x.label)}</label>`;
    if(x.kind==='choice') return `<label>${esc(x.label)}<select id="${id}" data-st-opt="${esc(x.key)}">${x.choices.map(([c,l])=>`<option value="${esc(c)}"${c===v?' selected':''}>${esc(l)}</option>`).join('')}</select></label>${x.help?`<div class="help">${esc(x.help)}</div>`:''}`;
    return `<label>${esc(x.label)}<input id="${id}" data-st-opt="${esc(x.key)}" value="${esc(v||'')}"></label>${x.help?`<div class="help">${esc(x.help)}</div>`:''}`;
  };
  return `<div class="st-form" data-st-form="${esc(t.slug)}">
    <label>Destination folder on this ROMarr server<input data-st="destination" value="${esc(s.destination||'')}" placeholder="The mounted SD card, share or emulator folder"></label>
    <label>Path on the device<input data-st="device_root" value="${esc(s.device_root||'')}" placeholder="${esc(t.default_root||'Same as the destination')}"></label>
    <div class="help">Settings files name games by the path the device sees. Leave it empty when the device is this computer.</div>
    <label>Platform<select data-st="platform"><option value="">Every platform it accepts</option>${t.platforms.map(p=>`<option value="${esc(p)}">${esc(p)}</option>`).join('')}</select></label>
    <div class="row">${t.sends.map(k=>`<label class="check"><input type="checkbox" data-st-inc="${k}"${inc.includes(k)?' checked':''}> ${({games:'Games',bios:'BIOS',saves:'Saves',settings:'Settings files'})[k]}</label>`).join('')}</div>
    ${t.options.map(opt).join('')}
    <div class="row"><label class="check"><input type="checkbox" data-st="link"> Hardlink instead of copying when on the same drive</label>
      <label class="check"><input type="checkbox" data-st="overwrite"> Replace different files already there (a backup is kept)</label></div>
    <div class="row"><button class="btn ghost" data-st-act="save">Save</button>
      <button class="btn ghost" data-st-act="plan">Preview</button>
      <button class="btn" data-st-act="send">Send</button>
      <button class="btn ghost" data-st-act="bundle">Download settings files</button></div>
    <div data-st-out></div></div>`;
}
function stBody(slug){
  const f=document.querySelector(`[data-st-form="${slug}"]`), val=k=>(f.querySelector(`[data-st="${k}"]`)||{}).value||'';
  const options={}; f.querySelectorAll('[data-st-opt]').forEach(el=>{options[el.dataset.stOpt]=el.type==='checkbox'?el.checked:el.value;});
  return {slug,destination:val('destination'),device_root:val('device_root'),platform:val('platform'),options,
    include:[...f.querySelectorAll('[data-st-inc]')].filter(el=>el.checked).map(el=>el.dataset.stInc),
    link:!!(f.querySelector('[data-st="link"]')||{}).checked,overwrite:!!(f.querySelector('[data-st="overwrite"]')||{}).checked};
}
function stPlanHtml(p){
  const counts=Object.entries(p.counts||{}).map(([k,v])=>`${v} ${esc(k)}`).join(', ')||'nothing';
  const miss=(p.missing_bios||[]).map(b=>`<tr><td>${esc(b.platform)}</td><td>${esc(b.name)}</td><td>${esc(b.dest)}</td><td>${esc(b.reason)}${b.required?'':' (optional)'}</td></tr>`).join('');
  const ops=(p.ops||[]).slice(0,60).map(o=>`<tr><td>${esc(o.kind)}</td><td>${esc(o.path)}</td><td>${esc(stSize(o.size))}</td></tr>`).join('');
  const skip=(p.skipped||[]).slice(0,30).map(x=>`<li>${esc(x.title)}: ${esc(x.reason)}</li>`).join('');
  return `<div class="help"><b>${p.games||0} games, ${counts}, ${esc(stSize(p.bytes))}.</b> Nothing is written until you press Send.</div>
    ${(p.warnings||[]).map(w=>`<div class="help">${esc(w)}</div>`).join('')}
    ${miss?`<h4>BIOS files ROMarr could not find</h4><table><tr><th>Platform</th><th>File</th><th>Goes to</th><th>Why</th></tr>${miss}</table>`:''}
    ${ops?`<h4>Files it would write</h4><table><tr><th>Kind</th><th>Path on the device</th><th>Size</th></tr>${ops}</table>${p.more?`<div class="help">and ${p.more} more</div>`:''}`:''}
    ${skip?`<details><summary>${p.skipped_total} games skipped</summary><ul>${skip}</ul></details>`:''}`;
}
function stJobHtml(job){
  const c=job&&job.current; if(!c) return '';
  const r=c.result||{}, running=c.state==='running';
  return `<div class="card"><h3>Send to ${esc(c.name||c.target)}: ${esc(c.state)}</h3>
    <div class="help">${esc(c.destination||'')}</div>
    ${running?`<div class="help">${c.done||0} of ${c.total||0} files. ${esc(c.current||'')}</div><button class="btn ghost" id="st-cancel">Stop</button>`:''}
    ${c.result?`<div class="help">${r.written||0} written, ${r.linked||0} linked, ${r.merged||0} settings merged, ${r.unchanged||0} already there, ${r.kept_total||0} kept as they were, ${r.errors_total||0} failed.</div>`:''}
    ${(r.errors||[]).slice(0,20).map(e=>`<div class="help">${esc(e.path)}: ${esc(e.error)}</div>`).join('')}
    ${c.error?`<div class="help">${esc(c.error)}</div>`:''}</div>`;
}
RENDER.targets=async()=>{
  const version=pageVersion;
  if(ST_TIMER){clearInterval(ST_TIMER);ST_TIMER=null;}
  $('#page').innerHTML='<div class="empty">Loading…</div>';
  let data;
  try{ data=await j('/api/v1/targets'); if(data.error) throw new Error(data.error); }
  catch(e){ if(stCur(version)) $('#page').innerHTML=`<div class="empty">Could not load the send-to targets: ${esc(e.message)}</div>`; return; }
  if(!stCur(version)) return;
  const all=data.targets||[], kinds=data.kinds||{};
  const show=t=>(!ST_KIND||t.kind===ST_KIND)&&(!ST_ONLY_ON||t.enabled)&&(!ST_QUERY||(t.name+' '+t.summary+' '+t.platforms.join(' ')).toLowerCase().includes(ST_QUERY));
  const card=t=>`<div class="card" id="st-${esc(t.slug)}"><h3>${esc(t.name)}</h3>
    <div class="help">${esc(t.kind_label)} · Runs on ${t.device_os.map(o=>esc(stOS[o]||o)).join(', ')} · Sends ${t.sends.map(esc).join(', ')}</div>
    <p class="help">${esc(t.summary)}</p>
    <details><summary>About</summary><p class="help">${esc(t.credit)} ${esc(t.licence_note)}</p><p class="help">${esc(t.verified)}</p>
      <p class="help">${t.platforms.length} platforms: ${t.platforms.map(esc).join(', ')}</p>
      <div class="row">${t.upstream_url?`<a class="btn ghost" href="${esc(t.upstream_url)}" target="_blank" rel="noopener noreferrer">Project site</a>`:''}
      <a class="btn ghost" href="${esc(stDocs(t))}" target="_blank" rel="noopener noreferrer">Guide</a></div></details>
    <div class="row"><button class="btn${t.enabled?' ghost':''}" data-st-toggle="${esc(t.slug)}" data-on="${t.enabled?1:0}">${t.enabled?'Turn off':'Turn on'}</button></div>
    ${t.enabled?stForm(t):''}</div>`;
  const paint=()=>{
    const list=all.filter(show);
    const groups=Object.keys(kinds).map(k=>{const items=list.filter(t=>t.kind===k); return items.length?`<h3>${esc(kinds[k])}</h3><div class="grid">${items.map(card).join('')}</div>`:'';}).join('');
    $('#page').innerHTML=`<div class="card"><h3>Send to devices</h3>
      <p class="help">Fill a device, frontend or emulator from your library: games in the folders it expects, the BIOS files it needs, and the settings or game lists it reads. Every target is off until you turn it on. Preview shows every file first. Nothing on the device is ever deleted, and settings files are merged with a backup kept.</p>
      <div class="row"><input id="st-q" placeholder="Search" value="${esc(ST_QUERY)}">
        <select id="st-kind"><option value="">Every kind</option>${Object.entries(kinds).map(([k,l])=>`<option value="${esc(k)}"${k===ST_KIND?' selected':''}>${esc(l)}</option>`).join('')}</select>
        <label class="check"><input type="checkbox" id="st-on"${ST_ONLY_ON?' checked':''}> Only switched on</label>
        <span class="help">${all.filter(t=>t.enabled).length} of ${all.length} switched on</span></div></div>
      <div id="st-job">${stJobHtml(data.job)}</div>${groups||'<div class="empty">No target matches.</div>'}`;
    $('#st-q').oninput=e=>{ST_QUERY=e.target.value.toLowerCase().trim(); paint(); const q=$('#st-q'); q.focus(); q.setSelectionRange(q.value.length,q.value.length);};
    $('#st-kind').onchange=e=>{ST_KIND=e.target.value; paint();};
    $('#st-on').onchange=e=>{ST_ONLY_ON=e.target.checked; paint();};
    bindJob();
    document.querySelectorAll('[data-st-toggle]').forEach(el=>el.onclick=async()=>{
      try{await stPost('/api/v1/plugins/builtin/toggle',{slug:el.dataset.stToggle,enabled:el.dataset.on!=='1'}); RENDER.targets();}catch(e){toast(e.message);}});
    document.querySelectorAll('[data-st-act]').forEach(el=>el.onclick=async()=>{
      const form=el.closest('[data-st-form]'), slug=form.dataset.stForm, out=form.querySelector('[data-st-out]'), body=stBody(slug), act=el.dataset.stAct;
      try{
        if(act==='save'){await stPost('/api/v1/targets/save',body); toast('Saved'); return;}
        if(act==='plan'){out.innerHTML='<div class="help">Working out the plan…</div>'; out.innerHTML=stPlanHtml(await stPost('/api/v1/targets/plan',body)); return;}
        if(act==='bundle'){
          const r=await fetch('/api/v1/targets/bundle',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)});
          if(!r.ok){const d=await r.json().catch(()=>({})); throw new Error(d.error||('HTTP '+r.status));}
          const url=URL.createObjectURL(await r.blob()), a=document.createElement('a'); a.href=url; a.download='romarr-'+slug+'.zip'; document.body.appendChild(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(url),5000); return;}
        if(act==='send'){
          if(!body.destination){toast('Choose a destination folder first'); return;}
          if(!confirm(`Send to ${body.destination}? Files already there are kept unless you chose to replace them, and nothing is deleted.`)) return;
          const d=await stPost('/api/v1/targets/send',body); $('#st-job').innerHTML=stJobHtml({current:d.job}); bindJob(); poll();}
      }catch(e){ if(act==='plan') out.innerHTML=`<div class="help">${esc(e.message)}</div>`; else toast(e.message); }
    });
  };
  const bindJob=()=>{const b=$('#st-cancel'); if(b) b.onclick=()=>stPost('/api/v1/targets/job/cancel').then(()=>toast('Asked the send to stop')).catch(e=>toast(e.message));};
  const poll=()=>{ if(ST_TIMER) return; ST_TIMER=setInterval(async()=>{
      if(!stCur(version)){clearInterval(ST_TIMER);ST_TIMER=null;return;}
      const d=await j('/api/v1/targets/job').catch(()=>null); if(!d||!stCur(version)) return;
      $('#st-job').innerHTML=stJobHtml(d); bindJob();
      if(!d.current||d.current.state!=='running'){clearInterval(ST_TIMER);ST_TIMER=null;}
    },1500);};
  paint();
  if(data.job&&data.job.current&&data.job.current.state==='running') poll();
};
"""
