/* Shared Workshop Advisor browser runtime (classic script; global bindings preserved).
 * Configure per app via window.ADVISOR_UI_CONFIG before loading this file.
 */
function _advisorLabel(key, fallback) {
  const cfg = window.ADVISOR_UI_CONFIG || {};
  return (cfg.labels && cfg.labels[key]) || fallback;
}


// ==== CUSTOM INDUSTRY DROPDOWN ====
let csOpen = false;

function toggleCS() {
  csOpen = !csOpen;
  document.getElementById('industry-trigger').classList.toggle('open', csOpen);
  document.getElementById('industry-panel').classList.toggle('open', csOpen);
}

function closeCS() {
  csOpen = false;
  document.getElementById('industry-trigger').classList.remove('open');
  document.getElementById('industry-panel').classList.remove('open');
}

function selectCS(el) {
  const value = el.dataset.value;
  document.getElementById('w-industry').value = value;
  document.getElementById('w-custom-industry').style.display = 'none';
  document.getElementById('w-custom-industry').value = '';
  const display = document.getElementById('industry-display');
  display.className = 'cs-trigger-text';
  const iconEl = el.querySelector('.cs-option-icon');
  const label = el.textContent.replace(iconEl ? iconEl.textContent : '', '').trim();
  display.innerHTML = (iconEl ? iconEl.outerHTML : '') + label;
  document.querySelectorAll('.cs-option').forEach(o => o.classList.remove('selected'));
  el.classList.add('selected');
  closeCS();
}

function selectCSCustom() {
  document.getElementById('w-industry').value = 'custom';
  document.getElementById('w-custom-industry').style.display = 'block';
  document.getElementById('w-custom-industry').focus();
  const display = document.getElementById('industry-display');
  display.className = 'cs-trigger-text';
  display.textContent = 'Custom industry';
  document.querySelectorAll('.cs-option').forEach(o => o.classList.remove('selected'));
  closeCS();
}

function getIndustry() {
  const val = document.getElementById('w-industry').value;
  if (val === 'custom') return document.getElementById('w-custom-industry').value.trim() || 'Custom Industry';
  return val;
}


// ==== API KEY HELP ====
function toggleHelp() {
  document.getElementById('helpPop').classList.toggle('open');
}
function closeHelp() {
  document.getElementById('helpPop').classList.remove('open');
}


// ==== CLIENT PROFILES (Workshop Prep - save/reuse client context) ====
const PROFILES_KEY = (window.ADVISOR_UI_CONFIG && window.ADVISOR_UI_CONFIG.profileStorageKey) || 'advisor_profiles';

function getProfiles() {
  try { return JSON.parse(localStorage.getItem(PROFILES_KEY) || '[]'); } catch(_) { return []; }
}

function setProfiles(list) {
  localStorage.setItem(PROFILES_KEY, JSON.stringify(list));
}

