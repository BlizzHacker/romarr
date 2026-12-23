'use strict';

const $ = (sel) => document.querySelector(sel);

let localFiles = [];
let crawledLinks = [];
let crawlCandidates = [];
let selectedTabUrl = '';
let tabRefreshVersion = 0;
const operationErrors = new Map();
let serverProfile = { url: '', apiKey: '', defaultPlatform: '' };

function sendMsg(payload) {
  return new Promise((resolve) => chrome.runtime.sendMessage(payload, resolve));
}

function setStatus(el, text, cls) {
  el.textContent = text || '';
  el.className = 'status' + (cls ? ' ' + cls : '');
}

function fmtBytes(n) {
  if (!n || n < 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function toHex(buf) {
  return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
}

function reportRefreshError(operation, message = '') {
  if (message) operationErrors.set(operation, message);
  else operationErrors.delete(operation);
  $('#side-operation-status').textContent = Array.from(operationErrors.values()).join(' ');
}

function switchView(name) {
  document.querySelectorAll('.nav-btn').forEach((b) => b.classList.toggle('active', b.dataset.view === name));
  ['library', 'crawler', 'downloads', 'remote', 'history'].forEach((v) => {
    $('#view-' + v).classList.toggle('hidden', v !== name);
  });
  if (name === 'crawler') refreshTabs().catch(() => reportRefreshError('tabs', 'Could not load browser tabs.'));
  if (name === 'downloads') refreshDownloads().catch(() => reportRefreshError('downloads', 'Could not load downloads.'));
  if (name === 'history') refreshHistory().catch(() => reportRefreshError('history', 'Could not load history.'));
}

// ---------------- 1. Standalone Local Folder Library ----------------
async function walkDirectory(dirHandle, prefix, out, maxFiles) {
  for await (const [name, handle] of dirHandle.entries()) {
    if (out.length >= maxFiles) return;
    if (handle.kind === 'directory') {
      if (name.startsWith('.')) continue;
      await walkDirectory(handle, prefix ? `${prefix}/${name}` : name, out, maxFiles);
    } else if (handle.kind === 'file') {
      const ext = '.' + (name.split('.').pop() || '').toLowerCase();
      if (!ROMarrScanner.ARCHIVE_EXTS.has(ext) && !ROMarrScanner.MEDIA_EXTS.has(ext)) continue;
      const file = await handle.getFile();
      const rel = prefix ? `${prefix}/${name}` : name;
      const platform = ROMarrScanner.guessPlatform(name, rel, prefix) || 'other';
      out.push({ name, rel, platform, size: file.size, handle, sha1: '', sha256: '' });
    }
  }
}

function updateLibraryMetrics() {
  const plats = new Set(localFiles.map((f) => f.platform).filter((p) => p && p !== 'other'));
  const totalBytes = localFiles.reduce((acc, f) => acc + (f.size || 0), 0);
  const hashed = localFiles.filter((f) => f.sha1).length;
  $('#m-files').textContent = String(localFiles.length);
  $('#m-plats').textContent = String(plats.size);
  $('#m-size').textContent = fmtBytes(totalBytes);
  $('#m-hashed').textContent = String(hashed);

  const sel = $('#lib-plat-filter');
  const prev = sel.value;
  sel.textContent = '';
  const allOpt = document.createElement('option');
  allOpt.value = '';
  allOpt.textContent = `All platforms (${localFiles.length})`;
  sel.appendChild(allOpt);
  Array.from(plats).sort((a, b) => a < b ? -1 : a > b ? 1 : 0).forEach((p) => {
    const opt = document.createElement('option');
    opt.value = p;
    opt.textContent = p;
    sel.appendChild(opt);
  });
  sel.value = prev;
  $('#btn-export-csv').disabled = localFiles.length === 0;
  $('#btn-export-json').disabled = localFiles.length === 0;
  $('#btn-hash-visible').disabled = localFiles.length === 0;
}

function filteredLocalFiles() {
  const q = ($('#lib-q').value || '').trim().toLowerCase();
  const pf = $('#lib-plat-filter').value;
  return localFiles.filter((f) => {
    if (pf && f.platform !== pf) return false;
    if (!q) return true;
    return f.name.toLowerCase().includes(q) || f.rel.toLowerCase().includes(q) || f.platform.toLowerCase().includes(q);
  });
}

async function computeHashFor(entry) {
  const file = await entry.handle.getFile();
  const buf = await file.arrayBuffer();
  // SHA-1 is retained for legacy ROM/DAT identification, not security.
  entry.sha1 = toHex(await crypto.subtle.digest('SHA-1', buf)); // NOSONAR - No-Intro/Redump DAT matching requires SHA-1
  entry.sha256 = toHex(await crypto.subtle.digest('SHA-256', buf));
}

function renderLocalLibrary() {
  const tbody = $('#lib-tbody');
  tbody.textContent = '';
  const items = filteredLocalFiles();
  if (!items.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 5;
    td.className = 'empty';
    td.textContent = localFiles.length ? 'No files match your filter.' : 'Click "Open ROM Folder…" to load a local folder.';
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }
  for (const entry of items.slice(0, 250)) {
    const tr = document.createElement('tr');

    const tdName = document.createElement('td');
    const b = document.createElement('b');
    b.textContent = entry.name;
    const sub = document.createElement('div');
    sub.className = 'mono';
    sub.textContent = entry.rel;
    tdName.appendChild(b);
    tdName.appendChild(sub);

    const tdPlat = document.createElement('td');
    const pill = document.createElement('span');
    pill.className = 'pill';
    pill.textContent = entry.platform;
    tdPlat.appendChild(pill);

    const tdSize = document.createElement('td');
    tdSize.textContent = fmtBytes(entry.size);

    const tdHash = document.createElement('td');
    tdHash.className = 'mono';
    tdHash.textContent = entry.sha1 ? `SHA1: ${entry.sha1}` : '—';

    const tdAct = document.createElement('td');
    const hashBtn = document.createElement('button');
    hashBtn.className = 'btn ghost sm';
    hashBtn.type = 'button';
    hashBtn.textContent = entry.sha1 ? 'Copy SHA-1' : 'Verify Hash';
    hashBtn.onclick = async () => {
      if (entry.sha1) {
        await navigator.clipboard.writeText(entry.sha1);
        setStatus($('#lib-status'), `Copied SHA-1 for ${entry.name}`, 'ok');
        return;
      }
      hashBtn.disabled = true;
      hashBtn.textContent = 'Hashing…';
      await computeHashFor(entry);
      updateLibraryMetrics();
      renderLocalLibrary();
    };
    tdAct.appendChild(hashBtn);

    tr.appendChild(tdName);
    tr.appendChild(tdPlat);
    tr.appendChild(tdSize);
    tr.appendChild(tdHash);
    tr.appendChild(tdAct);
    tbody.appendChild(tr);
  }
}

function downloadBlob(filename, mime, content) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---------------- 2. Scanner & Crawler ----------------
async function refreshTabs() {
  const generation = ++tabRefreshVersion;
  const sel = $('#tab-select');
  sel.textContent = '';
  sel.disabled = true;
  $('#btn-scan-tab').disabled = true;
  selectedTabUrl = '';
  crawlCandidates = [];
  if ($("#crawl-status").textContent === "Scanning tab…") setStatus($("#crawl-status"), "");
  try {
    const r = await sendMsg({ type: 'listTabs' });
    if (generation !== tabRefreshVersion) return;
    if (!r || !r.ok || !Array.isArray(r.tabs)) throw new Error('Could not load browser tabs.');
    const tabs = r.tabs;
    reportRefreshError('tabs');
    if (!tabs.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No http(s) browser tabs open';
      sel.appendChild(opt);
      return;
    }
    for (const t of tabs) {
      const opt = document.createElement('option');
      opt.value = String(t.id);
      opt.dataset.url = t.url;
      opt.textContent = `${t.title || t.url} — ${t.url}`;
      sel.appendChild(opt);
    }
    sel.disabled = false;
    $('#btn-scan-tab').disabled = false;
  } catch {
    if (generation === tabRefreshVersion) {
      sel.textContent = '';
      reportRefreshError('tabs', 'Could not load browser tabs.');
    }
  }
}

function filteredCrawledLinks() {
  const q = ($('#crawl-q').value || '').trim().toLowerCase();
  const cat = $('#crawl-cat').value;
  return crawledLinks.filter((item) => {
    if (cat !== 'all' && item.category !== cat) return false;
    if (!q) return true;
    return (item.title || '').toLowerCase().includes(q) || (item.url || '').toLowerCase().includes(q);
  });
}

function renderCrawledLinks() {
  const tbody = $('#crawl-tbody');
  tbody.textContent = '';
  const items = filteredCrawledLinks();
  if (!items.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 4;
    td.className = 'empty';
    td.textContent = crawledLinks.length ? 'No links match your filter.' : 'Select an open tab and click "Scan Selected Tab".';
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }
  const overridePlat = ($('#crawl-plat').value || '').trim().toLowerCase();
  for (const item of items) {
    const tr = document.createElement('tr');
    const plat = overridePlat || item.platform || serverProfile.defaultPlatform || '';

    const tdTitle = document.createElement('td');
    const b = document.createElement('b');
    b.textContent = item.title || item.url;
    const sub = document.createElement('div');
    sub.className = 'mono';
    sub.textContent = item.url.slice(0, 120);
    tdTitle.appendChild(b);
    tdTitle.appendChild(sub);

    const tdPlat = document.createElement('td');
    if (plat) {
      const p = document.createElement('span');
      p.className = 'pill';
      p.textContent = plat;
      tdPlat.appendChild(p);
    } else {
      tdPlat.textContent = '—';
    }

    const tdProto = document.createElement('td');
    tdProto.textContent = item.protocol || item.category;

    const tdAct = document.createElement('td');
    const row = document.createElement('div');
    row.className = 'row';
    if (!item.url.toLowerCase().startsWith('magnet:?')) {
      const dlBtn = document.createElement('button');
      dlBtn.className = 'btn ghost sm';
      dlBtn.type = 'button';
      dlBtn.textContent = 'Download';
      dlBtn.onclick = async () => {
        const r = await sendMsg({ type: 'download', item: { ...item, platform: plat } });
        setStatus($('#crawl-status'), r.ok ? `Started download: ${item.title}` : r.error, r.ok ? 'ok' : 'err');
      };
      row.appendChild(dlBtn);
    }
    const pushBtn = document.createElement('button');
    pushBtn.className = 'btn sm';
    pushBtn.type = 'button';
    pushBtn.textContent = 'Send to ROMarr';
    pushBtn.onclick = async () => {
      const r = await sendMsg({ type: 'push', item: { ...item, platform: plat } });
      setStatus($('#crawl-status'), r.ok ? `Sent to ROMarr (${plat}): ${item.title}` : r.error, r.ok ? 'ok' : 'err');
    };
    row.appendChild(pushBtn);
    tdAct.appendChild(row);

    tr.appendChild(tdTitle);
    tr.appendChild(tdPlat);
    tr.appendChild(tdProto);
    tr.appendChild(tdAct);
    tbody.appendChild(tr);
  }
}

// ---------------- 3. Downloads ----------------
async function refreshDownloads() {
  const r = await sendMsg({ type: 'listDownloads' });
  if (!r || r.ok === false) throw new Error('Could not load downloads.');
  reportRefreshError('downloads');
  const tbody = $('#dl-tbody');
  tbody.textContent = '';
  const items = (r && r.items) || [];
  if (!items.length) {
    renderEmptyRow(tbody, 4, 'empty', 'No recent Chrome downloads.');
    return;
  }
  for (const d of items) {
    const tr = document.createElement('tr');
    const fname = (d.filename || d.url || '').split(/[\\/]/).pop() || d.url;
    const tdName = document.createElement('td');
    tdName.textContent = fname;
    const tdState = document.createElement('td');
    tdState.textContent = d.state || '';
    const tdProg = document.createElement('td');
    const pct = d.totalBytes > 0 ? Math.round((d.bytesReceived / d.totalBytes) * 100) : 0;
    tdProg.textContent = d.totalBytes > 0 ? `${fmtBytes(d.bytesReceived)} / ${fmtBytes(d.totalBytes)} (${pct}%)` : fmtBytes(d.bytesReceived);
    const tdAct = document.createElement('td');
    const btn = document.createElement('button');
    btn.className = 'btn ghost sm';
    btn.type = 'button';
    btn.textContent = d.state === 'complete' ? 'Show in Folder' : (d.paused ? 'Resume' : 'Pause');
    btn.onclick = async () => {
      const action = d.state === 'complete' ? 'show' : (d.paused ? 'resume' : 'pause');
      try {
        const result = await sendMsg({ type: 'controlDownload', id: d.id, action });
        if (!result || !result.ok) throw new Error('Download action failed.');
        reportRefreshError('download-action');
        await refreshDownloads().catch(() => reportRefreshError('downloads', 'Could not load downloads.'));
      } catch {
        reportRefreshError('download-action', 'Could not update downloads.');
      }
    };
    tdAct.appendChild(btn);
    tr.appendChild(tdName);
    tr.appendChild(tdState);
    tr.appendChild(tdProg);
    tr.appendChild(tdAct);
    tbody.appendChild(tr);
  }
}

// ---------------- 4. Remote & History ----------------
async function loadRemote() {
  const r = await sendMsg({ type: 'getProfile' });
  if (r && r.ok && r.profile) {
    serverProfile = r.profile;
    $('#r-url').value = serverProfile.url || '';
    $('#r-key').value = serverProfile.apiKey || '';
    $('#r-plat').value = serverProfile.defaultPlatform || '';
  }
  const st = await sendMsg({ type: 'checkStatus' });
  if (st && st.ok) {
    $('#app-mode').textContent = `Standalone + ROMarr ${st.version || ''}`.trim();
    $('#side-status').textContent = `Connected ✓ (${st.platforms} platforms, ${st.dats} DATs)`;
    setStatus($('#r-status'), `Connected to ROMarr ${st.version || ''}`, 'ok');
  } else {
    $('#app-mode').textContent = 'Standalone ChromeOS';
    $('#side-status').textContent = st && st.configured ? `Remote offline: ${st.error || ''}` : 'Zero-server standalone mode';
  }
}

async function refreshHistory() {
  const r = await sendMsg({ type: 'getHistory' });
  if (!r || r.ok === false) throw new Error('Could not load history.');
  reportRefreshError('history');
  const tbody = $('#hist-tbody');
  tbody.textContent = '';
  const items = (r && r.items) || [];
  if (!items.length) {
    renderEmptyRow(tbody, 4, 'empty', 'No history recorded yet.');
    return;
  }
  for (const h of items) {
    const tr = document.createElement('tr');
    const tdAt = document.createElement('td');
    tdAt.textContent = h.at ? new Date(h.at).toLocaleString() : '';
    const tdMode = document.createElement('td');
    tdMode.textContent = h.mode || '';
    const tdTitle = document.createElement('td');
    tdTitle.textContent = h.title || h.url || '';
    const tdRes = document.createElement('td');
    tdRes.textContent = h.detail || (h.ok ? 'OK' : 'Failed');
    tr.appendChild(tdAt);
    tr.appendChild(tdMode);
    tr.appendChild(tdTitle);
    tr.appendChild(tdRes);
    tbody.appendChild(tr);
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  document.querySelectorAll('.nav-btn').forEach((b) => {
    b.onclick = () => switchView(b.dataset.view);
  });

  $('#btn-pick-dir').onclick = async () => {
    if (typeof window.showDirectoryPicker !== 'function') {
      setStatus($('#lib-status'), 'File System Access API is not available in this browser.', 'err');
      return;
    }
    try {
      const dir = await window.showDirectoryPicker({ mode: 'read' });
      setStatus($('#lib-status'), `Scanning "${dir.name}"…`);
      localFiles = [];
      await walkDirectory(dir, '', localFiles, 5000);
      updateLibraryMetrics();
      renderLocalLibrary();
      setStatus($('#lib-status'), `Loaded ${localFiles.length} files from "${dir.name}".`, 'ok');
    } catch (err) {
      if (err && err.name !== 'AbortError') {
        setStatus($('#lib-status'), `Folder scan failed: ${err.message || err}`, 'err');
      }
    }
  };
  $('#lib-q').oninput = renderLocalLibrary;
  $('#lib-plat-filter').onchange = renderLocalLibrary;
  $('#btn-hash-visible').onclick = async () => {
    const list = filteredLocalFiles().filter((f) => !f.sha1).slice(0, 25);
    setStatus($('#lib-status'), `Hashing ${list.length} files…`);
    for (const f of list) {
      await computeHashFor(f);
    }
    updateLibraryMetrics();
    renderLocalLibrary();
    setStatus($('#lib-status'), `Hashed ${list.length} files.`, 'ok');
  };
  $('#btn-export-csv').onclick = () => {
    const rows = [['name', 'path', 'platform', 'size_bytes', 'sha1', 'sha256']];
    for (const f of localFiles) {
      rows.push([f.name, f.rel, f.platform, String(f.size), f.sha1, f.sha256]);
    }
    const csv = rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(',')).join('\n');
    downloadBlob('romarr-chromeos-library.csv', 'text/csv;charset=utf-8', csv);
  };
  $('#btn-export-json').onclick = () => {
    const data = localFiles.map(({ name, rel, platform, size, sha1, sha256 }) => ({ name, path: rel, platform, size, sha1, sha256 }));
    downloadBlob('romarr-chromeos-library.json', 'application/json', JSON.stringify(data, null, 2));
  };

  $('#btn-refresh-tabs').onclick = () => refreshTabs().catch(() => reportRefreshError('tabs', 'Could not load browser tabs.'));
  $('#btn-scan-tab').onclick = async () => {
    const sel = $('#tab-select');
    const tabId = Number(sel.value);
    const opt = sel.options[sel.selectedIndex];
    const expectedUrl = opt ? (opt.dataset.url || '') : '';
    if (sel.disabled || !tabId || !expectedUrl) return;
    const generation = tabRefreshVersion;
    selectedTabUrl = '';
    crawlCandidates = [];
    const originPattern = new URL(expectedUrl).origin + '/*';
    const granted = await chrome.permissions.request({ origins: [originPattern] });
    if (!granted) {
      setStatus($('#crawl-status'), 'Host permission declined.', 'err');
      return;
    }
    if (generation !== tabRefreshVersion) return;
    setStatus($('#crawl-status'), 'Scanning tab…');
    const r = await sendMsg({ type: 'scanTab', tabId, expectedUrl });
    if (generation !== tabRefreshVersion) return;
    if (!r || !r.ok) {
      setStatus($('#crawl-status'), (r && r.error) || 'Scan failed.', 'err');
      return;
    }
    selectedTabUrl = expectedUrl;
    crawledLinks = r.links || [];
    crawlCandidates = r.crawlCandidates || [];
    renderCrawledLinks();
    setStatus($('#crawl-status'), `Found ${crawledLinks.length} links (${crawlCandidates.length} same-origin subpages available).`, 'ok');
  };
  $('#btn-app-crawl').onclick = async () => {
    if (!selectedTabUrl || !crawlCandidates.length) {
      setStatus($('#crawl-status'), 'Scan a tab first to discover same-origin pages.');
      return;
    }
    const maxPages = Number($('#app-crawl-max').value) || 10;
    $('#btn-app-crawl').disabled = true;
    setStatus($('#crawl-status'), `Crawling up to ${maxPages} pages…`);
    const resp = await sendMsg({ type: 'crawl', startUrl: selectedTabUrl, candidates: crawlCandidates, maxPages });
    $('#btn-app-crawl').disabled = false;
    if (!resp || !resp.ok) {
      setStatus($('#crawl-status'), (resp && resp.error) || 'Crawl failed.', 'err');
      return;
    }
    const seen = new Set(crawledLinks.map((x) => x.url));
    let added = 0;
    for (const item of resp.links || []) {
      if (!seen.has(item.url)) { seen.add(item.url); crawledLinks.push(item); added += 1; }
    }
    renderCrawledLinks();
    setStatus($('#crawl-status'), `Crawled ${resp.crawled} pages — added ${added} links (${crawledLinks.length} total).`, 'ok');
  };
  $('#crawl-q').oninput = renderCrawledLinks;
  $('#crawl-cat').onchange = renderCrawledLinks;
  $('#crawl-plat').oninput = renderCrawledLinks;
  $('#btn-app-copy-all').onclick = async () => {
    const urls = filteredCrawledLinks().map((x) => x.url).join('\n');
    if (!urls) return;
    await navigator.clipboard.writeText(urls);
    setStatus($('#crawl-status'), `Copied ${filteredCrawledLinks().length} URLs.`, 'ok');
  };
  $('#btn-app-dl-all').onclick = async () => {
    const direct = filteredCrawledLinks().filter((x) => !x.url.toLowerCase().startsWith('magnet:?'));
    let n = 0;
    for (const item of direct.slice(0, 20)) {
      const r = await sendMsg({ type: 'download', item });
      if (r && r.ok) n += 1;
    }
    setStatus($('#crawl-status'), `Started ${n} Chrome downloads.`, 'ok');
  };

  $('#btn-refresh-dl').onclick = () => refreshDownloads().catch(() => reportRefreshError('downloads', 'Could not load downloads.'));
  $('#btn-r-save').onclick = async () => {
    const rawUrl = ($('#r-url').value || '').trim();
    let urlEnd = rawUrl.length;
    while (urlEnd > 0 && rawUrl[urlEnd - 1] === '/') urlEnd -= 1;
    const url = rawUrl.slice(0, urlEnd);
    if (url) {
      try {
        await chrome.permissions.request({ origins: [new URL(url).origin + '/*'] });
      } catch (_) {
        setStatus($('#r-status'), 'Enter a valid http(s):// server URL.', 'err');
        return;
      }
    }
    await sendMsg({ type: 'saveProfile', profile: { url, apiKey: $('#r-key').value, defaultPlatform: $('#r-plat').value } });
    await loadRemote();
  };
  document.querySelectorAll('[data-route]').forEach((b) => {
    b.onclick = () => sendMsg({ type: 'openServerRoute', hash: b.dataset.route });
  });
  $('#btn-h-clear').onclick = async () => {
    try {
      const result = await sendMsg({ type: 'clearHistory' });
      if (!result || !result.ok) throw new Error('Could not clear history.');
      reportRefreshError('history-clear');
      await refreshHistory().catch(() => reportRefreshError('history', 'Could not load history.'));
    } catch {
      reportRefreshError('history-clear', 'Could not update history.');
    }
  };
  $('#btn-backup').onclick = async () => {
    const hist = await sendMsg({ type: 'getHistory' });
    const safeProfile = { url: serverProfile.url, defaultPlatform: serverProfile.defaultPlatform };
    downloadBlob('romarr-chrome-backup.json', 'application/json', JSON.stringify({ profile: safeProfile, history: (hist && hist.items) || [] }, null, 2));
  };

  await loadRemote();
});

function renderEmptyRow(tbody, colSpan, className, message) {
  const tr = document.createElement('tr');
  const td = document.createElement('td');
  td.colSpan = colSpan;
  td.className = className;
  td.textContent = message;
  tr.appendChild(td);
  tbody.appendChild(tr);
}
