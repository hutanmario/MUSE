'use strict';
// Loaded before app.js; DOM/state are accessed only through these hooks.
const audioUI=(()=>{
  let savedA=null,savedB=null;
  const key=()=>`muse-audio-comparison-${state.session.session_id}`;
  function persist(){localStorage.setItem(key(),JSON.stringify({a:savedA,b:savedB}));}
  function summary(){
    $('comparison-hint').textContent=savedA?'Căutarea A este păstrată. Schimbă numai sunetul sau fragmentul, păstrează ponderile și filtrele, apoi caută din nou.':'';
    $('clear-comparison').hidden=!savedA;
  }
  function clearComparison(){savedA=null;savedB=null;if(state.session)localStorage.removeItem(key());$('audio-comparison').hidden=true;$('compare-audio').disabled=true;summary();}
  function clearUpload(){
    const player=$('audio-player');player.pause();player.removeAttribute('src');player.load();
    state.audio=null;$('audio-file').value='';$('audio-tools').hidden=true;$('use-audio').checked=false;
    $('audio-start').value='0';$('audio-end').value='5';$('beta').value='0';
  }
  function showUpload(upload){
    state.audio=upload;$('audio-tools').hidden=false;
    $('audio-player').pause();$('audio-player').src=upload.audio_url||`/api/sessions/${state.session.session_id}/audio/${upload.upload_id}/file`;
    $('audio-info').textContent=`${upload.format} · ${upload.duration_s.toFixed(2)} s · ${upload.rate} Hz · ${upload.channels} canale`;
    $('audio-start').max=String(upload.duration_s);$('audio-end').max=String(upload.duration_s);
    $('audio-start').value='0';$('audio-end').value=String(Math.min(upload.duration_s,10));
  }
  function controls(photo,metadata){
    const active=!!state.audio&&$('use-audio').checked&&!metadata;
    const base=photo||!!$('text').value.trim();
    $('use-audio').disabled=metadata;
    $('beta').disabled=!active||!base;
    if(!active)$('beta').value='0';else if(!base)$('beta').value='1';
    $('audio-start').disabled=$('audio-end').disabled=!active;
    $('beta-label').textContent=photo?'Fotografie ↔ Audio':base?'Text ↔ Audio':'Numai audio';
    $('beta-value').textContent=`Audio ${Math.round(Number($('beta').value)*100)}%`;
    $('beta-help').textContent=metadata?'Modul Titlu / artist folosește numai text.':!active?'Sunetul este dezactivat.':!base?'Fără fotografie sau text, rezultatele sunt ghidate integral de sunet.':'La 0%, sunetul este complet dezactivat. Restul ponderii revine fotografiei și textului.';
  }
  function payload(){
    const active=state.audio&&$('use-audio').checked&&$('mode').value!=='metadata'&&Number($('beta').value)>0;
    return {audio_id:active?state.audio.upload_id:null,audio_start:active?Number($('audio-start').value):0,
      audio_end:active?Number($('audio-end').value):null,beta:active?Number($('beta').value):0};
  }
  function validate(request){
    if(request.beta>0){
      const start=request.audio_start,end=request.audio_end;
      if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end>state.audio.duration_s||end-start<.1-1e-9||end-start>10+1e-9)
        throw new Error('Alege un fragment de 0,1–10 secunde în limitele fișierului audio.');
    }
  }
  function busy(value){
    for(const id of ['audio-file','delete-audio'])$(id).disabled=value;
    if(value){$('save-audio-a').disabled=true;$('compare-audio').disabled=true;}
  }
  function dirty(){ $('audio-comparison').hidden=true;$('compare-audio').disabled=true; }
  function clearResult(){
    state.lastRendered=null;$('audio-profile').hidden=true;$('audio-comparison').hidden=true;
    $('save-audio-a').disabled=true;$('compare-audio').disabled=true;
  }
  function render(run,historical){
    state.lastRendered=run;
    const data=run.result.audio;$('audio-profile').hidden=!data;
    $('audio-matches').replaceChildren();
    if(data){
      const p=data.preprocessing;
      $('audio-analysis-context').textContent=`Căutarea ${run.revision} · fragment ${p.selected_start_s.toFixed(2)}–${p.selected_end_s.toFixed(2)} s · influență audio ${Math.round(run.result.configuration.beta*100)}%`;
      $('audio-weak').hidden=!data.weak_margin;
      for(const match of data.matches){
        const item=element('li','');item.append(element('strong','',match.sound),element('p','',match.visual),
          element('span','hint',`Pondere relativă ${(match.weight*100).toFixed(1)}% · asociere ${match.association==='literal'?'literală':match.association==='evocative'?'evocativă':'literală și evocativă'}`));
        $('audio-matches').append(item);
      }
    }
    const eligible=!!(run.result.configuration.upload_id&&data);
    $('save-audio-a').disabled=!eligible;
    $('compare-audio').disabled=!eligible||!savedA||savedA===run.run_id||historical;
  }
  function drawSide(target,side,label){
    target.replaceChildren();target.append(element('h4','',`${label} · Căutarea ${side.revision}`));
    const interval=side.audio_interval;
    target.append(element('p','hint',`${interval.selected_start_s.toFixed(2)}–${interval.selected_end_s.toFixed(2)} s · ${side.audio_matches[0].sound}`));
    for(const item of side.results){
      const card=element('article','comparison-card');const image=document.createElement('img');image.src=item.image_url;image.alt=item.title||'Operă';image.loading='lazy';
      const info=element('div','');info.append(element('strong','',item.title||'Titlu indisponibil'),
        element('p','hint',(item.artist||'Artist necunoscut')+' · '+(item.date_display||'Datare indisponibilă')),
        element('p','hint',`${item.artwork_id} · scor ${item.score.toFixed(3)}`));card.append(image,info);target.append(card);
    }
  }
  async function compare(restore=false){
    if(!savedA||!savedB)return;
    const generation=state.generation,sessionId=state.session.session_id;
    try{
      const data=await api(`/api/sessions/${sessionId}/audio-comparisons`,{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({revision:state.session.revision,left_run_id:savedA,right_run_id:savedB})});
      if(generation!==state.generation||state.session.session_id!==sessionId)return;
      drawSide($('comparison-left'),data.left,'A');drawSide($('comparison-right'),data.right,'B');
      $('comparison-context').textContent=`Aceeași fotografie, regiune, descriere, ponderi și filtre, verificate pe server. A: revizia ${data.left.revision}; B: revizia ${data.right.revision}. Comparația căutărilor salvate nu modifică rezultatul curent.`;
      $('audio-comparison').hidden=false;persist();
      if(!restore)$('audio-comparison').scrollIntoView({behavior:'smooth',block:'start'});
    }catch(e){
      if(restore){$('comparison-hint').textContent='Comparația salvată nu mai este disponibilă. Alege din nou două căutări.';return;}
      error(e.message);if(e.code==='STALE_REVISION')await refreshRevision();
    }
  }
  async function restoreComparison(){
    try{const saved=JSON.parse(localStorage.getItem(key())||'null');savedA=saved?.a||null;savedB=saved?.b||null;}
    catch{savedA=null;savedB=null;}
    summary();if(state.lastRendered)render(state.lastRendered,false);if(savedA&&savedB)await compare(true);
  }
  function restoreConfig(c){
    $('use-audio').checked=!!c.audio_id&&c.beta>0;
    $('beta').value=String(c.beta??0);$('audio-start').value=String(c.audio_start??0);
    if(c.audio_end!==null&&c.audio_end!==undefined)$('audio-end').value=String(c.audio_end);
  }
  function reset(){clearUpload();savedA=null;savedB=null;summary();clearResult();}
  function init(){
    $('audio-file').onchange=async()=>{
      const file=$('audio-file').files[0];if(!file||state.uploading)return;error('');
      if(file.size>20971520){error('Fișierul audio depășește 20 MiB.');return;}
      mediaBusy(true);$('status').textContent='Verific fișierul audio…';
      try{
        const body=new FormData();body.append('file',file);body.append('revision',state.session.revision);
        const data=await api(`/api/sessions/${state.session.session_id}/audio`,{method:'POST',body});
        state.session.revision=data.revision;showUpload(data);$('use-audio').checked=true;
        if($('mode').value==='metadata')$('mode').value='semantic';
        $('beta').value=(state.upload&&$('use-photo').checked)||$('text').value.trim()?'.5':'1';
        window.controls();window.dirty();
        $('status').textContent='Sunetul este pregătit. Alege fragmentul și pornește căutarea.';await history();
      }catch(e){error(e.message);if(e.code==='STALE_REVISION')await refreshRevision();}
      finally{mediaBusy(false);}
    };
    $('delete-audio').onclick=async()=>{
      if(!state.audio||state.uploading)return;error('');mediaBusy(true);window.dirty();state.run=null;
      try{
        const data=await api(`/api/sessions/${state.session.session_id}/audio/${state.audio.upload_id}`,{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:state.session.revision})});
        state.session.revision=data.revision;clearUpload();clearComparison();clearResults();window.controls();
        $('status').textContent=data.cleanup_pending?'Sunetul a fost eliminat din sesiune. Ștergerea fișierului este în curs.':'Sunetul a fost șters. Fotografia și textul sunt păstrate.';await history();
      }catch(e){error(e.message);if(e.code==='STALE_REVISION')await refreshRevision();}
      finally{mediaBusy(false);await exhibitionUI.restore();}
    };
    for(const id of ['use-audio','audio-start','audio-end','beta'])$(id).addEventListener('input',()=>{window.dirty();window.controls();});
    $('save-audio-a').onclick=()=>{
      if(!state.lastRendered?.result?.audio||!state.lastRendered.result.configuration.upload_id)return;
      savedA=state.lastRendered.run_id;savedB=null;persist();summary();$('audio-comparison').hidden=true;$('compare-audio').disabled=true;
    };
    $('compare-audio').onclick=()=>{savedB=state.lastRendered?.run_id;compare();};
    $('clear-comparison').onclick=clearComparison;
  }
  return {init,controls,payload,validate,busy,dirty,clearResult,render,reset,showUpload,restoreConfig,restoreComparison,clearComparison};
})();
