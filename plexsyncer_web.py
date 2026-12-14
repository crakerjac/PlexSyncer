"""
plexsyncer_web.py  —  PlexSyncer web UI (Flask + static frontend)

Replacement for the Streamlit UI (sync_ui.py). Same config files, same worker
and optimizer invocation, so cron, the webhook and existing slots keep working.

    pip install -r requirements.txt
    python3 plexsyncer_web.py              # http://0.0.0.0:8501
    python3 plexsyncer_web.py --port 8600  # custom port

The frontend lives in web/ (index.html, app.css, app.js) and talks to the JSON
API below.
"""

import argparse
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Optional

from flask import Flask, abort, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

from quality_presets import QUALITY_PRESETS, parse_ffmpeg_env

VERSION     = 'v2.2.0'
SCRIPT_DIR  = os.path.dirname(os.path.abspath(__file__))
CONFIGS_DIR = os.path.join(SCRIPT_DIR, 'configs')
STATE_DIR   = os.path.join(CONFIGS_DIR, '_state')   # UI-only state (last sync summaries)
PLEX_CONFIG = os.path.join(CONFIGS_DIR, 'plex.json')
WEB_DIR     = os.path.join(SCRIPT_DIR, 'web')
WORKER      = os.path.join(SCRIPT_DIR, 'plex_hardlink_sync.py')
OPTIMIZER   = os.path.join(SCRIPT_DIR, 'plex_optimize.py')
LOCK_FILE   = '/tmp/plexsyncer.lock'
LOG_FILE    = '/tmp/plexsyncer_optimize.log'
FLOCK_BIN   = shutil.which('flock')
SLOT_RE     = re.compile(r'^[\w\-]+$')
RESERVED    = ('plex', 'example')

# Order matters: the UI shows these in this order. Must stay in sync with the
# worker's understanding of mode configs (plex_hardlink_sync.py).
SYNC_MODES = [
    ("All episodes",       {"mode": "all"}),
    ("Latest episode",     {"mode": "latest", "count": 1}),
    ("3 latest episodes",  {"mode": "latest", "count": 3}),
    ("5 latest episodes",  {"mode": "latest", "count": 5}),
    ("Next unwatched",     {"mode": "next_unwatched", "count": 1}),
    ("Next 3 unwatched",   {"mode": "next_unwatched", "count": 3}),
    ("Next 5 unwatched",   {"mode": "next_unwatched", "count": 5}),
    ("Next 10 unwatched",  {"mode": "next_unwatched", "count": 10}),
    ("Next 15 unwatched",  {"mode": "next_unwatched", "count": 15}),
    ("Next 20 unwatched",  {"mode": "next_unwatched", "count": 20}),
    ("Season(s)",          {"mode": "seasons"}),
]

os.makedirs(CONFIGS_DIR, exist_ok=True)
app = Flask(__name__, static_folder=None)


# ══════════════════════════════════════════════════════════════════════════════
# CONFIG I/O  —  same formats as sync_ui.py
# ══════════════════════════════════════════════════════════════════════════════

PLEX_DEFAULTS = {
    'host':                    'http://localhost:32400',
    'token':                   '',
    'managed_user':            '',
    'sync_root':               '',
    'subtitle_languages':      ['en'],
    'subtitle_forced_only':    False,
    'hidden_libraries':        [],
    'transcode_incompatible':  False,
    'transcode_device':        '/dev/dri/renderD128',
    'transcode_quality':       23,
    'transcode_audio_bitrate': '256k',
    'transcode_env':           '',
}


def _write_json(path: str, data: dict) -> None:
    """Atomic write so a crash never leaves a half-written config."""
    tmp = f'{path}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def load_plex_config() -> dict:
    cfg = dict(PLEX_DEFAULTS)
    if os.path.exists(PLEX_CONFIG):
        with open(PLEX_CONFIG, encoding='utf-8') as f:
            cfg.update(json.load(f))
    return cfg


def save_plex_config(cfg: dict) -> None:
    _write_json(PLEX_CONFIG, cfg)


def list_slots() -> list:
    paths = glob.glob(os.path.join(CONFIGS_DIR, '*.json'))
    names = [os.path.splitext(os.path.basename(p))[0] for p in sorted(paths)]
    return [n for n in names if n not in RESERVED]


def _slot_path(slot: str) -> str:
    if not SLOT_RE.match(slot or '') or slot in RESERVED:
        abort(400, 'Invalid slot name')
    return os.path.join(CONFIGS_DIR, f'{slot}.json')


