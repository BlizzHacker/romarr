/* Pure link, archive, media, and same-origin crawler parser for ROMarr Companion.
 * Runs in Chrome extension contexts (service worker / popup / injected script) and Node.js tests.
 */
(function (root) {
  'use strict';

  const ARCHIVE_EXTS = new Set([
    '.zip', '.7z', '.rar', '.iso', '.bin', '.cue', '.chd', '.rvz', '.wbfs',
    '.nsp', '.nsz', '.xci', '.xcz', '.pkg', '.cso', '.pbp', '.gdi', '.cdi',
    '.tar', '.gz', '.xz', '.zst', '.wua', '.wux', '.3ds', '.cia', '.nds',
    '.gba', '.gb', '.gbc', '.nes', '.sfc', '.smc', '.n64', '.z64', '.v64',
    '.md', '.gen', '.sms', '.gg', '.pce', '.a26', '.lnx', '.exe', '.msi',
    '.dmg', '.apk', '.pdf', '.cbz', '.cbr', '.epub'
  ]);

  const MEDIA_EXTS = new Set([
    '.mp4', '.webm', '.mkv', '.mov', '.m4v', '.ogv', '.avi',
    '.mp3', '.flac', '.ogg', '.opus', '.wav', '.m4a', '.aac'
  ]);

  const PART_RE = /\.(?:r\d{2}|z\d{2}|\d{3}|part\d+\.rar)$/i;
  const CD_STAR_RE = /(?:^|;)\s*filename\*\s*=\s*([^;]+)/i;
  const CD_PLAIN_RE = /(?:^|;)\s*filename\s*=\s*(?:"([^"]+)"|([^;\s]+))/i;

  const EXT_TO_PLATFORM = {
    '.gba': 'gba', '.gb': 'gb', '.gbc': 'gbc', '.nes': 'nes',
    '.sfc': 'snes', '.smc': 'snes', '.n64': 'n64', '.z64': 'n64', '.v64': 'n64',
    '.nds': 'nds', '.3ds': '3ds', '.cia': '3ds',
    '.nsp': 'switch', '.nsz': 'switch', '.xci': 'switch', '.xcz': 'switch',
    '.rvz': 'ngc', '.wbfs': 'wii', '.wua': 'wiiu', '.wux': 'wiiu',
    '.md': 'genesis', '.gen': 'genesis', '.sms': 'sms', '.gg': 'gamegear',
    '.pce': 'turbografx16--1', '.a26': 'atari2600', '.lnx': 'lynx',
    '.pbp': 'psp', '.cso': 'psp', '.gdi': 'dc', '.cdi': 'dc'
  };

  const PATH_PLATFORM_HINTS = [
    [/\b(game\s*boy\s*advance|gba)\b/i, 'gba'],
    [/\b(game\s*boy\s*color|gbc)\b/i, 'gbc'],
    [/\b(game\s*boy)\b/i, 'gb'],
    [/\b(super\s*nintendo|snes|sfc)\b/i, 'snes'],
    [/\b(nintendo\s*64|n64)\b/i, 'n64'],
    [/\b(gamecube|ngc)\b/i, 'ngc'],
    [/\b(wii\s*u|wiiu)\b/i, 'wiiu'],
    [/\b(wii)\b/i, 'wii'],
    [/\b(nintendo\s*switch|switch)\b/i, 'switch'],
    [/\b(nintendo\s*3ds|3ds)\b/i, '3ds'],
    [/\b(nintendo\s*ds|nds)\b/i, 'nds'],
    [/\b(playstation\s*5|ps5|ppsa\d+)\b/i, 'ps5'],
    [/\b(playstation\s*4|ps4|cusa\d+)\b/i, 'ps4'],
    [/\b(playstation\s*3|ps3)\b/i, 'ps3'],
    [/\b(playstation\s*2|ps2)\b/i, 'ps2'],
    [/\b(playstation\s*portable|psp)\b/i, 'psp'],
    [/\b(ps\s*vita|vita)\b/i, 'psvita'],
    [/\b(playstation|psx|ps1)\b/i, 'psx'],
    [/\b(dreamcast)\b/i, 'dc'],
    [/\b(saturn)\b/i, 'saturn'],
    [/\b(genesis|mega\s*drive)\b/i, 'genesis'],
    [/\b(xbox\s*360|xbox360)\b/i, 'xbox360'],
    [/\b(xbox)\b/i, 'xbox'],
    [/\b(nes|famicom)\b/i, 'nes'],
    [/\b(arcade|mame|fbneo)\b/i, 'arcade'],
    [/\b(dos|ms-?dos)\b/i, 'dos']
  ];

  const HTML_ENTITIES = {
    '&amp;': '&',
    '&quot;': '"',
    '&apos;': "'",
    '&lt;': '<',
    '&gt;': '>'
  };

  function decodeHtmlEntities(str) {
    if (typeof str !== 'string' || !str.includes('&')) return str || '';
    return str.replace(/&(?:amp|quot|apos|lt|gt|#0*39);/gi, (match) => {
      const low = match.toLowerCase();
      if (low.startsWith('&#')) return "'";
      return HTML_ENTITIES[low] || match;
    });
  }

  function isSafeHttpOrMagnet(raw) {
    if (typeof raw !== 'string') return false;
    const s = raw.trim();
    if (!s || s.length > 8192) return false;
    if (/[\x00-\x1f\x7f-\x9f\s]/.test(s)) return false;
    const low = s.toLowerCase();
    if (low.startsWith('magnet:?')) return true;
    return low.startsWith('http://') || low.startsWith('https://');
  }

  function dispositionFilename(rawUrl) {
    try {
      const u = new URL(rawUrl);
      let cd = '';
      for (const [k, v] of u.searchParams.entries()) {
        if (k.toLowerCase() === 'response-content-disposition' && v) {
          cd = v;
          break;
        }
      }
      if (!cd) return '';
      let name = '';
      const star = CD_STAR_RE.exec(cd);
      if (star) {
        const val = star[1].trim().replace(/^"|"$/g, '');
        const idx = val.indexOf("''");
        name = decodeURIComponent(idx >= 0 ? val.slice(idx + 2) : val);
      }
      if (!name) {
        const plain = CD_PLAIN_RE.exec(cd);
        if (plain) name = (plain[1] || plain[2] || '').trim();
      }
      name = name.replace(/\\/g, '/').split('/').pop() || '';
      name = name.replace(/[\x00-\x1f\x7f-\x9f]/g, '').trim();
      return (name === '.' || name === '..') ? '' : name;
    } catch (_) {
      return '';
    }
  }

  function extOf(name) {
    const clean = (name || '').split('?')[0].split('#')[0];
    const dot = clean.lastIndexOf('.');
    return dot >= 0 ? clean.slice(dot).toLowerCase() : '';
  }

  function filenameForUrl(rawUrl, fallbackText) {
    const low = (rawUrl || '').toLowerCase();
    if (low.startsWith('magnet:?')) {
      try {
        const q = rawUrl.slice(rawUrl.indexOf('?') + 1);
        const params = new URLSearchParams(q);
        const dn = (params.get('dn') || '').trim();
        if (dn) return dn;
      } catch (_) {}
      return (fallbackText || 'Magnet link').trim();
    }
    const disp = dispositionFilename(rawUrl);
    if (disp) return disp;
    try {
      const u = new URL(rawUrl);
      const seg = decodeURIComponent((u.pathname.split('/').pop() || '')).trim();
      if (seg && seg.includes('.')) return seg;
    } catch (_) {}
    return (fallbackText || rawUrl).trim();
  }

  function classifyLink(rawUrl, linkText, pageContext) {
    if (!isSafeHttpOrMagnet(rawUrl)) return null;
    const low = rawUrl.toLowerCase();
    const name = filenameForUrl(rawUrl, linkText);
    const ext = extOf(name) || extOf(rawUrl);

    if (low.startsWith('magnet:?')) {
      return {
        url: rawUrl,
        title: name.slice(0, 200),
        category: 'torrent',
        protocol: 'torrent',
        ext: 'magnet',
        platform: guessPlatform(name, rawUrl, pageContext)
      };
    }
    if (ext === '.torrent') {
      return {
        url: rawUrl,
        title: name.slice(0, 200),
        category: 'torrent',
        protocol: 'torrent',
        ext,
        platform: guessPlatform(name, rawUrl, pageContext)
      };
    }
    if (ext === '.nzb') {
      return {
        url: rawUrl,
        title: name.slice(0, 200),
        category: 'nzb',
        protocol: 'usenet',
        ext,
        platform: guessPlatform(name, rawUrl, pageContext)
      };
    }
    if (ARCHIVE_EXTS.has(ext) || PART_RE.test(name)) {
      return {
        url: rawUrl,
        title: name.slice(0, 200),
        category: 'archive',
        protocol: 'direct',
        ext: ext || '.part',
        platform: guessPlatform(name, rawUrl, pageContext)
      };
    }
    if (MEDIA_EXTS.has(ext)) {
      return {
        url: rawUrl,
        title: name.slice(0, 200),
        category: 'media',
        protocol: 'direct',
        ext,
        platform: ''
      };
    }
    // Check explicit download action URLs (e.g. /download?mediaId=..., ?download=1, dl*.vimm.net)
    try {
      const u = new URL(rawUrl);
      const pLow = u.pathname.toLowerCase();
      const qLow = u.search.toLowerCase();
      const hostLow = u.hostname.toLowerCase();
      const looksDownload =
        hostLow.startsWith('dl') ||
        pLow.includes('/download') ||
        qLow.includes('mediaid=') ||
        qLow.includes('download=1');
      if (looksDownload && !pLow.endsWith('.html') && !pLow.endsWith('.php')) {
        return {
          url: rawUrl,
          title: (name || linkText || u.hostname).slice(0, 200),
          category: 'archive',
          protocol: 'direct',
          ext: ext || 'file',
          platform: guessPlatform(name, rawUrl, pageContext)
        };
      }
    } catch (_) {}
    return null;
  }

  function guessPlatform(title, url, pageContext) {
    const ext = extOf(title) || extOf(url);
    if (EXT_TO_PLATFORM[ext]) return EXT_TO_PLATFORM[ext];
    const own = `${title || ''} ${url || ''}`;
    for (const [re, slug] of PATH_PLATFORM_HINTS) {
      if (re.test(own)) return slug;
    }
    const ctx = pageContext || '';
    for (const [re, slug] of PATH_PLATFORM_HINTS) {
      if (re.test(ctx)) return slug;
    }
    return '';
  }

  function extractFromHtml(htmlText, baseUrl, pageTitle) {
    const links = [];
    const crawlCandidates = [];
    const seen = new Set();
    const crawlSeen = new Set();
    let baseOrigin = '';
    try {
      baseOrigin = new URL(baseUrl).origin;
    } catch (_) {
      return { links, crawlCandidates };
    }

    const addRaw = (rawHref, text) => {
      if (!rawHref) return;
      const trimmed = decodeHtmlEntities(rawHref).trim();
      const lowTrimmed = trimmed.toLowerCase();
      if (!trimmed || trimmed.startsWith('#') ||
          lowTrimmed.startsWith('javascript:') ||
          lowTrimmed.startsWith('data:') ||
          lowTrimmed.startsWith('vbscript:')) {
        return;
      }
      let resolved = trimmed;
      if (!lowTrimmed.startsWith('magnet:?')) {
        try {
          resolved = new URL(trimmed, baseUrl).href;
        } catch (_) {
          return;
        }
      }
      if (!isSafeHttpOrMagnet(resolved)) return;
      const item = classifyLink(resolved, text, `${pageTitle || ''} ${baseUrl}`);
      if (item) {
        if (!seen.has(item.url)) {
          seen.add(item.url);
          links.push(item);
        }
        return;
      }
      // Same-origin subpage candidate for user-triggered crawling
      try {
        const u = new URL(resolved);
        if (u.origin === baseOrigin && u.href !== baseUrl) {
          const p = u.pathname.toLowerCase();
          if (!p.endsWith('.css') && !p.endsWith('.js') && !p.endsWith('.png') &&
              !p.endsWith('.jpg') && !p.endsWith('.jpeg') && !p.endsWith('.svg') &&
              !p.endsWith('.ico') && !p.endsWith('.woff2')) {
            if (!crawlSeen.has(u.href)) {
              crawlSeen.add(u.href);
              crawlCandidates.push(u.href);
            }
          }
        }
      } catch (_) {}
    };

    // Match <a href="...">text</a>
    const aRe = /<a\b[^>]*\bhref\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))[^>]*>([\s\S]*?)<\/a>/gi;
    let m;
    while ((m = aRe.exec(htmlText)) !== null) {
      const href = m[1] || m[2] || m[3] || '';
      const text = (m[4] || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
      addRaw(href, text);
    }
    // Match <source src="...">, <video src="...">, <audio src="...">
    const srcRe = /<(?:source|video|audio)\b[^>]*\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))/gi;
    while ((m = srcRe.exec(htmlText)) !== null) {
      addRaw(m[1] || m[2] || m[3] || '', '');
    }
    // Match download <form action="..."> with hidden mediaId/id inputs
    const formRe = /<form\b[^>]*\baction\s*=\s*(?:"([^"]+)"|'([^']+)')[^>]*>([\s\S]*?)<\/form>/gi;
    while ((m = formRe.exec(htmlText)) !== null) {
      const action = m[1] || m[2] || '';
      const body = m[3] || '';
      const params = [];
      const inRe = /<input\b[^>]*>/gi;
      let im;
      while ((im = inRe.exec(body)) !== null) {
        const tag = im[0];
        const nm = /\bname\s*=\s*(?:"([^"]+)"|'([^']+)')/i.exec(tag);
        const vm = /\bvalue\s*=\s*(?:"([^"]*)"|'([^']*)')/i.exec(tag);
        if (nm && vm) {
          params.push([nm[1] || nm[2], vm[1] !== undefined ? vm[1] : vm[2]]);
        }
      }
      if (action && params.length) {
        try {
          const u = new URL(action, baseUrl);
          for (const [k, v] of params) u.searchParams.set(k, v);
          addRaw(u.href, pageTitle || 'Download');
        } catch (_) {}
      }
    }

    return { links, crawlCandidates };
  }

  const api = {
    ARCHIVE_EXTS,
    MEDIA_EXTS,
    isSafeHttpOrMagnet,
    dispositionFilename,
    filenameForUrl,
    classifyLink,
    guessPlatform,
    extractFromHtml
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.ROMarrScanner = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : self);
