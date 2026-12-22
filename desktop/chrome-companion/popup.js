'use strict';

let allLinks = [];
let crawlCandidates = [];
let activeTabUrl = '';
let activeCategory = 'all';
let serverProfile = { url: '', apiKey: '', defaultPlatform: '' };

const $ = (sel) => document.querySelector(sel);

function setStatus(el, text, cls) {
  el.textContent = text || '';
  el.className = 'status' + (cls ? ' ' + cls : '');
}

function sendMsg(payload) {
  return new Promise((resolve) => chrome.runtime.sendMessage(payload, resolve));
}

function reportHistoryError(message) {
  const list = $('#hist-list');
  list.textContent = '';
  const item = document.createElement('li');
  item.className = 'empty';
  item.textContent = typeof message === 'string' ? message : 'Could not load history.';
  list.appendChild(item);
}

function switchTab(name) {
  document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  ['links', 'remote', 'history'].forEach((t) => {
    $('#tab-' + t).classList.toggle('hidden', t !== name);
  });
  if (name === 'history') renderHistory().catch(reportHistoryError);
}

function updateCounts() {
  const counts = { all: allLinks.length, archive: 0, torrent: 0, nzb: 0, media: 0 };
  for (const item of allLinks) {
    if (counts[item.category] !== undefined) counts[item.category] += 1;
  }
  for (const [k, v] of Object.entries(counts)) {
    const el = $('#cnt-' + k);
    if (el) el.textContent = String(v);
  }
}

function filteredLinks() {
  const q = ($('#filter-q').value || '').trim().toLowerCase();
  return allLinks.filter((item) => {
    if (activeCategory !== 'all' && item.category !== activeCategory) return false;
    if (!q) return true;
    return (
      (item.title || '').toLowerCase().includes(q) ||
      (item.url || '').toLowerCase().includes(q) ||
      (item.platform || '').toLowerCase().includes(q)
    );
  });
}

function renderLinks() {
  updateCounts();
  const list = $('#link-list');
  list.textContent = '';
  const items = filteredLinks();
  if (!items.length) {
    const li = document.createElement('li');
    li.className = 'empty';
    li.textContent = allLinks.length
      ? 'No links match your filter.'
      : 'No direct archives, ROMs, torrents, or media found on this page yet. Try "Crawl Same-Origin Links" on index or catalog pages.';
    list.appendChild(li);
    return;
  }
  const overridePlat = $('#platform-override').value;
  for (const item of items) {
    const li = document.createElement('li');
    li.className = 'item';

    const title = document.createElement('div');
    title.className = 'item-title';
    title.textContent = item.title || item.url;
    li.appendChild(title);

    const meta = document.createElement('div');
    meta.className = 'meta';
    const plat = overridePlat || item.platform || serverProfile.defaultPlatform || '';
    if (plat) {
      const p = document.createElement('span');
      p.className = 'pill plat';
      p.textContent = plat;
      meta.appendChild(p);
    }
    const proto = document.createElement('span');
    proto.className = 'pill';
    proto.textContent = item.protocol || item.category;
    meta.appendChild(proto);
    if (item.ext) {
      const ext = document.createElement('span');
      ext.className = 'pill';
      ext.textContent = item.ext;
      meta.appendChild(ext);
    }
    li.appendChild(meta);

    const actions = document.createElement('div');
    actions.className = 'row';

    if (!item.url.toLowerCase().startsWith('magnet:?')) {
      const dlBtn = document.createElement('button');
      dlBtn.className = 'btn ghost sm';
      dlBtn.type = 'button';
      dlBtn.textContent = 'Download';
      dlBtn.onclick = async () => {
        dlBtn.disabled = true;
        const r = await sendMsg({ type: 'download', item: { ...item, platform: plat } });
        dlBtn.disabled = false;
        setStatus($('#status-line'), r.ok ? `Started download: ${item.title}` : r.error, r.ok ? 'ok' : 'err');
      };
      actions.appendChild(dlBtn);
    }

    const pushBtn = document.createElement('button');
    pushBtn.className = 'btn sm';
    pushBtn.type = 'button';
    pushBtn.textContent = 'Send to ROMarr';
    pushBtn.onclick = async () => {
      pushBtn.disabled = true;
      const r = await sendMsg({ type: 'push', item: { ...item, platform: plat } });
      pushBtn.disabled = false;
      setStatus($('#status-line'), r.ok ? `Sent to ROMarr (${plat}): ${item.title}` : r.error, r.ok ? 'ok' : 'err');
    };
    actions.appendChild(pushBtn);

    const copyBtn = document.createElement('button');
    copyBtn.className = 'btn ghost sm';
    copyBtn.type = 'button';
    copyBtn.textContent = 'Copy';
    copyBtn.onclick = async () => {
      await navigator.clipboard.writeText(item.url);
      setStatus($('#status-line'), 'Copied link to clipboard.', 'ok');
    };
    actions.appendChild(copyBtn);

    li.appendChild(actions);
    list.appendChild(li);
  }
}