function renderProfileSelect() {
  const sel = document.getElementById('w-profile-select');
  if (!sel) return;
  const current = sel.value;
  const profiles = getProfiles();
  sel.innerHTML = '<option value="">Load saved client profile...</option>' +
    profiles.map(p => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
  if (profiles.some(p => p.id === current)) sel.value = current;
  if (window.ADVISOR_UI_CONFIG && typeof window.ADVISOR_UI_CONFIG.onProfilesRendered === 'function') window.ADVISOR_UI_CONFIG.onProfilesRendered();
}

function saveProfile() {
  const name = prompt('Name this client profile (e.g. company or project):');
  if (!name || !name.trim()) return;
  const profile = {
    id: Date.now().toString(36),
    name: name.trim(),
    savedAt: Date.now(),
    industry: document.getElementById('w-industry').value,
    customIndustry: document.getElementById('w-custom-industry').value,
    headcount: document.getElementById('w-headcount').value,
    countries: document.getElementById('w-countries').value,
    wtype: document.getElementById('w-wtype').value,
    modules: getChecked('w-modules-grid'),
    pain: document.getElementById('w-pain').value,
    context: document.getElementById('w-context').value,
  };
  const profiles = getProfiles();
  profiles.push(profile);
  setProfiles(profiles);
  renderProfileSelect();
  document.getElementById('w-profile-select').value = profile.id;
}

function loadProfile(id) {
  if (!id) return;
  const profile = getProfiles().find(p => p.id === id);
  if (!profile) return;
  if (profile.industry === 'custom') {
    selectCSCustom();
    document.getElementById('w-custom-industry').value = profile.customIndustry || '';
  } else if (profile.industry) {
    const opt = document.querySelector(`.cs-option[data-value="${profile.industry.replace(/"/g,'\\"')}"]`);
    if (opt) selectCS(opt);
  }
  document.getElementById('w-headcount').value = profile.headcount || '';
  document.getElementById('w-countries').value = profile.countries || '';
  document.getElementById('w-wtype').value = profile.wtype || '';
  document.getElementById('w-pain').value = profile.pain || '';
  document.getElementById('w-context').value = profile.context || '';
  setChecked('w-modules-grid', profile.modules || []);
}

function deleteProfile() {
  const sel = document.getElementById('w-profile-select');
  const id = sel.value;
  if (!id) { alert('Select a saved profile first.'); return; }
  if (!confirm('Delete this saved client profile?')) return;
  setProfiles(getProfiles().filter(p => p.id !== id));
  renderProfileSelect();
}


// ==== MARKDOWN ====
function mdToHtml(text) {
  text = text.replace(/—/g, ' - ').replace(/–/g, ' - ');
  const lines = text.split('\n');
  let html = '', inList = false, tableRows = [], inTable = false, inCode = false, codeLines = [];

  function flushList() { if(inList){html+='</ul>';inList=false;} }
  function flushTable() {
    if(!tableRows.length) return;
    // require at least 2 cols with a separator row to treat as real table
    const hasSep = tableRows.some(r => /^\|[\s\-:|]+\|/.test(r));
    if (!hasSep || tableRows.length < 2) {
      tableRows.forEach(r => { html += `<p>${ifmt(r)}</p>`; });
      tableRows = []; inTable = false; return;
    }
    html += '<div class="md-table-wrap"><button class="tbl-copy-btn" onclick="copyTSV(this)">&#x229E; Copy</button><table class="md-table"><thead><tr>';
    const cols = tableRows[0].split('|').map(c=>c.trim()).filter((_,i,a)=>i>0&&i<a.length-1);
    cols.forEach(c => { html += `<th>${ifmt(c)}</th>`; });
    html += '</tr></thead><tbody>';
    for(let ri=1;ri<tableRows.length;ri++) {
      if(/^\|[\s\-:|]+\|/.test(tableRows[ri])) continue;
      const cells = tableRows[ri].split('|').map(c=>c.trim()).filter((_,i,a)=>i>0&&i<a.length-1);
      html += '<tr>';
      cells.forEach(c => { html += `<td>${ifmt(c)}</td>`; });
      html += '</tr>';
    }
    html += '</tbody></table></div>';
    tableRows = []; inTable = false;
  }

  for (let line of lines) {
    if (/^```/.test(line.trim())) {
      if (!inCode) { flushList(); flushTable(); inCode = true; codeLines = []; }
      else { html += `<pre class="md-pre"><code>${esc(codeLines.join('\n'))}</code></pre>`; inCode = false; codeLines = []; }
      continue;
    }
    if (inCode) { codeLines.push(line); continue; }

    const isTRow = /^\|.+\|/.test(line.trim());
    if (isTRow) { flushList(); inTable=true; tableRows.push(line.trim()); continue; }
    if (inTable) { flushTable(); }
    if (/^#### (.+)/.test(line))  { flushList(); html+=`<h4>${ifmt(line.slice(5))}</h4>`; continue; }
    if (/^### (.+)/.test(line))   { flushList(); html+=`<h3>${ifmt(line.slice(4))}</h3>`; continue; }
    if (/^## (.+)/.test(line))    { flushList(); html+=`<h2>${ifmt(line.slice(3))}</h2>`; continue; }
    if (/^# (.+)/.test(line))     { flushList(); html+=`<h2>${ifmt(line.slice(2))}</h2>`; continue; }
    if (/^---+$/.test(line.trim())){ flushList(); html+='<hr>'; continue; }
    if (/^> (.+)/.test(line))     { flushList(); html+=`<blockquote>${ifmt(line.slice(2))}</blockquote>`; continue; }
    if (/^[\-\*\+] (.+)/.test(line)) { if(!inList){html+='<ul>';inList=true;} html+=`<li>${ifmt(line.replace(/^[\-\*\+] /,''))}</li>`; continue; }
    if (/^\d+\./.test(line))     { if(!inList){html+='<ul>';inList=true;} html+=`<li>${ifmt(line.replace(/^\d+\. /,''))}</li>`; continue; }
    if (line.trim()==='')          { flushList(); continue; }
    flushList();
    html += `<p>${ifmt(line)}</p>`;
  }
  if (inCode) html += `<pre class="md-pre"><code>${esc(codeLines.join('\n'))}</code></pre>`;
  flushList(); flushTable();
  return html;
}

function ifmt(t) {
  return esc(t).replace(/&lt;br\s*\/?&gt;/gi,'<br>').replace(/\*\*(.+?)\*\*/g,'<strong>$1</strong>').replace(/\*(.+?)\*/g,'<em>$1</em>').replace(/`(.+?)`/g,'<code>$1</code>');
}

function esc(t) { return String(t).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }


// ==== TOKEN COST ESTIMATION ====
const TOKEN_COSTS = {
  anthropic:{'claude-sonnet-5':[3,15],'claude-opus-4-8':[15,75],'claude-fable-5':[15,75],'claude-sonnet-4-6':[3,15],'claude-haiku-4-5-20251001':[0.25,1.25],'_default':[3,15]},
  openai:{'o3':[10,40],'o4-mini':[1.1,4.4],'gpt-4o':[2.5,10],'gpt-4o-mini':[0.15,0.6],'_default':[2.5,10]},
  gemini:{'gemini-2.5-pro':[1.25,5],'gemini-2.0-flash':[0,0],'gemini-1.5-flash':[0,0],'_default':[0,0]},
  groq:{'_default':[0,0]},
  deepseek:{'deepseek-v4-flash':[0.14,0.28],'deepseek-v4-pro':[0.435,0.87],'_default':[0.14,0.28]},
  openrouter:{'_default':[1,4]}
};
function estimateTokCost(inTok, outTok) {
  const p = TOKEN_COSTS[currentProvider] || {'_default':[1,4]};
  const [ir, or_] = p[currentModel] || p['_default'] || [1,4];
  const cost = (inTok * ir + outTok * or_) / 1_000_000;
  const total = inTok + outTok;
  if (ir === 0 && or_ === 0) return `~${total.toLocaleString()} tok  ·  free`;
  return `~${total.toLocaleString()} tok  ·  ~$${cost < 0.01 ? cost.toFixed(4) : cost.toFixed(3)}`;
}
function showTokChip(containerId, sys, userMsg, outText) {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.querySelectorAll('.tok-chip').forEach(c => c.remove());
  const inTok = Math.round((sys.length + userMsg.length) / 4);
  const outTok = Math.round(outText.length / 4);
  const chip = document.createElement('div');
  chip.className = 'tok-chip';
  chip.textContent = estimateTokCost(inTok, outTok);
  el.querySelector('.output-area')?.appendChild(chip);
}


// ==== TABLE TSV COPY ====
function copyTSV(btn) {
  const table = btn.nextElementSibling;
  if (!table) return;
  const rows = Array.from(table.querySelectorAll('tr'));
  const tsv = rows.map(r => Array.from(r.querySelectorAll('th,td')).map(c => c.textContent.trim()).join('\t')).join('\n');
  navigator.clipboard.writeText(tsv).then(() => { btn.textContent = 'Copied!'; setTimeout(() => btn.textContent = '⊞ Copy', 1500); }).catch(() => {});
}


// ==== NAMED SESSIONS (RENAME) ====
async function renameItem(id) {
  const s = _historySessions.find(x => x.id === id);
  if (!s) return;
  const name = prompt('Rename this session:', s.custom_name || s.query_summary);
  if (name === null) return;
  const newName = name.trim() || s.query_summary;
  try {
    const db = await openDB();
    const tx = db.transaction('sessions','readwrite');
    const store = tx.objectStore('sessions');
    const req = store.get(id);
    req.onsuccess = () => { const r = req.result; if(r){ r.custom_name = newName; store.put(r); s.custom_name = newName; const el = document.querySelector(`#hi-${id} .history-summary`); if(el) el.textContent = newName; } };
  } catch(e) {}
}


function skeleton() {
  return '<div class="output-area"><div class="skeleton skeleton-title"></div>'
    + '<div class="skeleton skeleton-line w80"></div><div class="skeleton skeleton-line w60"></div>'
    + '<div class="skeleton skeleton-line w90"></div><div class="skeleton skeleton-line w40"></div>'
    + '<div class="skeleton skeleton-line w80" style="margin-top:16px"></div>'
    + '<div class="skeleton skeleton-line w70"></div><div class="skeleton skeleton-line w90"></div></div>';
}

// ==== AI CALL ====
// On localhost, route through proxy.py to bypass browser CORS restrictions.
async function proxyFetch(url, hdrs, bodyObj) {
  if (['localhost','127.0.0.1'].includes(window.location.hostname)) {
    return fetch('/proxy', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({url, headers:hdrs, body:bodyObj})});
  }
  return fetch(url, {method:'POST', headers:hdrs, body:JSON.stringify(bodyObj)});
}

// Safe JSON parse - surfaces readable error if API returns HTML (e.g. Groq rate-limit page)
async function safeJSON(r) {
  const txt = await r.text();
  try { return JSON.parse(txt); }
  catch(_) {
    const preview = txt.replace(/<[^>]+>/g,'').trim().slice(0,120);
    throw new Error(`Non-JSON response (HTTP ${r.status}): ${preview || '(empty)'}`);
  }
}

function isTruncatedStopReason(reason) {
  return ['max_tokens', 'model_context_window_exceeded', 'length', 'MAX_TOKENS'].includes(reason);
}

const COMPACT_MODELS = ['claude-haiku-4-5-20251001','gpt-4o-mini','llama-3.1-8b-instant','gemini-1.5-flash','gemini-2.0-flash','deepseek-v4-flash'];
function isCompact(m) { return COMPACT_MODELS.some(c => m.includes(c.split('-')[0]) && COMPACT_MODELS.includes(m)); }

// ==== STREAMING ====
async function readSSE(response, onData) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let sawDone = false;
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += decoder.decode(value, {stream: true});
      let nl;
      while ((nl = buf.indexOf('\n')) !== -1) {
        const line = buf.slice(0, nl).trimEnd();
        buf = buf.slice(nl + 1);
        if (line.startsWith('data: ')) {
          const payload = line.slice(6).trim();
          if (payload === '[DONE]') sawDone = true;
          else if (payload) onData(payload);
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
  return sawDone;
}

async function streamAnthropic(m, sys, turns, maxTok, key, onChunk) {
  const resp = await proxyFetch(
    'https://api.anthropic.com/v1/messages',
    {'Content-Type':'application/json','x-api-key':key,'anthropic-version':'2023-06-01','anthropic-dangerous-direct-browser-calls':'true','anthropic-beta':'output-128k-2025-02-19'},
    {model:m, max_tokens:maxTok, system:sys, messages:turns, stream:true}
  );
  if (!resp.ok) { const txt = await resp.text(); let msg='Anthropic error '+resp.status; try{msg=JSON.parse(txt)?.error?.message||msg;}catch(_){} throw new Error(msg); }
  let stopReason = null;
  let sawMessageStop = false;
  let streamError = null;
  await readSSE(resp, raw => {
    try {
      const e=JSON.parse(raw);
      if(e.type==='content_block_delta'&&e.delta?.type==='text_delta') onChunk(e.delta.text);
      if(e.type==='message_delta'&&e.delta?.stop_reason) stopReason=e.delta.stop_reason;
      if(e.type==='message_stop') sawMessageStop=true;
      if(e.type==='error') streamError=e.error?.message||'Anthropic stream error';
    } catch(_) {}
  });
  if (streamError) throw new Error(streamError);
  return {truncated: isTruncatedStopReason(stopReason), complete: sawMessageStop};
}

async function streamGemini(m, sys, turns, maxTok, key, onChunk) {
  const contents = turns.map(t => ({role: t.role==='assistant'?'model':'user', parts:[{text:t.content}]}));
  if (contents.length && contents[0].role==='user') contents[0].parts[0].text = sys+'\n\n'+contents[0].parts[0].text;
  const resp = await proxyFetch(
    `https://generativelanguage.googleapis.com/v1beta/models/${m}:streamGenerateContent?key=${encodeURIComponent(key)}&alt=sse`,
    {'Content-Type':'application/json'},
    {contents, generationConfig:{maxOutputTokens:maxTok}}
  );
  if (!resp.ok) { const txt = await resp.text(); let msg='Gemini error '+resp.status; try{msg=JSON.parse(txt)?.error?.message||msg;}catch(_){} throw new Error(msg); }
  let finishReason = null;
  await readSSE(resp, raw => {
    try { const e=JSON.parse(raw); const t=e.candidates?.[0]?.content?.parts?.[0]?.text; if(t) onChunk(t); if(e.candidates?.[0]?.finishReason) finishReason=e.candidates[0].finishReason; } catch(_) {}
  });
  return {truncated: isTruncatedStopReason(finishReason), complete: Boolean(finishReason)};
}

async function streamOpenAICompat(p, m, sys, turns, maxTok, key, onChunk) {
  const endpoints = {openai:'https://api.openai.com/v1/chat/completions',groq:'https://api.groq.com/openai/v1/chat/completions',openrouter:'https://openrouter.ai/api/v1/chat/completions',deepseek:'https://api.deepseek.com/v1/chat/completions'};
  const hdrs = {'Content-Type':'application/json','Authorization':'Bearer '+key};
  if (p==='openrouter') { const cfg = window.ADVISOR_UI_CONFIG || {}; hdrs['HTTP-Referer']=cfg.openRouterReferer||'https://workshop-advisor'; hdrs['X-Title']=cfg.openRouterTitle||'Workshop Advisor'; }
  const resp = await proxyFetch(endpoints[p], hdrs, {model:m, max_tokens:maxTok, messages:[{role:'system',content:sys}, ...turns], stream:true});
  if (!resp.ok) { const txt = await resp.text(); let msg='API error '+resp.status; try{msg=JSON.parse(txt)?.error?.message||msg;}catch(_){} throw new Error(msg); }
  let finishReason = null;
  const sawDone = await readSSE(resp, raw => {
    try { const e=JSON.parse(raw); const d=e.choices?.[0]?.delta?.content; if(d) onChunk(d); const fr=e.choices?.[0]?.finish_reason; if(fr) finishReason=fr; } catch(_) {}
  });
  return {truncated: isTruncatedStopReason(finishReason), complete: sawDone || Boolean(finishReason)};
}

async function streamOnce(p, m, sys, turns, maxTok, key, onChunk) {
  if (p === 'anthropic') return streamAnthropic(m, sys, turns, maxTok, key, onChunk);
  if (p === 'gemini') return streamGemini(m, sys, turns, maxTok, key, onChunk);
  return streamOpenAICompat(p, m, sys, turns, maxTok, key, onChunk);
}

// ==== COMPASS MATCH ====
function matchCompass(text, max=4) {
  const terms = text.toLowerCase().split(/\W+/).filter(t => t.length > 3);
  return COMPASS_DATA
    .map(e => { const hay = `${e.q} ${e.s} ${e.tags.join(' ')} ${e.approach}`.toLowerCase();
      return {...e, score: terms.reduce((n,t) => n + (hay.includes(t)?1:0), 0)}; })
    .filter(e => e.score > 0).sort((a,b) => b.score-a.score).slice(0, max);
}

function feasBadge(f) { return `<span class="feas-badge feas-${f}"><span class="feas-dot"></span>${FEASIBILITY[f]?FEASIBILITY[f].label:f}</span>`; }

function compassCard(e, compact) {
  return `<div class="compass-card">
    <div class="compass-card-header"><div class="compass-q">${esc(e.q)}</div>${feasBadge(e.f)}</div>
    <div class="compass-s">${esc(e.s)}</div>
    ${compact?'':` <div class="compass-approach">${esc(e.approach)}</div>`}
    <div class="compass-meta">${e.tags.map(t=>`<span class="compass-tag">${esc(t)}</span>`).join('')}<span class="compass-level">${esc(e.level)}</span></div>
  </div>`;
}

function updateSidebar(userText, aiText) {
  const matches = matchCompass(userText + ' ' + (aiText||'').slice(0,500));
  const el = document.getElementById('sidebar-compass');
  el.innerHTML = matches.length ? matches.map(e => compassCard(e, true)).join('') :
    '<div class="empty-state" style="padding:20px"><div class="empty-state-icon">&#x1F9ED;</div><p style="font-size:12px">No matching scenarios found.</p></div>';
}

function btnReset(id, html) { const b=document.getElementById(id); b.disabled=false; b.innerHTML=html; }
function btnLoading(id) { const b=document.getElementById(id); b.disabled=true; b.innerHTML=BOLT+'<span class="spinner"></span> Generating...'; }
const BOLT = '<svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/></svg> ';


function goTab(label) {
  const btn = Array.from(document.querySelectorAll('.tab-btn')).find(b => b.textContent.trim() === label);
  if (btn) btn.click();
}

// ==== COPY ====
function copyText(btn, id) {
  const el = document.getElementById(id);
  navigator.clipboard.writeText(el ? el.innerText : '').then(() => {
    btn.textContent = 'Copied!';
    setTimeout(() => btn.textContent = 'Copy', 1500);
  });
}

// _mdCtx stores raw markdown (pre-render) keyed by output bodyId, for pasting into
// Notion/Confluence/Slack with formatting intact - plain Copy only grabs rendered text.
const _mdCtx = {};

function copyMarkdown(btn, id) {
  navigator.clipboard.writeText(_mdCtx[id] || '').then(() => {
    btn.textContent = 'Copied!';
    setTimeout(() => btn.textContent = 'MD', 1500);
  });
}

async function histCopyMarkdown(btn) {
  const id = parseInt(btn.dataset.hid);
  try {
    const db = await openDB();
    const s = await new Promise((res, rej) => {
      const r = db.transaction('sessions','readonly').objectStore('sessions').get(id);
      r.onsuccess = e => res(e.target.result);
      r.onerror = rej;
    });
    await navigator.clipboard.writeText(s ? s.full_output : '');
    btn.textContent = 'Copied!';
    setTimeout(() => btn.textContent = 'MD', 1500);
  } catch(_) {}
}


// ==== PDF DOWNLOAD ====
// _pdfCtx stores input context HTML keyed by output bodyId, set after each generate
const _pdfCtx = {};

function _buildPdfCtxHtml(mode, inp) {
  if (!inp) return '';
  const row = (label, val) => val ? `<tr><th>${label}</th><td>${esc(val)}</td></tr>` : '';
  const rowList = (label, arr) => arr && arr.length ? `<tr><th>${label}</th><td>${esc(arr.join(', '))}</td></tr>` : '';
  let rows = '';
  if (mode === 'Solution Architect') {
    rows += row('Business Problem', inp.problem);
    rows += rowList(_advisorLabel('archModules', 'SF Modules in Scope'), inp.modules);
    rows += row('Client Maturity', inp.maturity);
    rows += row('Constraints', inp.constraints);
  } else if (mode === 'Workshop Prep') {
    rows += row('Industry', inp.industry);
    rows += row('Headcount', inp.headcount);
    rows += row('Countries / Geographies', inp.countries);
    rows += row('Workshop Type', inp.wtype);
    rows += rowList('Modules in Scope', inp.modules);
    rows += row('Key Pain Points', inp.pain);
    rows += row('Additional Context', inp.ctx);
  } else if (mode === 'Module Briefer') {
    rows += row('Module', inp.mod);
    rows += row('Audience', inp.audience);
    rows += row('Client Context', inp.ctx);
  } else if (mode === 'Effort Estimator') {
    rows += rowList(_advisorLabel('effortModules', 'SF Modules in Scope'), inp.modules);
    rows += row('Implementation Approach', inp.maturity);
    rows += row(_advisorLabel('headcount', 'Employee Count'), inp.headcount);
    rows += row('Countries', inp.countries);
    rows += row('Integration Complexity', inp.integrations);
    rows += row('Data Migration', inp.datamig);
    rows += row(_advisorLabel('customdev', 'Configuration / Extension'), inp.customdev);
    rows += row('Additional Context', inp.context);
  } else if (mode === 'Risk Register') {
    rows += rowList(_advisorLabel('modulesShort', 'SF Modules'), inp.modules);
    rows += row('Headcount', inp.headcount);
    rows += row('Countries', inp.countries);
    rows += row('Approach', inp.approach);
    rows += row('Context', inp.context);
  } else if (mode === 'Roadmap') {
    rows += rowList(_advisorLabel('modulesShort', 'SF Modules'), inp.modules);
    rows += row('Approach', inp.approach);
    rows += row('Target Go-Live', inp.golive);
    rows += row('Countries', inp.countries);
    rows += row('Team Size', inp.team);
    rows += row('Context', inp.context);
  } else if (mode === 'Client Pack') {
    const p = inp.profile || {};
    const industry = p.industry === 'custom' ? p.customIndustry : p.industry;
    rows += row('Client / Project', p.name);
    rows += row('Industry', industry);
    rows += row('Headcount', p.headcount);
    rows += row('Countries', p.countries);
    rows += row('Workshop Type', p.wtype);
    rows += rowList('Modules in Scope', p.modules);
    rows += row('Included Artefacts', inp.count ? `${inp.count}` : '');
  }
  if (!rows) return '';
  return `<div class="ctx-panel"><div class="ctx-label">USE CASE CONTEXT</div><table class="ctx-table">${rows}</table></div><div class="ctx-divider"></div>`;
}

function downloadPDF(bodyId, title) {
  const el = document.getElementById(bodyId);
  if (!el) return;
  const safeTitle = esc(title);
  const ctxHtml = _pdfCtx[bodyId] || '';
  const w = window.open('', '_blank');
  w.document.write(`<!DOCTYPE html><html><head><meta charset="UTF-8"><title>${safeTitle} - ${esc((window.ADVISOR_UI_CONFIG && window.ADVISOR_UI_CONFIG.appTitle) || 'Workshop Advisor')}</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Segoe UI',Arial,sans-serif;color:#1a1a2e;background:#fff;padding:40px 48px;max-width:860px;margin:0 auto;font-size:14px;line-height:1.65}
h1{font-size:20px;font-weight:800;color:#0050C1;border-bottom:2px solid #0070F3;padding-bottom:8px;margin-bottom:20px}
h2{font-size:16px;font-weight:700;color:#0050C1;margin:22px 0 8px;padding-bottom:5px;border-bottom:1px solid #dde3f0}
h3{font-size:14px;font-weight:700;color:#1a3a6e;margin:14px 0 6px}
h4{font-size:13px;font-weight:600;color:#1a3a6e;margin:10px 0 4px}
ul,ol{padding-left:20px;margin:6px 0}
li{margin:4px 0;line-height:1.6}
p{margin:6px 0;color:#333}
hr{border:none;border-top:1px solid #dde3f0;margin:16px 0}
strong{font-weight:700;color:#1a1a2e}
code{background:#f0f4ff;padding:1px 5px;border-radius:3px;font-size:12px;font-family:monospace;color:#0050C1}
blockquote{border-left:3px solid #0070F3;margin:10px 0;padding:8px 14px;background:#f0f4ff;border-radius:0 3px 3px 0;font-size:13px;color:#444}
table{width:100%;border-collapse:collapse;margin:12px 0;font-size:13px}
th{background:#e8eef8;color:#1a1a2e;font-weight:700;padding:8px 12px;text-align:left;border:1px solid #c0cce0;white-space:nowrap;width:160px}
td{padding:7px 12px;border:1px solid #c0cce0;color:#333;vertical-align:top}
tr:nth-child(even) td{background:#f7f9fc}
.ctx-panel{background:#f0f6ff;border:1px solid #c0d4f5;border-radius:6px;padding:14px 16px;margin-bottom:6px}
.ctx-label{font-size:10px;font-weight:800;letter-spacing:.08em;color:#0050C1;margin-bottom:10px;text-transform:uppercase}
.ctx-table{margin:0}
.ctx-table th{background:#dde8f8;font-size:12px;padding:6px 10px;width:150px}
.ctx-table td{background:#fff;font-size:12px;padding:6px 10px}
.ctx-divider{border-top:2px solid #0070F3;margin:20px 0}
.footer{margin-top:40px;padding-top:12px;border-top:1px solid #dde3f0;font-size:11px;color:#888;display:flex;justify-content:space-between}
/* hide app-specific history markup that leaks into history PDFs */
.history-input-detail,.history-divider{display:none}
@media print{body{padding:20px 28px}@page{margin:20mm 18mm}}
</style></head><body>
<h1>${safeTitle}</h1>
${ctxHtml}
${el.innerHTML}
<div class="footer"><span>${esc((window.ADVISOR_UI_CONFIG && window.ADVISOR_UI_CONFIG.pdfFooter) || 'Workshop Advisor')}</span><span>${new Date().toLocaleDateString('en-GB',{day:'2-digit',month:'short',year:'numeric'})}</span></div>
</body></html>`);
  w.document.close();
  w.onload = () => { w.focus(); w.print(); };
}


// ==== COMPASS ====
function initCompass() {
  const cats = [...new Set(COMPASS_DATA.map(e => e.cat))].sort();
  const sel = document.getElementById('cat-filter');
  cats.forEach(c => { const o = document.createElement('option'); o.value = c; o.textContent = fmtCat(c); sel.appendChild(o); });
  filterCompass();
}

function fmtCat(c) {
  const map = (window.ADVISOR_UI_CONFIG && window.ADVISOR_UI_CONFIG.compassCategories) || {};
  return map[c] || c;
}

function setFeasFilter(f, btn) {
  compassFeasFilter = f;
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  filterCompass();
}

function filterCompass() {
  const q = (document.getElementById('compass-search').value || '').toLowerCase().trim();
  const cat = document.getElementById('cat-filter').value;
  const terms = q ? q.split(/\s+/).filter(t => t.length > 1) : [];

  let results = COMPASS_DATA.filter(e => {
    if (compassFeasFilter !== 'all' && e.f !== compassFeasFilter) return false;
    if (cat !== 'all' && e.cat !== cat) return false;
    if (!terms.length) return true;
    const hay = `${e.q} ${e.s} ${e.tags.join(' ')} ${e.approach}`.toLowerCase();
    return terms.some(t => hay.includes(t));
  });

  document.getElementById('compass-count').textContent = `${results.length} of ${COMPASS_DATA.length} scenarios`;
  const el = document.getElementById('compass-results');
  if (!results.length) { el.innerHTML = '<div class="no-results">&#x1F50D; No matching scenarios. Try different keywords or clear filters.</div>'; return; }
  el.innerHTML = results.map(e => compassCard(e, false)).join('');
}


// ==== INDEXEDDB ====
let dbP = null;
function openDB() {
  if (dbP) return dbP;
  dbP = new Promise((res, rej) => {
    const req = indexedDB.open((window.ADVISOR_UI_CONFIG && window.ADVISOR_UI_CONFIG.dbName) || 'advisor_v2', 1);
    req.onupgradeneeded = e => { const s = e.target.result.createObjectStore('sessions',{keyPath:'id',autoIncrement:true}); s.createIndex('ts','timestamp'); };
    req.onsuccess = e => res(e.target.result);
    req.onerror = () => rej(req.error);
  });
  return dbP;
}

async function dbSave(mode, summary, input, output) {
  try {
    const db = await openDB();
    const tx = db.transaction('sessions','readwrite');
    tx.objectStore('sessions').add({mode, provider:currentProvider, model:currentModel, query_summary:summary, full_input:JSON.stringify(input), full_output:output, timestamp:Date.now(), rating:null});
    if (window.ADVISOR_UI_CONFIG && typeof window.ADVISOR_UI_CONFIG.onHistoryChanged === 'function') window.ADVISOR_UI_CONFIG.onHistoryChanged();
  } catch(e) { console.warn('DB save failed', e); }
}

// _historySessions caches the loaded list so search/filter can run client-side
// without re-hitting IndexedDB on every keystroke.
let _historySessions = [];

async function loadHistory() {
  const el = document.getElementById('history-list');
  try {
    const db = await openDB();
    const sessions = await new Promise((res,rej) => { const r = db.transaction('sessions','readonly').objectStore('sessions').index('ts').getAll(); r.onsuccess = e => res(e.target.result.reverse()); r.onerror = rej; });
    _historySessions = sessions;
    if (!sessions.length) { el.innerHTML = '<div class="empty-state"><div class="empty-state-icon">&#x1F4CB;</div><h3>No history yet</h3><p>Generate a workshop pack or brief to start building your history.</p></div>'; document.getElementById('history-count').textContent = ''; return; }
    filterHistory();
  } catch(e) { el.innerHTML = '<div class="error-box">Could not load history: ' + esc(e.message) + '</div>'; }
}

function filterHistory() {
  const el = document.getElementById('history-list');
  const countEl = document.getElementById('history-count');
  if (!_historySessions.length) return;
  const q = (document.getElementById('history-search').value || '').toLowerCase().trim();
  const mode = document.getElementById('history-mode-filter').value;
  const terms = q ? q.split(/\s+/).filter(t => t.length > 1) : [];

  const results = _historySessions.filter(s => {
    if (mode !== 'all' && s.mode !== mode) return false;
    if (!terms.length) return true;
    const hay = `${s.mode} ${s.query_summary} ${s.full_input || ''} ${s.full_output || ''}`.toLowerCase();
    return terms.every(t => hay.includes(t));
  });

  countEl.textContent = `${results.length} of ${_historySessions.length} session${_historySessions.length===1?'':'s'}`;
  el.innerHTML = results.length
    ? results.map(s => histItem(s)).join('')
    : '<div class="empty-state"><div class="empty-state-icon">&#x1F50D;</div><h3>No matches</h3><p>Try a different search term or mode filter.</p></div>';
}

function histInputChips(mode, inp) {
  if (!inp) return '';
  const chips = [];
  if (mode === 'Solution Architect') {
    if (inp.maturity) chips.push(`<b>Maturity:</b> ${esc(inp.maturity)}`);
    if (inp.modules && inp.modules.length) chips.push(`<b>Modules:</b> ${esc(inp.modules.slice(0,4).join(', '))+(inp.modules.length>4?' +'+( inp.modules.length-4):'')}`);
    if (inp.constraints) chips.push(`<b>Constraints:</b> ${esc(inp.constraints.slice(0,60)+(inp.constraints.length>60?'…':''))}`);
  } else if (mode === 'Workshop Prep') {
    if (inp.industry) chips.push(`<b>Industry:</b> ${esc(inp.industry)}`);
    if (inp.headcount) chips.push(`<b>Headcount:</b> ${esc(inp.headcount)}`);
    if (inp.wtype) chips.push(`<b>Type:</b> ${esc(inp.wtype)}`);
    if (inp.modules && inp.modules.length) chips.push(`<b>Modules:</b> ${esc(inp.modules.slice(0,4).join(', '))+(inp.modules.length>4?' +'+( inp.modules.length-4):'')}`);
  } else if (mode === 'Module Briefer') {
    if (inp.mod) chips.push(`<b>Module:</b> ${esc(inp.mod)}`);
    if (inp.audience) chips.push(`<b>Audience:</b> ${esc(inp.audience)}`);
  } else if (mode === 'Effort Estimator') {
    if (inp.maturity) chips.push(`<b>Approach:</b> ${esc(inp.maturity.split('(')[0].trim())}`);
    if (inp.headcount) chips.push(`<b>${esc(_advisorLabel('headcountShort', 'Employees'))}:</b> ${esc(inp.headcount)}`);
    if (inp.modules && inp.modules.length) chips.push(`<b>Modules:</b> ${esc(inp.modules.slice(0,4).join(', '))+(inp.modules.length>4?' +'+( inp.modules.length-4):'')}`);
  } else if (mode === 'Risk Register') {
    if (inp.approach) chips.push(`<b>Approach:</b> ${esc(inp.approach.split('(')[0].trim())}`);
    if (inp.countries) chips.push(`<b>Countries:</b> ${esc(inp.countries)}`);
    if (inp.modules && inp.modules.length) chips.push(`<b>Modules:</b> ${esc(inp.modules.slice(0,4).join(', '))+(inp.modules.length>4?' +'+( inp.modules.length-4):'')}`);
  } else if (mode === 'Roadmap') {
    if (inp.golive) chips.push(`<b>Go-Live:</b> ${esc(inp.golive)}`);
    if (inp.countries) chips.push(`<b>Countries:</b> ${esc(inp.countries)}`);
    if (inp.modules && inp.modules.length) chips.push(`<b>Modules:</b> ${esc(inp.modules.slice(0,4).join(', '))+(inp.modules.length>4?' +'+( inp.modules.length-4):'')}`);
  }
  if (!chips.length) return '';
  return `<div class="history-ctx-chips">${chips.map(c=>`<span class="history-ctx-chip">${c}</span>`).join('')}</div>`;
}

function histInputDetail(mode, inp) {
  if (!inp) return '';
  const rows = [];
  const row = (label, val) => val ? `<div class="history-input-row"><b>${label}</b>${esc(val)}</div>` : '';
  const rowList = (label, arr) => arr && arr.length ? `<div class="history-input-row"><b>${label}</b>${esc(arr.join(', '))}</div>` : '';
  if (mode === 'Solution Architect') {
    if (inp.problem) rows.push(row('Problem', inp.problem));
    if (inp.maturity) rows.push(row('Maturity', inp.maturity));
    rows.push(rowList('Modules', inp.modules));
    if (inp.constraints) rows.push(row('Constraints', inp.constraints));
  } else if (mode === 'Workshop Prep') {
    if (inp.industry) rows.push(row('Industry', inp.industry));
    if (inp.headcount) rows.push(row('Headcount', inp.headcount));
    if (inp.countries) rows.push(row('Countries', inp.countries));
    if (inp.wtype) rows.push(row('Workshop type', inp.wtype));
    rows.push(rowList('Modules', inp.modules));
    if (inp.pain) rows.push(row('Pain points', inp.pain));
    if (inp.ctx) rows.push(row('Extra context', inp.ctx));
  } else if (mode === 'Module Briefer') {
    if (inp.mod) rows.push(row('Module', inp.mod));
    if (inp.audience) rows.push(row('Audience', inp.audience));
    if (inp.ctx) rows.push(row('Context', inp.ctx));
  } else if (mode === 'Effort Estimator') {
    rows.push(rowList(_advisorLabel('modulesShort', 'SF Modules'), inp.modules));
    if (inp.maturity) rows.push(row('Approach', inp.maturity));
    if (inp.headcount) rows.push(row(_advisorLabel('headcount', 'Employee Count'), inp.headcount));
    if (inp.countries) rows.push(row('Countries', inp.countries));
    if (inp.integrations) rows.push(row('Integration Complexity', inp.integrations));
    if (inp.datamig) rows.push(row('Data Migration', inp.datamig));
    if (inp.customdev) rows.push(row(_advisorLabel('customdev', 'Configuration / Extension'), inp.customdev));
    if (inp.context) rows.push(row('Context', inp.context));
  } else if (mode === 'Risk Register') {
    rows.push(rowList(_advisorLabel('modulesShort', 'SF Modules'), inp.modules));
    if (inp.headcount) rows.push(row('Headcount', inp.headcount));
    if (inp.countries) rows.push(row('Countries', inp.countries));
    if (inp.approach) rows.push(row('Approach', inp.approach));
    if (inp.context) rows.push(row('Context', inp.context));
  } else if (mode === 'Roadmap') {
    rows.push(rowList(_advisorLabel('modulesShort', 'SF Modules'), inp.modules));
    if (inp.approach) rows.push(row('Approach', inp.approach));
    if (inp.golive) rows.push(row('Target Go-Live', inp.golive));
    if (inp.countries) rows.push(row('Countries', inp.countries));
    if (inp.team) rows.push(row('Team Size', inp.team));
    if (inp.context) rows.push(row('Context', inp.context));
  }
  if (!rows.length) return '';
  return `<div class="history-input-detail"><h4>Input</h4>${rows.join('')}</div><hr class="history-divider">`;
}

function histItem(s) {
  const d = new Date(Number(s.timestamp) || Date.now());
  const ts = d.toLocaleDateString('en-GB',{day:'2-digit',month:'short',year:'numeric'}) + ' ' + d.toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit'});
  const r1 = s.rating===1?' active-r':'', r2 = s.rating===-1?' active-r':'';
  const provider = String(s.provider || 'unknown');
  const model = String(s.model || 'unknown');
  const summary = String(s.custom_name || s.query_summary || 'Untitled session');
  let inp = null;
  try { inp = s.full_input ? JSON.parse(s.full_input) : null; } catch(_) {}
  const chips = histInputChips(s.mode, inp);
  return `<div class="history-item" id="hi-${s.id}">
    <div class="history-header">
      <span class="mode-chip">${esc(s.mode)}</span>
      <span class="history-time">${ts}</span>
      <span class="history-model">${esc(provider)} / ${esc(model.split('/').pop())}</span>
    </div>
    <div class="history-summary">${esc(summary)}</div>
    ${chips}
    <div class="history-actions">
      <button class="btn btn-secondary btn-sm" onclick="toggleFull(${s.id})">Expand</button>
      <button class="btn btn-secondary btn-sm" onclick="renameItem(${s.id})" title="Rename session">&#x270F;&#xFE0F;</button>
      <button class="copy-btn btn-sm" onclick="histCopyMarkdown(this)" data-hid="${s.id}">MD</button>
      <button class="pdf-btn btn-sm" onclick="histPDF(this)" data-hid="${s.id}" data-title="${esc(s.mode)}"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="12" y1="18" x2="12" y2="12"/><line x1="9" y1="15" x2="15" y2="15"/></svg>PDF</button>
      <button class="rating-btn${r1}" onclick="rateItem(${s.id},1,this)" title="Helpful">&#x1F44D;</button>
      <button class="rating-btn${r2}" onclick="rateItem(${s.id},-1,this)" title="Not helpful">&#x1F44E;</button>
      <button class="btn btn-secondary btn-sm" onclick="delItem(${s.id})">Delete</button>
    </div>
    <div class="history-full" id="hf-${s.id}" data-rendered="0"></div>
  </div>`;
}

async function histPDF(btn) {
  const id = parseInt(btn.dataset.hid);
  const title = btn.dataset.title;
  try {
    const db = await openDB();
    const s = await new Promise((res, rej) => {
      const r = db.transaction('sessions','readonly').objectStore('sessions').get(id);
      r.onsuccess = e => res(e.target.result);
      r.onerror = rej;
    });
    if (s && s.full_input) {
      const inp = JSON.parse(s.full_input);
      _pdfCtx['hf-' + id] = _buildPdfCtxHtml(s.mode, inp);
    }
  } catch(_) {}
  ensureHistoryRendered(id);
  downloadPDF('hf-' + id, title);
}

// Full markdown render is deferred until first needed (Expand or PDF) - with 100+
// history entries, eagerly rendering every full_output into hidden DOM up front gets slow.
function ensureHistoryRendered(id) {
  const el = document.getElementById('hf-' + id);
  if (!el || el.dataset.rendered !== '0') return el;
  const s = _historySessions.find(x => x.id === id);
  if (s) {
    let inp = null;
    try { inp = s.full_input ? JSON.parse(s.full_input) : null; } catch(_) {}
    el.innerHTML = histInputDetail(s.mode, inp) + mdToHtml(String(s.full_output || ''));
    el.dataset.rendered = '1';
  }
  return el;
}

function toggleFull(id) {
  const el = ensureHistoryRendered(id);
  const btn = el.previousElementSibling.querySelector('button');
  el.classList.toggle('open');
  if (btn) btn.textContent = el.classList.contains('open') ? 'Collapse' : 'Expand';
}

async function rateItem(id, rating, btn) {
  try {
    const db = await openDB();
    const tx = db.transaction('sessions','readwrite');
    const store = tx.objectStore('sessions');
    const req = store.get(id);
    req.onsuccess = () => { const r = req.result; if(r){r.rating=rating; store.put(r);} };
    document.querySelectorAll(`#hi-${id} .rating-btn`).forEach(b => b.classList.remove('active-r'));
    btn.classList.add('active-r');
  } catch(e) {}
}

async function delItem(id) {
  try {
    const db = await openDB(); const tx = db.transaction('sessions','readwrite'); tx.objectStore('sessions').delete(id);
    document.getElementById('hi-' + id)?.remove();
    _historySessions = _historySessions.filter(s => s.id !== id);
    const countEl = document.getElementById('history-count');
    if (countEl) countEl.textContent = `${document.querySelectorAll('.history-item').length} of ${_historySessions.length} session${_historySessions.length===1?'':'s'}`;
    if (window.ADVISOR_UI_CONFIG && typeof window.ADVISOR_UI_CONFIG.onHistoryChanged === 'function') window.ADVISOR_UI_CONFIG.onHistoryChanged();
  } catch(e) {}
}

async function clearHistory() {
  if (!confirm('Clear all history? This cannot be undone.')) return;
  try {
    const db = await openDB(); db.transaction('sessions','readwrite').objectStore('sessions').clear();
    document.getElementById('history-search').value = '';
    document.getElementById('history-mode-filter').value = 'all';
    loadHistory();
  } catch(e) {}
}