def load_slot_config(slot: str) -> dict:
    path = _slot_path(slot)
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            cfg = json.load(f)
    else:
        cfg = {'slot_name': slot}
    sel = cfg.setdefault('selections', {})
    sel.setdefault('playlists', [])
    sel.setdefault('movies', [])
    sel.setdefault('shows', {})
    return cfg


def save_slot_config(slot: str, cfg: dict) -> None:
    cfg['slot_name'] = slot
    _write_json(_slot_path(slot), cfg)


def _normalize_show_cfg(cfg) -> dict:
    """Accept legacy {'next': N} and return the modern shape."""
    if not isinstance(cfg, dict):
        return {'mode': 'next_unwatched', 'count': 1}
    if 'next' in cfg and 'mode' not in cfg:
        return {'mode': 'next_unwatched', 'count': cfg['next']}
    return cfg


def _valid_show_cfg(cfg: dict) -> dict:
    cfg = _normalize_show_cfg(cfg)
    mode = cfg.get('mode')
    if mode == 'seasons':
        seasons = cfg.get('season', [])
        if isinstance(seasons, int):
            seasons = [seasons]
        seasons = sorted({int(s) for s in seasons if str(s).isdigit()})
        return {'mode': 'seasons', 'season': seasons} if seasons else {'mode': 'seasons'}
    for _, c in SYNC_MODES:
        if c.get('mode') == mode and c.get('count') == cfg.get('count'):
            return dict(c)
    abort(400, f'Unknown sync mode: {cfg}')


# ══════════════════════════════════════════════════════════════════════════════
# PLEX CONNECTION + LIBRARY CACHE
# ══════════════════════════════════════════════════════════════════════════════

_plex_lock   = threading.RLock()
_plex_admin  = None          # PlexServer (admin token)
_plex_error  = ''            # last connection error, shown in UI
_browse      = {}            # username -> PlexServer
_cache       = {}            # key -> (timestamp, value)
CACHE_TTL    = 300


def _connect(host: str, token: str):
    from plexapi.server import PlexServer
    return PlexServer(host.strip(), token.strip(), timeout=15)


def get_admin(reconnect: bool = False):
    global _plex_admin, _plex_error
    with _plex_lock:
        if _plex_admin is not None and not reconnect:
            return _plex_admin
        cfg = load_plex_config()
        _browse.clear()
        _cache.clear()
        if not cfg.get('token'):
            _plex_admin, _plex_error = None, 'No Plex token configured'
            return None
        try:
            _plex_admin, _plex_error = _connect(cfg['host'], cfg['token']), ''
        except Exception as e:  # noqa: BLE001 — surface any connection error
            _plex_admin, _plex_error = None, str(e)
        return _plex_admin


def get_browse(slot: Optional[str]):
    """PlexServer for browsing as the slot's user (falls back to global, then admin)."""
    admin = get_admin()
    if admin is None:
        return None, ''
    user = ''
    if slot:
        user = load_slot_config(slot).get('managed_user', '').strip()
    user = user or load_plex_config().get('managed_user', '').strip()
    if not user:
        return admin, ''
    with _plex_lock:
        if user not in _browse:
            try:
                _browse[user] = admin.switchUser(user)
            except Exception:  # noqa: BLE001 — fall back to admin like sync_ui did
                _browse[user] = admin
        return _browse[user], user


def _cached(key: str, fn, refresh: bool = False):
    now = time.time()
    with _plex_lock:
        hit = _cache.get(key)
        if hit and not refresh and now - hit[0] < CACHE_TTL:
            return hit[1]
    value = fn()
    with _plex_lock:
        _cache[key] = (now, value)
    return value


def _sections(plex, user: str, refresh=False) -> list:
    return _cached(f'sections:{user}', lambda: [
        {'key': str(s.key), 'title': s.title, 'type': s.type}
        for s in plex.library.sections() if s.type in ('movie', 'show')
    ], refresh)


def _raw(item, name):
    """Read an attribute straight from the listing XML.

    plexapi re-fetches a partial object from the server when you getattr() an
    attribute that is missing, so on a 1,500-movie library a plain getattr on
    e.g. audienceRating could fire hundreds of extra requests.
    """
    data = getattr(item, '_data', None)
    if data is not None:
        return data.attrib.get(name)
    return getattr(item, name, None) if name in vars(item) else None


def _num(v, cast=float):
    try:
        return cast(v)
    except (TypeError, ValueError):
        return None


