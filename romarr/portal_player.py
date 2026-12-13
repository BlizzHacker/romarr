"""Compatibility shim for RomM's asynchronously mounted EmulatorJS player."""

# RomM's v2 shell starts loading EmulatorJS independently of its async player
# component. The script can execute before that component provides EJS_player.
# Intercept only the known loaders on a RomM player route. Leave foreign
# resources and normal DOM operations alone.
PLAYER_SHIM = r"""
(function(){
  const append=Node.prototype.appendChild;
  const assetRoot='/assets/emulatorjs/data';
  Node.prototype.appendChild=function(node){
    if(node?.localName!=='script'||!/^\/rom\/\d+\/ejs\/?$/.test(location.pathname)){
      return append.call(this,node);
    }
    const loader=new URL(node.src,location.href);
    const local=loader.origin===location.origin&&loader.pathname===assetRoot+'/loader.js';
    const cdn=loader.origin==='https://cdn.emulatorjs.org'&&
      /^\/(?:nightly|[\d.]+)\/data\/loader\.js$/.test(loader.pathname);
    if(!local&&!cdn)return append.call(this,node);

    const destination=this;
    const page=location.pathname+location.search;
    const expires=Date.now()+10000;
    const stillHere=()=>page===location.pathname+location.search&&destination.isConnected;
    const fail=()=>node.dispatchEvent(new Event('error'));
    const bundledRoot=rw(assetRoot);
    const attach=()=>{
      if(stillHere()){
        if(typeof romarrObserveBrowserPlay==='function')romarrObserveBrowserPlay();
        append.call(destination,node);
      }else fail();
    };
    const bundled=()=>{
      window.EJS_pathtodata=bundledRoot;
      node.src=bundledRoot+'/loader.js';
      attach();
    };
    function start(){
      if(!stillHere()||Date.now()>=expires){fail();return;}
      if(window.EJS_player!=='#game'||!document.getElementById('game')){
        setTimeout(start,25);return;
      }
      if(local){bundled();return;}
      // The mutable nightly mGBA package can fail during WASM startup. In
      // the embedded shell, use the matching bundle shipped by RomM.
      if(window.top!==window&&loader.pathname.startsWith('/nightly/')&&
         /^(?:gba|mgba)$/.test(window.EJS_core||'')&&!window.EJS_threads){
        fetch(bundledRoot+'/loader.js',{signal:AbortSignal.timeout(2500)})
          .then(response=>response.ok&&/javascript|ecmascript/i.test(response.headers.get('Content-Type')||''))
          .then(ready=>{if(!stillHere())fail();else if(ready)bundled();else attach();})
          .catch(attach);
        return;
      }
      attach();
    }
    start();
    return node;
  };
})();
"""

# EmulatorJS sets these documented callbacks before its loader is attached.
# The wrapper uses the original same-origin fetch so the portal's RomM proxy
# never rewrites or forwards private journal events.
PLAY_TRACKER = r"""
const romarrObserveBrowserPlay=(function(){
  const pathId=()=>location.pathname.match(/^\/rom\/(\d{1,18})\/ejs\/?$/)?.[1]||'';
  const endpoint='/api/v1/backlog/browser-play';
  const idleLimit=5*60*1000;
  const interval=15000;
  let tab=null, bound='', timer=null, padState='';
  const visible=()=>document.visibilityState==='visible'&&document.hasFocus();
  function emit(data,keepalive=false){
    return _f.call(window,endpoint,{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(data),keepalive})
      .then(r=>r.ok?r.json():{}).catch(()=>({}));
  }
  function stop(row,credit){
    if(row.token){
      const token=row.token;
      row.token='';
      emit({action:'end',token,credit},true);
    }
    row.epoch++;
    row.loading=false;
  }
  function canCount(row){
    return row.started&&row.id===pathId()&&visible()&&Date.now()-row.used<idleLimit;
  }
  async function begin(row){
    if(row.loading||row.token||row.unsupported||!canCount(row))return;
    row.loading=true;
    const epoch=++row.epoch;
    const response=await emit({action:'begin',target:TARGET,rom_id:row.id});
    if(tab!==row||row.epoch!==epoch){
      if(response.token)emit({action:'end',token:response.token,credit:false},true);
      return;
    }
    row.loading=false;
    if(response.token)row.token=response.token;
    else row.unsupported=true;
  }
  function tick(){
    const row=tab;
    if(!row||!row.started)return;
    if(row.id!==pathId()){stop(row,false);row.started=false;return;}
    if(visible()){
      try{
        const pads=Array.from(navigator.getGamepads?.()||[]);
        const next=pads.map(p=>p?p.buttons.map(b=>b.pressed?'1':'0').join('')+
          p.axes.map(n=>n>0.5?'1':n< -0.5?'2':'0').join(''):'').join('|');
        if(next!==padState&&/[12]/.test(next))row.used=Date.now();
        padState=next;
      }catch(_){}
    }
    if(!canCount(row)){stop(row,false);return;}
    if(!row.token){begin(row);return;}
    if(row.sending)return;
    row.sending=true;
    const current=row.token;
    emit({action:'pulse',token:current,credit:true}).then(result=>{
      row.sending=false;
      if(row.token===current&&!result.tracked)row.token='';
    });
  }
  function input(event){
    if(!event.isTrusted||!tab?.started||tab.id!==pathId()||!visible())return;
    tab.used=Date.now();
    begin(tab);
  }
  for(const name of ['pointerdown','keydown','touchstart'])
    window.addEventListener(name,input,{capture:true,passive:true});
  const onAway=()=>{
    if(tab?.started)stop(tab,tab.id===pathId()&&Date.now()-tab.used<idleLimit);
  };
  document.addEventListener('visibilitychange',()=>{
    if(document.visibilityState!=='visible')onAway();
  });
  window.addEventListener('blur',onAway);
  window.addEventListener('pagehide',onAway);
  function observe(){
    const id=pathId();
    if(!id||typeof _f!=='function')return;
    if(!timer)timer=setInterval(tick,interval);
    const currentStart=window.EJS_onGameStart;
    if(bound===id&&currentStart?.romarrWrapped)return;
    bound=id;
    const currentExit=window.EJS_onExit;
    const priorStart=currentStart?.romarrWrapped?currentStart.romarrPrevious:currentStart;
    const priorExit=currentExit?.romarrWrapped?currentExit.romarrPrevious:currentExit;
    function onStart(...args){
      try{return typeof priorStart==='function'?priorStart.apply(this,args):undefined;}
      finally{
        if(pathId()===id){
          if(tab)stop(tab,false);
          tab={id,started:true,used:Date.now(),token:'',epoch:0,loading:false,sending:false,unsupported:false};
          begin(tab);
        }
      }
    }
    function onExit(...args){
      if(tab?.id===id){stop(tab,true);tab.started=false;}
      if(typeof priorExit==='function')return priorExit.apply(this,args);
    }
    onStart.romarrWrapped=onExit.romarrWrapped=true;
    onStart.romarrPrevious=priorStart;onExit.romarrPrevious=priorExit;
    window.EJS_onGameStart=onStart;window.EJS_onExit=onExit;
  }
  return observe;
})();
"""
