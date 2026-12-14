/* PlexSyncer web UI — vanilla JS, no build step. Talks to plexsyncer_web.py. */
'use strict';

// ── Helpers ──────────────────────────────────────────────────────────────────
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const plural = (n, word, many) => `${n} ${n === 1 ? word : (many || word + 's')}`;

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) throw new Error((data && data.error) || `${res.status} ${res.statusText}`);
  return data;
}

const ICONS = {
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  check: '<path d="m5 12 5 5L20 7"/>',
  back: '<path d="m15 18-6-6 6-6"/>',
  sync: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>',
  bolt: '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
  alert: '<path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
};
const icon = (name, cls = '') => `<svg class="i ${cls}" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;
const LOGO = '<svg width="44" height="30" aria-hidden="true" viewBox="3 14.5 59 40"><g transform="translate(17.5 19.5) scale(1.22)" fill="none" stroke="#34D3BF" stroke-linejoin="round" stroke-linecap="round"> <rect x="1" y="1" width="34" height="19" rx="1.4" stroke-width="1.6"/><path d="M1 5.2H35" stroke-width="1.6"/> <path d="M9.4 8H26.6C29.4 8 31 10.2 31 12.6S29.4 17.2 26.6 17.2H9.4C6.6 17.2 5 15 5 12.6S6.6 8 9.4 8Z" stroke-width="1.4"/> <path d="M13.2 9.8C10.4 10.1 9.1 11.2 9.1 12.6S10.4 15.1 13.2 15.4" stroke-width="1.2"/><path d="M22.8 9.8C25.6 10.1 26.9 11.2 26.9 12.6S25.6 15.1 22.8 15.4" stroke-width="1.2"/> <rect x="13.2" y="9.8" width="9.6" height="5.6" rx=".3" stroke-width="1.2"/></g><path d="M4.00 15.50H12.50L22.00 34.50 12.50 53.50H4.00L13.50 34.50Z" fill="#F08A24"/></svg>'; // chevron pointing into a VHS (web/icons/logo.svg)

function fmtGB(gb) {
  if (gb == null) return '—';
  if (gb < 1) return `${Math.round(gb * 1024)} MB`;
  return `${gb.toFixed(1)} GB`;
}
const presetLabel = (key) => ((S.app.quality_presets || []).find((p) => p.key === key) || {}).label || '';
const fmtHours = (secs) => (secs < 5400 ? `${Math.max(1, Math.round(secs / 60))} min` : `${(secs / 3600).toFixed(1)} h`);

// Callout under the queue / on the phone bar: files the device can't play yet,
// or that are still above the device's max quality.
function pendingCallout(info, short) {
  const ls = info.last_sync || {};
  const incompat = ls.incompatible || 0;
  const big = ls.quality_pending || 0;
  if (!incompat && !big) return '';
  const msg = big
    ? `${plural(big, 'file')} not yet shrunk to ${esc(presetLabel(info.max_quality) || 'this device\'s max quality')}.`
    : `${plural(incompat, 'file')} may not play${short ? '' : ' on Android'}.`;
  return `<div class="callout">${icon('bolt')}<span>${msg} <button data-act="optimize">${short ? 'Optimize' : 'Optimize them'}</button></span></div>`;
}

const fmtElapsed = (secs) => (secs < 90 ? `${Math.round(secs)} s` : secs < 5400 ? `${Math.round(secs / 60)} min` : `${(secs / 3600).toFixed(1)} h`);

// "File i of N": the optimizer numbers each file "[i/N]" in its log (and writes
// current_index/total to its status file). Latest marker wins.
const PROGRESS_RE = /\[(\d+)\/(\d+)\] (?:Transcoding|Not optimized)/;
function progressFromLines(lines) {
  for (let k = lines.length - 1; k >= 0; k--) {
    const m = PROGRESS_RE.exec(lines[k]);
    if (m) return { i: Number(m[1]), n: Number(m[2]) };
  }
  return null;
}
function progressBar(i, n) {
  const done = Math.max(0, i - 1);   // files finished before the current one
  return `<div class="progress" role="progressbar" aria-label="Files optimized" aria-valuemin="0" aria-valuemax="${n}" aria-valuenow="${done}"><span style="width:${(done / n * 100).toFixed(1)}%"></span></div>`;
}

function ago(iso) {
  if (!iso) return '';
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
function toast(msg, bad = false) {
  const el = document.createElement('div');
  el.className = 'toast' + (bad ? ' bad' : '');
  el.textContent = msg;
  $('#toasts').appendChild(el);
  setTimeout(() => el.remove(), bad ? 6000 : 3000);
}
const sortKey = (t) => (t || '').toLowerCase().replace(/^(the|a|an) /, '');
const letterOf = (t) => { const c = sortKey(t).charAt(0).toUpperCase(); return /[A-Z]/.test(c) ? c : '#'; };

// ── State ────────────────────────────────────────────────────────────────────
const S = {
  app: null,            // /api/state
  slot: null,           // active device (slot) name
  sel: { movies: new Set(), shows: {}, playlists: new Set() },
  dirty: false,
  libs: [], playlistsCount: 0, activeLib: null,
  items: {},            // library key -> {type, items}
  search: '', mtab: 'queue',
  filters: {},          // library key -> filter settings (see F())
  genres: {},           // library key -> [genre names]
  genreKeys: {},        // 'key|genre' -> Set of ratingKeys
  rows: [],             // row index -> {type, title, item}
  qrows: [],            // queue index -> {type, title}
  timers: {},
};

const slotInfo = () => S.app.slots.find((s) => s.name === S.slot);
const selCount = () => S.sel.movies.size + Object.keys(S.sel.shows).length + S.sel.playlists.size;
const modes = () => S.app.sync_modes;

function cfgToLabel(cfg) {
  if (!cfg) return 'Next unwatched';
  if (cfg.mode === 'seasons') return 'Season(s)';
  const m = modes().find((x) => x.cfg.mode === cfg.mode && x.cfg.count === cfg.count);
  return m ? m.label : 'Next unwatched';
}
function modeSummary(cfg) {
  if (cfg && cfg.mode === 'seasons') {
    const s = [].concat(cfg.season || []);
    if (!s.length) return 'Seasons — none picked';
    return (s.length === 1 ? 'Season ' : 'Seasons ') + s.join(', ');
  }
  return cfgToLabel(cfg);
}
const parseSeasons = (raw) => [...new Set(String(raw).split(/[\s,]+/).filter((x) => /^\d+$/.test(x)).map(Number))].sort((a, b) => a - b);

function setDirty(v = true) {
  S.dirty = v;
  renderQueue();
  renderMobileBar();
}

// ── Boot & routing ───────────────────────────────────────────────────────────
async function boot() {
  try {
    S.app = await api('GET', '/api/state');
  } catch (e) {
    $('#app').innerHTML = `<div class="boot">Can't reach the PlexSyncer server: ${esc(e.message)}</div>`;
    return;
  }
  const remembered = localStorage.getItem('plexsyncer.slot');
  const names = S.app.slots.map((s) => s.name);
  if (names.length) await loadSlot(names.includes(remembered) ? remembered : names[0], false);
  window.addEventListener('hashchange', route);
  route();
  S.timers.state = setInterval(refreshState, 20000);
}

function route() {
  clearInterval(S.timers.poll);
  closeSheet();
  const h = location.hash;
  if (h.startsWith('#/settings')) renderSettings();
  else if (h.startsWith('#/job/')) renderJob(h.slice(6));
  else if (h.startsWith('#/optimize')) renderOptimizeStatus();
  else renderMain();
  window.scrollTo(0, 0);
}

async function refreshState() {
  try {
    S.app = await api('GET', '/api/state');
  } catch (_) { return; }
  if (!location.hash || location.hash === '#/') {
    const d = $('#devices'); if (d) d.outerHTML = devicesHtml();
    const b = $('#banners'); if (b) b.innerHTML = bannersHtml();
    renderQueue();
    renderMobileBar();
  }
}

async function loadSlot(name, render = true) {
  const data = await api('GET', `/api/slots/${encodeURIComponent(name)}`);
  S.slot = name;
  localStorage.setItem('plexsyncer.slot', name);
  const sel = data.selections;
  S.sel = { movies: new Set(sel.movies), shows: { ...sel.shows }, playlists: new Set(sel.playlists) };
  S.dirty = false;
  S.items = {};
  S.libs = [];
  S.genres = {};
  S.genreKeys = {};
  S.activeLib = null;
  if (render) renderMain();
}

async function switchSlot(name) {
  if (name === S.slot) return;
  if (S.dirty) {
    const ok = await save(true);
    if (!ok) return;
    toast(`Saved ${S.slot} before switching`);
  }
  await loadSlot(name);
}

window.addEventListener('beforeunload', (e) => {
  if (S.dirty) { e.preventDefault(); e.returnValue = ''; }
});