def _rating(item):
    """Best single 0-10 rating plus where it came from (imdb / rt / tmdb)."""
    for value_attr, image_attr in (('audienceRating', 'audienceRatingImage'), ('rating', 'ratingImage')):
        value = _num(_raw(item, value_attr))
        if value is None:
            continue
        image = (_raw(item, image_attr) or '').lower()
        source = ('imdb' if 'imdb' in image else 'rt' if 'rottentomatoes' in image
                  else 'tmdb' if 'themoviedb' in image else '')
        return round(value, 1), source
    return None, ''


def _item_dict(i, kind):
    rating, source = _rating(i)
    d = {'title': i.title, 'year': _num(_raw(i, 'year'), int), 'ratingKey': str(i.ratingKey),
         'rating': rating, 'ratingSource': source,
         'addedAt': _num(_raw(i, 'addedAt'), int), 'contentRating': _raw(i, 'contentRating') or ''}
    if kind == 'show':
        leaves = _num(_raw(i, 'leafCount'), int)
        viewed = _num(_raw(i, 'viewedLeafCount'), int) or 0
        d.update(unwatched=None if leaves is None else max(0, leaves - viewed),
                 seasons=_num(_raw(i, 'childCount'), int),
                 watched='watched' if leaves and viewed >= leaves else 'progress' if viewed else 'unwatched')
    else:
        views = _num(_raw(i, 'viewCount'), int) or 0
        offset = _num(_raw(i, 'viewOffset'), int) or 0
        d['watched'] = 'watched' if views else 'progress' if offset else 'unwatched'
    return d


def _section_items(plex, user: str, key: str, refresh=False) -> list:
    def load():
        section = plex.library.sectionByID(int(key))
        raw = section.searchShows() if section.type == 'show' else section.all()
        items = [_item_dict(i, section.type) for i in raw]
        return sorted(items, key=lambda x: _sort_title(x['title']))
    return _cached(f'items:{user}:{key}', load, refresh)


def _genres(plex, user: str, key: str) -> list:
    def load():
        section = plex.library.sectionByID(int(key))
        return sorted({c.title for c in section.listFilterChoices('genre')}, key=str.lower)
    return _cached(f'genres:{user}:{key}', load)


def _genre_keys(plex, user: str, key: str, genre: str) -> list:
    """ratingKeys in a genre. Uses Plex's own filter: listings can truncate genre tags."""
    def load():
        section = plex.library.sectionByID(int(key))
        return [str(i.ratingKey) for i in section.search(genre=genre)]
    return _cached(f'genre:{user}:{key}:{genre}', load)


def _playlists(plex, user: str, refresh=False) -> list:
    return _cached(f'playlists:{user}', lambda: sorted(
        [{'title': p.title, 'count': p.leafCount, 'ratingKey': str(p.ratingKey)}
         for p in plex.playlists(playlistType='video') if p.leafCount > 0],
        key=lambda x: x['title'].lower()), refresh)


def _sort_title(t: str) -> str:
    t = (t or '').lower()
    for art in ('the ', 'a ', 'an '):
        if t.startswith(art):
            return t[len(art):]
    return t


def _home_users() -> list:
    admin = get_admin()
    if admin is None:
        return []
    def load():
        try:
            return [u.title for u in admin.myPlexAccount().users() if u.home]
        except Exception:  # noqa: BLE001
            return []
    return _cached('home_users', load)


# ══════════════════════════════════════════════════════════════════════════════
# DISK, LOCK, OPTIMIZER STATUS
# ══════════════════════════════════════════════════════════════════════════════

_size_cache = {}


def slot_dir_size_gb(slot: str, refresh=False) -> Optional[float]:
    sync_root = load_plex_config().get('sync_root', '').strip()
    if not sync_root:
        return None
    slot_dir = os.path.join(sync_root, slot)
    hit = _size_cache.get(slot_dir)
    if hit and not refresh and time.time() - hit[0] < 60:
        return hit[1]
    if not os.path.isdir(slot_dir):
        return None
    total = 0
    for dirpath, _, files in os.walk(slot_dir):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    gb = total / 1024 ** 3
    _size_cache[slot_dir] = (time.time(), gb)
    return gb


def is_locked() -> bool:
    try:
        with open(LOCK_FILE, 'w') as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def _pid_is_optimizer(pid) -> bool:
    try:
        with open(f'/proc/{int(pid)}/cmdline', 'rb') as f:
            return b'plex_optimize' in f.read()
    except (OSError, ValueError, TypeError):
        return False


def _optimize_dir() -> Optional[str]:
    root = load_plex_config().get('sync_root', '').strip()
    return os.path.join(root, '_optimized') if root else None


