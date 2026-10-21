'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="updater-token"]').content;
let state = { rows: [], files: [], excluded: new Set(), loaded: false, busy: false, ready: false, settings: null, preview: null };
let fileRefresh = 0;
state.mode='custom'; state.tabs={}; state.registrationLinks={};
const node = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
function message(text, success=false) { $('message').textContent = text; $('message').hidden = !text; $('message').className = success ? 'success' : ''; }
async function api(path, data, blob=false) {
  const response = await fetch('/api/' + path, {method: data === undefined ? 'GET' : 'POST', headers:{'X-Updater-Token':token, ...(data === undefined ? {} : {'Content-Type':'application/json'})}, body: data === undefined ? undefined : JSON.stringify(data)});
  if (!response.ok) { const result = await response.json(); throw new Error(result.error || 'Something went wrong. Try again.'); }
  return blob ? response.blob() : response.json();
}
function controls() {
  for (const id of ['select-all-documents','deselect-all-documents']) $(id).disabled = !state.loaded || state.busy;
  $('check-links').disabled = !state.ready || state.busy;
  $('preview').disabled = !state.loaded || state.busy;
  $('generate').disabled = !state.ready || state.busy;
  for (const id of ['choose-folder','change-folder','import-table','load-saved','tap-preset','hiring-preset','blank-preset','find-links','add-row','export-table']) $(id).disabled = state.busy;
  for (const input of document.querySelectorAll('input:not([type=file]),textarea,.remove-row')) input.disabled = state.busy || input.dataset.patternBlocked === 'true';
  $('action-note').textContent = state.busy ? 'Working on your documents…' : state.ready ? 'Preview ready.' : state.loaded ? 'Ready to preview.' : 'Choose a folder to begin.';
}
function dirty() {
  state.ready = false; state.preview = null; $('link-results').replaceChildren();
  $('preview-status').textContent = $('review-results').hidden ? 'Not previewed' : 'Preview out of date';
  $('preview-status').className = 'status-badge'; controls();
}
function lines(value) { return value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean); }
function payload() { return {mode:state.mode, include_approving:$('include-approving').checked, registration_links:state.registrationLinks, rows:state.rows.filter(row=>state.mode!=='tap'||$('include-approving').checked||!/^Approving session:/i.test(row.label)), output_name:$('output-name').value, ignore_files:lines($('ignore-patterns').value), excluded_files:[...state.excluded].sort(), options:{case_sensitive:$('case-sensitive').checked,preserve_case:$('preserve-case').checked,whole_word:$('whole-word').checked},leftover_terms:lines($('leftover-input').value)}; }
function renderRows() {
  const body = $('replacement-rows'); body.replaceChildren();
  state.rows.forEach((row, index) => {
    if(state.mode==='tap'&&!$('include-approving').checked&&/^Approving session:/i.test(row.label))return;
    const tr=node('tr');
    for (const key of ['label','old','new']) {
      const td=node('td'), input=node('textarea'); input.value=row[key] || ''; input.rows=2;
      input.placeholder=key==='label' ? 'Optional label' : key==='old' ? 'Existing wording or URL' : 'Replacement wording or URL';
      input.setAttribute('aria-label', `${key === 'label' ? 'Label' : key === 'old' ? 'Old text' : 'New text'} for row ${index+1}`);
      input.addEventListener('input',()=>{row[key]=input.value;if(key==='old') {const url=/^https?:\/\//i.test(input.value.trim());if(url) row.rename_files=false; check.checked=row.rename_files;check.dataset.patternBlocked=String(url);check.disabled=url;check.title=url?'URL rules update hyperlink destinations, not filenames':'Also change filenames';}dirty();});
      td.append(input);tr.append(td);
    }
    const td=node('td'), check=node('input'); check.type='checkbox';check.checked=!!row.rename_files;check.setAttribute('aria-label',`Update filenames for row ${index+1}`);
    check.dataset.patternBlocked=String(/^https?:\/\//i.test(row.old)); check.disabled=check.dataset.patternBlocked==='true';
    check.addEventListener('change',()=>{row.rename_files=check.checked;dirty();});td.append(check);tr.append(td);
    const last=node('td'), remove=node('button','×','remove-row');remove.setAttribute('aria-label',`Remove row ${index+1}`);
    remove.addEventListener('click',()=>{state.rows.splice(index,1);renderRows();dirty();});last.append(remove);tr.append(last);body.append(tr);
  }); controls();
}
function hasEdits() {return state.rows.some(row=>row.old || row.new);}
function setRows(rows, kind) {
  state.mode=kind; $('approving-option').hidden=kind!=='tap';
  state.rows = structuredClone(rows); renderRows(); dirty();
  $('tap-preset').classList.toggle('selected', kind==='tap'); $('blank-preset').classList.toggle('selected', kind==='custom'); $('hiring-preset').classList.toggle('selected', kind==='hiring');
  $('preset-hint').textContent = kind==='tap' ? 'TAP / STRAP starter rows are ready. Fill only the items that change this semester; add rows for additional sessions.' : 'Add text or hyperlink URLs. Use the exact old wording, including punctuation.';
}
function applyImported(result) {
  setRows(result.rows,'custom');
  if (result.ignore_files) $('ignore-patterns').value=result.ignore_files.join('\n');
  if (result.options) {
    $('case-sensitive').checked=!!result.options.case_sensitive;
    $('preserve-case').checked=result.options.preserve_case!==false;
    $('whole-word').checked=result.options.whole_word!==false;
  }
  if (result.leftover_terms) $('leftover-input').value=result.leftover_terms.join('\n');
  refreshFiles();dirty();
}
async function refreshFiles() {
  if (!state.files.length) return;
  const request=++fileRefresh;
  try {
    const result=await api('files',{ignore_files:lines($('ignore-patterns').value),mode:state.mode,include_approving:$('include-approving').checked});
    if(request!==fileRefresh)return;
    const list=$('file-list');list.replaceChildren(); let included=0;
    result.files.forEach(file=>{
      const excluded=!!file.pattern || state.excluded.has(file.path) || !file.supported;
      const row=node('label',undefined,'file-item'+(excluded?' excluded':''));
      const checkbox=node('input');checkbox.type='checkbox';checkbox.checked=!excluded;
      checkbox.dataset.patternBlocked=String(!file.supported || !!file.pattern);checkbox.disabled=state.busy || checkbox.dataset.patternBlocked==='true';
      checkbox.setAttribute('aria-label',`Include ${file.path}`);
      checkbox.addEventListener('change',()=>{checkbox.checked?state.excluded.delete(file.path):state.excluded.add(file.path);dirty();refreshFiles();});
      const text=node('span',file.path);if(file.pattern)text.append(node('small','Skipped by '+file.pattern));else if(!file.supported)text.append(node('small','Not a supported Word document'));else if(excluded)text.append(node('small','Skipped by your selection'));
      row.append(checkbox,text);list.append(row);if(!excluded)included++;
    });
    $('file-count').textContent=`(${included} included)`;
  } catch(error) {message(error.message);}
}
async function chooseFolder(files) {
  if(!files.length)return;
  state.registrationLinks={};$('registration-links').replaceChildren();
  message('');state.busy=true;state.loaded=false;state.ready=false;state.excluded.clear();controls();
  $('review-results').hidden=true;$('review-empty').hidden=false;$('preview-status').textContent='Not previewed';
  try {
    const firstPath=files[0].webkitRelativePath;
    if(!firstPath || !firstPath.includes('/'))throw new Error('Please use Choose a folder to select the whole folder.');
    const folder=firstPath.split('/')[0];
    const entries=files.map(file=>({file,path:file.webkitRelativePath.slice(folder.length+1)}));
    const result=await api('folder',{folder,files:entries.map(item=>item.path)});
    state.files=result.files;$('output-name').value=result.output_name;$('folder-name').textContent=folder;$('folder-info').hidden=false;$('choose-folder').hidden=true;
    const supported=new Set(result.files.filter(file=>file.supported).map(file=>file.path));
    const docs=entries.filter(item=>supported.has(item.path));
    if(docs.some(item=>item.file.size>40*1024*1024) || docs.reduce((sum,item)=>sum+item.file.size,0)>200*1024*1024)throw new Error('Each document must be under 40 MB; the whole batch must be under 200 MB.');
    for(let i=0;i<docs.length;i++) {
      $('folder-progress').textContent=`Loading document ${i+1} of ${docs.length}…`;
      const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);reader.onerror=()=>reject(new Error('Unable to read '+docs[i].path));reader.readAsDataURL(docs[i].file);});
      await api('upload',{path:docs[i].path,data});
    }
    state.loaded=true;$('folder-progress').textContent=`${docs.length} Word documents loaded · Originals unchanged`;
    await refreshFiles();
  } catch(error) {message(error.message);$('folder-progress').textContent='Folder not ready. Choose it again to retry.';}
  finally {state.busy=false;controls();}
}
function download(blob, filename) {const url=URL.createObjectURL(blob), link=node('a');link.href=url;link.download=filename;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);}
function detail(title, items, render, open=false) {
  const box=node('details',undefined,'review-details');box.open=open;box.append(node('summary',`${title} (${items.length})`));
  const list=node('div',undefined,'result-list');items.forEach(item=>list.append(render(item)));box.append(list);return box;
}
function review(report) {
  const area=$('review-results');area.replaceChildren();area.hidden=false;$('review-empty').hidden=true;
  const metrics=node('div',undefined,'metrics');for(const [value,label] of [[report.processed,'documents checked'],[report.changes.reduce((sum,r)=>sum+r.count,0),'changes'],[report.skipped.length,'files skipped']]){const item=node('div',undefined,'metric');item.append(node('strong',String(value)),node('span',label));metrics.append(item);}area.append(metrics);
  const notices=[...report.errors.map(x=>({title:x.file,message:x.message})),...report.warnings.map(x=>({title:x.file,message:x.message})),...report.unmatched.map(x=>({title:'No matches found',message:x})),...report.leftovers.map(x=>({title:x.file,message:`Possibly outdated text: ${x.term}. ${x.context}`}))];
  if(notices.length)area.append(detail('Needs a look',notices,item=>{const d=node('div',undefined,'result-item warning-item');d.append(node('strong',item.title),node('span',item.message));return d;},true));
  area.append(detail('Replacement matches',report.rules,item=>{const d=node('div',undefined,'result-item');d.append(node('strong',`${item.label} · ${item.matches} match${item.matches===1?'':'es'}`),node('span',item.old,'before'),node('span',' → '),node('span',item.new,'after'));return d;}));
  if(report.changes.length)area.append(detail('Changes by document',report.changes,item=>{const d=node('div',undefined,'result-item');d.append(node('strong',item.file),node('span',item.old_value,'before'),node('span',' → '),node('span',item.new_value,'after'),node('small',`${item.location} · ${item.parameter} · ${item.count} occurrence${item.count===1?'':'s'}`));return d;},notices.length===0));
  else area.append(node('p','No changes matched. Check your old text and URLs before downloading.','empty-note'));
  if(report.skipped.length)area.append(detail('Skipped files',report.skipped,item=>{const d=node('div',undefined,'result-item');d.append(node('strong',item.file),node('small',item.reason));return d;}));
  $('preview-status').textContent=report.errors.length?'Resolve errors':'Preview ready';$('preview-status').className='status-badge'+(report.errors.length?'':' ready');
}
function selectAllDocuments(selected) {
  if (!state.loaded || state.busy) return;
  for (const file of state.files) {
    if (!file.supported) continue;
    if (selected) state.excluded.delete(file.path);
    else state.excluded.add(file.path);
  }
  dirty();
  refreshFiles();
}
$('select-all-documents').onclick=()=>selectAllDocuments(true);
$('deselect-all-documents').onclick=()=>selectAllDocuments(false);
$('choose-folder').onclick=$('change-folder').onclick=()=>$('folder-picker').click();
$('folder-picker').onchange=event=>{chooseFolder([...event.target.files]);event.target.value='';};
function switchTab(kind) {
  state.tabs[state.mode]=structuredClone(state.rows);
  const defaults=kind==='tap'?state.settings.preset:kind==='hiring'?state.settings.hiring_preset:[{label:'',old:'',new:'',rename_files:false}];
  setRows(state.tabs[kind]||defaults,kind);
  state.registrationLinks={};$('registration-links').replaceChildren();refreshFiles();
}
$('tap-preset').onclick=()=>switchTab('tap');
$('hiring-preset').onclick=()=>switchTab('hiring');
$('blank-preset').onclick=()=>switchTab('custom');
$('include-approving').onchange=()=>{state.registrationLinks={};$('registration-links').replaceChildren();renderRows();dirty();refreshFiles();};
$('find-links').onclick=async()=>{
  state.busy=true;controls();message('');
  try {
    const result=await api('discover-links',payload());
    const area=$('registration-links');area.replaceChildren();
    const groups=new Map();
    for(const link of result.links.filter(x=>x.registration)) {
      if(!groups.has(link.url))groups.set(link.url,[]);
      groups.get(link.url).push(link);
    }
    const current={};
    for(const [url,links] of groups) {
      current[url]=state.registrationLinks[url]||'';
      const card=node('div',undefined,'result-item');
      card.append(node('strong',`Registration link ${groups.size===1?'': [...groups.keys()].indexOf(url)+1}`));
      const contexts=[...new Set(links.map(x=>x.context))];
      contexts.forEach(context=>card.append(node('p',context)));
      card.append(node('small',[...new Set(links.map(x=>x.file))].join(' · ')));
      const input=node('input');input.type='url';input.placeholder='New registration URL';input.value=current[url];input.setAttribute('aria-label','New registration URL '+([...groups.keys()].indexOf(url)+1));
      input.oninput=()=>{state.registrationLinks[url]=input.value;dirty();};card.append(input);
      const details=node('details');details.append(node('summary','Current destination'),node('span',url));card.append(details);area.append(card);
    }
    state.registrationLinks=current;
    if(!groups.size)area.append(node('p','No Register Here or Join Here hyperlinks found in the included documents.'));
    if(result.errors.length)message(result.errors.map(x=>x.file+': '+x.message).join('\n'));
    dirty();
  } catch(error){message(error.message);}finally{state.busy=false;controls();}
};
$('check-links').onclick=async()=>{
  state.busy=true;controls();$('check-links').textContent='Checking links…';message('');
  try {
    const result=await api('check-links',payload());const area=$('link-results');area.replaceChildren();
    if(!result.links.length)area.append(node('p','No hyperlinks found.'));
    area.append(detail('Link results',result.links,item=>{const d=node('div',undefined,'result-item');d.append(node('strong',item.status),node('span',item.url),node('small',item.detail+' · '+item.files.join(' · ')));return d;},true));
  }catch(error){message(error.message);}finally{state.busy=false;$('check-links').textContent='Check updated links';controls();}
};
$('add-row').onclick=()=>{state.rows.push({label:'',old:'',new:'',rename_files:false});renderRows();dirty();$('replacement-rows').lastElementChild.querySelector('textarea').focus();};
$('load-saved').onclick=()=>{if(!state.settings.saved){message(state.settings.saved_error || 'No saved configuration was found. Use Import table or enter replacements.');return;}if(hasEdits()&&!confirm('Replace the table with the current saved configuration?'))return;applyImported(state.settings.saved);message('Saved replacements and skip patterns loaded. Choose the document folder you want to update.',true);};
$('import-table').onclick=()=>$('table-picker').click();
$('table-picker').onchange=async event=>{const file=event.target.files[0];event.target.value='';if(!file)return;if(hasEdits()&&!confirm('Replace the current table with the imported file?'))return;try{const result=await api('import',{filename:file.name,content:await file.text()});applyImported(result);message(`Loaded ${result.rows.length} replacement rows.`,true);}catch(error){message(error.message);}};
$('export-table').onclick=()=>{const quote=x=>'"'+String(x??'').replaceAll('"','""')+'"';const csv=['label,old,new,rename_files',...state.rows.map(row=>[row.label,row.old,row.new,row.rename_files?'true':'false'].map(quote).join(','))].join('\r\n');download(new Blob(['\ufeff'+csv],{type:'text/csv;charset=utf-8'}),'semester-replacements.csv');};
$('output-name').oninput=dirty;
let skipTimer;$('ignore-patterns').oninput=()=>{dirty();clearTimeout(skipTimer);skipTimer=setTimeout(refreshFiles,300);};
for(const id of ['case-sensitive','preserve-case','whole-word'])$(id).onchange=dirty;
$('leftover-input').oninput=dirty;
$('preview').onclick=async()=>{message('');state.busy=true;state.ready=false;controls();$('preview').textContent='Previewing…';try{const result=await api('preview',payload());review(result);state.preview=result;state.ready=result.errors.length===0;}catch(error){message(error.message);$('preview-status').textContent='Preview failed';}finally{state.busy=false;$('preview').textContent='Preview changes';controls();}};
$('generate').onclick=async()=>{message('');state.busy=true;controls();$('generate').textContent='Preparing download…';try{const result=await api('generate',payload());const link=node('a','Download ZIP again');link.href=result.download_url;link.download=result.filename;link.className='download-again';message('Your updated folder is ready. Unzip the download to see the documents and reports. ',true);$('message').append(link);link.click();}catch(error){message(error.message);state.ready=false;}finally{state.busy=false;$('generate').textContent='Download updated folder ↓';controls();}};
(async()=>{try{state.settings=await api('settings');$('ignore-patterns').value=state.settings.ignore_files.join('\n');setRows([{label:'',old:'',new:'',rename_files:false},{label:'',old:'',new:'',rename_files:false}],'custom');}catch(error){message('Unable to start the app: '+error.message);}})();