async function scanActiveTab() {
  setStatus($('#status-line'), 'Scanning active page…');
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id || !tab.url || !/^https?:\/\//i.test(tab.url)) {
      allLinks = [];
      crawlCandidates = [];
      activeTabUrl = '';
      renderLinks();
      setStatus($('#status-line'), 'Open an http(s) webpage to scan for links.');
      return;
    }
    activeTabUrl = tab.url;
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => ({
        html: document.documentElement ? document.documentElement.outerHTML : '',
        title: document.title || '',
        url: window.location.href
      })
    });
    const snap = results && results[0] && results[0].result;
    if (!snap) {
      setStatus($('#status-line'), 'Could not inspect this page.', 'err');
      return;
    }
    const parsed = ROMarrScanner.extractFromHtml(snap.html, snap.url, snap.title);
    allLinks = parsed.links;
    crawlCandidates = parsed.crawlCandidates;
    renderLinks();
    setStatus(
      $('#status-line'),
      `Found ${allLinks.length} downloadable link${allLinks.length === 1 ? '' : 's'} (${crawlCandidates.length} same-origin pages available to crawl).`,
      allLinks.length ? 'ok' : ''
    );
  } catch (err) {
    setStatus($('#status-line'), `Scan failed: ${err && err.message ? err.message : err}`, 'err');
  }
}

async function runCrawl() {
  if (!activeTabUrl || !crawlCandidates.length) {
    setStatus($('#status-line'), 'No same-origin subpages found to crawl on this tab.');
    return;
  }
  const originPattern = new URL(activeTabUrl).origin + '/*';
  const granted = await chrome.permissions.request({ origins: [originPattern] });
  if (!granted) {
    setStatus($('#status-line'), 'Host permission declined — crawl cancelled.', 'err');
    return;
  }
  const maxPages = Number($('#crawl-max').value) || 10;
  $('#btn-crawl').disabled = true;
  setStatus($('#status-line'), `Crawling up to ${maxPages} same-origin pages…`);
  const resp = await sendMsg({
    type: 'crawl',
    startUrl: activeTabUrl,
    candidates: crawlCandidates,
    maxPages
  });
  $('#btn-crawl').disabled = false;
  if (!resp || !resp.ok) {
    setStatus($('#status-line'), (resp && resp.error) || 'Crawl failed.', 'err');
    return;
  }
  const seen = new Set(allLinks.map((x) => x.url));
  let added = 0;
  for (const item of resp.links || []) {
    if (!seen.has(item.url)) {
      seen.add(item.url);
      allLinks.push(item);
      added += 1;
    }
  }
  renderLinks();
  setStatus($('#status-line'), `Crawled ${resp.crawled} pages — found ${added} new link${added === 1 ? '' : 's'} (${allLinks.length} total).`, 'ok');
}

async function loadRemoteProfile() {
  const r = await sendMsg({ type: 'getProfile' });
  if (r && r.ok && r.profile) {
    serverProfile = r.profile;
    $('#srv-url').value = serverProfile.url || '';
    $('#srv-key').value = serverProfile.apiKey || '';
    $('#srv-plat').value = serverProfile.defaultPlatform || '';
  }
  const st = await sendMsg({ type: 'checkStatus' });
  const badge = $('#mode-badge');
  if (st && st.ok) {
    badge.textContent = `Connected to ROMarr ${st.version || ''}`.trim();
    badge.className = 'sub ok';
    setStatus($('#srv-status'), `Connected ✓ (${st.platforms} platforms, ${st.dats} DATs)`, 'ok');
  } else if (st && st.configured) {
    badge.textContent = 'Standalone Mode (Server offline)';
    badge.className = 'sub';
    setStatus($('#srv-status'), `Server unreachable: ${st.error || 'offline'}`, 'err');
  } else {
    badge.textContent = 'Standalone Mode';
    badge.className = 'sub';
  }
}