def read_optimize_status() -> Optional[dict]:
    d = _optimize_dir()
    if not d:
        return None
    path = os.path.join(d, '.status.json')
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            status = json.load(f)
    except (OSError, ValueError):
        return None
    if status.get('state') == 'running' and not _pid_is_optimizer(status.get('pid')):
        status['state'] = 'interrupted'
    status['cancel_requested'] = os.path.exists(os.path.join(d, '.cancel'))
    return status


def tail_log(n=200) -> str:
    try:
        with open(LOG_FILE, encoding='utf-8', errors='replace') as f:
            return ''.join(deque(f, maxlen=n))
    except OSError:
        return ''


def read_log_since(offset, first_lines=1000, max_bytes=2_000_000) -> dict:
    """Incremental read of the optimizer log, for a live view that only appends.

    offset None (first call), or past the end (the log was truncated for a new
    run): return the last `first_lines` lines and reset=True. Otherwise return
    complete lines written since `offset`; a half-written last line waits for
    the next poll so a multi-byte character is never split.
    """
    try:
        size = os.path.getsize(LOG_FILE)
    except OSError:
        return {'text': '', 'offset': 0, 'reset': offset not in (None, 0)}
    if offset is None or offset > size:
        return {'text': tail_log(first_lines), 'offset': size, 'reset': True}
    with open(LOG_FILE, 'rb') as f:
        f.seek(offset)
        data = f.read(max_bytes)
    cut = data.rfind(b'\n')
    data = data[:cut + 1] if cut >= 0 else b''
    return {'text': data.decode('utf-8', errors='replace'), 'offset': offset + len(data), 'reset': False}


# ══════════════════════════════════════════════════════════════════════════════
# JOBS — sync / optimize run in background threads; the browser polls output
# ══════════════════════════════════════════════════════════════════════════════

_jobs      = {}
_jobs_lock = threading.Lock()

RE_VIDEOS   = re.compile(r'^Videos\s*:\s*(\d+) new, (\d+) existing, (\d+) errors')
RE_SUBS     = re.compile(r'^Subs\s*:\s*(\d+) new, (\d+) existing, (\d+) errors')
RE_PRUNED   = re.compile(r'\[removed (\d+)\]')
RE_ADDED    = re.compile(r'^\s+\+ (.+?) \(([\d.]+) MB\)\s*$')
RE_COMPAT   = re.compile(r'\[COMPAT\] (\d+) incompatible')
RE_MANIFEST = re.compile(r'^Manifest written: (\d+) item')
RE_QUALITY  = re.compile(r'\[QUALITY\] (\d+) file')
RE_ESTIMATE = re.compile(r'^\[ESTIMATE\] (.*)$')


def parse_sync_output(lines: list) -> dict:
    s = {'new': 0, 'existing': 0, 'errors': 0, 'subs_new': 0, 'pruned': 0,
         'manifest_items': None, 'incompatible': 0, 'quality_pending': 0,
         'added': [], 'added_mb': 0.0,
         'warnings': []}
    for line in lines:
        if m := RE_VIDEOS.match(line):
            s['new'], s['existing'], s['errors'] = map(int, m.groups())
        elif m := RE_SUBS.match(line):
            s['subs_new'] = int(m.group(1))
        elif m := RE_MANIFEST.match(line):
            s['manifest_items'] = int(m.group(1))
        elif m := RE_ADDED.match(line):
            s['added'].append({'path': m.group(1), 'mb': float(m.group(2))})
            s['added_mb'] += float(m.group(2))
        if m := RE_PRUNED.search(line):
            s['pruned'] = int(m.group(1))
        if m := RE_COMPAT.search(line):
            s['incompatible'] = int(m.group(1))
        if m := RE_QUALITY.search(line):
            s['quality_pending'] = int(m.group(1))
        if '[WARNING]' in line or '[ERROR]' in line:
            s['warnings'].append(line.strip())
    return s


def parse_estimate(lines: list) -> Optional[dict]:
    """The optimizer's dry-run '[ESTIMATE] files=3 video_secs=4000 work_secs=900'."""
    for line in reversed(lines):
        if m := RE_ESTIMATE.match(line.strip()):
            out = {}
            for part in m.group(1).split():
                k, _, v = part.partition('=')
                if v.isdigit():
                    out[k] = int(v)
            return out
    return None


def _state_path(slot: str) -> str:
    return os.path.join(STATE_DIR, f'{slot}.json')


