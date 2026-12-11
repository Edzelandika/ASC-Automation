'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="updater-token"]').content;
let state = { rows: [], files: [], excluded: new Set(), loaded: false, busy: false, ready: false, settings: null, preview: null };
let fileRefresh = 0;
state.semesterReview=null; state.detecting=false;
state.approvingDrafts={};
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
  $('check-links').disabled = !state.ready || state.busy || state.refreshingFiles;
  $('preview').disabled = !state.loaded || state.busy || state.refreshingFiles || state.detecting || state.semesterPending;
  $('generate').disabled = !state.ready || state.busy || state.refreshingFiles;
  for (const id of ['choose-folder','change-folder','import-table','load-saved','tap-preset','hiring-preset','blank-preset','add-row','export-table']) $(id).disabled = state.busy;
  for (const input of document.querySelectorAll('input:not([type=file]),textarea,.remove-row,#old-field-detection button,#old-field-detection input')) input.disabled = state.busy || input.dataset.patternBlocked === 'true';
  $('action-note').textContent = state.busy ? 'Working on your documents…' : state.ready ? 'Preview ready.' : state.semesterPending ? 'Semester conflict.' : state.loaded ? 'Ready to preview.' : 'No folder selected.';
}
function dirty() {
  state.ready = false; state.preview = null; $('link-results').replaceChildren();
  $('preview-status').textContent = $('review-results').hidden ? 'Not previewed' : 'Preview out of date';
  $('preview-status').className = 'status-badge'; controls();
}
function lines(value) { return value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean); }
function payload() { return {semester_review:state.semesterReview, mode:state.mode, include_approving:$('include-approving').checked, registration_links:state.registrationLinks, rows:state.rows.filter(row=>row.remove_session || !row.detectedOld || row.new.trim() || row.old !== row.detectedOld).filter(row=>state.mode!=='tap'||$('include-approving').checked||!/^Approving session(?: \d+)?:/i.test(row.label)), output_name:$('output-name').value, ignore_files:lines($('ignore-patterns').value), excluded_files:[...state.excluded].sort(), options:{case_sensitive:$('case-sensitive').checked,preserve_case:$('preserve-case').checked,whole_word:$('whole-word').checked},leftover_terms:lines($('leftover-input').value)}; }
function renderRows() {
  const body = $('replacement-rows'); body.replaceChildren();
  state.rows.forEach((row, index) => {
    if(state.mode==='tap'&&!$('include-approving').checked&&/^Approving session(?: \d+)?:/i.test(row.label))return;
    const tr=node('tr');
    for (const key of ['label','old','new']) {
      const td=node('td'), input=node('textarea'); input.value=row[key] || ''; input.rows=2;
      input.setAttribute('aria-label', `${key === 'label' ? 'Label' : key === 'old' ? 'Old text' : 'New text'} for row ${index+1}`);
      input.addEventListener('input',()=>{row[key]=input.value;if(key==='old') {delete row.detectedOld;delete row.detectedChoice;if(row.old_variants)row.old_variants=lines(input.value);const url=/^https?:\/\//i.test(input.value.trim());if(url) row.rename_files=false; check.checked=row.rename_files;check.dataset.patternBlocked=String(url);check.disabled=url;check.title=url?'URL rules update hyperlink destinations, not filenames':'Also change filenames';}dirty();});
      const field = node('div', undefined, 'replacement-field');
      field.append(input);
      if (key === 'new' && state.mode === 'tap' && /^(Applying|Approving) session(?: \d+)?: date and time$/i.test(row.label)) {
        input.dataset.patternBlocked = String(!!row.remove_session);
        input.disabled = !!row.remove_session;
        const label = node('label', undefined, 'remove-session-option');
        const toggle = node('input');
        toggle.type = 'checkbox';
        toggle.checked = !!row.remove_session;
        toggle.setAttribute('aria-label', 'Remove ' + row.label);
        toggle.onchange = () => {
          row.remove_session = toggle.checked;
          renderRows();
          dirty();
          refreshFiles();
        };
        label.append(toggle, node('span', 'Remove this session'));
        field.classList.add('session-new-field');
        field.append(label);
      }
      td.append(field);tr.append(td);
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
}
function applyImported(result) {
  setRows(result.rows,result.mode || 'custom');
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
  state.refreshingFiles=true;
  controls();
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
      const text=node('span',file.path);if(file.pattern)text.append(node('small','Skipped by '+file.pattern));else if(!file.supported)text.append(node('small','Unsupported file type'));else if(excluded)text.append(node('small','Skipped by your selection'));
      row.append(checkbox,text);list.append(row);if(!excluded)included++;
    });
    $('file-count').textContent=`(${included} included)`;
    await detectOldFields(request);
    if(request===fileRefresh) await findRegistrationLinks(request);
  } catch(error) {
    if(request===fileRefresh) message(error.message);
  } finally {
    if(request===fileRefresh) {state.refreshingFiles=false;controls();}
  }
}
function fillDetected(row, values) {
  row.old_variants = values;
  row.old = values.join('\n');
  row.detectedOld = row.old;
}

function renderSemesterReview(area, choices) {
  const values = choices.map(choice => choice.value);
  const key = JSON.stringify(values);
  const approved = state.semesterReview &&
    JSON.stringify(state.semesterReview.candidates) === key;
  state.semesterPending = !approved;
  const panel = node('section', undefined, 'conflict-panel');
  panel.setAttribute('aria-labelledby', 'conflict-title');
  panel.hidden = !!approved;
  const header = node('div', undefined, 'conflict-header');
  const title = node('h2', 'Review conflicting semesters');
  title.id = 'conflict-title';
  header.append(title);
  panel.append(header);
  const reopen = node('button', approved ? 'Review approved semesters' : 'Review semester conflicts', 'secondary');
  reopen.type = 'button';
  reopen.hidden = !approved;
  reopen.onclick = () => {
    panel.hidden = false;
    reopen.hidden = true;
  };
  area.append(reopen, panel);
  const columns = node('div', undefined, 'conflict-columns');
  panel.append(columns);
  const selections = new Map();
  for (const choice of choices) {
    const column = node('section', undefined, 'conflict-column');
    columns.append(column);
    const label = node('label', undefined, 'conflict-candidate');
    const checkbox = node('input');
    checkbox.type = 'checkbox';
    checkbox.checked = approved && state.semesterReview.selected.includes(choice.value);
    checkbox.setAttribute('aria-label', 'Update semester ' + choice.value);
    selections.set(choice.value, checkbox);
    label.append(checkbox, node('span', choice.value));
    column.append(label);
    const documents = new Map();
    for (const source of choice.sources) {
      if (!documents.has(source.file)) documents.set(source.file, []);
      documents.get(source.file).push(source);
    }
    for (const [file, sources] of documents) {
      const card = node('div', undefined, 'result-item');
      const context = node('details');
      context.append(node('summary', file));
      for (const source of sources) {
        const occurrence = node('div', undefined, 'conflict-occurrence');
        occurrence.append(node('small', source.location), node('p', source.context));
        if (source.document_url) {
          const link = node('a', 'Open document', 'document-link');
          link.href = source.document_url;
          link.setAttribute('download', file.split('/').pop());
          link.title = 'Download a copy';
          occurrence.append(link);
        }
        context.append(occurrence);
      }
      card.append(context);
      const skip = node('button', 'Skip this document', 'text-button');
      skip.type = 'button';
      skip.setAttribute('aria-label', 'Skip ' + file);
      skip.onclick = () => {
        if (state.busy) return;
        state.excluded.add(file);
        state.semesterReview = null;
        dirty();
        refreshFiles();
      };
      card.append(skip);
      column.append(card);
    }
    checkbox.onchange = () => {
      state.semesterReview = null;
      state.semesterPending = true;
      approve.textContent = 'Approve selected semesters';
      dirty();
    };
  }
  const approve = node('button', approved ? 'Semester selection approved' : 'Approve selected semesters', 'primary');
  approve.type = 'button';
  approve.onclick = () => {
    if (state.busy) return;
    const selected = [...selections].filter(([, checkbox]) => checkbox.checked).map(([value]) => value);
    if (!selected.length) { message('Select at least one semester to approve.'); return; }
    state.semesterReview = {candidates:values, selected};
    state.semesterPending = false;
    const row = state.rows.find(item => item.label === 'Semester name and year');
    if (row) fillDetected(row, selected);
    fillSemesterWord(selected.length === values.length ? selected : []);
    approve.textContent = 'Semester selection approved';
    reopen.textContent = 'Review approved semesters';
    panel.hidden = true;
    reopen.hidden = false;
    renderRows();
    dirty();
  };
  panel.append(approve);
}

function fillSemesterWord(semesters) {
  const row = state.rows.find(item => item.label === 'Semester word');
  if (!row || (row.old.trim() && row.old !== row.detectedOld)) return;
  const words = [...new Set(semesters.map(value => value.split(/\s+/)[0]))];
  fillDetected(row, words);
}

function syncApprovingSessions(result) {
  if (state.mode !== 'tap') return;
  const isApproving = row => /^Approving session(?: \d+)?: date and time$/i.test(row.label);
  const previous = state.rows.filter(isApproving);
  const sessions = result.approving_sessions || [];
  const replacements = sessions.map(session => {
    let row = previous.find(item => item.approvingSessionKey === session.key);
    const variants = result.candidates[session.label].map(choice => choice.value);
    if (!row) {
      row = previous.find(item => !item.approvingSessionKey && item.old.trim() &&
        (item.old_variants || [item.old]).every(value => variants.includes(value)));
    }
    return {...(row || {old:'', new:'', rename_files:false}),
      label:session.label, approvingSessionKey:session.key};
  });
  // Preserve manually entered replacement values if a session leaves the selection.
  // Returning to that session restores them by its date/time identity.
  for (const row of previous) {
    if (row.approvingSessionKey) state.approvingDrafts[row.approvingSessionKey] = {...row};
  }
  for (const row of replacements) {
    const draft = state.approvingDrafts[row.approvingSessionKey];
    if (draft && !row.new) row.new = draft.new;
    if (draft && row.remove_session === undefined) row.remove_session = draft.remove_session;
  }
  if (previous.some(row => row.new && !row.approvingSessionKey &&
      !replacements.some(item => item.new === row.new))) {
    message('The previous shared approving-session replacement needs review. Enter a separate New value for each detected session.');
    // Keep the user's previous value visible for reference without applying it.
    $('old-field-detection').append(node('p', 'Previous shared New value: ' +
      previous.filter(row => row.new).map(row => row.new).join(' / '), 'help'));
  }
  let position = state.rows.findIndex(isApproving);
  if (position < 0) position = state.rows.findIndex(row => row.label === 'Application opening date');
  if (position < 0) position = state.rows.length;
  state.rows = state.rows.filter(row => !isApproving(row));
  state.rows.splice(position, 0, ...replacements);
}

async function detectOldFields(request) {
  const area = $('old-field-detection');
  area.replaceChildren();
  state.semesterPending = false;
  if (!state.loaded || state.mode === 'custom') { state.detecting = false; controls(); return; }
  state.detecting = true;
  dirty();
  area.append(node('p', 'Looking for old values…', 'help'));
  try {
    const result = await api('detect-old-fields', payload());
    if (request !== fileRefresh) return;
    area.replaceChildren();
    syncApprovingSessions(result);
    const semesters = result.candidates['Semester name and year'] || [];
    if (semesters.length > 1) {
      state.rows = state.rows.filter(row => row.label !== 'Semester word');
      state.semesterWordSuppressed = true;
    } else if (state.semesterWordSuppressed && semesters.length === 1) {
      const position = state.rows.findIndex(row => row.label === 'Semester name and year');
      if (position >= 0 && !state.rows.some(row => row.label === 'Semester word')) {
        state.rows.splice(position + 1, 0, {label:'Semester word', old:'', new:'', rename_files:false});
      }
      state.semesterWordSuppressed = false;
    }
    if (semesters.length > 1) renderSemesterReview(area, semesters);
    else state.semesterReview = null;
    for (const row of state.rows) {
      if (row.old.trim() && row.old !== row.detectedOld) continue;
      if (row.label === 'Semester word') continue;
      let choices = result.candidates[row.label] || [];
      if (row.label === 'Semester name and year' && semesters.length > 1) {
        const approved = state.semesterPending ? [] : state.semesterReview.selected;
        choices = choices.filter(choice => approved.includes(choice.value));
      }
      fillDetected(row, choices.map(choice => choice.value));
      if (choices.length > 1) {
        const group = node('details');
        group.open = false;
        group.append(node('summary', 'Old entries for ' + row.label));
        for (const choice of choices) {
          const card = node('div', undefined, 'result-item');
          card.append(node('strong', choice.value));
          for (const source of choice.sources) {
            card.append(node('small', source.file + ' · ' + source.location), node('p', source.context));
          }
          group.append(card);
        }
        area.append(group);
      }
    }
    const selected = semesters.length > 1
      ? (state.semesterPending ? [] : state.semesterReview.selected)
      : semesters.map(choice => choice.value);
    fillSemesterWord(semesters.length > 1 && selected.length < semesters.length ? [] : selected);
    renderRows();
    dirty();
    if (result.unreadable.length) {
      area.append(node('p', 'Could not scan: ' + result.unreadable.join(', '), 'help'));
    }
  } catch (error) {
    if (request === fileRefresh) area.textContent = error.message;
  } finally {
    if (request === fileRefresh) { state.detecting = false; controls(); }
  }
}

async function chooseFolder(files) {
  if(!files.length)return;
  ++fileRefresh;
  state.approvingDrafts={};
  state.rows=state.rows.filter(row=>!row.approvingSessionKey);
  for(const rows of Object.values(state.tabs)) {
    for(let i=rows.length-1;i>=0;i--) if(rows[i].approvingSessionKey) rows.splice(i,1);
  }
  state.semesterReview=null; state.semesterPending=false; state.detecting=false;
  $('old-field-detection').replaceChildren();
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
    state.loaded=true;$('folder-progress').textContent=`${docs.length} files loaded`;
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
  else area.append(node('p','No matching changes.','empty-note'));
  if(report.skipped.length)area.append(detail('Skipped files',report.skipped,item=>{const d=node('div',undefined,'result-item');d.append(node('strong',item.file),node('small',item.reason));return d;}));
  $('preview-status').textContent=report.errors.length?'Preview error':'Preview ready';$('preview-status').className='status-badge'+(report.errors.length?' error':' ready');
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
  refreshFiles();
}
$('tap-preset').onclick=()=>switchTab('tap');
$('hiring-preset').onclick=()=>switchTab('hiring');
$('blank-preset').onclick=()=>switchTab('custom');
$('include-approving').onchange=()=>{renderRows();dirty();refreshFiles();};
async function findRegistrationLinks(request) {
  if (!state.loaded) return;

  try {
    const result=await api('discover-links',payload());
    if(request!==fileRefresh)return;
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
      const input=node('input');input.type='url';input.value=current[url];input.setAttribute('aria-label','New registration URL '+([...groups.keys()].indexOf(url)+1));
      input.oninput=()=>{state.registrationLinks[url]=input.value;dirty();};card.append(input);
      const details=node('details');details.append(node('summary','Current destination'),node('span',url));card.append(details);area.append(card);
    }
    state.registrationLinks=current;
    if(!groups.size)area.append(node('p','No registration links found.'));
    if(result.errors.length)message(result.errors.map(x=>x.file+': '+x.message).join('\n'));
    dirty();
  } catch(error) {
    if(request===fileRefresh) message('Unable to find registration links: '+error.message);
  }
}
$('check-links').onclick=async()=>{
  state.busy=true;controls();$('check-links').textContent='Checking links…';message('');
  try {
    const result=await api('check-links',payload());const area=$('link-results');area.replaceChildren();
    if(!result.links.length)area.append(node('p','No hyperlinks found.'));
    area.append(detail('Link results',result.links,item=>{const d=node('div',undefined,'result-item');d.append(node('strong',item.status),node('span',item.url),node('small',item.detail+' · '+item.files.join(' · ')));return d;},true));
  }catch(error){message(error.message);}finally{state.busy=false;$('check-links').textContent='Check updated links';controls();}
};
$('add-row').onclick=()=>{state.rows.push({label:'',old:'',new:'',rename_files:false});renderRows();dirty();$('replacement-rows').lastElementChild.querySelector('textarea').focus();};
$('load-saved').onclick=()=>{if(!state.settings.saved){message(state.settings.saved_error || 'No saved configuration was found. Use Import table or enter replacements.');return;}if(hasEdits()&&!confirm('Replace the table with the current saved configuration?'))return;applyImported(state.settings.saved);message('Settings loaded.',true);};
$('import-table').onclick=()=>$('table-picker').click();
$('table-picker').onchange=async event=>{const file=event.target.files[0];event.target.value='';if(!file)return;if(hasEdits()&&!confirm('Replace the current table with the imported file?'))return;try{const result=await api('import',{filename:file.name,content:await file.text()});applyImported(result);message(`Loaded ${result.rows.length} replacement rows.`,true);}catch(error){message(error.message);}};
$('export-table').onclick=()=>{const quote=x=>'"'+String(x??'').replaceAll('"','""')+'"';const csv=['label,old,new,rename_files,remove_session',...state.rows.flatMap(row=>(row.old_variants?.length?row.old_variants:[row.old]).map(old=>[row.label,old,row.new,row.rename_files?'true':'false',row.remove_session?'true':'false'].map(quote).join(',')))].join('\r\n');download(new Blob(['\ufeff'+csv],{type:'text/csv;charset=utf-8'}),'semester-replacements.csv');};
$('output-name').oninput=dirty;
let skipTimer;$('ignore-patterns').oninput=()=>{dirty();clearTimeout(skipTimer);skipTimer=setTimeout(refreshFiles,300);};
for(const id of ['case-sensitive','preserve-case','whole-word'])$(id).onchange=dirty;
$('leftover-input').oninput=dirty;
function showPreviewErrors(errors) {
  $('preview-status').textContent = 'Preview error';
  $('preview-status').className = 'status-badge error';
  const list = $('preview-error-list');
  list.replaceChildren();
  for (const error of errors) {
    const item = node('div', undefined, 'result-item');
    if (error.file) item.append(node('strong', error.file));
    item.append(node('p', error.message));
    list.append(item);
  }
  const dialog = $('preview-error-dialog');
  if (!dialog.open) dialog.showModal();
}
$('close-preview-error').onclick = () => $('preview-error-dialog').close();
$('preview').onclick = async () => {
  message('');
  state.busy = true;
  state.ready = false;
  state.preview = null;
  $('review-results').hidden = true;
  $('review-empty').hidden = false;
  $('preview-status').textContent = 'Previewing…';
  $('preview-status').className = 'status-badge';
  controls();
  $('preview').textContent = 'Previewing…';
  try {
    const result = await api('preview', payload());
    review(result);
    state.preview = result;
    state.ready = result.errors.length === 0;
    if (result.errors.length) showPreviewErrors(result.errors);
  } catch (error) {
    message(error.message);
    showPreviewErrors([{message:error.message}]);
  } finally {
    state.busy = false;
    $('preview').textContent = 'Preview changes';
    controls();
  }
};
$('generate').onclick=async()=>{message('');state.busy=true;controls();$('generate').textContent='Preparing download…';try{const result=await api('generate',payload());const link=node('a','Download ZIP again');link.href=result.download_url;link.download=result.filename;link.className='download-again';message('Download ready. ',true);$('message').append(link);link.click();}catch(error){message(error.message);state.ready=false;}finally{state.busy=false;$('generate').textContent='Download updated folder ↓';controls();}};
(async()=>{try{state.settings=await api('settings');$('ignore-patterns').value=state.settings.ignore_files.join('\n');setRows([{label:'',old:'',new:'',rename_files:false},{label:'',old:'',new:'',rename_files:false}],'custom');}catch(error){message('Unable to start the app: '+error.message);}})();