// ── Header & banners ─────────────────────────────────────────────────────────
function headerHtml() {
  const a = S.app;
  const status = a.connected
    ? `<span class="dot"></span>${esc(a.server_name)}`
    : `<span class="dot off"></span>Not connected`;
  return `<header class="topbar">
    <a class="brand" href="#/">${LOGO}<span><span class="brand-name">PlexSyncer</span><span class="brand-sub">${status}</span></span></a>
    ${devicesHtml()}
    ${a.slots.length ? `<select class="input device-select" id="device-select" aria-label="Device">${a.slots.map((s) => `<option value="${esc(s.name)}" ${s.name === S.slot ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select>` : ''}
    <button class="icon-btn" data-act="settings" aria-label="Settings" title="Settings">${icon('gear')}</button>
  </header>`;
}

function devicesHtml() {
  const chips = S.app.slots.map((s) => {
    const sub = s.count ? `${plural(s.count, 'item')} · ${s.size_gb != null ? fmtGB(s.size_gb) : 'not synced'}` : 'Empty';
    return `<button class="device" data-act="slot" data-slot="${esc(s.name)}" aria-current="${s.name === S.slot}"><b>${esc(s.name)}</b><small>${esc(sub)}</small></button>`;
  }).join('');
  return `<nav class="devices" id="devices" aria-label="Devices">${chips}<button class="device add" data-act="add-device">+ Add device</button></nav>`;
}

function bannersHtml() {
  const a = S.app;
  const out = [];
  if (!a.connected) {
    out.push(`<div class="banner bad"><div class="grow"><b>Can't reach Plex</b><div class="sub">${esc(a.error || 'Check the server address and token.')}</div></div><button class="btn sm" data-act="settings">Open settings</button><button class="btn sm ghost" data-act="reconnect">Retry</button></div>`);
  } else if (!a.config.sync_root) {
    out.push(`<div class="banner warn"><div class="grow"><b>Choose a sync folder</b><div class="sub">PlexSyncer needs a folder on the same drive as your media before it can save or sync.</div></div><button class="btn sm" data-act="settings">Open settings</button></div>`);
  }
  if (a.running_job) {
    const j = a.running_job;
    const what = j.kind === 'optimize_scan' ? 'Checking codecs' : j.kind.startsWith('optimize') ? 'Optimizing' : 'Syncing';
    out.push(`<div class="banner ok"><span class="spinner"></span><div class="grow"><b>${what} ${esc(j.slot)}…</b></div><a class="btn sm" href="#/job/${esc(j.id)}">View progress</a></div>`);
  }
  const st = a.optimize_status;
  if (st && !(a.running_job && a.running_job.kind.startsWith('optimize'))) {
    if (st.state === 'running') {
      out.push(`<div class="banner warn">${icon('bolt')}<div class="grow"><b>Optimizing ${esc(st.slot)}</b>${st.total ? ` — file ${st.current_index || 0} of ${st.total}` : ''}: ${esc(st.current_item || '…')}<div class="sub">${st.transcoded || 0} done, ${st.failed || 0} failed · started ${esc((st.started || '').slice(0, 16).replace('T', ' '))} UTC</div></div><a class="btn sm" href="#/optimize">View progress</a></div>`);
    } else if (st.state === 'interrupted') {
      out.push(`<div class="banner warn">${icon('alert')}<div class="grow"><b>Last optimization was interrupted</b><div class="sub">Finished files are kept. Run Optimize again to resume.</div></div><a class="btn sm" href="#/optimize">View log</a><button class="btn sm ghost" data-act="dismiss-opt">Dismiss</button></div>`);
    } else if (st.state === 'complete') {
      const failed = st.final_failed || 0;
      const cancelled = !!st.cancelled;
      const cls = failed ? 'warn' : 'ok';
      const title = cancelled ? 'Optimization canceled' : failed ? `Optimization finished — ${plural(failed, 'file')} failed` : 'Optimization complete';
      out.push(`<div class="banner ${cls}">${icon(failed ? 'alert' : 'check')}<div class="grow"><b>${title}</b></div><a class="btn sm" href="#/optimize">View log</a><button class="btn sm ghost" data-act="dismiss-opt">Dismiss</button></div>`);
    }
  }
  return out.join('');
}

// ── Main view ────────────────────────────────────────────────────────────────
async function renderMain() {
  const a = S.app;
  document.title = S.slot ? `${S.slot} · PlexSyncer` : 'PlexSyncer';
  if (!a.slots.length) {
    $('#app').innerHTML = `${headerHtml()}<div id="banners">${bannersHtml()}</div>
      <div class="page"><div class="card empty"><h3>Add your first device</h3><p>A device is a phone or tablet that gets its own folder of synced media.</p><button class="btn primary" data-act="add-device">+ Add device</button></div></div>`;
    return;
  }
  $('#app').innerHTML = `${headerHtml()}
    <div id="banners">${bannersHtml()}</div>
    <div class="mobile-tabs" role="tablist">
      <button class="tab" role="tab" data-act="mtab" data-tab="queue" aria-selected="${S.mtab === 'queue'}">Queue · <span id="mt-count">${selCount()}</span></button>
      <button class="tab" role="tab" data-act="mtab" data-tab="browse" aria-selected="${S.mtab === 'browse'}">Browse</button>
    </div>
    <div class="layout" data-mtab="${S.mtab}">
      <section class="browser" aria-label="Library">
        <label class="search">${icon('search')}<input id="search" type="search" placeholder="Search movies, shows, playlists…" aria-label="Search all libraries" value="${esc(S.search)}" autocomplete="off"><span class="kbd">/</span></label>
        <div class="toolbar"><div class="tabs" role="tablist" aria-label="Libraries" id="lib-tabs"></div></div>
        <div class="filters" id="filters" role="group" aria-label="Filters"></div>
        <div class="list-wrap" id="list-wrap"><div class="list"><div class="empty"><span class="spinner" style="display:inline-block"></span></div></div></div>
      </section>
      <aside class="queue" id="queue" aria-label="Sync queue"></aside>
    </div>
    <div class="mobile-bar" id="mobile-bar"></div>
    <div class="footer">PlexSyncer ${esc(a.version)}</div>`;
  renderQueue();
  renderMobileBar();
  if (!a.connected) {
    $('#list-wrap').innerHTML = `<div class="list"><div class="empty"><h3>Not connected to Plex</h3><p>Your queue is shown, but browsing needs a connection.</p></div></div>`;
    return;
  }
  try {
    if (!S.libs.length) {
      const r = await api('GET', `/api/libraries?slot=${encodeURIComponent(S.slot)}`);
      S.libs = r.libraries;
      S.playlistsCount = r.playlists;
    }
    const keys = S.libs.map((l) => l.key).concat(S.playlistsCount ? ['playlists'] : []);
    if (!keys.includes(S.activeLib)) S.activeLib = keys[0] || null;
    renderTabs();
    await renderList();
  } catch (e) {
    $('#list-wrap').innerHTML = `<div class="list"><div class="empty"><h3>Couldn't load libraries</h3><p>${esc(e.message)}</p></div></div>`;
  }
}

function renderTabs() {
  const tabs = S.libs.map((l) => ({ key: l.key, title: l.title }));
  if (S.playlistsCount) tabs.push({ key: 'playlists', title: 'Playlists' });
  $('#lib-tabs').innerHTML = tabs.map((t) => {
    const n = S.items[t.key] ? S.items[t.key].items.length : (t.key === 'playlists' ? S.playlistsCount : '');
    return `<button class="tab" role="tab" data-act="lib" data-key="${esc(t.key)}" aria-selected="${!S.search && t.key === S.activeLib}">${esc(t.title)}${n !== '' ? `<span class="n">${n}</span>` : ''}</button>`;
  }).join('');
}

// ── Filters ──────────────────────────────────────────────────────────────────
const FILTER_DEFAULTS = { genre: '', watched: 'any', rating: 0, decade: '', sort: 'title' };
const F = (key = S.activeLib) => (S.filters[key] = S.filters[key] || { ...FILTER_DEFAULTS });
const filtersActive = (f) => Object.keys(FILTER_DEFAULTS).some((k) => k !== 'sort' && String(f[k]) !== String(FILTER_DEFAULTS[k]));

// Which rating source most items use (IMDb, Rotten Tomatoes, TMDB) decides the label.
function ratingSource(items) {
  const n = {};
  for (const it of items) if (it.ratingSource) n[it.ratingSource] = (n[it.ratingSource] || 0) + 1;
  return Object.keys(n).sort((a, b) => n[b] - n[a])[0] || '';
}
const RATING_NAMES = { imdb: 'IMDb', rt: 'RT', tmdb: 'TMDB' };
const fmtRating = (r, src) => (src === 'rt' ? `${Math.round(r * 10)}%` : r.toFixed(1));