async function renderHistory() {
  const r = await sendMsg({ type: 'getHistory' });
  if (!r || r.ok === false) throw new Error('Could not load history.');
  const list = $('#hist-list');
  list.textContent = '';
  const items = (r && r.items) || [];
  if (!items.length) {
    const li = document.createElement('li');
    li.className = 'empty';
    li.textContent = 'No downloads or ROMarr pushes yet.';
    list.appendChild(li);
    return;
  }
  for (const h of items) {
    const li = document.createElement('li');
    li.className = 'item';
    const title = document.createElement('div');
    title.className = 'item-title';
    title.textContent = h.title || h.url;
    li.appendChild(title);
    const meta = document.createElement('div');
    meta.className = 'meta';
    const p1 = document.createElement('span');
    p1.className = 'pill' + (h.ok ? ' plat' : '');
    p1.textContent = `${h.mode} · ${h.detail || (h.ok ? 'OK' : 'Failed')}`;
    meta.appendChild(p1);
    li.appendChild(meta);
    list.appendChild(li);
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  document.querySelectorAll('.tab').forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab);
  });
  document.querySelectorAll('#cat-chips .chip').forEach((c) => {
    c.onclick = () => {
      activeCategory = c.dataset.cat;
      document.querySelectorAll('#cat-chips .chip').forEach((x) => x.classList.toggle('active', x === c));
      renderLinks();
    };
  });
  $('#filter-q').oninput = renderLinks;
  $('#platform-override').onchange = renderLinks;
  $('#btn-full-app').onclick = () => sendMsg({ type: 'openFullApp' });
  $('#btn-rescan').onclick = scanActiveTab;
  $('#btn-crawl').onclick = runCrawl;
  $('#btn-copy-all').onclick = async () => {
    const urls = filteredLinks().map((x) => x.url).join('\n');
    if (!urls) return;
    await navigator.clipboard.writeText(urls);
    setStatus($('#status-line'), `Copied ${filteredLinks().length} URLs to clipboard.`, 'ok');
  };
  $('#btn-dl-all').onclick = async () => {
    const direct = filteredLinks().filter((x) => !x.url.toLowerCase().startsWith('magnet:?'));
    if (!direct.length) return;
    let started = 0;
    for (const item of direct.slice(0, 15)) {
      const r = await sendMsg({ type: 'download', item });
      if (r && r.ok) started += 1;
    }
    setStatus($('#status-line'), `Started ${started} Chrome download${started === 1 ? '' : 's'}.`, 'ok');
  };
  $('#btn-save-srv').onclick = async () => {
    const rawUrl = ($('#srv-url').value || '').trim();
    let urlEnd = rawUrl.length;
    while (urlEnd > 0 && rawUrl[urlEnd - 1] === '/') urlEnd -= 1;
    const url = rawUrl.slice(0, urlEnd);
    if (url) {
      try {
        const originPattern = new URL(url).origin + '/*';
        await chrome.permissions.request({ origins: [originPattern] });
      } catch (_) {
        setStatus($('#srv-status'), 'Enter a valid http(s):// server URL.', 'err');
        return;
      }
    }
    await sendMsg({
      type: 'saveProfile',
      profile: {
        url,
        apiKey: $('#srv-key').value,
        defaultPlatform: $('#srv-plat').value
      }
    });
    await loadRemoteProfile();
    renderLinks();
  };
  document.querySelectorAll('[data-route]').forEach((b) => {
    b.onclick = () => sendMsg({ type: 'openServerRoute', hash: b.dataset.route });
  });
  $('#btn-clear-hist').onclick = async () => {
    try {
      const result = await sendMsg({ type: 'clearHistory' });
      if (!result || !result.ok) throw new Error('Could not clear history.');
    } catch {
      reportHistoryError('Could not clear history.');
      return;
    }
    try {
      await renderHistory();
    } catch {
      reportHistoryError();
    }
  };

  await loadRemoteProfile();
  await scanActiveTab();
});