def load_last_sync(slot: str) -> Optional[dict]:
    try:
        with open(_state_path(slot), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class Job:
    def __init__(self, kind: str, slot: str, cmd: list):
        self.id, self.kind, self.slot, self.cmd = uuid.uuid4().hex[:12], kind, slot, cmd
        self.lines, self.rc, self.proc = [], None, None
        self.started, self.finished = time.time(), None
        self.summary = None
        self.estimate = None

    @property
    def done(self) -> bool:
        return self.rc is not None

    def run(self) -> None:
        try:
            self.proc = subprocess.Popen(
                self.cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, cwd=SCRIPT_DIR)
            for raw in self.proc.stdout:
                self.lines.append(raw.rstrip('\n'))
            self.rc = self.proc.wait()
        except Exception as e:  # noqa: BLE001
            self.lines.append(f'[ERROR] {e}')
            self.rc = -1
        self.finished = time.time()
        _size_cache.clear()
        if self.kind == 'optimize_scan':
            self.estimate = parse_estimate(self.lines)
        if self.kind in ('sync', 'optimize_sync'):
            self.summary = parse_sync_output(self.lines)
            if self.rc == 0:
                os.makedirs(STATE_DIR, exist_ok=True)
                _write_json(_state_path(self.slot), {
                    'finished': datetime.now(timezone.utc).isoformat(),
                    'seconds': round(self.finished - self.started, 1),
                    **self.summary})

    def to_dict(self, since: int = 0) -> dict:
        return {'id': self.id, 'kind': self.kind, 'slot': self.slot,
                'done': self.done, 'rc': self.rc, 'started': self.started,
                'seconds': round((self.finished or time.time()) - self.started, 1),
                'total_lines': len(self.lines), 'lines': self.lines[since:],
                'summary': self.summary, 'estimate': self.estimate}


def _with_flock(cmd: list) -> list:
    return [FLOCK_BIN, '-n', LOCK_FILE, *cmd] if FLOCK_BIN else cmd


def start_job(kind: str, slot: str) -> Job:
    py = sys.executable
    if kind == 'sync':
        cmd = _with_flock([py, WORKER, '--slot', slot])
    elif kind == 'optimize_scan':
        cmd = [py, OPTIMIZER, '--slot', slot, '--dry-run']
    elif kind == 'optimize':
        cmd = _with_flock([py, OPTIMIZER, '--slot', slot])
    elif kind == 'optimize_sync':
        cmd = _with_flock([py, OPTIMIZER, '--slot', slot, '--sync'])
    else:
        abort(400, 'Unknown job kind')
    with _jobs_lock:
        running = [j for j in _jobs.values() if not j.done and j.kind != 'optimize_scan']
        if kind != 'optimize_scan' and (running or is_locked()):
            abort(409, 'A PlexSyncer run (cron, webhook or another tab) is already in '
                       'progress. Wait for it to finish.')
        job = Job(kind, slot, cmd)
        _jobs[job.id] = job
        # keep memory bounded
        for old in sorted(_jobs.values(), key=lambda j: j.started)[:-20]:
            if old.done:
                _jobs.pop(old.id, None)
    threading.Thread(target=job.run, daemon=True).start()
    return job


# ══════════════════════════════════════════════════════════════════════════════
# QUEUED SYNCS — "Save & sync when free"
# ══════════════════════════════════════════════════════════════════════════════
# While another run holds the lock (a UI job, cron, the webhook, or an optimizer
# started elsewhere) a device's sync can't start. Instead of making the user wait,
# the UI queues it here; a watcher thread starts it as soon as the lock is free.
# Kept on disk so a queued sync survives a service restart.

PENDING_FILE  = os.path.join(STATE_DIR, 'pending_syncs.json')
_pending      = []               # slot names, oldest first
_pending_lock = threading.Lock()
_watcher      = None
WATCH_SECS    = 10


def _load_pending() -> None:
    try:
        with open(PENDING_FILE, encoding='utf-8') as f:
            names = json.load(f)
    except (OSError, ValueError):
        names = []
    with _pending_lock:
        _pending[:] = [n for n in names if isinstance(n, str) and n in list_slots()]


def _save_pending() -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    _write_json(PENDING_FILE, list(_pending))


def is_busy() -> bool:
    """Something would block a sync from starting right now."""
    if any(not j.done and j.kind != 'optimize_scan' for j in _jobs.values()):
        return True
    st = read_optimize_status()
    return is_locked() or bool(st and st.get('state') == 'running')


def queue_sync(slot: str) -> None:
    with _pending_lock:
        if slot not in _pending:
            _pending.append(slot)
            _save_pending()
    _ensure_watcher()


def unqueue_sync(slot: str) -> None:
    with _pending_lock:
        if slot in _pending:
            _pending.remove(slot)
            _save_pending()


def run_pending_once() -> Optional[str]:
    """Start the oldest queued sync if nothing is running. Returns the slot started."""
    if is_busy():
        return None
    with _pending_lock:
        while _pending and _pending[0] not in list_slots():   # device deleted meanwhile
            _pending.pop(0)
        if not _pending:
            _save_pending()
            return None
        slot = _pending[0]
    try:
        start_job('sync', slot)
    except HTTPException:            # lost a race with cron/webhook: try next round
        return None
    with _pending_lock:
        if slot in _pending:
            _pending.remove(slot)
        _save_pending()
    return slot


def _watch_loop() -> None:
    while True:
        time.sleep(WATCH_SECS)
        try:
            run_pending_once()
        except Exception as e:  # noqa: BLE001 — never let the watcher die
            print(f'[WARNING] queued sync watcher: {e}', flush=True)


def _ensure_watcher() -> None:
    global _watcher
    if _watcher is None or not _watcher.is_alive():
        _watcher = threading.Thread(target=_watch_loop, daemon=True, name='pending-syncs')
        _watcher.start()


# ══════════════════════════════════════════════════════════════════════════════
# API
# ══════════════════════════════════════════════════════════════════════════════

@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(409)
def _err(e):
    return jsonify({'error': getattr(e, 'description', str(e))}), e.code


def _public_config(cfg: dict) -> dict:
    out = {k: v for k, v in cfg.items() if k != 'token'}
    out['has_token'] = bool(cfg.get('token'))
    return out


def _slot_summary(slot: str) -> dict:
    cfg = load_slot_config(slot)
    sel = cfg['selections']
    last = load_last_sync(slot)
    return {
        'name': slot,
        'managed_user': cfg.get('managed_user', ''),
        'budget_gb': cfg.get('storage_budget_gb'),
        'max_quality': cfg.get('max_quality') if cfg.get('max_quality') in QUALITY_PRESETS else '',
        'count': len(sel['movies']) + len(sel['shows']) + len(sel['playlists']),
        'size_gb': slot_dir_size_gb(slot),
        'last_sync': {k: last.get(k) for k in ('finished', 'incompatible', 'quality_pending',
                                               'manifest_items')}
                     if last else None,
        'sync_pending': slot in _pending,
    }


@app.get('/api/state')
def api_state():
    admin = get_admin(reconnect=request.args.get('reconnect') == '1')
    cfg = load_plex_config()
    running = next((j.to_dict(len(j.lines)) for j in _jobs.values() if not j.done), None)
    return jsonify({
        'busy': is_busy(),
        'version': VERSION,
        'connected': admin is not None,
        'server_name': getattr(admin, 'friendlyName', '') if admin else '',
        'error': _plex_error,
        'config': _public_config(cfg),
        'slots': [_slot_summary(s) for s in list_slots()],
        'home_users': _home_users(),
        'sync_modes': [{'label': l, 'cfg': c} for l, c in SYNC_MODES],
        'quality_presets': [{'key': k, 'label': p['label']} for k, p in QUALITY_PRESETS.items()],
        'optimize_status': read_optimize_status(),
        'running_job': running,
        'locked': is_locked(),
    })


@app.get('/api/libraries')
def api_libraries():
    slot = request.args.get('slot')
    refresh = request.args.get('refresh') == '1'
    plex, user = get_browse(slot)
    if plex is None:
        return jsonify({'libraries': [], 'playlists': 0})
    hidden = set(load_plex_config().get('hidden_libraries', []))
    secs = _sections(plex, user, refresh)
    if request.args.get('all') != '1':
        secs = [s for s in secs if s['title'] not in hidden]
    return jsonify({'libraries': [dict(s, hidden=s['title'] in hidden) for s in secs],
                    'playlists': len(_playlists(plex, user, refresh))})


@app.get('/api/libraries/<key>/items')
def api_items(key):
    plex, user = get_browse(request.args.get('slot'))
    if plex is None:
        abort(409, 'Not connected to Plex')
    if key == 'playlists':
        return jsonify({'type': 'playlist',
                        'items': _playlists(plex, user, request.args.get('refresh') == '1')})
    sec = next((s for s in _sections(plex, user) if s['key'] == key), None)
    if not sec:
        abort(404, 'Library not found')
    return jsonify({'type': sec['type'],
                    'items': _section_items(plex, user, key, request.args.get('refresh') == '1')})


@app.get('/api/libraries/<key>/genres')
def api_genres(key):
    plex, user = get_browse(request.args.get('slot'))
    if plex is None:
        abort(409, 'Not connected to Plex')
    if not any(sec['key'] == key for sec in _sections(plex, user)):
        abort(404, 'Library not found')
    genre = request.args.get('genre')
    if genre:
        return jsonify({'genre': genre, 'keys': _genre_keys(plex, user, key, genre)})
    return jsonify({'genres': _genres(plex, user, key)})


@app.get('/api/slots/<slot>')
def api_slot_get(slot):
    if slot not in list_slots():
        abort(404, 'Device not found')
    cfg = load_slot_config(slot)
    sel = cfg['selections']
    sel['shows'] = {t: _normalize_show_cfg(c) for t, c in sel['shows'].items()}
    return jsonify({**_slot_summary(slot), 'selections': sel, 'last_sync_full': load_last_sync(slot)})


@app.put('/api/slots/<slot>')
def api_slot_save(slot):
    if slot not in list_slots():
        abort(404, 'Device not found')
    if not load_plex_config().get('sync_root', '').strip():
        abort(400, 'Set the sync folder in Settings before saving.')
    body = request.get_json(force=True) or {}
    sel = body.get('selections', {})
    cfg = load_slot_config(slot)
    cfg['selections'] = {
        'movies':    sorted({str(t) for t in sel.get('movies', [])}),
        'shows':     {str(t): _valid_show_cfg(c) for t, c in (sel.get('shows') or {}).items()},
        'playlists': sorted({str(t) for t in sel.get('playlists', [])}),
    }
    save_slot_config(slot, cfg)
    return jsonify(_slot_summary(slot))


@app.post('/api/slots')
def api_slot_create():
    name = ((request.get_json(force=True) or {}).get('name') or '').strip()
    if not SLOT_RE.match(name) or name in RESERVED:
        abort(400, 'Device names may only use letters, numbers, hyphens and underscores.')
    if name in list_slots():
        abort(400, f'"{name}" already exists.')
    save_slot_config(name, {'selections': {'playlists': [], 'movies': [], 'shows': {}}})
    return jsonify(_slot_summary(name)), 201


@app.patch('/api/slots/<slot>')
def api_slot_meta(slot):
    if slot not in list_slots():
        abort(404, 'Device not found')
    body = request.get_json(force=True) or {}
    cfg = load_slot_config(slot)
    if 'managed_user' in body:
        cfg['managed_user'] = (body['managed_user'] or '').strip()
    if 'max_quality' in body:
        q = body['max_quality'] or ''
        if q and q not in QUALITY_PRESETS:
            abort(400, 'Unknown quality preset')
        if q:
            cfg['max_quality'] = q
        else:
            cfg.pop('max_quality', None)
    if 'budget_gb' in body:
        b = body['budget_gb']
        if b in (None, '', 0):
            cfg.pop('storage_budget_gb', None)
        else:
            try:
                cfg['storage_budget_gb'] = max(0.1, float(b))
            except (TypeError, ValueError):
                abort(400, 'Storage budget must be a number of GB')
    save_slot_config(slot, cfg)
    return jsonify(_slot_summary(slot))


@app.delete('/api/slots/<slot>')
def api_slot_delete(slot):
    if slot not in list_slots():
        abort(404, 'Device not found')
    os.remove(_slot_path(slot))
    unqueue_sync(slot)
    try:
        os.remove(_state_path(slot))
    except OSError:
        pass
    return jsonify({'ok': True})


SETTINGS_FIELDS = {
    'host': str, 'managed_user': str, 'sync_root': str,
    'subtitle_languages': list, 'subtitle_forced_only': bool,
    'hidden_libraries': list, 'transcode_incompatible': bool,
    'transcode_device': str, 'transcode_quality': int, 'transcode_audio_bitrate': str,
    'transcode_env': str,
}


@app.put('/api/settings')
def api_settings():
    body = request.get_json(force=True) or {}
    cfg = load_plex_config()
    reconnect = False
    for key, typ in SETTINGS_FIELDS.items():
        if key not in body:
            continue
        val = body[key]
        if typ is str:
            val = str(val or '').strip()
        elif typ is bool:
            val = bool(val)
        elif typ is int:
            try:
                val = int(val)
            except (TypeError, ValueError):
                abort(400, f'{key} must be a whole number')
            if key == 'transcode_quality' and not 0 <= val <= 51:
                abort(400, 'Quality must be between 0 and 51')
        elif typ is list:
            val = [str(v).strip() for v in (val or []) if str(v).strip()]
        if key == 'transcode_env':
            try:
                parse_ffmpeg_env(val)
            except ValueError as e:
                abort(400, f'ffmpeg environment: {e}')
        if key in ('host', 'managed_user') and cfg.get(key) != val:
            reconnect = True
        cfg[key] = val
    if not cfg['subtitle_languages']:
        cfg['subtitle_languages'] = ['en']
    if body.get('token'):
        cfg['token'] = str(body['token']).strip()
        reconnect = True
    save_plex_config(cfg)
    _size_cache.clear()
    if reconnect:
        get_admin(reconnect=True)
    return jsonify(_public_config(cfg))


@app.post('/api/settings/test')
def api_settings_test():
    body = request.get_json(force=True) or {}
    cfg = load_plex_config()
    try:
        srv = _connect(body.get('host') or cfg['host'], body.get('token') or cfg['token'])
        return jsonify({'ok': True, 'server_name': srv.friendlyName})
    except Exception as e:  # noqa: BLE001
        return jsonify({'ok': False, 'error': str(e)})


@app.get('/api/settings/check-folder')
def api_check_folder():
    path = (request.args.get('path') or '').strip()
    if not path:
        return jsonify({'ok': False, 'message': 'Not set'})
    if not os.path.isdir(path):
        return jsonify({'ok': False, 'message': 'Folder does not exist yet'})
    if not os.access(path, os.W_OK):
        return jsonify({'ok': False, 'message': 'Folder is not writable by PlexSyncer'})
    return jsonify({'ok': True, 'message': 'Folder exists and is writable. It must be '
                                           'on the same drive as your Plex media.'})


@app.post('/api/jobs')
def api_job_start():
    body = request.get_json(force=True) or {}
    slot = body.get('slot', '')
    if slot not in list_slots():
        abort(404, 'Device not found')
    return jsonify(start_job(body.get('kind', ''), slot).to_dict()), 201


@app.get('/api/jobs/<job_id>')
def api_job(job_id):
    job = _jobs.get(job_id)
    if not job:
        abort(404, 'Job not found')
    return jsonify(job.to_dict(int(request.args.get('since', 0))))


@app.post('/api/slots/<slot>/sync-later')
def api_sync_later(slot):
    if slot not in list_slots():
        abort(404, 'Device not found')
    queue_sync(slot)
    started = run_pending_once()      # free already? start now instead of in 10 s
    return jsonify({'queued': started != slot, 'started': started == slot})


@app.delete('/api/slots/<slot>/sync-later')
def api_sync_later_cancel(slot):
    unqueue_sync(slot)
    return jsonify({'queued': False})


@app.post('/api/optimize/cancel')
def api_optimize_cancel():
    d = _optimize_dir()
    if not d:
        abort(400, 'Sync folder not set')
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, '.cancel'), 'w').close()
    return jsonify({'ok': True})