function renderFilters(shown) {
  const el = $('#filters');
  if (!el) return;
  const lib = S.items[S.activeLib];
  if (S.search.trim() || !lib) { el.innerHTML = ''; return; }
  const f = F();
  const type = lib.type;
  const sel = (name, label, opts) => {
    const val = String(f[name]);
    const on = val !== String(FILTER_DEFAULTS[name]);
    return `<label class="fsel ${on ? 'on' : ''}"><select data-filter="${name}" aria-label="${label}">${
      opts.map(([v, t]) => `<option value="${esc(v)}" ${String(v) === val ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select></label>`;
  };
  let html = '';
  if (type !== 'playlist') {
    const genres = S.genres[S.activeLib];
    html += sel('genre', 'Genre', [['', genres ? 'All genres' : 'Genres…'], ...(genres || []).map((g) => [g, g])]);
    html += sel('watched', 'Watched status', [['any', 'Any status'], ['unwatched', 'Unwatched'], ['progress', 'In progress'], ['watched', 'Watched']]);
    const src = ratingSource(lib.items);
    if (src || lib.items.some((it) => it.rating != null)) {
      const name = RATING_NAMES[src] || 'Rating';
      html += sel('rating', 'Minimum rating', [[0, 'Any rating'], ...[6, 7, 8, 9].map((r) => [r, `${name} ${src === 'rt' ? r * 10 + '%' : r}+`])]);
    }
    const decades = [...new Set(lib.items.filter((it) => it.year).map((it) => Math.floor(it.year / 10) * 10))].sort((a, b) => b - a);
    if (decades.length > 1) html += sel('decade', 'Decade', [['', 'Any year'], ...decades.map((d) => [d, `${d}s`])]);
  }
  html += sel('sort', 'Sort', [['title', 'Sort: Title'], ...(type !== 'playlist' ? [['year', 'Newest first'], ['rating', 'Highest rated'], ['added', 'Recently added']] : [])]);
  html += `<span class="fcount">${shown === lib.items.length ? plural(shown, 'title') : `${shown} of ${lib.items.length}`}</span>`;
  if (filtersActive(f)) html += '<button class="link-btn" data-act="clear-filters">Clear filters</button>';
  el.innerHTML = html;
}

async function ensureGenres(key) {
  if (S.genres[key] || S.items[key].type === 'playlist') return;
  try {
    S.genres[key] = (await api('GET', `/api/libraries/${encodeURIComponent(key)}/genres?slot=${encodeURIComponent(S.slot)}`)).genres;
  } catch (_) { S.genres[key] = []; }
  if (key === S.activeLib) renderFilters(S.lastShown);
}

async function setFilter(name, value) {
  const f = F();
  f[name] = name === 'rating' ? Number(value) : value;
  if (name === 'genre' && value) {
    const k = `${S.activeLib}|${value}`;
    if (!S.genreKeys[k]) {
      try {
        const r = await api('GET', `/api/libraries/${encodeURIComponent(S.activeLib)}/genres?slot=${encodeURIComponent(S.slot)}&genre=${encodeURIComponent(value)}`);
        S.genreKeys[k] = new Set(r.keys);
      } catch (e) { toast(e.message, true); f.genre = ''; }
    }
  }
  renderList();
}

async function ensureItems(key) {
  if (!S.items[key]) {
    S.items[key] = await api('GET', `/api/libraries/${encodeURIComponent(key)}/items?slot=${encodeURIComponent(S.slot)}`);
    renderQueue(); // queue shows years / item counts once the library is known
  }
  return S.items[key];
}

function isSelected(type, title) {
  if (type === 'show') return title in S.sel.shows;
  if (type === 'movie') return S.sel.movies.has(title);
  return S.sel.playlists.has(title);
}

function applyFilter(type, items) {
  const f = F();
  let out = items;
  if (type !== 'playlist') {
    const keys = f.genre && S.genreKeys[`${S.activeLib}|${f.genre}`];
    if (keys) out = out.filter((it) => keys.has(it.ratingKey));
    if (f.watched !== 'any') out = out.filter((it) => it.watched === f.watched);
    if (f.rating) out = out.filter((it) => it.rating != null && it.rating >= f.rating);
    if (f.decade) { const d = Number(f.decade); out = out.filter((it) => it.year >= d && it.year < d + 10); }
  }
  const by = {
    year: (a, b) => (b.year || 0) - (a.year || 0),
    rating: (a, b) => (b.rating ?? -1) - (a.rating ?? -1),
    added: (a, b) => (b.addedAt || 0) - (a.addedAt || 0),
  }[f.sort];
  return by ? [...out].sort(by) : out; // server already sorts by title
}

async function renderList() {
  const wrap = $('#list-wrap');
  if (!wrap) return;
  S.rows = [];
  const q = S.search.trim().toLowerCase();
  if (q) {
    const keys = S.libs.map((l) => l.key).concat(S.playlistsCount ? ['playlists'] : []);
    await Promise.all(keys.map(ensureItems));
    let groups = '';
    let total = 0;
    for (const key of keys) {
      const lib = S.items[key];
      const hits = lib.items.filter((it) => it.title.toLowerCase().includes(q));
      if (!hits.length) continue;
      total += hits.length;
      const name = key === 'playlists' ? 'Playlists' : S.libs.find((l) => l.key === key).title;
      groups += `<div class="group-head">${esc(name)} · ${hits.length}</div>` + hits.map((it) => rowHtml(lib.type, it)).join('');
    }
    renderTabs();
    renderFilters();
    wrap.classList.remove('has-rail');
    wrap.innerHTML = `<div class="list">${total ? groups : `<div class="empty"><h3>No matches</h3><p>Nothing in your libraries matches “${esc(S.search)}”.</p></div>`}</div>`;
    return;
  }
  if (!S.activeLib) {
    wrap.innerHTML = '<div class="list"><div class="empty"><h3>No libraries</h3><p>All libraries are hidden. Turn some on in Settings → Libraries.</p></div></div>';
    return;
  }
  const lib = await ensureItems(S.activeLib);
  renderTabs();
  ensureGenres(S.activeLib);
  const items = applyFilter(lib.type, lib.items);
  S.lastShown = items.length;
  renderFilters(items.length);
  const byTitle = F().sort === 'title';
  const cls = lib.type === 'show' ? 'shows' : lib.type === 'movie' ? 'movies' : 'playlists';
  const head = lib.type === 'show'
    ? '<div class="list-head"><span></span><span>Show</span><span>Sync mode</span></div>'
    : `<div class="list-head"><span></span><span>${lib.type === 'movie' ? 'Movie' : 'Playlist'}</span><span></span></div>`;
  let body = '';
  let lastLetter = '';
  const present = new Set();
  for (const it of items) {
    const L = letterOf(it.title);
    present.add(L);
    body += rowHtml(lib.type, it, byTitle && L !== lastLetter ? L : null);
    lastLetter = L;
  }
  if (!items.length) {
    body = filtersActive(F())
      ? '<div class="empty"><h3>No titles match these filters</h3><p><button class="btn sm" data-act="clear-filters">Clear filters</button></p></div>'
      : '<div class="empty"><h3>Nothing to show</h3></div>';
  }
  const rail = byTitle && lib.type !== 'playlist' && items.length > 12
    ? `<nav class="rail" aria-label="Jump to letter">${LETTERS.map((L) => `<button data-act="jump" data-l="${L}" class="${present.has(L) ? '' : 'none'}" aria-label="Jump to ${L === '#' ? 'numbers' : L}">${L}</button>`).join('')}</nav>`
    : '';
  wrap.classList.toggle('has-rail', !!rail);
  wrap.innerHTML = `<div class="list ${cls}">${head}${body}</div>${rail}`;
  updateRail();
}

function rowHtml(type, it, anchorLetter = null) {
  const i = S.rows.push({ type, title: it.title, item: it }) - 1;
  const on = isSelected(type, it.title);
  const year = it.year ? ` <span>${esc(it.year)}</span>` : '';
  let meta = '';
  const ratingTxt = it.rating != null ? `${RATING_NAMES[it.ratingSource] || '★'} ${fmtRating(it.rating, it.ratingSource)}` : '';
  if (type === 'show') {
    const parts = [];
    if (it.unwatched != null) parts.push(it.unwatched > 0 ? `${it.unwatched} unwatched` : 'Watched');
    if (it.seasons) parts.push(plural(it.seasons, 'season'));
    if (ratingTxt) parts.push(ratingTxt);
    meta = parts.join(' · ');
  } else if (type === 'movie') {
    meta = [ratingTxt, it.watched === 'watched' ? 'Watched' : it.watched === 'progress' ? 'In progress' : ''].filter(Boolean).join(' · ');
  } else if (type === 'playlist') {
    meta = plural(it.count, 'item');
  }
  let right = '';
  if (type === 'show' && on) {
    const cfg = S.sel.shows[it.title];
    const label = cfgToLabel(cfg);
    const seasons = cfg.mode === 'seasons'
      ? `<input class="input seasons" data-i="${i}" value="${esc([].concat(cfg.season || []).join(', '))}" placeholder="e.g. 1, 3" aria-label="Seasons for ${esc(it.title)}">` : '';
    right = `<span class="mode">
      <select class="input mode-select" data-i="${i}" aria-label="Sync mode for ${esc(it.title)}">${modes().map((m) => `<option ${m.label === label ? 'selected' : ''}>${esc(m.label)}</option>`).join('')}</select>${seasons}
      <button class="mode-btn" data-act="sheet" data-i="${i}">${esc(modeSummary(cfg))}</button></span>`;
  } else if (!on) {
    right = `<button class="btn sm ghost add-btn" data-act="add" data-i="${i}">+ Add to queue</button>`;
  } else {
    right = '<span class="muted add-btn" style="font-size:13px">In queue</span>';
  }
  return `<div class="row ${on ? 'on' : ''}" ${anchorLetter ? `data-letter="${anchorLetter}"` : ''}>
    <label class="main"><input type="checkbox" class="check" data-i="${i}" ${on ? 'checked' : ''}><span class="title"><b>${esc(it.title)}${year}</b>${meta ? `<small>${esc(meta)}</small>` : ''}</span></label>
    ${right}</div>`;
}

function toggleItem(i, on) {
  const { type, title } = S.rows[i];
  if (type === 'show') {
    if (on) S.sel.shows[title] = S.sel.shows[title] || { mode: 'next_unwatched', count: 1 };
    else delete S.sel.shows[title];
  } else {
    const set = type === 'movie' ? S.sel.movies : S.sel.playlists;
    on ? set.add(title) : set.delete(title);
  }
  setDirty();
  const box = document.querySelector(`.check[data-i="${i}"]`);
  const row = box && box.closest('.row');
  if (!row) { renderList(); return; }
  // Re-render just this row: with libraries of 1,000+ items a full redraw is slow on phones.
  const tmp = document.createElement('div');
  tmp.innerHTML = rowHtml(type, S.rows[i].item, row.dataset.letter || null);
  row.replaceWith(tmp.firstElementChild);
}

// ── Letter rail (desktop click, phone tap or drag) ──────────────────────────
const LETTERS = ['#', ...'ABCDEFGHIJKLMNOPQRSTUVWXYZ'];

function jumpTo(L, smooth) {
  const want = LETTERS.indexOf(L);
  // An empty letter jumps to the next letter that has titles (or the last one).
  const rows = [...document.querySelectorAll('.row[data-letter]')];
  const row = rows.find((r) => LETTERS.indexOf(r.dataset.letter) >= want) || rows[rows.length - 1];
  if (row) row.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' });
}

// Phone only: show the fixed rail once the list's top edge has scrolled up past the search box and tabs.
function updateRail() {
  const rail = $('.rail');
  const list = $('#list-wrap .list');
  if (!rail || !list) return;
  rail.classList.toggle('show', list.getBoundingClientRect().top < 12);
}
let railFrame = 0;
const queueRailUpdate = () => { if (!railFrame) railFrame = requestAnimationFrame(() => { railFrame = 0; updateRail(); }); };
window.addEventListener('scroll', queueRailUpdate, { passive: true });
window.addEventListener('resize', queueRailUpdate);

function railBubble(L) {
  let b = $('#rail-bubble');
  if (!b) { b = document.createElement('div'); b.id = 'rail-bubble'; b.setAttribute('aria-hidden', 'true'); document.body.appendChild(b); }
  clearTimeout(S.timers.bubble);
  if (L) { b.textContent = L; b.classList.add('on'); }
  else S.timers.bubble = setTimeout(() => b.classList.remove('on'), 350);
}

function railTouch(e) {
  const t = e.touches[0];
  if (!t) return;
  const el = document.elementFromPoint(t.clientX, t.clientY);
  const btn = el && el.closest('.rail button');
  if (!btn) return;
  e.preventDefault(); // scrub the rail instead of scrolling the page
  if (btn.dataset.l !== S.railLetter) {
    S.railLetter = btn.dataset.l;
    railBubble(S.railLetter);
    jumpTo(S.railLetter, false);
  }
}
document.addEventListener('touchstart', (e) => { if (e.target.closest('.rail')) { S.railLetter = null; railTouch(e); } }, { passive: false });
// touchmove keeps the touchstart element as its target, so this only fires for drags that began on the rail
document.addEventListener('touchmove', (e) => { if (e.target.closest('.rail')) railTouch(e); }, { passive: false });
document.addEventListener('touchend', () => { if (S.railLetter) { S.railLetter = null; railBubble(null); S.railTapped = Date.now(); } });

// ── Queue ────────────────────────────────────────────────────────────────────
function renderQueue() {
  const el = $('#queue');
  if (!el || !S.slot) return;
  const info = slotInfo() || {};
  const n = selCount();
  const mt = $('#mt-count'); if (mt) mt.textContent = n;
  S.qrows = [];
  const group = (name, type, entries) => {
    if (!entries.length) return '';
    return `<div class="q-group"><span>${name}</span><span>${entries.length}</span></div>` + entries.map(([title, sub, subAct]) => {
      const qi = S.qrows.push({ type, title }) - 1;
      return `<div class="q-item"><button class="t" data-act="q-open" data-qi="${qi}" title="${subAct ? 'Change sync mode' : 'Details'}"><span>${esc(title)}</span><small class="${subAct ? 'mode-link' : ''}">${esc(sub)}</small></button>
        <button class="icon-btn flat" data-act="remove" data-qi="${qi}" aria-label="Remove ${esc(title)} from queue">${icon('x')}</button></div>`;
    }).join('');
  };
  const sortT = (a, b) => sortKey(a).localeCompare(sortKey(b));
  const shows = Object.keys(S.sel.shows).sort(sortT).map((t) => [t, modeSummary(S.sel.shows[t]), true]);
  const movieYear = (t) => {
    for (const lib of Object.values(S.items)) {
      if (lib.type !== 'movie') continue;
      const m = lib.items.find((x) => x.title === t);
      if (m) return m.year ? String(m.year) : 'Movie';
    }
    return 'Movie';
  };
  const movies = [...S.sel.movies].sort(sortT).map((t) => [t, movieYear(t)]);
  const pls = [...S.sel.playlists].sort(sortT).map((t) => {
    const p = S.items.playlists && S.items.playlists.items.find((x) => x.title === t);
    return [t, p ? plural(p.count, 'item') : 'Playlist'];
  });

  const size = info.size_gb;
  const budget = info.budget_gb;
  let meter = '';
  if (budget) {
    const pct = Math.min(100, ((size || 0) / budget) * 100);
    meter = `<div><div class="meter"><span class="${(size || 0) > budget ? 'over' : ''}" style="width:${pct}%"></span></div>
      <div class="meter-label"><span><b>${fmtGB(size || 0)}</b> in sync folder</span><span>of ${fmtGB(budget)} budget</span></div></div>`;
  } else {
    meter = `<div class="meter-label" style="margin:0"><span>${size != null ? `<b>${fmtGB(size)}</b> in sync folder` : 'Not synced yet'}</span><button class="link-btn" data-act="settings" data-anchor="devices">Set a storage budget</button></div>`;
  }
  const last = info.last_sync ? `Last synced ${ago(info.last_sync.finished)}` : 'Never synced from here';

  // Order (desktop): title, storage, actions, then the full list. The list has no scroll
  // area of its own; it grows with the page, so redraws can't reset its scroll position.
  el.innerHTML = `<div class="q-head">
      <div class="q-title"><h2>${esc(S.slot)} queue</h2>${S.dirty ? '<span class="pill warn">Unsaved changes</span>' : info.max_quality ? `<button class="pill quality" data-act="settings" data-anchor="devices" title="Max quality for ${esc(S.slot)} — change in Settings">Max ${esc(presetLabel(info.max_quality))}</button>` : ''}</div>
      ${meter}
    </div>
    <div class="q-foot">
      ${syncButton(info, true)}
      ${pendingNote(info)}
      <div class="q-meta"><button class="link-btn" data-act="save" ${S.dirty ? '' : 'disabled'}>Save without syncing</button>${n ? `<button class="link-btn" data-act="clear">Clear queue</button>` : ''}<span>${esc(last)}</span></div>
      ${pendingCallout(info, false)}
    </div>
    <div class="q-body">${n ? group('Shows', 'show', shows) + group('Movies', 'movie', movies) + group('Playlists', 'playlist', pls)
      : '<div class="empty" style="padding:32px 8px"><h3>Queue is empty</h3><p>Tick shows, movies or playlists in the library to add them.</p></div>'}</div>`;
}

// Main action. While another run holds the lock (a UI job, cron, the webhook or an
// optimizer started elsewhere) a sync can't start, so the button saves now and
// queues the sync; the server starts it as soon as the lock is free.
const isBusy = () => !!(S.app.busy || S.app.running_job);
function syncButton(info, withIcon) {
  const ic = withIcon ? icon('sync') : '';
  if (!isBusy()) return `<button class="btn primary big" data-act="sync">${ic}Save &amp; sync</button>`;
  if (info.sync_pending && !S.dirty) return `<button class="btn big" disabled>${ic}Sync queued</button>`;
  return `<button class="btn primary big" data-act="sync-later">${ic}Save &amp; sync when free</button>`;
}
function pendingNote(info) {
  if (info.sync_pending) {
    return `<div class="q-meta"><span>Sync queued: it starts when the current run finishes.</span><button class="link-btn" data-act="cancel-sync-later">Cancel</button></div>`;
  }
  return isBusy() ? '<div class="q-meta"><span>Another run is in progress. Your changes save now and the sync waits for it.</span></div>' : '';
}

async function syncLater(slot = S.slot) {
  if (slot === S.slot && S.dirty && !(await save(true))) return;
  try {
    const r = await api('POST', `/api/slots/${encodeURIComponent(slot)}/sync-later`);
    toast(r.started ? `Saved. ${slot} is syncing now.` : `Saved. ${slot} will sync when the current run finishes.`);
  } catch (e) { toast(e.message, true); }
  await refreshState(true);
}

function renderMobileBar() {
  const el = $('#mobile-bar');
  if (!el) return;
  const info = slotInfo() || {};
  el.innerHTML = `
    ${pendingCallout(info, true)}
    <div class="q-meta">${S.dirty ? '<span style="color:#F5C26B">● Unsaved changes</span><button class="link-btn" data-act="save">Save only</button>' : '<span>All changes saved</span>'}<span>${info.last_sync ? 'Last synced ' + esc(ago(info.last_sync.finished)) : ''}</span></div>
    ${pendingNote(info)}
    ${syncButton(info, false)}`;
  // the phone letter rail stops just above this bar, whose height varies
  document.documentElement.style.setProperty('--bar-h', `${el.offsetHeight || 136}px`);
}

function removeFromQueue(qi) {
  const { type, title } = S.qrows[qi];
  if (type === 'show') delete S.sel.shows[title];
  else (type === 'movie' ? S.sel.movies : S.sel.playlists).delete(title);
  setDirty();
  renderList();
}

// ── Save / sync / optimize ───────────────────────────────────────────────────
async function save(quiet = false) {
  const bad = Object.entries(S.sel.shows).find(([, c]) => c.mode === 'seasons' && ![].concat(c.season || []).length);
  if (bad) {
    toast(`Pick at least one season for “${bad[0]}”, or choose another sync mode.`, true);
    return false;
  }
  try {
    const info = await api('PUT', `/api/slots/${encodeURIComponent(S.slot)}`, {
      selections: { movies: [...S.sel.movies], shows: S.sel.shows, playlists: [...S.sel.playlists] },
    });
    const idx = S.app.slots.findIndex((s) => s.name === S.slot);
    if (idx >= 0) S.app.slots[idx] = info;
    S.dirty = false;
    if (!quiet) toast(`Saved — ${plural(info.count, 'item')}`);
    const d = $('#devices'); if (d) d.outerHTML = devicesHtml();
    renderQueue();
    renderMobileBar();
    return true;
  } catch (e) {
    toast(e.message, true);
    return false;
  }
}

async function startJob(kind, slot = S.slot) {
  if (slot === S.slot && S.dirty && !(await save(true))) return;
  try {
    const job = await api('POST', '/api/jobs', { kind, slot });
    location.hash = `#/job/${job.id}`;
  } catch (e) {
    if (kind === 'sync' && /in progress/.test(e.message)) { await syncLater(slot); return; }
    toast(e.message, true);
  }
}

// ── Job view ─────────────────────────────────────────────────────────────────
const STEP_DEFS = [
  { t: 'Resolve selections', start: /./, end: /^Pruning/ },
  { t: 'Prune watched', start: /^Pruning/, end: /^Linking video files/ },
  { t: 'Link files', start: /^Linking video files/, end: /^Videos\s*:/ },
  { t: 'Write manifest', start: /^Videos\s*:/, end: /^Manifest written/ },
];

function stepsHtml(lines, done, summary) {
  const seen = (re) => lines.some((l) => re.test(l));
  const details = summary ? [
    summary.warnings.length ? plural(summary.warnings.length, 'warning') : 'OK',
    `${summary.pruned} removed`,
    `${summary.new} new${summary.subs_new ? `, ${summary.subs_new} subs` : ''}`,
    summary.manifest_items != null ? plural(summary.manifest_items, 'item') : '',
  ] : [];
  return `<ol class="steps" aria-label="Sync steps">${STEP_DEFS.map((s, i) => {
    const isDone = seen(s.end) || (done && seen(s.start));
    const active = !isDone && seen(s.start) && !done;
    return `<li class="${isDone ? 'done' : active ? 'active' : ''}"><span>${isDone ? '✓ ' : ''}${s.t}${details[i] ? ` <span class="muted">· ${esc(details[i])}</span>` : ''}</span></li>`;
  }).join('')}</ol>`;
}

const prettyPath = (p) => p.split('/').pop().replace(/\.[^.]+$/, '');

async function renderJob(id) {
  let job;
  try {
    job = await api('GET', `/api/jobs/${encodeURIComponent(id)}`);
  } catch (e) {
    $('#app').innerHTML = `${subbarHtml('Run')}<div class="page"><div class="card empty"><h3>This run isn't available</h3><p>${esc(e.message)}. The server may have restarted.</p><a class="btn" href="#/">Back to queue</a></div></div>`;
    return;
  }
  const lines = job.lines;
  // Full draw only on open and when the run finishes. While it runs, each poll
  // appends to the existing log box and updates a few text nodes. Replacing the
  // page every 0.7 s threw the reader back to the top of the log and, on phones,
  // killed any scroll gesture in progress.
  const fullDraw = () => {
    const logEl = $('#job-log');
    const keep = logEl ? { top: logEl.scrollTop, bottom: logAtBottom(logEl) } : null;
    const openState = $('#log-details') ? $('#log-details').open : !job.done;
    const pageY = window.scrollY;
    $('#app').innerHTML = jobHtml(job, lines);
    const d = $('#log-details'); if (d) d.open = job.done ? (job.rc !== 0 || openState && !job.summary) : true;
    const nl = $('#job-log');
    if (nl) nl.scrollTop = !keep || keep.bottom ? nl.scrollHeight : keep.top;
    if (keep) window.scrollTo(0, pageY);
  };
  const liveUpdate = (newLines) => {
    if (newLines.length) appendLog($('#job-log'), (lines.length > newLines.length ? '\n' : '') + newLines.join('\n'));
    const tpl = document.createElement('template');
    tpl.innerHTML = jobHtml(job, lines, false);
    // Text-only parts first (no spinner restart, no button re-creation)…
    for (const id of ['job-title', 'job-sub', 'log-count']) {
      const n = tpl.content.getElementById(id); const o = document.getElementById(id);
      if (n && o && o.textContent !== n.textContent) o.textContent = n.textContent;
    }
    // …then blocks that change rarely, only when they actually differ.
    for (const id of ['job-actions', 'job-steps', 'job-progress']) {
      const n = tpl.content.getElementById(id); const o = document.getElementById(id);
      if (n && o && o.innerHTML !== n.innerHTML) o.innerHTML = n.innerHTML;
    }
  };
  fullDraw();
  if (job.done) return;
  S.timers.poll = setInterval(async () => {
    try {
      const upd = await api('GET', `/api/jobs/${encodeURIComponent(id)}?since=${lines.length}`);
      lines.push(...upd.lines);
      Object.assign(job, upd, { lines });
      if (upd.done) {
        clearInterval(S.timers.poll);
        S.app = await api('GET', '/api/state');
        fullDraw();
      } else {
        liveUpdate(upd.lines);
      }
    } catch (_) { /* transient; keep polling */ }
  }, 700);
}

// ── Live log helpers ─────────────────────────────────────────────────────────
// Follow new output only when the reader is already at the bottom.
const logAtBottom = (el) => el.scrollHeight - el.scrollTop - el.clientHeight < 40;
function appendLog(el, text) {
  if (!el || !text) return;
  const follow = logAtBottom(el);
  el.appendChild(document.createTextNode(text));
  if (follow) el.scrollTop = el.scrollHeight;
}

function subbarHtml(crumb) {
  return `<header class="subbar"><a class="btn" href="#/">${icon('back')}Back to queue</a><span class="brand-name">PlexSyncer</span><span class="crumb">${esc(crumb)}</span></header>`;
}

function jobHtml(job, lines, withLog = true) {
  const slot = esc(job.slot);
  const running = !job.done;
  const ok = job.done && job.rc === 0;
  const isSync = job.kind === 'sync' || job.kind === 'optimize_sync';
  const kindName = { sync: 'Sync', optimize_scan: 'Codec check', optimize: 'Optimize', optimize_sync: 'Optimize & sync' }[job.kind];
  const s = job.summary;
  let title, sub, iconHtml;
  if (running) {
    title = { sync: `Syncing ${slot}…`, optimize_scan: `Checking ${slot} for files that may not play…`, optimize: `Optimizing ${slot}…`, optimize_sync: `Optimizing & syncing ${slot}…` }[job.kind];
    const p = job.kind.startsWith('optimize') && job.kind !== 'optimize_scan' ? progressFromLines(lines) : null;
    sub = p ? `File ${p.i} of ${p.n} · running for ${fmtElapsed(job.seconds)}`
      : `Running for ${fmtElapsed(job.seconds)} · ${plural(lines.length, 'line')} of output`;
    iconHtml = '<span class="hero-icon run"><span class="spinner"></span></span>';
  } else if (ok) {
    title = isSync ? `${slot} is up to date` : job.kind === 'optimize_scan' ? 'Codec check finished' : 'Optimization finished';
    sub = `Finished ${new Date((job.started + job.seconds) * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })} · took ${job.seconds} s`
      + (s && s.manifest_items != null ? ` · ${plural(s.manifest_items, 'item')} in the sync folder` : '');
    iconHtml = `<span class="hero-icon ok">${icon('check')}</span>`;
  } else {
    title = `${kindName} failed`;
    sub = `Exited with code ${job.rc} — see the log below`;
    iconHtml = `<span class="hero-icon bad">${icon('alert')}</span>`;
  }

  let actions = '';
  if (running && job.kind.startsWith('optimize') && job.kind !== 'optimize_scan') {
    actions = `<button class="btn" data-act="opt-cancel">${icon('stop')}Stop</button><a class="btn" href="#/">Back (keeps running)</a>`;
  } else if (!running && job.kind === 'optimize_scan') {
    const enabled = optimizeEnabled(job.slot);
    actions = `<a class="btn" href="#/">Cancel</a>
      <button class="btn" data-act="job" data-kind="optimize" data-slot="${slot}" ${enabled && ok ? '' : 'disabled'}>Optimize only</button>
      <button class="btn primary" data-act="job" data-kind="optimize_sync" data-slot="${slot}" ${enabled && ok ? '' : 'disabled'}>Optimize &amp; sync</button>`;
  } else if (!running) {
    actions = `${isSync ? `<button class="btn" data-act="job" data-kind="sync" data-slot="${slot}">Sync again</button>` : ''}<a class="btn primary" href="#/">Done</a>`;
  }

  let body = '';
  if (running && (job.kind === 'optimize' || job.kind === 'optimize_sync')) {
    const p = progressFromLines(lines);
    body += `<div id="job-progress">${p ? progressBar(p.i, p.n) : ''}</div>`;
  }
  if (isSync) body += `<div id="job-steps">${stepsHtml(lines, job.done, s)}</div>`;
  if (!running && job.kind === 'optimize_scan' && ok) body += estimateHtml(job.estimate);
  if (!running && job.kind === 'optimize_scan' && !optimizeEnabled(job.slot)) {
    body += `<div class="banner warn" style="margin:0">${icon('alert')}<div class="grow"><b>Optimization is turned off</b><div class="sub">The check below shows what would be converted. Turn on optimization in Settings to run it.</div></div><a class="btn sm" href="#/settings" data-anchor="optimization">Open settings</a></div>`;
  }
  if (s && job.done) {
    const gb = s.added_mb / 1024;
    body += `<div class="stats">
      <div class="stat"><span class="n accent">${s.new}</span><b>New videos</b><small>${gb ? fmtGB(gb) + ' linked' : 'Nothing new'}</small></div>
      <div class="stat"><span class="n">${s.existing}</span><b>Already there</b><small>Unchanged</small></div>
      <div class="stat"><span class="n">${s.pruned}</span><b>Removed</b><small>Watched or no longer queued</small></div>
      <div class="stat"><span class="n ${s.errors ? 'bad' : ''}">${s.errors}</span><b>Errors</b><small>${s.errors ? 'See the log' : 'All links created'}</small></div></div>`;
    if (s.quality_pending) {
      const preset = presetLabel((S.app.slots.find((x) => x.name === job.slot) || {}).max_quality);
      body += `<div class="banner warn" style="margin:0">${icon('bolt')}<div class="grow"><b>${plural(s.quality_pending, 'file')} sent at original quality</b><div class="sub">They're above this device's ${esc(preset || 'max quality')} limit. Optimize now, or leave them for the next scheduled run; smaller copies replace them on the next sync.</div></div><button class="btn warn" data-act="job" data-kind="optimize_scan" data-slot="${slot}">Check &amp; optimize</button></div>`;
    } else if (s.incompatible) {
      body += `<div class="banner warn" style="margin:0">${icon('bolt')}<div class="grow"><b>${plural(s.incompatible, 'file')} may not play on Android</b><div class="sub">Optimizing makes phone-friendly copies. Your originals stay untouched.</div></div><button class="btn warn" data-act="job" data-kind="optimize_scan" data-slot="${slot}">Optimize ${plural(s.incompatible, 'file')}</button></div>`;
    }
    const added = s.added.length
      ? s.added.map((a) => `<div class="card-row"><span><span class="plus">+</span> ${esc(prettyPath(a.path))}</span><span class="muted">${fmtGB(a.mb / 1024)}</span></div>`).join('')
      : '<div class="card-row"><span class="muted">Nothing new this time</span></div>';
    const warn = s.warnings.length
      ? s.warnings.map((w) => `<div class="card-row"><span>${esc(w)}</span></div>`).join('')
      : '<div class="card-row"><span class="muted">No warnings</span></div>';
    body += `<div class="two"><section class="card"><h2 class="card-h">Added · ${s.added.length}</h2>${added}</section>
      <section class="card"><h2 class="card-h">Warnings · ${s.warnings.length}</h2>${warn}</section></div>`;
  }
  body += `<details class="log ${running ? 'log-live' : ''}" id="log-details"><summary>Full log <span class="muted" id="log-count">· ${plural(lines.length, 'line')}</span></summary><pre class="log-text" id="job-log">${withLog ? esc(lines.join('\n')) : ''}</pre></details>`;
  if (ok && isSync) body += '<p class="muted" style="margin:0">Your device picks up these changes the next time Round Sync or Syncthing runs.</p>';

  return `${subbarHtml(`/ ${job.slot} / ${kindName}`)}<div class="page">
    <section class="hero"><div class="hero-l">${iconHtml}<div><h1 id="job-title">${title}</h1><p id="job-sub">${esc(sub)}</p></div></div><div class="actions" id="job-actions">${actions}</div></section>
    ${body}</div>`;
}

// Codec fixes need the global switch; a device with a max quality is opted in on its own.
function optimizeEnabled(slot) {
  const info = S.app.slots.find((x) => x.name === slot);
  return !!(S.app.config.transcode_incompatible || (info && info.max_quality));
}

// A long batch ties up the optimizer (and blocks other syncs) for hours, so say so.
const BIG_BATCH_SECS = 2 * 3600;      // estimated conversion time
const BIG_BATCH_VIDEO = 6 * 3600;     // hours of video, when there's no speed history yet
function estimateHtml(est) {
  if (!est || !est.files) return '';
  const work = est.work_secs;
  const big = work != null ? work > BIG_BATCH_SECS : est.video_secs > BIG_BATCH_VIDEO;
  const what = `${plural(est.files, 'file')} · ${fmtHours(est.video_secs)} of video`;
  const time = work != null ? `about ${fmtHours(work)} to convert` : 'no timing history yet, so this is a guess';
  if (!big) return `<p class="muted" style="margin:0">${what} · ${time}.</p>`;
  return `<div class="banner warn" style="margin:0">${icon('alert')}<div class="grow"><b>That's a big batch: ${what}</b><div class="sub">${work != null ? `Expect ${time}. ` : ''}Other syncs wait until it finishes, though you can stop it at any time and finished files are kept. You can also leave it for the next scheduled run. Until then the device gets the originals.</div></div><a class="btn sm" href="#/">Leave it for later</a></div>`;
}

// ── Optimize status (started elsewhere / after refresh) ──────────────────────
async function renderOptimizeStatus() {
  // Drawn once; each poll appends only new log text (?offset=) and swaps the
  // header only when the state changes, so you can scroll a long log freely.
  let offset = '';          // empty: first call returns the last 1,000 lines
  let shownState = null;
  let shownActions = null;
  const heroFor = (st) => {
    if (!st) return { key: 'none', html: `<span class="hero-icon ok">${icon('check')}</span><div><h1>No optimization running</h1><p>Nothing to show right now.</p></div>` };
    if (st.state === 'running') {
      return { key: 'running', html: `<span class="hero-icon run"><span class="spinner"></span></span><div><h1 id="opt-title">Optimizing ${esc(st.slot)}…</h1><p id="opt-sub"></p></div>` };
    }
    const label = st.state === 'interrupted' ? 'Optimization was interrupted' : st.cancelled ? 'Optimization canceled' : 'Optimization complete';
    return { key: `${st.state}|${st.cancelled}|${st.final_failed}`, html: `<span class="hero-icon ${st.state === 'interrupted' || st.final_failed ? 'bad' : 'ok'}">${icon(st.state === 'interrupted' ? 'alert' : 'check')}</span><div><h1>${label}</h1><p>${st.final_failed ? plural(st.final_failed, 'file') + ' failed — see log' : 'Finished files are kept.'}</p></div>` };
  };
  const actionsFor = (st) => {
    if (!st) return '<a class="btn primary" href="#/">Back to queue</a>';
    if (st.state === 'running') {
      return (st.cancel_requested ? '<span class="pill warn">Stopping after the current file…</span>' : `<button class="btn" data-act="opt-cancel">${icon('stop')}Stop</button>`)
        + '<a class="btn" href="#/">Back (keeps running)</a>';
    }
    return '<button class="btn" data-act="dismiss-opt">Dismiss</button><a class="btn primary" href="#/">Back to queue</a>';
  };
  $('#app').innerHTML = `${subbarHtml('/ Optimize')}<div class="page"><section class="hero"><div class="hero-l" id="opt-hero"></div><div class="actions" id="opt-actions"></div></section><div id="opt-progress"></div>
    <details class="log log-live" open><summary>Optimizer log</summary><pre class="log-text" id="job-log"></pre></details></div>`;
  const draw = async () => {
    let r;
    try { r = await api('GET', `/api/optimize/log?offset=${offset}`); } catch (e) { return; }
    if (!$('#opt-hero')) { clearInterval(S.timers.poll); return; }   // navigated away
    const st = r.status;
    const hero = heroFor(st);
    if (hero.key !== shownState) { $('#opt-hero').innerHTML = hero.html; shownState = hero.key; }
    const sub = $('#opt-sub');
    if (sub && st) {
      const pos = st.total ? `File ${st.current_index || 0} of ${st.total} · ` : '';
      const txt = `${pos}${st.current_item || ''} · ${st.transcoded || 0} done, ${st.failed || 0} failed`;
      if (sub.textContent !== txt) sub.textContent = txt;
    }
    const bar = st && st.state === 'running' && st.total ? progressBar(st.current_index || 1, st.total) : '';
    if ($('#opt-progress').innerHTML !== bar) $('#opt-progress').innerHTML = bar;
    const acts = actionsFor(st);
    if (acts !== shownActions) { $('#opt-actions').innerHTML = acts; shownActions = acts; }
    const logEl = $('#job-log');
    if (r.offset === undefined) {
      // Server from before ?offset= support (not restarted yet): it sends the last
      // 200 lines each time. Swap the text but keep the reader's place.
      const text = r.log || 'No log yet.';
      if (logEl.textContent !== text) {
        const follow = logAtBottom(logEl); const top = logEl.scrollTop;
        logEl.textContent = text;
        logEl.scrollTop = follow ? logEl.scrollHeight : top;
      }
      offset = '';
    } else if (r.reset) {
      logEl.textContent = r.text || 'No log yet.';
      logEl.scrollTop = logEl.scrollHeight;
    } else if (r.text) {
      if (logEl.textContent === 'No log yet.') logEl.textContent = '';
      appendLog(logEl, r.text);
    }
    if (r.offset !== undefined) offset = r.offset;
    if (!st || st.state !== 'running') clearInterval(S.timers.poll);
  };
  await draw();
  S.timers.poll = setInterval(draw, 3000);
}

// ── Settings ─────────────────────────────────────────────────────────────────
async function renderSettings() {
  document.title = 'Settings · PlexSyncer';
  const a = S.app;
  const c = a.config;
  let libs = [];
  try { libs = (await api('GET', '/api/libraries?all=1')).libraries; } catch (_) { /* not connected */ }
  const userOpts = (val) => ['', ...a.home_users].map((u) => `<option value="${esc(u)}" ${u === (val || '') ? 'selected' : ''}>${u ? esc(u) : 'Main account'}</option>`).join('');
  const qualityOpts = (val) => [{ key: '', label: 'Original' }, ...(a.quality_presets || [])].map((p) => `<option value="${esc(p.key)}" ${p.key === (val || '') ? 'selected' : ''}>${esc(p.label)}</option>`).join('');
  const devRows = a.slots.map((s) => `<div class="tbl-row">
      <b>${esc(s.name)}</b>
      <select class="input" data-slot-user="${esc(s.name)}" aria-label="Browse ${esc(s.name)} as">${userOpts(s.managed_user)}</select>
      <select class="input" data-slot-quality="${esc(s.name)}" aria-label="Max quality for ${esc(s.name)}">${qualityOpts(s.max_quality)}</select>
      <span class="inline" style="align-items:center"><input class="input" type="number" min="0" step="1" data-slot-budget="${esc(s.name)}" value="${s.budget_gb ?? ''}" placeholder="—" aria-label="Storage budget for ${esc(s.name)} in GB" style="height:40px"><span class="muted">GB</span></span>
      <span class="muted">${s.count ? plural(s.count, 'item') : 'Empty'}${s.size_gb != null ? ' · ' + fmtGB(s.size_gb) : ''}</span>
      <button class="icon-btn flat" data-act="delete-device" data-slot="${esc(s.name)}" aria-label="Delete ${esc(s.name)}">${icon('trash')}</button></div>`).join('');
  const libRows = libs.length
    ? libs.map((l) => `<label class="switch-row"><span>${esc(l.title)} <small style="display:inline">· ${l.type === 'show' ? 'TV' : 'Movies'}</small></span><span class="toggle"><input type="checkbox" data-lib="${esc(l.title)}" ${l.hidden ? '' : 'checked'}><span></span></span></label>`).join('')
    : '<p class="muted" style="margin:0">Connect to Plex to see your libraries.</p>';

  $('#app').innerHTML = `<header class="subbar"><a class="btn" href="#/">${icon('back')}Back</a><h1 style="font-size:22px">Settings</h1><span class="saved-flag" id="saved-flag">Changes save automatically</span></header>
  <div class="settings">
    <nav aria-label="Settings sections"><a href="#/settings" data-anchor="connection">Plex connection</a><a href="#/settings" data-anchor="devices">Devices</a><a href="#/settings" data-anchor="sync">Sync &amp; subtitles</a><a href="#/settings" data-anchor="optimization">Optimization</a><a href="#/settings" data-anchor="libraries">Libraries</a></nav>
    <main>
      <section class="section" id="connection">
        <div class="section-h"><h2>Plex connection</h2>${a.connected ? `<span class="pill ok"><span class="dot"></span> Connected to ${esc(a.server_name)}</span>` : `<span class="pill warn">Not connected${a.error ? ' — ' + esc(a.error) : ''}</span>`}</div>
        <div class="grid2">
          <label class="field"><span>Server address</span><input class="input" data-setting="host" value="${esc(c.host)}" autocomplete="off"></label>
          <div class="field"><label for="token">Plex token</label><span class="inline"><input class="input" id="token" type="password" placeholder="${c.has_token ? '•••••••••••• (saved)' : 'Paste your token'}" autocomplete="off"><button class="btn" data-act="save-token">${c.has_token ? 'Replace' : 'Save'}</button></span></div>
        </div>
        <label class="field" style="max-width:360px"><span>Browse as (default for all devices)</span><select class="input" data-setting="managed_user">${userOpts(c.managed_user)}</select></label>
        <p class="hint" style="margin:0">Find your token in Plex Web → Settings → Troubleshooting → Show secret token. <button class="link-btn" style="color:var(--accent);font-size:12px" data-act="test-conn">Test connection</button> <span id="test-result"></span></p>
      </section>

      <section class="section" id="devices">
        <div class="section-h"><h2>Devices</h2><button class="btn sm" data-act="add-device">+ Add device</button></div>
        ${a.slots.length ? `<div class="tbl"><div class="tbl-inner"><div class="tbl-row head"><span>Device</span><span>Browse as</span><span>Max quality</span><span>Budget</span><span>In folder</span><span></span></div>${devRows}</div></div>
        <p class="hint" style="margin:0">Max quality makes 8-bit H.264 copies of files above that bitrate, more than one step above that resolution (4K on a 720p setting), or that older tablets can't decode in hardware (10-bit, AV1, old codecs; 10-bit HDR keeps the original), to save space and battery. If any version Plex already has fits, including Plex's own optimized versions, the smallest is linked instead. Copies are never aimed above the source's bitrate, and a copy that wouldn't save space is skipped. Originals are untouched. The budget only drives the storage bar in the queue. Nothing is blocked if you go over it.</p>` : '<p class="muted" style="margin:0">No devices yet.</p>'}
      </section>

      <section class="section" id="sync">
        <h2>Sync &amp; subtitles</h2>
        <label class="field"><span>Sync folder</span><input class="input" data-setting="sync_root" value="${esc(c.sync_root)}" placeholder="/media/drive/PlexSyncer" autocomplete="off"><span class="hint" id="folder-hint"></span></label>
        <div class="field"><span>Subtitle languages</span>
          <div class="chips" style="align-items:center">${(c.subtitle_languages || []).map((l) => `<span class="tag">${esc(l)}<button data-act="rm-lang" data-lang="${esc(l)}" aria-label="Remove ${esc(l)}">×</button></span>`).join('')}
          <input class="input lang-add" id="lang-add" placeholder="+ Add (e.g. es)" aria-label="Add subtitle language"></div>
          <span class="hint">Two-letter language codes, or “all”.</span></div>
        <label class="switch-row"><span>Forced subtitles only<small>Only copy subtitles for foreign-language parts</small></span><span class="toggle"><input type="checkbox" data-setting="subtitle_forced_only" ${c.subtitle_forced_only ? 'checked' : ''}><span></span></span></label>
      </section>

      <section class="section" id="optimization">
        <h2>Optimization</h2>
        <label class="switch-row"><span>Make phone-friendly copies<small>Converts files with codecs Android can't play (uses plex_optimize.py and VAAPI). Devices with a max quality are always optimized, even when this is off.</small></span><span class="toggle"><input type="checkbox" data-setting="transcode_incompatible" ${c.transcode_incompatible ? 'checked' : ''}><span></span></span></label>
        <div class="grid2">
          <label class="field"><span>VAAPI device</span><input class="input" data-setting="transcode_device" value="${esc(c.transcode_device)}"></label>
          <label class="field"><span>Audio bitrate</span><input class="input" data-setting="transcode_audio_bitrate" value="${esc(c.transcode_audio_bitrate)}"></label>
          <label class="field"><span>Quality (0–51, lower is better)</span><input class="input" type="number" min="0" max="51" data-setting="transcode_quality" value="${esc(c.transcode_quality)}"></label>
        </div>
        <label class="field"><span>ffmpeg environment (advanced)</span><input class="input" data-setting="transcode_env" value="${esc(c.transcode_env || '')}" placeholder="e.g. LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu" autocomplete="off" spellcheck="false" style="font-family:var(--mono)"><span class="hint">Extra KEY=VALUE settings for PlexSyncer's ffmpeg only. Use this to point it at a working VAAPI driver without changing the system. Leave empty if hardware encoding already works.</span></label>
      </section>

      <section class="section" id="libraries">
        <h2>Libraries</h2>
        <p class="hint" style="margin:0">Hidden libraries don't appear in the browser or search. Syncing isn't affected.</p>
        ${libRows}
      </section>
      <p class="muted" style="font-size:12px;margin:0">PlexSyncer ${esc(a.version)}</p>
    </main>
  </div>`;
  checkFolder(c.sync_root);
}

async function saveSetting(patch, msg = 'Saved') {
  try {
    const cfg = await api('PUT', '/api/settings', patch);
    S.app.config = cfg;
    S.libs = []; S.items = {};
    const f = $('#saved-flag');
    if (f) { f.textContent = `✓ ${msg}`; f.classList.add('on'); clearTimeout(S.timers.flag); S.timers.flag = setTimeout(() => { f.textContent = 'Changes save automatically'; f.classList.remove('on'); }, 2000); }
    return cfg;
  } catch (e) {
    toast(e.message, true);
    return null;
  }
}

async function checkFolder(path) {
  const el = $('#folder-hint');
  if (!el) return;
  try {
    const r = await api('GET', `/api/settings/check-folder?path=${encodeURIComponent(path || '')}`);
    el.textContent = (r.ok ? '✓ ' : '') + r.message;
    el.className = 'hint ' + (r.ok ? 'ok' : 'bad');
  } catch (_) { el.textContent = ''; }
}

// ── Dialogs & sheet ──────────────────────────────────────────────────────────
function dialog({ title, body, confirm = 'OK', danger = false, input = null }) {
  return new Promise((resolve) => {
    const root = $('#sheet-root');
    root.innerHTML = `<div class="scrim center" id="scrim"><form class="dialog" role="dialog" aria-modal="true" aria-labelledby="dlg-t">
      <h2 id="dlg-t">${esc(title)}</h2>${body ? `<p class="muted" style="margin:0">${body}</p>` : ''}
      ${input ? `<label class="field"><span>${esc(input.label)}</span><input class="input" id="dlg-in" placeholder="${esc(input.placeholder || '')}" autocomplete="off"></label><span class="hint bad" id="dlg-err"></span>` : ''}
      <div class="actions" style="justify-content:flex-end"><button type="button" class="btn ghost" id="dlg-cancel">Cancel</button><button class="btn ${danger ? 'danger' : 'primary'}" style="${danger ? 'border-color:rgba(242,123,107,.5)' : ''}">${esc(confirm)}</button></div></form></div>`;
    const done = (v) => { root.innerHTML = ''; S.dialogDone = null; resolve(v); };
    S.dialogDone = done;
    const inp = $('#dlg-in');
    (inp || root.querySelector('button.btn:last-child')).focus();
    $('#dlg-cancel').onclick = () => done(null);
    $('#scrim').onclick = (e) => { if (e.target.id === 'scrim') done(null); };
    root.querySelector('form').onsubmit = async (e) => {
      e.preventDefault();
      if (input && input.validate) {
        const err = await input.validate(inp.value.trim());
        if (err) { $('#dlg-err').textContent = err; return; }
      }
      done(input ? inp.value.trim() : true);
    };
  });
}

function findItem(type, title) {
  for (const lib of Object.values(S.items)) {
    if (lib.type !== type) continue;
    const it = lib.items.find((x) => x.title === title);
    if (it) return it;
  }
  return null;
}

// Movies and playlists have no sync mode; same window style, with details and Remove.
function openItemSheet(type, title, item) {
  const facts = [];
  if (item) {
    if (item.year) facts.push(String(item.year));
    if (item.rating != null) facts.push(`${RATING_NAMES[item.ratingSource] || 'Rating'} ${fmtRating(item.rating, item.ratingSource)}`);
    if (item.contentRating) facts.push(item.contentRating);
    if (type === 'movie') facts.push({ watched: 'Watched', progress: 'In progress', unwatched: 'Unwatched' }[item.watched] || '');
    if (type === 'playlist') facts.push(plural(item.count, 'item'));
  }
  const root = $('#sheet-root');
  root.innerHTML = `<div class="scrim" id="scrim"><section class="sheet" role="dialog" aria-modal="true" aria-label="${esc(title)}">
    <span class="grab"></span>
    <div><h2>${esc(title)}</h2><p>${esc(facts.filter(Boolean).join(' · ') || (type === 'movie' ? 'Movie' : 'Playlist'))}</p></div>
    <p style="margin:0">${type === 'movie' ? 'The whole movie and its subtitles' : 'Every item in this playlist'} sync to ${esc(S.slot)}.</p>
    <div class="grid2" style="grid-template-columns:1fr 1fr"><button type="button" class="btn big danger" style="border:1px solid var(--line-2)" data-sheet="remove">Remove</button><button type="button" class="btn big primary" data-sheet="done">Done</button></div>
  </section></div>`;
  root.onclick = (e) => {
    const act = e.target.closest('[data-sheet]');
    if (e.target.id !== 'scrim' && !act) return;
    if (act && act.dataset.sheet === 'remove') {
      (type === 'movie' ? S.sel.movies : S.sel.playlists).delete(title);
      setDirty();
      renderList();
    }
    root.onclick = null;
    closeSheet();
  };
}

function closeSheet() { const r = $('#sheet-root'); if (r) r.innerHTML = ''; }

const NEXT_COUNTS = [1, 3, 5, 10, 15, 20];
const LATEST_COUNTS = [1, 3, 5];

function openModeSheet(title, item) {
  const current = S.sel.shows[title] || { mode: 'next_unwatched', count: 1 };
  const st = { mode: current.mode, count: current.count || 1, season: [].concat(current.season || []) };
  const draw = () => {
    const counts = st.mode === 'latest' ? LATEST_COUNTS : NEXT_COUNTS;
    if ((st.mode === 'latest' || st.mode === 'next_unwatched') && !counts.includes(st.count)) st.count = counts[0];
    const card = (mode, t, d) => `<button type="button" class="mode-card" role="radio" aria-checked="${st.mode === mode}" data-mode="${mode}"><b>${t}</b><small>${d}</small></button>`;
    const meta = item ? [item.year, item.unwatched != null ? `${item.unwatched} unwatched` : '', item.seasons ? plural(item.seasons, 'season') : ''].filter(Boolean).join(' · ') : '';
    let extra = '';
    if (st.mode === 'latest' || st.mode === 'next_unwatched') {
      extra = `<div class="switch-row"><span>How many episodes</span><span class="stepper"><button type="button" data-step="-1" aria-label="Fewer">−</button><output>${st.count}</output><button type="button" data-step="1" aria-label="More">+</button></span></div>`;
    } else if (st.mode === 'seasons') {
      extra = `<label class="field"><span>Seasons (comma separated)</span><input class="input" id="sheet-seasons" inputmode="numeric" value="${esc(st.season.join(', '))}" placeholder="e.g. 1, 3"></label>`;
    }
    $('#sheet-root').innerHTML = `<div class="scrim" id="scrim"><section class="sheet" role="dialog" aria-modal="true" aria-label="Sync mode for ${esc(title)}">
      <span class="grab"></span>
      <div><h2>${esc(title)}</h2>${meta ? `<p>${esc(meta)}</p>` : ''}</div>
      <div class="field"><span>What to keep on ${esc(S.slot)}</span><div class="modes" role="radiogroup">
        ${card('next_unwatched', 'Next unwatched', 'Rotates as you watch')}${card('latest', 'Latest', 'Newest episodes')}
        ${card('seasons', 'Seasons', 'Pick seasons')}${card('all', 'Everything', 'Every episode')}</div></div>
      ${extra}
      <div class="grid2" style="grid-template-columns:1fr 1fr"><button type="button" class="btn big danger" style="border:1px solid var(--line-2)" data-sheet="remove">Remove</button><button type="button" class="btn big primary" data-sheet="done">Done</button></div>
    </section></div>`;
  };
  draw();
  const root = $('#sheet-root');
  root.onclick = (e) => {
    if (e.target.id === 'scrim') { closeSheet(); return; }
    const m = e.target.closest('[data-mode]');
    if (m) { const si = $('#sheet-seasons'); if (si) st.season = parseSeasons(si.value); st.mode = m.dataset.mode; draw(); return; }
    const step = e.target.closest('[data-step]');
    if (step) {
      const counts = st.mode === 'latest' ? LATEST_COUNTS : NEXT_COUNTS;
      const i = Math.max(0, Math.min(counts.length - 1, counts.indexOf(st.count) + Number(step.dataset.step)));
      st.count = counts[i]; draw(); return;
    }
    const act = e.target.closest('[data-sheet]');
    if (!act) return;
    if (act.dataset.sheet === 'remove') delete S.sel.shows[title];
    else {
      const si = $('#sheet-seasons'); if (si) st.season = parseSeasons(si.value);
      if (st.mode === 'all') S.sel.shows[title] = { mode: 'all' };
      else if (st.mode === 'seasons') S.sel.shows[title] = st.season.length ? { mode: 'seasons', season: st.season } : { mode: 'seasons' };
      else S.sel.shows[title] = { mode: st.mode, count: st.count };
    }
    closeSheet();
    root.onclick = null;
    setDirty();
    renderList();
  };
}

// ── Events ───────────────────────────────────────────────────────────────────
async function addDevice() {
  const name = await dialog({
    title: 'Add a device', confirm: 'Add device',
    body: 'Each device gets its own folder inside the sync folder.',
    input: { label: 'Device name', placeholder: 'e.g. Pixel8', validate: (v) => (!/^[\w-]+$/.test(v) ? 'Use letters, numbers, hyphens and underscores only.' : null) },
  });
  if (!name) return;
  try {
    await api('POST', '/api/slots', { name });
    S.app = await api('GET', '/api/state');
    toast(`Added ${name}`);
    if (location.hash.startsWith('#/settings')) renderSettings();
    else { if (S.dirty) await save(true); await loadSlot(name); }
  } catch (e) { toast(e.message, true); }
}

document.addEventListener('click', async (e) => {
  const anchor = e.target.closest('[data-anchor]');
  if (anchor && location.hash.startsWith('#/settings') && anchor.tagName === 'A') {
    e.preventDefault();
    const t = document.getElementById(anchor.dataset.anchor);
    if (t) t.scrollIntoView({ behavior: 'smooth' });
    return;
  }
  const el = e.target.closest('[data-act]');
  if (!el) return;
  const act = el.dataset.act;
  const i = el.dataset.i !== undefined ? Number(el.dataset.i) : null;
  switch (act) {
    case 'slot': switchSlot(el.dataset.slot); break;
    case 'add-device': addDevice(); break;
    case 'settings':
      location.hash = '#/settings';
      if (el.dataset.anchor) setTimeout(() => { const t = document.getElementById(el.dataset.anchor); if (t) t.scrollIntoView(); }, 150);
      break;
    case 'reconnect':
      S.app = await api('GET', '/api/state?reconnect=1');
      S.libs = []; S.items = {};
      renderMain();
      if (!S.app.connected) toast('Still can\'t reach Plex', true);
      break;
    case 'lib': {
      S.activeLib = el.dataset.key; S.search = '';
      const si = $('#search'); if (si) si.value = '';
      renderList(); break;
    }
    case 'clear-filters': S.filters[S.activeLib] = { ...FILTER_DEFAULTS, sort: F().sort }; renderList(); break;
    case 'mtab': S.mtab = el.dataset.tab; renderMain(); break;
    case 'add': toggleItem(i, true); break;
    case 'jump':
      // touch already jumped on touchstart; ignore the synthetic click that follows
      if (!S.railTapped || Date.now() - S.railTapped > 600) jumpTo(el.dataset.l, false);
      break;
    case 'sheet': openModeSheet(S.rows[i].title, S.rows[i].item); break;
    case 'q-open': {
      const { type, title } = S.qrows[Number(el.dataset.qi)];
      let item = findItem(type, title);
      if (!item && S.app.connected) {
        // e.g. a show clicked while the Movies tab is open: load the libraries of that type first
        const keys = type === 'playlist' ? ['playlists'] : S.libs.filter((l) => l.type === type).map((l) => l.key);
        try { await Promise.all(keys.map(ensureItems)); } catch (_) { /* window still opens without details */ }
        item = findItem(type, title);
      }
      if (type === 'show') openModeSheet(title, item);
      else openItemSheet(type, title, item);
      break;
    }
    case 'remove': removeFromQueue(Number(el.dataset.qi)); break;
    case 'clear':
      if (await dialog({ title: `Clear ${S.slot}'s queue?`, body: 'Everything is removed from the queue. Nothing changes on disk until you save.', confirm: 'Clear queue', danger: true })) {
        S.sel = { movies: new Set(), shows: {}, playlists: new Set() };
        setDirty(); renderList();
      }
      break;
    case 'save': save(); break;
    case 'sync': startJob('sync'); break;
    case 'sync-later': syncLater(); break;
    case 'cancel-sync-later':
      try { await api('DELETE', `/api/slots/${encodeURIComponent(S.slot)}/sync-later`); toast('Queued sync canceled'); } catch (err) { toast(err.message, true); }
      await refreshState();
      break;
    case 'optimize': startJob('optimize_scan'); break;
    case 'job': startJob(el.dataset.kind, el.dataset.slot); break;
    case 'opt-cancel':
      try { await api('POST', '/api/optimize/cancel'); toast('Stopping after the current file…'); } catch (err) { toast(err.message, true); }
      break;
    case 'dismiss-opt':
      await api('POST', '/api/optimize/dismiss');
      S.app = await api('GET', '/api/state');
      if (location.hash.startsWith('#/optimize')) location.hash = '#/'; else { const b = $('#banners'); if (b) b.innerHTML = bannersHtml(); }
      break;
    case 'save-token': {
      const t = $('#token').value.trim();
      if (!t) { toast('Paste a token first', true); break; }
      if (await saveSetting({ token: t }, 'Token saved')) { S.app = await api('GET', '/api/state'); renderSettings(); }
      break;
    }
    case 'test-conn': {
      const out = $('#test-result');
      out.textContent = 'Testing…';
      const r = await api('POST', '/api/settings/test', { host: $('[data-setting="host"]').value, token: $('#token').value.trim() });
      out.innerHTML = r.ok ? `<span style="color:var(--ok-text)">✓ Connected to ${esc(r.server_name)}</span>` : `<span style="color:var(--danger-text)">✗ ${esc(r.error)}</span>`;
      break;
    }
    case 'rm-lang': {
      const langs = S.app.config.subtitle_languages.filter((l) => l !== el.dataset.lang);
      if (await saveSetting({ subtitle_languages: langs })) renderSettings();
      break;
    }
    case 'delete-device': {
      const name = el.dataset.slot;
      if (!(await dialog({ title: `Delete ${name}?`, body: 'This removes the device and its queue. Files already in its sync folder are left alone.', confirm: 'Delete device', danger: true }))) break;
      try {
        await api('DELETE', `/api/slots/${encodeURIComponent(name)}`);
        S.app = await api('GET', '/api/state');
        if (S.slot === name) { S.slot = null; const first = S.app.slots[0]; if (first) await loadSlot(first.name, false); }
        toast(`Deleted ${name}`);
        renderSettings();
      } catch (err) { toast(err.message, true); }
      break;
    }
    default: break;
  }
});

document.addEventListener('change', async (e) => {
  const t = e.target;
  if (t.matches('.check')) toggleItem(Number(t.dataset.i), t.checked);
  else if (t.dataset.filter) setFilter(t.dataset.filter, t.value);
  else if (t.id === 'device-select') switchSlot(t.value);
  else if (t.matches('.mode-select')) {
    const { title } = S.rows[Number(t.dataset.i)];
    const m = modes().find((x) => x.label === t.value);
    const prev = S.sel.shows[title] || {};
    S.sel.shows[title] = m.cfg.mode === 'seasons' ? { mode: 'seasons', season: [].concat(prev.season || []) } : { ...m.cfg };
    setDirty();
    renderList();
    if (m.cfg.mode === 'seasons') setTimeout(() => { const inp = document.querySelector(`.seasons[data-i="${t.dataset.i}"]`); if (inp) inp.focus(); }, 0);
  } else if (t.matches('.seasons')) {
    const { title } = S.rows[Number(t.dataset.i)];
    const s = parseSeasons(t.value);
    S.sel.shows[title] = s.length ? { mode: 'seasons', season: s } : { mode: 'seasons' };
    t.value = s.join(', ');
    setDirty();
  } else if (t.dataset.setting) {
    const key = t.dataset.setting;
    const val = t.type === 'checkbox' ? t.checked : t.value;
    await saveSetting({ [key]: val });
    if (key === 'sync_root') checkFolder(val);
    if (key === 'host' || key === 'managed_user') { S.app = await api('GET', '/api/state'); renderSettings(); }
  } else if (t.dataset.lib !== undefined) {
    const hidden = [...document.querySelectorAll('[data-lib]')].filter((x) => !x.checked).map((x) => x.dataset.lib);
    await saveSetting({ hidden_libraries: hidden });
  } else if (t.dataset.slotUser !== undefined || t.dataset.slotBudget !== undefined || t.dataset.slotQuality !== undefined) {
    const name = t.dataset.slotUser ?? t.dataset.slotBudget ?? t.dataset.slotQuality;
    const patch = t.dataset.slotUser !== undefined ? { managed_user: t.value }
      : t.dataset.slotQuality !== undefined ? { max_quality: t.value }
      : { budget_gb: t.value === '' ? null : Number(t.value) };
    try {
      await api('PATCH', `/api/slots/${encodeURIComponent(name)}`, patch);
      S.app = await api('GET', '/api/state');
      if (name === S.slot) { S.libs = []; S.items = {}; }
      const f = $('#saved-flag'); if (f) { f.textContent = '✓ Saved'; f.classList.add('on'); }
    } catch (err) { toast(err.message, true); }
  } else if (t.id === 'lang-add') {
    const v = t.value.trim().toLowerCase();
    if (v && !S.app.config.subtitle_languages.includes(v)) {
      if (await saveSetting({ subtitle_languages: [...S.app.config.subtitle_languages, v] })) renderSettings();
    }
  }
});

document.addEventListener('input', (e) => {
  if (e.target.id !== 'search') return;
  S.search = e.target.value;
  clearTimeout(S.timers.search);
  S.timers.search = setTimeout(renderList, 150);
});

document.addEventListener('keydown', (e) => {
  if (e.key === '/' && !e.target.closest('input, select, textarea')) {
    const s = $('#search');
    if (s) { e.preventDefault(); s.focus(); }
  } else if (e.key === 'Escape') {
    if (S.dialogDone) S.dialogDone(null); else closeSheet();
  }
});

boot();
