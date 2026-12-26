'use strict';
const exhibitionUI=(()=>{
  let saved=null,current=null,ready=false,selected=new Set(),galleryIndex=0,epoch=0,chain=Promise.resolve(),posterURL=null,detailToken=0;
  const endpoint=()=>`/api/sessions/${state.session.session_id}/exhibition`;
  const json=body=>({headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const validSession=id=>state.session?.session_id===id;
  function dialogControls(dialog){return Array.from(dialog.querySelectorAll('button,input,select,textarea,a[href],summary,audio[controls],[tabindex]')).filter(el=>!el.classList.contains('dialog-focus-guard')&&!el.disabled&&el.tabIndex>=0&&el.getClientRects().length);}
  function openDialog(id){
    const dialog=$(id);
    if(!dialog.querySelector('.dialog-focus-guard')){
      for(const end of [false,true]){const guard=document.createElement('button');guard.type='button';guard.className='dialog-focus-guard';guard.textContent=end?'Revino la începutul ferestrei':'Revino la sfârșitul ferestrei';guard.onfocus=()=>{const controls=dialogControls(dialog);(end?controls[0]:controls.at(-1))?.focus();};if(end)dialog.append(guard);else dialog.prepend(guard);}
    }
    if(!dialog.open){dialog.showModal();dialogControls(dialog)[0]?.focus();}
  }
  function closeDialog(id){if($(id).open)$(id).close();}
  function openControls(){if(matchMedia('(max-width:760px)').matches){$('controls-slot').append($('control-panel'));openDialog('controls-dialog');}}
  function closeControls(){closeDialog('controls-dialog');}
  function positionControls(){if(!matchMedia('(max-width:760px)').matches){closeControls();$('explore-workspace').prepend($('control-panel'));}}
  function explore(){closeControls();$('exhibition-view').hidden=true;$('workspace-view').hidden=false;$('selection-tray').hidden=!selected.size;$('explore-workspace').scrollIntoView({behavior:'smooth'});}
  function selection(){
    $('selection-tray').hidden=!selected.size||!$('exhibition-view').hidden;
    $('selection-thumbs').replaceChildren();
    for(const id of selected){const item=current?.result.results.find(i=>i.artwork_id===id);if(item){const img=element('img','');img.src=item.image_url;img.alt=item.title;$('selection-thumbs').append(img);}}
    $('selection-count').textContent=`${selected.size} / 8 opere${selected.size<6?' · alege minimum 6':''}`;
    $('build-selected').disabled=!ready||selected.size<6;
    for(const button of document.querySelectorAll('[data-select]')){const on=selected.has(button.dataset.select);button.textContent=on?'În expoziție ✓':'Adaugă în expoziție';button.setAttribute('aria-pressed',String(on));button.disabled=!ready||(!on&&selected.size>=8);button.closest('article').classList.toggle('is-selected',on);}
  }
  function begin(run,historical){if(current?.run_id!==run.run_id)selected.clear();current=run;state.lastRendered=run;ready=!historical&&run.is_current&&run.status==='SUCCEEDED'&&run.result.returned>0;$('build-tools').hidden=false;$('build-auto').disabled=!ready;selection();}
  function dirty(){ready=false;$('build-auto').disabled=true;selection();}
  function clearSearch(){current=null;state.lastRendered=null;selected.clear();ready=false;$('build-tools').hidden=true;selection();}
  function decorate(card,item,run){
    const image=card.querySelector('.art-image');image.type='button';image.setAttribute('aria-label',`Vezi ${item.title}`);image.onclick=()=>details(item,run);
    const actions=element('div','art-actions');const detail=element('button','secondary','Vezi detalii');detail.type='button';detail.onclick=()=>details(item,run);
    const add=element('button','secondary','Adaugă în expoziție');add.type='button';add.dataset.select=item.artwork_id;add.onclick=()=>{if(!ready)return;if(selected.has(item.artwork_id))selected.delete(item.artwork_id);else if(selected.size<8)selected.add(item.artwork_id);selection();};actions.append(detail,add);card.querySelector('.art-content').append(actions);
  }
  function drawPalette(target,colors,label){target.append(element('p','hint',label));const row=element('div','palette');for(const c of colors){const swatch=element('span','');swatch.style.backgroundColor=c.hex;swatch.title=c.hex;swatch.setAttribute('aria-label',c.hex);row.append(swatch);}target.append(row);}
  async function details(item,run=null){
    const token=++detailToken,sid=state.session?.session_id,body=$('detail-body');body.replaceChildren(element('h2','',item.title));body.firstChild.id='detail-title';openDialog('art-dialog');
    try{
      const art=await api(`/api/artworks/${item.artwork_id}`);
      let photo=null;if(run?.result.configuration.upload_id)photo=await api(`/api/sessions/${sid}/runs/${run.run_id}/comparison`);
      if(token!==detailToken||!validSession(sid))return;
      const image=element('img','');image.src=art.image_url;image.alt=art.title;
      const info=element('div','');const title=element('h2','',art.title||'Titlu indisponibil');title.id='detail-title';info.append(title,element('p','',art.artist||'Artist necunoscut'));
      const dl=element('dl','');for(const [label,value] of [['Datare',art.date_display||'Datare indisponibilă'],['Tehnică',art.technique||'Tehnică indisponibilă'],['Muzeu','Cleveland Museum of Art'],['Drepturi',art.license]])dl.append(element('dt','',label),element('dd','',value));info.append(dl);
      drawPalette(info,art.palette,'Paleta operei · rezumat vizual al culorilor');
      if(photo){const p=element('img','comparison-photo');p.src=photo.image_url;p.alt=photo.region?'Regiunea fotografiei folosită în această căutare':'Fotografia folosită în această căutare';info.append(p);drawPalette(info,photo.palette,'Paleta fotografiei / regiunii analizate');}
      if(item.scores){info.append(element('h3','','De ce apare aici?'));for(const [key,label] of [['clip','Subiect'],['hsv','Culoare'],['audio','Sunet'],['combined','Total'],['metadata','Metadate'],['rrf','RRF']])if(item.scores[key]!=null){const row=element('div','detail-score');row.append(element('span','',label),element('span','',item.scores[key].toFixed(key==='rrf'?4:3)));info.append(row);}info.append(element('p','hint',`Scoruri ale căutării ${run.revision}; similarități și ranguri, nu probabilități. Paletele nu explică integral modelul semantic.`));}
      info.append(element('p','hint',art.credit_line||'Credit indisponibil în sursă'));const source=element('a','source-link','Vezi opera la muzeu ↗');source.href=art.source_url;source.target='_blank';source.rel='noopener';info.append(source);body.replaceChildren(image,info);
    }catch(e){if(token===detailToken)body.append(element('p','error',e.message));}
  }
  function renderSaved(){
    if(!saved)return;
    $('exhibition-title').value=saved.title;$('coherence').value=String(saved.coherence);$('coherence-value').textContent=`Coerență ${Math.round(saved.coherence*100)}%`;
    $('exhibition-counter').textContent=`${saved.items.length} / ${saved.target_count} opere`;
    $('pin-count').textContent=`${saved.items.filter(i=>i.pinned).length} opere fixate`;
    $('exhibition-source').textContent=`Căutarea ${saved.source_revision} · ${saved.eligible_count} opere eligibile. Filtrele și intrările acestei căutări sunt păstrate.`;
    $('exhibition-saved').textContent=`Salvat · versiunea ${saved.version}`;
    $('alternatives-info').textContent=`${saved.alternative_count} alternative în întregul domeniu eligibil`;
    $('exhibition-notice').textContent=saved.insufficient?`Sunt disponibile ${saved.items.length} din ${saved.target_count} lucrări cerute. Filtrele au fost păstrate.`:saved.alternative_count?'':'Nu există alte opere care respectă filtrele acestei căutări.';
    $('exhibition-grid').replaceChildren();
    saved.items.forEach((item,index)=>{
      const card=element('article','curated-work'+(item.pinned?' is-pinned':''));card.dataset.artworkId=item.artwork_id;
      const frame=element('div','curated-image'),image=element('img','');image.src=item.image_url;image.alt=item.title;frame.append(image);
      const top=element('div','curated-image-top');top.append(element('span','curated-number',String(index+1).padStart(2,'0')));
      const pin=element('button','pin-button',item.pinned?'● Fixată':'◇ Fixează');pin.setAttribute('aria-pressed',String(item.pinned));pin.setAttribute('aria-label',`${item.pinned?'Deblochează':'Fixează'} ${item.title}`);pin.onclick=()=>edit({action:'pin',artwork_id:item.artwork_id,pinned:!item.pinned});top.append(pin);frame.append(top);card.append(frame,element('h2','',item.title),element('p','',`${item.artist||'Artist necunoscut'} · ${item.date_display||'Datare indisponibilă'}`));
      const actions=element('div','curated-actions');for(const [delta,label] of [[-1,'mai devreme'],[1,'mai târziu']]){const move=element('button','',delta<0?'←':'→');move.setAttribute('aria-label',`Mută ${item.title} ${label}`);move.disabled=index+delta<0||index+delta>=saved.items.length;move.onclick=()=>{const ids=saved.items.map(i=>i.artwork_id);[ids[index],ids[index+delta]]=[ids[index+delta],ids[index]];edit({action:'reorder',artwork_ids:ids});};actions.append(move);}
      const replace=element('button','replace-work','Înlocuiește ↗');replace.disabled=item.pinned||!saved.alternative_count;replace.title=item.pinned?'Deblochează opera pentru a o înlocui':!saved.alternative_count?'Nu există alternative eligibile':'Păstrează celelalte opere și caută o alternativă';replace.onclick=()=>edit({action:'replace',artwork_id:item.artwork_id});actions.append(replace);card.append(actions);$('exhibition-grid').append(card);
    });
    $('enter-gallery').disabled=!saved.items.length;$('diversify').disabled=saved.items.every(i=>i.pinned);
  }
  function showSaved(){if(!saved){explore();error('Construiește mai întâi o expoziție dintr-o căutare finalizată.');return;}closeControls();$('workspace-view').hidden=true;$('selection-tray').hidden=true;$('exhibition-view').hidden=false;renderSaved();window.scrollTo(0,0);}
  function change(task){
    const sid=state.session.session_id;epoch++;
    chain=chain.then(async()=>{
      if(!validSession(sid))return false;
      $('exhibition-feedback').textContent='Salvez selecția…';
      const buttons=Array.from(document.querySelectorAll('#exhibition-grid button,#diversify,#build-auto,#build-selected')).map(b=>[b,b.disabled]);
      for(const [b] of buttons)b.disabled=true;
      try{const result=await task();if(!validSession(sid))return false;saved=result;renderSaved();$('exhibition-feedback').textContent='Expoziția este salvată. Ordinea și fixările sunt păstrate.';return true;}
      catch(e){if(validSession(sid)){error(e.message);$('exhibition-feedback').textContent=e.message;if(e.code==='STALE_REVISION'){try{await refreshRevision();}catch(refreshError){error(refreshError.message);}}}return false;}
      finally{if(validSession(sid)){for(const [b,disabled] of buttons)if(b.isConnected)b.disabled=disabled;$('build-auto').disabled=!ready;selection();}}
    });return chain;
  }
  function edit(body){return change(()=>api(endpoint(),{method:'PATCH',...json({revision:state.session.revision,version:saved.version,...body})}));}
  async function create(manual){
    if(!current||!ready)return;
    const created=await change(()=>api(endpoint(),{method:'POST',...json({revision:state.session.revision,expected_version:saved?.version??null,run_id:current.run_id,title:saved?.title||'Perspective personale',target_count:manual?selected.size:Number($('exhibition-size').value),coherence:saved?.coherence??.75,artwork_ids:manual?[...selected]:[]})}));
    if(created)showSaved();
  }
  async function restore(){
    if(!state.session)return;const sid=state.session.session_id,token=epoch;
    try{const result=await api(endpoint());if(!validSession(sid)||token!==epoch)return;saved=result;if(!$('exhibition-view').hidden){if(saved)renderSaved();else explore();}}
    catch(e){if(validSession(sid)){error(e.message);$('exhibition-feedback').textContent=e.message;}}
  }
  function gallery(){
    if(!saved?.items.length)return;galleryIndex=0;galleryFrame();const player=$('gallery-audio');player.pause();player.hidden=!saved.audio_url;
    if(saved.audio_url){player.src=saved.audio_url;player.load();}else{player.removeAttribute('src');player.load();}
    $('gallery-name').textContent=saved.title;openDialog('gallery-dialog');
  }
  function galleryFrame(){
    const items=saved.items,item=items[galleryIndex];$('gallery-image').src=item.image_url;$('gallery-image').alt=item.title;
    $('gallery-previous').src=items[(galleryIndex-1+items.length)%items.length].image_url;$('gallery-following').src=items[(galleryIndex+1)%items.length].image_url;
    $('gallery-title').textContent=item.title;$('gallery-counter').textContent=`${String(galleryIndex+1).padStart(2,'0')} / ${items.length}`;
    $('gallery-caption').textContent=`${item.artist||'Artist necunoscut'} · ${item.date_display||'Datare indisponibilă'} · ${item.technique||'Tehnică indisponibilă'} · Cleveland Museum of Art`;
    $('gallery-thumbnails').replaceChildren();items.forEach((work,index)=>{const b=element('button','');b.setAttribute('aria-label',`Opera ${index+1}: ${work.title}`);b.setAttribute('aria-current',String(index===galleryIndex));const im=element('img','');im.src=work.image_url;im.alt='';b.append(im);b.onclick=()=>{galleryIndex=index;galleryFrame();};$('gallery-thumbnails').append(b);});
  }
  function step(delta){galleryIndex=(galleryIndex+delta+saved.items.length)%saved.items.length;galleryFrame();}
  function revokePoster(){if(posterURL)URL.revokeObjectURL(posterURL);posterURL=null;$('poster-preview').removeAttribute('src');$('poster-preview').hidden=true;}
  function exports(){if(!saved)return;$('gallery-audio').pause();revokePoster();$('include-personal-photo').checked=false;$('include-personal-photo').disabled=!saved.configuration.upload_id;$('export-status').textContent='';openDialog('export-dialog');}
  async function exportFile(format,preview=false){
    const sid=state.session.session_id,version=saved.version,id=saved.exhibition_id;const photo=format==='png'&&$('include-personal-photo').checked;
    $('export-status').textContent='Pregătesc exportul cu creditele operelor…';
    try{const r=await fetch(`${endpoint()}/export/${format}?version=${version}&include_photo=${photo}`);if(!r.ok){const body=await r.json();throw new Error(body.error?.message||'Exportul nu este disponibil.');}const blob=await r.blob();if(!validSession(sid)||saved?.version!==version||saved?.exhibition_id!==id)throw new Error('Expoziția s-a schimbat. Reîncearcă exportul selecției curente.');
      if(preview){revokePoster();posterURL=URL.createObjectURL(blob);$('poster-preview').src=posterURL;$('poster-preview').hidden=false;}else{const url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download=`muse-exhibition.${format}`;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),20000);}
      $('export-status').textContent=preview?'Previzualizare a selecției salvate.':'Exportul a fost pregătit.';
    }catch(e){if(validSession(sid))$('export-status').textContent=e.message;}
  }
  function reset(){epoch++;saved=null;current=null;ready=false;selected.clear();detailToken++;revokePoster();for(const d of document.querySelectorAll('dialog[open]'))d.close();$('detail-body').replaceChildren();$('gallery-audio').pause();$('gallery-audio').removeAttribute('src');$('gallery-audio').load();$('exhibition-view').hidden=true;$('workspace-view').hidden=false;clearSearch();}
  function init(){
    document.querySelectorAll('[data-close-dialog]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
    document.querySelectorAll('dialog').forEach(d=>d.addEventListener('click',e=>{const box=d.getBoundingClientRect();if(e.target===d&&(e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom))d.close();}));
    $('controls-dialog').addEventListener('close',positionControls);matchMedia('(max-width:760px)').addEventListener('change',positionControls);
    $('mobile-controls').onclick=openControls;$('start-exploring').onclick=explore;$('go-explore').onclick=explore;$('back-explore').onclick=explore;
    $('go-home').onclick=()=>{$('exhibition-view').hidden=true;$('workspace-view').hidden=false;selection();window.scrollTo({top:0,behavior:'smooth'});};
    document.querySelectorAll('[data-entry]').forEach(b=>b.onclick=()=>{explore();openControls();$(b.dataset.entry).focus();});
    $('open-exhibition').onclick=async()=>{await restore();showSaved();};$('reload-exhibition').onclick=()=>restore();
    $('build-auto').onclick=()=>create(false);$('build-selected').onclick=()=>create(true);
    $('exhibition-title').onchange=()=>edit({action:'title',title:$('exhibition-title').value});$('exhibition-title').onkeydown=e=>{if(e.key==='Enter')e.target.blur();};
    $('coherence').oninput=()=>{$('coherence-value').textContent=`Coerență ${Math.round(Number($('coherence').value)*100)}% · apasă Actualizează selecția`;};
    $('diversify').onclick=()=>edit({action:'diversify',coherence:Number($('coherence').value)});
    $('enter-gallery').onclick=gallery;$('gallery-prev').onclick=()=>step(-1);$('gallery-next').onclick=()=>step(1);
    $('gallery-dialog').addEventListener('keydown',e=>{if(e.target.closest('input,textarea,select,audio'))return;if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();step(e.key==='ArrowRight'?1:-1);}});
    $('gallery-dialog').addEventListener('close',()=>{$('gallery-audio').pause();if(!$('exhibition-view').hidden)$('enter-gallery').focus();});
    $('gallery-audio').addEventListener('play',()=>{const player=$('gallery-audio'),c=saved.configuration,start=c.audio_start??0,end=c.audio_end??start+10;if(player.currentTime<start||player.currentTime>=end)player.currentTime=start;});
    $('gallery-audio').addEventListener('timeupdate',()=>{if(saved&&$('gallery-audio').currentTime>=(saved.configuration.audio_end??(saved.configuration.audio_start??0)+10))$('gallery-audio').pause();});
    $('art-dialog').addEventListener('close',()=>{detailToken++;});$('open-export').onclick=exports;$('gallery-export').onclick=exports;
    $('export-dialog').addEventListener('close',revokePoster);$('preview-poster').onclick=()=>exportFile('png',true);$('download-png').onclick=()=>exportFile('png');$('download-json').onclick=()=>exportFile('json');
    $('open-delete-session').onclick=()=>{$('delete-session-status').textContent='';openDialog('delete-session-dialog');};
    $('confirm-delete-session').onclick=async()=>{
      const sid=state.session.session_id;try{$('confirm-delete-session').disabled=true;const result=await api(`/api/sessions/${sid}`,{method:'DELETE',...json({revision:state.session.revision})});if(!validSession(sid))return;localStorage.removeItem(`muse-audio-comparison-${sid}`);localStorage.removeItem('muse-session');await newSession();$('status').textContent=result.cleanup_pending?'Sesiunea a fost eliminată. Curățarea fișierelor continuă.':'Sesiunea și fișierele sale au fost șterse. Poți începe o explorare nouă.';}catch(e){$('delete-session-status').textContent=e.message;if(e.code==='STALE_REVISION')await refreshRevision();}finally{$('confirm-delete-session').disabled=false;}
    };
  }
  function featured(records){document.querySelectorAll('[data-feature]').forEach(b=>{const item=records[Number(b.dataset.feature)];if(!item)return;const im=b.querySelector('img');im.src=item.image_url;im.alt=item.title;b.setAttribute('aria-label',`Vezi ${item.title}`);b.onclick=()=>details(item);b.parentElement.querySelector('figcaption').textContent=`${item.artist||'Artist necunoscut'} · ${item.date_display||'Datare indisponibilă'}`;});}
  return {init,begin,decorate,selection,dirty,clearSearch,restore,reset,featured,closeControls};
})();