@app.post('/api/optimize/dismiss')
def api_optimize_dismiss():
    d = _optimize_dir()
    status = read_optimize_status()
    if d and status and status.get('state') != 'running':
        try:
            os.remove(os.path.join(d, '.status.json'))
        except OSError:
            pass
    return jsonify({'ok': True})


@app.get('/api/optimize/log')
def api_optimize_log():
    # ?offset=N: only what was written since byte N (the live view appends it);
    # ?offset= (empty): start a live view with the last 1,000 lines.
    if 'offset' in request.args:
        raw = request.args.get('offset')
        offset = int(raw) if raw and raw.isdigit() else None
        return jsonify({'status': read_optimize_status(), **read_log_since(offset)})
    return jsonify({'status': read_optimize_status(), 'log': tail_log(200)})


# ── Static frontend ───────────────────────────────────────────────────────────

@app.get('/')
def index():
    return send_from_directory(WEB_DIR, 'index.html')


@app.get('/static/<path:name>')
def static_files(name):
    resp = send_from_directory(WEB_DIR, name)
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


def main():
    p = argparse.ArgumentParser(description='PlexSyncer web UI')
    p.add_argument('--host', default='0.0.0.0')
    p.add_argument('--port', type=int, default=8501)
    p.add_argument('--dev', action='store_true', help='Flask dev server with reload')
    args = p.parse_args()
    if args.dev:
        app.run(host=args.host, port=args.port, debug=True)
        return
    from waitress import serve
    _load_pending()
    if _pending:
        print(f'Queued syncs waiting for a free slot: {", ".join(_pending)}')
        _ensure_watcher()
    print(f'PlexSyncer {VERSION} — http://{args.host}:{args.port}')
    serve(app, host=args.host, port=args.port, threads=8)


if __name__ == '__main__':
    main()
