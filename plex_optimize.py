"""
plex_optimize.py

Pre-transcodes Plex content with incompatible codecs to H.264/AAC MP4 files
stored in a shared _optimized/ cache directory.  plex_hardlink_sync.py
automatically uses these optimized versions when linking files to sync slots.

── Usage ─────────────────────────────────────────────────────────────────────
    python3 plex_optimize.py --all-slots           # transcode all slots
    python3 plex_optimize.py --slot OnePlus13r     # single slot only
    python3 plex_optimize.py --all-slots --dry-run # report only, no transcode

── How it works ──────────────────────────────────────────────────────────────
    1. Reads your slot configs to determine which Plex items are in scope.
    2. Checks each item's video codec against a blocklist.
    3. For incompatible items, transcodes to H.264/AAC MP4 using:
         - VAAPI hardware encoding (Intel iGPU) — fast, low CPU
         - libx264 software fallback if VAAPI is unavailable
    4. Output files are cached in {sync_root}/_optimized/{name}_{ratingKey}.mp4.
       Already-cached files are skipped on subsequent runs.
    5. plex_hardlink_sync.py detects these files and uses them automatically.

── Per-device max quality ────────────────────────────────────────────────────
    A slot config may set "max_quality" to a preset key from quality_presets.py
    (e.g. "480p-1500"). For that slot, anything above the preset's resolution
    or bitrate — and any incompatible codec — is converted to the preset into
    {sync_root}/_optimized/{preset}/, shared by all slots on the same preset.
    Setting a preset opts that slot in even if "transcode_incompatible" is off.

── plex.json settings (all optional) ────────────────────────────────────────
    "transcode_incompatible": true          # master switch (default: false)
    "transcode_device":  "/dev/dri/renderD128"  # VAAPI device node
    "transcode_quality": 23                 # global_quality / CRF (0-51, lower=better)
    "transcode_audio_bitrate": "256k"       # AAC audio bitrate
    "transcode_env": ""                     # extra env for ffmpeg only, e.g.
                                            # "LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu"

── Requirements ──────────────────────────────────────────────────────────────
    ffmpeg (with h264_vaapi support)  — already present on MediaBox
    plexapi, requests                 — same as plex_hardlink_sync.py
"""

from __future__ import annotations

import os, re, json, glob, argparse, subprocess, shutil, sys, atexit, signal, time
from datetime import datetime, timezone
from typing import Optional

import plexapi, plexapi.exceptions, requests
from plexapi.server import PlexServer
from plexapi.video import Show

from quality_presets import (
    pick_best_media, slot_preset, preset_dir, find_cached, plan_preset,
    load_skips, add_skip, media_size, media_file, smallest_media, target_video_kbps,
    MIN_SAVING, load_hdr, save_hdr, is_high_bit_depth, HW_FRIENDLY_CODECS,
    media_height, media_width, video_kbps, parse_ffmpeg_env, QUALITY_PRESETS,
)

# ── Constants ─────────────────────────────────────────────────────────────────

CONFIGS_DIR  = os.path.join(os.path.dirname(__file__), 'configs')
PLEX_CONFIG  = os.path.join(CONFIGS_DIR, 'plex.json')
OPTIMIZED_DIR_NAME = '_optimized'
LOCK_FILE          = '/tmp/plexsyncer.lock'
SYNC_WORKER        = os.path.join(os.path.dirname(__file__), 'plex_hardlink_sync.py')
LOG_FILE           = '/tmp/plexsyncer_optimize.log'

# Video codecs that Android cannot direct-play reliably.
# H.264 (h264/avc), HEVC (hevc/h265), VP8, VP9, AV1 are generally fine.
# Everything else is suspect.
INCOMPATIBLE_VIDEO_CODECS = {
    'mpeg4',       # MPEG-4 Part 2 — your exact case
    'msmpeg4v3',   # Microsoft MPEG-4 v3 (old DivX/XviD)
    'msmpeg4v2',
    'msmpeg4v1',
    'mpeg2video',  # MPEG-2 (DVD)
    'mpeg1video',
    'wmv3',        # Windows Media Video 9
    'wmv2',
    'wmv1',
    'vc1',         # Windows Media Video VC-1
    'theora',      # Ogg Theora
    'rv40',        # RealVideo 4
    'rv30',
    'flv1',        # Sorenson Spark (old Flash)
    'vp6f',        # Flash VP6
    'indeo5',      # Intel Indeo
    'cinepak',
    'mjpeg',       # Motion JPEG (large files, poor seeking)
    'prores',      # Apple ProRes
    'dnxhd',       # Avid DNxHD
    'huffyuv',
}


# ══════════════════════════════════════════════════════════════════════════════
# LOCK
# ══════════════════════════════════════════════════════════════════════════════

def acquire_lock() -> Optional[int]:
    """Try to acquire the PlexSyncer flock. Returns fd on success, None if busy."""
    try:
        import fcntl
        fd = open(LOCK_FILE, 'w')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except (IOError, OSError):
        return None


def is_locked() -> bool:
    """Return True if another process holds the PlexSyncer lock."""
    try:
        import fcntl
        fd = open(LOCK_FILE, 'w')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        fd.close()
        return False
    except (IOError, OSError):
        return True


# ══════════════════════════════════════════════════════════════════════════════
# STATUS FILE
# ══════════════════════════════════════════════════════════════════════════════

_status_path: Optional[str] = None  # set in main() once we know sync_root


def _status_file(sync_root: str) -> str:
    return os.path.join(sync_root, OPTIMIZED_DIR_NAME, '.status.json')


def write_status(sync_root: str, **kwargs) -> None:
    """Write/update the status file. All kwargs are merged into the JSON."""
    path = _status_file(sync_root)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        existing = {}
        if os.path.exists(path):
            with open(path) as f:
                existing = json.load(f)
        existing.update(kwargs)
        with open(path, 'w') as f:
            json.dump(existing, f, indent=2)
    except Exception:
        pass  # status file is best-effort


def clear_status(sync_root: str) -> None:
    try:
        path = _status_file(sync_root)
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def read_status(sync_root: str) -> Optional[dict]:
    path = _status_file(sync_root)
    try:
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f)
    except Exception:
        pass
    return None


class Tee:
    """Write to both stdout and a log file simultaneously.

    If stdout goes away (e.g. the UI that launched us stopped reading the
    pipe), keep logging to the file instead of crashing mid-transcode."""
    def __init__(self, log_path: str):
        self._log = open(log_path, 'w', encoding='utf-8', buffering=1)
        self._stdout = sys.stdout

    def write(self, data):
        if self._stdout is not None:
            try:
                self._stdout.write(data)
            except (BrokenPipeError, OSError, ValueError):
                self._stdout = None
        self._log.write(data)

    def flush(self):
        if self._stdout is not None:
            try:
                self._stdout.flush()
            except (BrokenPipeError, OSError, ValueError):
                self._stdout = None
        self._log.flush()

    def close(self):
        self._log.close()


# ══════════════════════════════════════════════════════════════════════════════
# CONFIG
# ══════════════════════════════════════════════════════════════════════════════

def _load_global_plex_cfg() -> dict:
    if os.path.exists(PLEX_CONFIG):
        with open(PLEX_CONFIG, encoding='utf-8') as f:
            return json.load(f)
    return {}


def load_plex_credentials(slot_config: dict) -> tuple[str, str]:
    if 'plex' in slot_config:
        return slot_config['plex']['host'], slot_config['plex']['token']
    if os.path.exists(PLEX_CONFIG):
        with open(PLEX_CONFIG, encoding='utf-8') as f:
            cfg = json.load(f)
        return cfg['host'], cfg['token']
    raise RuntimeError('No Plex credentials found.')


def connect(host: str, token: str) -> PlexServer:
    print('Connecting to Plex...', end='', flush=True)
    try:
        plex = PlexServer(host, token)
    except plexapi.exceptions.Unauthorized:
        print(' [FAILED -- bad token]')
        raise
    except requests.exceptions.ConnectionError:
        print(' [FAILED -- could not reach server]')
        raise
    print(f' [DONE -- {plex.friendlyName}]')
    return plex


def load_slot_config(slot_name: str) -> Optional[dict]:
    path = os.path.join(CONFIGS_DIR, f'{slot_name}.json')
    if not os.path.exists(path):
        print(f'[ERROR] Config not found: {path}')
        return None
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def get_all_slot_names() -> list:
    paths = glob.glob(os.path.join(CONFIGS_DIR, '*.json'))
    names = [os.path.splitext(os.path.basename(p))[0] for p in sorted(paths)]
    return [n for n in names if n not in ('example', 'plex')]


# ══════════════════════════════════════════════════════════════════════════════
# PLEX ITEM COLLECTION
# ══════════════════════════════════════════════════════════════════════════════

def _find_show(plex: PlexServer, title: str) -> Optional[Show]:
    results = plex.library.search(title=title, libtype='show')
    exact   = [r for r in results if r.title.lower() == title.lower()]
    cands   = exact or results
    if not cands:
        print(f'    [WARNING] Show not found: "{title}"')
        return None
    return cands[0]


def collect_items_for_slot(plex: PlexServer, config: dict) -> dict:
    """
    Collect all items for a slot config.
    Returns {ratingKey: (item, source_path, video_codec, media)} for every
    item in the slot; callers decide which ones need converting.
    """
    selections = config.get('selections', {})
    all_items  = {}

    def merge(d: dict) -> None:
        for k, v in d.items():
            if k not in all_items:
                all_items[k] = v

    # Playlists
    for name in selections.get('playlists', []):
        try:
            pl = plex.playlist(name)
            for item in pl.items():
                media = pick_best_media(item)
                if media and media.parts:
                    all_items[str(item.ratingKey)] = (
                        item, media.parts[0].file,
                        getattr(media, 'videoCodec', None), media,
                    )
        except Exception:
            pass

    # Movies
    for title in selections.get('movies', []):
        try:
            results = plex.library.search(title=title, libtype='movie')
            exact   = [r for r in results if r.title.lower() == title.lower()]
            item    = (exact or results)[0] if (exact or results) else None
            if item:
                media = pick_best_media(item)
                if media and media.parts:
                    all_items[str(item.ratingKey)] = (
                        item, media.parts[0].file,
                        getattr(media, 'videoCodec', None), media,
                    )
        except Exception:
            pass

    # Shows
    for show_title, mode_cfg in selections.get('shows', {}).items():
        if isinstance(mode_cfg, int):
            mode_cfg = {'mode': 'next_unwatched', 'count': mode_cfg}
        if 'next' in mode_cfg and 'mode' not in mode_cfg:
            mode_cfg = {'mode': 'next_unwatched', 'count': mode_cfg['next']}

        mode  = mode_cfg.get('mode', 'next_unwatched')
        count = mode_cfg.get('count', 1)
        _sf        = mode_cfg.get('season')
        season_set = ({_sf} if isinstance(_sf, int) else set(_sf)) if _sf else set()

        show = _find_show(plex, show_title)
        if show is None:
            continue

        if mode == 'seasons':
            if not season_set:
                continue
            episodes = [ep for ep in show.episodes() if ep.parentIndex in season_set]
        elif mode == 'all':
            episodes = show.episodes()
        elif mode == 'latest':
            all_eps  = show.episodes()
            episodes = all_eps[-count:] if len(all_eps) >= count else all_eps
        else:
            episodes = show.unwatched()[:count]

        for ep in episodes:
            media = pick_best_media(ep)
            if media and media.parts:
                all_items[str(ep.ratingKey)] = (
                    ep, media.parts[0].file,
                    getattr(media, 'videoCodec', None), media,
                )

    return all_items


# ══════════════════════════════════════════════════════════════════════════════
# FFMPEG TRANSCODE
# ══════════════════════════════════════════════════════════════════════════════

_FFMPEG_ENV: Optional[dict] = None   # os.environ + "transcode_env"; None = inherit


def set_ffmpeg_env(spec: Optional[str]) -> None:
    """Apply the "transcode_env" setting to every ffmpeg this process starts.
    Lets one host point ffmpeg at a working VAAPI driver without changing the
    system (e.g. a stale /usr/local/lib/libigdgmm.so.12 that stops iHD loading)."""
    global _FFMPEG_ENV
    extra = parse_ffmpeg_env(spec)
    _FFMPEG_ENV = {**os.environ, **extra} if extra else None
    if extra:
        print('ffmpeg environment: ' + ' '.join(f'{k}={v}' for k, v in extra.items()))


def _vaapi_available(device: str) -> bool:
    """Quick check: does the VAAPI device node exist and is ffmpeg built with h264_vaapi?"""
    if not os.path.exists(device):
        return False
    result = subprocess.run(
        ['ffmpeg', '-hide_banner', '-encoders'],
        capture_output=True, text=True, env=_FFMPEG_ENV
    )
    return 'h264_vaapi' in result.stdout


def _opt_filename(item, rk: str) -> str:
    """Build a human-readable filename: 'Show S01E02_293000.mp4'"""
    show   = getattr(item, 'grandparentTitle', None)
    season = getattr(item, 'parentIndex', None)
    ep     = getattr(item, 'index', None)
    title  = getattr(item, 'title', '')
    import re
    def clean(s): return re.sub(r'[<>:"/\\|?*]', '', s).strip()
    if show and season is not None and ep is not None:
        name = f'{clean(show)} S{season:02d}E{ep:02d}'
    elif show:
        name = f'{clean(show)} {clean(title)}'
    else:
        name = clean(title) or rk
    return f'{name}_{rk}.mp4'


def _rk_from_opt_filename(filename: str) -> Optional[str]:
    """Extract ratingKey from filename like 'Show S01E02_293000.mp4'"""
    stem = os.path.splitext(filename)[0]
    parts = stem.rsplit('_', 1)
    if len(parts) == 2 and parts[1].isdigit():
        return parts[1]
    return None


_CANCEL_PATH: Optional[str] = None  # set in main() for real (non-dry) runs
_FFMPEG_PROC = None                 # live ffmpeg Popen, if any
_FFMPEG_DST: Optional[str] = None   # its output (.part) path


def _kill_ffmpeg():
    """Stop any running ffmpeg and remove its partial output.
    Registered with atexit so an optimizer crash or SIGTERM never leaves an
    orphaned ffmpeg encoding in the background."""
    proc = _FFMPEG_PROC
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        except Exception:
            pass
    if _FFMPEG_DST and os.path.exists(_FFMPEG_DST) and (proc is None or proc.poll() is not None):
        try:
            os.remove(_FFMPEG_DST)
        except OSError:
            pass


atexit.register(_kill_ffmpeg)


_CANCELLED = False  # latched once a cancel is seen; the sentinel file is only
                    # removed at the very end of the run so every slot sees it


def _cancel_requested() -> bool:
    return bool(_CANCEL_PATH) and os.path.exists(_CANCEL_PATH)


def _check_cancel() -> bool:
    """Latch and return whether the user asked us to stop."""
    global _CANCELLED
    if _cancel_requested():
        _CANCELLED = True
    return _CANCELLED


FFMPEG_ERROR_LOG = '/tmp/plexsyncer_ffmpeg_error.log'

# Noise that shows up on every run on some systems and isn't the failure:
# libva tries the iHD driver first and falls back to i965 when it won't load.
_FFMPEG_NOISE = re.compile(r'iHD_drv_video|^\s*lib(av|sw|post)\w+\s+\d')
_FFMPEG_ERR   = re.compile(r'error|failed|invalid|cannot|unable|not supported|no such', re.I)


def _report_ffmpeg_failure(cmd: list, rc: int, output: str) -> None:
    """Print the lines that explain an ffmpeg failure, and keep the full
    output (with the command) in FFMPEG_ERROR_LOG for anything deeper."""
    lines = [l for l in output.splitlines() if l.strip() and not _FFMPEG_NOISE.search(l)]
    errors, seen = [], set()
    for l in lines:
        if _FFMPEG_ERR.search(l) and l not in seen and not l.lstrip().startswith('frame='):
            seen.add(l)
            errors.append(l)
    print(f'    ffmpeg exited with code {rc}:')
    for l in (errors[:8] or lines[-5:]):
        print(f'      {l.strip()}')
    if len(errors) > 8:
        print(f'      … {len(errors) - 8} more')
    try:
        with open(FFMPEG_ERROR_LOG, 'a', encoding='utf-8') as f:
            f.write(f'\n===== {datetime.now().isoformat(timespec="seconds")}  exit {rc}\n')
            f.write(' '.join(f'"{a}"' if ' ' in a else a for a in cmd) + '\n\n')
            f.write(output)
        print(f'    Full ffmpeg output: {FFMPEG_ERROR_LOG}')
    except OSError:
        pass


def _run_ffmpeg(cmd: list, dst: str) -> bool:
    """Run ffmpeg writing to dst. Polls for the cancel sentinel and kills
    ffmpeg if it appears. Removes dst on any failure/cancel.
    Returns True on success."""
    import tempfile
    try:
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8',
                                    errors='replace') as out:
            global _FFMPEG_PROC, _FFMPEG_DST
            proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT,
                                    env=_FFMPEG_ENV)
            _FFMPEG_PROC, _FFMPEG_DST = proc, dst
            cancelled = False
            while True:
                try:
                    proc.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if _cancel_requested():
                        cancelled = True
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                        break
            _FFMPEG_PROC = _FFMPEG_DST = None
            if (not cancelled and proc.returncode == 0
                    and os.path.exists(dst) and os.path.getsize(dst) > 0):
                size_mb = os.path.getsize(dst) / 1024 / 1024
                print(f'    Done — {size_mb:.1f} MB')
                return True
            if cancelled:
                print('    [CANCELLED] ffmpeg stopped, partial file removed.')
            else:
                out.seek(0)
                _report_ffmpeg_failure(cmd, proc.returncode, out.read())
        # Failure or cancel — never leave a partial file behind.
        try:
            if os.path.exists(dst):
                os.remove(dst)
        except Exception:
            pass
        return False
    except FileNotFoundError:
        print('    [ERROR] ffmpeg not found. Install with: sudo apt install ffmpeg')
        return False
    except Exception as e:
        print(f'    [ERROR] {e}')
        if os.path.exists(dst):
            os.remove(dst)
        return False


def transcode_file(
    src: str,
    dst: str,
    vaapi_device: str  = '/dev/dri/renderD128',
    quality: int       = 23,
    audio_bitrate: str = '256k',
    preset: Optional[dict] = None,
    media=None,
    hw_decode: bool = False,
    target_kbps: Optional[int] = None,
) -> bool:
    """
    Transcode src to dst as H.264/AAC MP4.

    Without a preset this is the codec fix: same resolution, constant quality.
    With a device quality preset (see quality_presets.py) the output is also
    scaled down to the preset's height and its video bitrate is capped at
    target_kbps (default: the preset's own video bitrate).

    Tier 0 (preset + hw_decode): decode, scale and encode all on the GPU.
            scale_vaapi gets extra_hw_frames=32: its default output pool is
            so small that a single duplicated frame (common at the end of a
            file) exhausts it and ffmpeg fails with "Cannot allocate memory"
            after converting the whole file. Runs with -xerror so any problem
            stops it at once and the next tier starts. About 2x faster than
            Tier 1 on 4K HEVC, at a fraction of the CPU.
    Tier 1: VAAPI encode-only (software decode, hardware encode via Intel iGPU).
            Old codecs (mpeg4, mpeg2, etc.) always fail hwaccel_output_format
            vaapi, so they start here.
    Tier 2: libx264 software fallback.
    """
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    final_dst = dst
    dst = final_dst + '.part'   # only renamed to final_dst on success
    cpu_cores = os.cpu_count() or 4

    if preset:
        audio_bitrate = f"{preset['audio_kbps']}k"
    common_audio = [
        '-c:a', 'aac', '-b:a', audio_bitrate,
        '-ar', '48000', '-ac', '2',
        '-metadata:s:a:0', 'language=eng',
    ]

    # Scaling and rate control for a device preset. Never scale up.
    src_h = media_height(media) if media is not None else None
    target_h = preset['height'] if preset and src_h and src_h > preset['height'] else None
    if preset:
        vk = target_kbps or video_kbps(preset)
        vaapi_rate = ['-rc_mode', 'VBR', '-b:v', f'{int(vk * 0.85)}k',
                      '-maxrate', f'{vk}k', '-bufsize', f'{vk * 2}k']
        x264_rate  = ['-crf', str(quality), '-maxrate', f'{vk}k', '-bufsize', f'{vk * 2}k']
        print(f"    Target: {preset['label']}"
              + (f'  ({src_h}p → {target_h}p)' if target_h else '')
              + f'  · video ≤ {vk} kbps', flush=True)
    else:
        vaapi_rate = ['-global_quality', str(quality)]
        x264_rate  = ['-crf', str(quality)]
    sw_scale = [f'scale=-2:{target_h}'] if target_h else []

    vaapi_ok = _vaapi_available(vaapi_device)

    if vaapi_ok and preset and hw_decode:
        print('    Encoding via VAAPI (hardware decode + scale + encode)...', flush=True)
        # format=nv12 also turns 10-bit HEVC into 8-bit for the H.264 encoder.
        vpp = 'scale_vaapi=format=nv12:extra_hw_frames=32'
        if target_h:
            src_w = media_width(media) if media is not None else None
            target_w = max(2, round(src_w * target_h / src_h / 2) * 2) if src_w else -2
            vpp = f'scale_vaapi=w={target_w}:h={target_h}:format=nv12:extra_hw_frames=32'
        cmd0 = [
            'ffmpeg', '-y', '-xerror',
            '-hwaccel', 'vaapi', '-hwaccel_device', vaapi_device,
            '-hwaccel_output_format', 'vaapi',
            '-i', src,
            '-movflags', '+faststart',
            '-vf', vpp,
            '-c:v', 'h264_vaapi',
        ] + vaapi_rate + common_audio + ['-f', 'mp4', dst]
        if _run_ffmpeg(cmd0, dst):
            os.replace(dst, final_dst)
            return True
        if _cancel_requested():
            return False
        print('    Hardware decode failed — retrying with software decode...', flush=True)

    if vaapi_ok:
        print('    Encoding via VAAPI (encode-only)...', flush=True)
        cmd1 = [
            'ffmpeg', '-y',
            '-i', src,
            '-movflags', '+faststart',
            '-vf', ','.join(sw_scale + ['format=nv12', 'hwupload']),
            '-vaapi_device', vaapi_device,
            '-c:v', 'h264_vaapi',
        ] + vaapi_rate + common_audio + ['-f', 'mp4', dst]
        if _run_ffmpeg(cmd1, dst):
            os.replace(dst, final_dst)
            return True
        if _cancel_requested():
            return False

    print('    VAAPI failed — falling back to software encoding (libx264)...', flush=True)
    cmd2 = [
        'ffmpeg', '-y',
        '-i', src,
        '-movflags', '+faststart',
    ] + (['-vf', sw_scale[0]] if sw_scale else []) + [
        '-c:v', 'libx264',
    ] + x264_rate + [
        '-preset', 'fast',
        '-threads', str(cpu_cores),
    ] + common_audio + ['-f', 'mp4', dst]
    if _run_ffmpeg(cmd2, dst):
        os.replace(dst, final_dst)
        return True
    return False


# ── Speed history: lets a dry run estimate how long the real run will take ──

def _speed_path(sync_root: str) -> str:
    return os.path.join(sync_root, OPTIMIZED_DIR_NAME, '.speed.json')


def load_speeds(sync_root: str) -> dict:
    try:
        with open(_speed_path(sync_root), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def record_speed(sync_root: str, kind: str, video_secs: float, wall_secs: float) -> None:
    """Keep a rolling average of 'seconds of video per second of work' per kind
    ('codec' or a preset key)."""
    if video_secs <= 0 or wall_secs <= 0:
        return
    speeds = load_speeds(sync_root)
    ratio = video_secs / wall_secs
    old = speeds.get(kind)
    speeds[kind] = round(ratio if old is None else old * 0.7 + ratio * 0.3, 3)
    try:
        os.makedirs(os.path.dirname(_speed_path(sync_root)), exist_ok=True)
        with open(_speed_path(sync_root), 'w', encoding='utf-8') as f:
            json.dump(speeds, f)
    except OSError:
        pass


def _duration_secs(item, media) -> float:
    ms = getattr(media, 'duration', None) or getattr(item, 'duration', None) or 0
    try:
        return int(ms) / 1000
    except (TypeError, ValueError):
        return 0.0


# ══════════════════════════════════════════════════════════════════════════════
# CORE OPTIMIZE
# ══════════════════════════════════════════════════════════════════════════════

def _source_desc(codec, media) -> str:
    """'hevc 1080p 8.2 Mbps' — what the source file is, for the log."""
    bits = [codec or '?']
    h = media_height(media) if media is not None else None
    if h:
        bits.append(f'{h}p')
    br = getattr(media, 'bitrate', None) if media is not None else None
    if br:
        bits.append(f'{int(br) / 1000:.1f} Mbps')
    return ' '.join(bits)


def _lookup_hdr(item, media) -> bool:
    """Whether this source version is HDR (PQ, HLG or Dolby Vision). One Plex
    request: stream details aren't in library listings. False if unsure."""
    try:
        full = item._server.fetchItem(int(item.ratingKey))
        for m in full.media:
            if getattr(media, 'id', None) not in (None, m.id):
                continue
            for part in m.parts:
                for st in part.videoStreams():
                    trc = str(getattr(st, 'colorTrc', '') or '').lower()
                    if trc in ('smpte2084', 'arib-std-b67') or getattr(st, 'DOVIPresent', False):
                        return True
    except Exception as e:
        print(f'    [WARNING] Could not check HDR for {getattr(item, "title", "?")}: {e}')
    return False


def _needs_hdr_check(media) -> bool:
    return (media is not None and is_high_bit_depth(media)
            and str(getattr(media, 'videoCodec', '') or '').lower() in HW_FRIENDLY_CODECS)


def _not_smaller(item, rk: str, source_media, out_path: str, quality_dir: str) -> bool:
    """After a preset re-encode: if the copy isn't at least MIN_SAVING smaller
    than the smallest version Plex already has that the device can play,
    delete it and remember that, so the device gets the smaller file and the
    item isn't redone every night. If nothing else is playable (the original
    is an old codec), the copy is always kept, whatever its size: a smaller
    file the device can't play is no use."""
    if (getattr(source_media, 'videoCodec', '') or '').lower() in INCOMPATIBLE_VIDEO_CODECS:
        return False
    smallest = smallest_media(item, playable_only=True)   # hardware-friendly only
    best = media_size(smallest) if smallest is not None else float('inf')
    try:
        out = os.path.getsize(out_path)
    except OSError:
        return False
    if best == float('inf') or out < best * (1 - MIN_SAVING):
        return False
    print(f'    ↩ Not worth it: {out / 1048576:.1f} MB vs {best / 1048576:.1f} MB '
          f'already in Plex — keeping the smaller file.', flush=True)
    try:
        os.remove(out_path)
    except OSError:
        pass
    add_skip(quality_dir, rk, media_size(source_media), out, best)
    return True


def optimize_slot(slot_name: str, plex: PlexServer, plex_cfg: dict,
                  dry_run: bool = False,
                  sync_root: str = '',
                  config: Optional[dict] = None,
                  all_items: Optional[dict] = None) -> dict:
    """
    Scan a slot's items and transcode the ones this slot needs converted:
      - incompatible codecs (when "transcode_incompatible" is on, or always on
        a device with a max quality preset), and
      - anything above the device's max quality preset, if it has one.
    Codec-only copies go in _optimized/; preset copies in _optimized/<preset>/.
    Returns summary dict with counts.
    """
    sync_root    = plex_cfg.get('sync_root', '')
    optimized_dir = os.path.join(sync_root, OPTIMIZED_DIR_NAME)
    vaapi_device  = plex_cfg.get('transcode_device', '/dev/dri/renderD128')
    quality       = int(plex_cfg.get('transcode_quality', 23))
    audio_bitrate = plex_cfg.get('transcode_audio_bitrate', '256k')
    codec_fix_on  = bool(plex_cfg.get('transcode_incompatible', False))

    if config is None:
        config = load_slot_config(slot_name)
    if config is None:
        return {'error': f'Config not found for slot {slot_name}'}
    preset = slot_preset(config)
    if preset:
        print(f'  Max quality: {preset["label"]}')

    if all_items is None:
        print(f'\nCollecting items for slot "{slot_name}"...')
        all_items = collect_items_for_slot(plex, config)
    print(f'  {len(all_items)} total items')

    compatible   = []
    incompatible = []
    already_done = []
    transcoded   = []
    failed       = []
    skipped      = []   # incompatible, but codec optimization is off
    not_smaller  = []   # re-encoded, but no smaller than a version Plex had
    targets      = []   # (dir, rk) for every item routed to a cache dir
    work         = []   # items still to transcode (filled by the first pass)

    quality_dir = preset_dir(optimized_dir, preset) if preset else None
    skips       = load_skips(quality_dir) if preset else {}
    hdr_cache   = load_hdr(optimized_dir) if preset else {}
    hdr_before  = dict(hdr_cache)

    for rk, (item, src_path, codec, media) in all_items.items():
        title       = getattr(item, 'title', rk)
        show_title  = getattr(item, 'grandparentTitle', None)
        label       = f'[{show_title}] {title}' if show_title else title

        if preset:
            # Every version Plex has counts; a copy we already made always wins.
            hdr = bool(hdr_cache.get(rk))
            action, what = plan_preset(item, preset, quality_dir, skips, hdr)
            if action == 'transcode' and rk not in hdr_cache and _needs_hdr_check(what):
                # 10-bit H.264/HEVC is only converted for hardware decoding if
                # it isn't HDR: we'd wash out its colours.
                hdr_cache[rk] = hdr = _lookup_hdr(item, what)
                if hdr:
                    action, what = plan_preset(item, preset, quality_dir, skips, hdr)
            if hdr and action == 'fits':
                print(f'  ✓ Kept original (HDR, 10-bit): {label}')
            elif hdr and action == 'transcode':
                print(f'  ! HDR source too big for {preset["label"]}: {label} — '
                      f'the copy\'s colours may look flat (no HDR conversion yet)')
            if action == 'cached':
                targets.append((quality_dir, rk))
                already_done.append({'rk': rk, 'title': label, 'codec': codec,
                                     'kind': preset['key']})
                print(f'  ✓ Already optimized: {label}')
                continue
            if action in ('fits', 'skipped'):
                compatible.append({'rk': rk, 'title': label, 'codec': codec})
                continue
            if what is None:
                continue
            media    = what               # re-encode from an original
            src_path = media_file(media)
            codec    = getattr(media, 'videoCodec', None)
            target_dir = quality_dir
        else:
            # A dry run reports codec fixes even while they're switched off.
            target_dir = target_dir_for(optimized_dir, None, codec, media,
                                        codec_fix_on or dry_run)

        is_incompat = (codec or '').lower() in INCOMPATIBLE_VIDEO_CODECS
        if target_dir is None:
            if is_incompat:
                skipped.append({'rk': rk, 'title': label, 'codec': codec})
                print(f'  – Skipped (codec optimization is off): {label}  [{codec}]')
            else:
                compatible.append({'rk': rk, 'title': label, 'codec': codec})
            continue
        kind = 'codec' if target_dir == optimized_dir else preset['key']

        targets.append((target_dir, rk))
        desc  = _source_desc(codec, media)
        entry = {'rk': rk, 'title': label, 'codec': codec, 'kind': kind,
                 'secs': _duration_secs(item, media)}

        existing = find_cached(target_dir, rk)
        if existing:
            already_done.append(entry)
            print(f'  ✓ Already optimized: {label}')
            continue

        opt_path = os.path.join(target_dir, _opt_filename(item, rk))
        incompatible.append(dict(entry, src=src_path))

        if dry_run:
            print(f'  ⚠ Would transcode: {label}  [{desc}]')
            continue
        work.append((entry, item, src_path, media, target_dir, opt_path, kind, is_incompat, label, desc))

    if preset and hdr_cache != hdr_before and sync_root and not dry_run:
        try:
            save_hdr(optimized_dir, hdr_cache)
        except OSError as e:
            print(f'  [WARNING] Could not save HDR notes: {e}')

    # Second pass: transcode. Splitting the scan from the encoding means the total
    # is known up front, so every file is numbered "[i/N]" in the log and the
    # status file carries current_index/total for the UI's "File i of N".
    if work:
        print(f'\n  {len(work)} file(s) to transcode')
    for i, (entry, item, src_path, media, target_dir, opt_path, kind, is_incompat, label, desc) in enumerate(work, 1):
        pos = f'[{i}/{len(work)}]'

        # Once cancelled, keep walking the list WITHOUT transcoding. This lets
        # us report exactly how many items were left unoptimized, and records
        # every item as active so cache cleanup can't mistake it for stale.
        if sync_root:
            _was_cancelled = _CANCELLED
            if _check_cancel():
                if not _was_cancelled:
                    print('\n[CANCELLED] Cancel requested — stopping.')
                print(f'  ↷ {pos} Not optimized (canceled): {label}  [{desc}]')
                continue

        # Transcode
        print(f'  ⚡ {pos} Transcoding: {label}  [{desc}]')
        src_size = os.path.getsize(src_path) / 1024 / 1024 if os.path.exists(src_path) else 0
        print(f'    Source: {os.path.basename(src_path)}  ({src_size:.1f} MB)')

        if sync_root:
            write_status(sync_root,
                current_item=label,
                current_index=i,
                total=len(work),
                transcoded=len(transcoded),
                failed=len(failed),
                updated=datetime.now(timezone.utc).isoformat(),
            )

        os.makedirs(target_dir, exist_ok=True)
        t0 = time.monotonic()
        use_preset = preset if kind != 'codec' else None
        ok = transcode_file(src_path, opt_path, vaapi_device, quality, audio_bitrate,
                            preset=use_preset, media=media,
                            hw_decode=not is_incompat,
                            target_kbps=target_video_kbps(use_preset, media) if use_preset else None)
        if ok:
            record_speed(sync_root, kind, entry['secs'], time.monotonic() - t0)
            if use_preset and _not_smaller(item, rk, media, opt_path, target_dir):
                not_smaller.append(entry)
            else:
                transcoded.append(entry)
        elif _check_cancel():
            pass    # killed by Stop — neither transcoded nor failed
        else:
            failed.append(entry)

    return {
        'slot':        slot_name,
        'total':       len(all_items),
        'compatible':  compatible,
        'already':     already_done,
        'transcoded':  transcoded,
        'failed':      failed,
        'skipped':     skipped,
        'not_smaller': not_smaller,
        'targets':     targets,
        'would_do':    incompatible if dry_run else [],
        'cancelled':   [] if dry_run else [
            i for i in incompatible
            if i['rk'] not in {t['rk'] for t in transcoded + failed + not_smaller}
        ] if _CANCELLED else [],
    }


def print_estimate(results: list, sync_root: str) -> None:
    """Machine-readable line the web UI uses to warn about long runs:
        [ESTIMATE] files=12 video_secs=15840 work_secs=3960
    work_secs is omitted until we have timed at least one real conversion."""
    todo = [i for r in results for i in r.get('would_do', [])]
    if not todo:
        return
    speeds = load_speeds(sync_root)
    video = sum(i['secs'] for i in todo)
    work, known = 0.0, True
    for i in todo:
        ratio = speeds.get(i['kind'])
        if not ratio:
            known = False
            break
        work += i['secs'] / ratio
    hours = video / 3600
    line = f'[ESTIMATE] files={len(todo)} video_secs={int(video)}'
    if known:
        line += f' work_secs={int(work)}'
    print(f'\n{line}')
    print(f'  {len(todo)} file(s), {hours:.1f} h of video'
          + (f' — about {work / 3600:.1f} h to convert at past speeds' if known else ''))


def print_summary(results: list, dry_run: bool) -> None:
    print(f'\n{"=" * 60}')
    print('  Optimization Summary')
    print(f'{"=" * 60}')

    total_transcoded = sum(len(r.get('transcoded', [])) for r in results)
    total_already    = sum(len(r.get('already',    [])) for r in results)
    total_failed     = sum(len(r.get('failed',     [])) for r in results)
    total_would      = sum(len(r.get('would_do',   [])) for r in results)
    total_compatible = sum(len(r.get('compatible', [])) for r in results)

    for r in results:
        if 'error' in r:
            print(f'  {r.get("slot", "?")} : ERROR — {r["error"]}')
            continue
        slot = r['slot']
        if dry_run:
            print(f'  {slot} : {r["total"]} items, '
                  f'{len(r["already"])} already optimized, '
                  f'{len(r["would_do"])} would transcode')
        else:
            print(f'  {slot} : {r["total"]} items, '
                  f'{len(r["transcoded"])} transcoded, '
                  f'{len(r["already"])} already done, '
                  f'{len(r["failed"])} failed')

    print()
    if dry_run:
        print(f'  Fine as is (no action needed) : {total_compatible}')
        print(f'  Already optimized             : {total_already}')
        print(f'  Would transcode               : {total_would}')
    else:
        print(f'  Fine as is (no action needed) : {total_compatible}')
        print(f'  Already optimized             : {total_already}')
        print(f'  Newly transcoded              : {total_transcoded}')
        n_ns = sum(len(r.get('not_smaller', [])) for r in results)
        if n_ns:
            print(f'  Not smaller (kept Plex file)  : {n_ns}')
        if total_failed:
            print(f'  Failed                        : {total_failed}  ← check output above')
        if _CANCELLED:
            n_can = sum(len(r.get('cancelled', [])) for r in results)
            print(f'  Not optimized (canceled)      : {n_can}')


# ══════════════════════════════════════════════════════════════════════════════
# CACHE CLEANUP
# ══════════════════════════════════════════════════════════════════════════════

def target_dir_for(optimized_dir: str, preset: Optional[dict], codec,
                   media, codec_fix_on: bool, item=None) -> Optional[str]:
    """Which cache dir an item belongs in for a slot, or None if it needs no copy.
    Must match the routing in optimize_slot(). With a preset, item is needed:
    every version of it counts, and a copy already made is always kept."""
    if preset:
        qdir = preset_dir(optimized_dir, preset)
        action, _ = plan_preset(item, preset, qdir, load_skips(qdir))
        return qdir if action in ('cached', 'transcode') else None
    if (codec or '').lower() in INCOMPATIBLE_VIDEO_CODECS and codec_fix_on:
        return optimized_dir
    return None


def cache_dirs(sync_root: str) -> list:
    """The codec cache dir plus every preset dir that exists."""
    root = os.path.join(sync_root, OPTIMIZED_DIR_NAME)
    dirs = [root]
    for key in QUALITY_PRESETS:
        d = os.path.join(root, key)
        if os.path.isdir(d):
            dirs.append(d)
    return dirs


def cleanup_cache(directory: str, active_keys: set, dry_run: bool = False) -> int:
    """
    Remove optimized files in one cache dir whose ratingKey no slot needs there.
    Parses rk from filename suffix: 'Show S01E02_293000.mp4' → '293000'.
    Returns number of files removed (or that would be removed in dry-run).
    """
    if not os.path.isdir(directory):
        return 0

    rel = os.path.basename(directory) + '/' if os.path.basename(directory) != OPTIMIZED_DIR_NAME else ''
    removed = 0
    for fname in os.listdir(directory):
        if not fname.endswith('.mp4'):
            continue
        rk = _rk_from_opt_filename(fname)
        if rk is None:
            continue  # unknown format, leave it alone
        if rk in active_keys:
            continue
        fpath = os.path.join(directory, fname)
        if dry_run:
            print(f'  🗑 Would delete stale: {rel}{fname}')
            removed += 1
        else:
            try:
                os.remove(fpath)
                print(f'  🗑 Deleted stale: {rel}{fname}')
                removed += 1
            except Exception as e:
                print(f'  [WARNING] Could not delete {rel}{fname}: {e}')
    if not dry_run and rel and not os.listdir(directory):
        try:
            os.rmdir(directory)   # preset no device uses any more
        except OSError:
            pass
    return removed


# ══════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

def _chain_sync(args) -> None:
    print(f'\n{"=" * 60}')
    print('  Chaining into plex_hardlink_sync.py...')
    print(f'{"=" * 60}', flush=True)
    sync_cmd = [sys.executable, SYNC_WORKER]
    if args.slot:
        sync_cmd += ['--slot', args.slot]
    else:
        sync_cmd += ['--all-slots']
    # The flock(1) wrapper's lock stays held while we wait.
    _sp = subprocess.Popen(sync_cmd, cwd=os.path.dirname(__file__),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, bufsize=1)
    for _line in _sp.stdout:
        print(_line, end='')
    _sp.wait()


def main() -> None:
    p = argparse.ArgumentParser(
        description='Pre-transcode incompatible Plex content for PlexSyncer.')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--slot',      metavar='NAME', help='Optimize a single slot')
    mode.add_argument('--all-slots', action='store_true', help='Optimize all slots')
    p.add_argument('--dry-run', action='store_true',
                   help='Report what would be transcoded without doing it')
    p.add_argument('--sync', action='store_true',
                   help='Run plex_hardlink_sync.py for the same slot(s) after optimizing')
    args = p.parse_args()

    if not args.slot and not args.all_slots:
        p.error('Specify --slot NAME or --all-slots')

    lock_fd = None  # lock managed externally by flock(1) in webhook/cron

    plex_cfg  = _load_global_plex_cfg()
    sync_root = plex_cfg.get('sync_root', '')

    if not sync_root:
        print('[ERROR] sync_root not set in configs/plex.json')
        sys.exit(1)


    slot_names = [args.slot] if args.slot else get_all_slot_names()
    slot_cfgs  = {n: load_slot_config(n) for n in get_all_slot_names()}
    if args.slot and args.slot not in slot_cfgs:
        slot_cfgs[args.slot] = load_slot_config(args.slot)
    codec_fix_on = bool(plex_cfg.get('transcode_incompatible', False))

    # Gate real transcoding: on if codec optimization is enabled, or if any
    # slot in this run has a max quality preset (that is its own opt-in).
    # dry-run always works so users can see what would happen before enabling.
    any_preset = any(slot_preset(slot_cfgs.get(n) or {}) for n in slot_names)
    if not args.dry_run and not codec_fix_on and not any_preset:
        print('[INFO] Transcoding is not enabled.')
        print('       Turn on "Make phone-friendly copies" in Settings → Optimization,')
        print('       or set a max quality for a device in Settings → Devices.\n')
        if args.sync:
            _chain_sync(args)
        sys.exit(0)

    if not shutil.which('ffmpeg'):
        print('[ERROR] ffmpeg not found. Install with: sudo apt install ffmpeg')
        sys.exit(1)

    try:
        set_ffmpeg_env(plex_cfg.get('transcode_env', ''))
    except ValueError as e:
        print(f'[WARNING] Ignoring transcode_env setting: {e}')

    host, token = load_plex_credentials({})
    admin       = connect(host, token)

    # Each slot browses as its own managed user (same rule as the sync worker),
    # so "next unwatched" here matches what the sync will actually link.
    _users: dict = {}
    def plex_for(cfg: Optional[dict]) -> PlexServer:
        user = ((cfg or {}).get('managed_user', '') or plex_cfg.get('managed_user', '')).strip()
        if not user:
            return admin
        if user not in _users:
            print(f'Switching to managed user "{user}"...', end='', flush=True)
            try:
                _users[user] = admin.switchUser(user)
                print(' [DONE]')
            except Exception as e:
                print(f' [FAILED: {e}] — continuing as admin')
                _users[user] = admin
        return _users[user]

    if not slot_names:
        print('No slot configs found.')
        sys.exit(0)

    if args.dry_run:
        print('\n[DRY RUN — no files will be transcoded]\n')
    else:
        # Clear any leftover cancel sentinel from a previous run
        cancel_path = os.path.join(sync_root, OPTIMIZED_DIR_NAME, '.cancel')
        if os.path.exists(cancel_path):
            try:
                os.remove(cancel_path)
                print('[INFO] Cleared leftover cancel sentinel from previous run.')
            except Exception:
                pass
        global _CANCEL_PATH
        _CANCEL_PATH = cancel_path
        # Remove partial encodes left by a crash/reboot/kill
        for _odir in cache_dirs(sync_root):
            for _f in os.listdir(_odir) if os.path.isdir(_odir) else []:
                if _f.endswith('.mp4.part'):
                    try:
                        os.remove(os.path.join(_odir, _f))
                        print(f'[INFO] Removed leftover partial file: {_f}')
                    except OSError:
                        pass
        # Tee stdout to log file so UI can tail it after a page refresh
        sys.stdout = Tee(LOG_FILE)
        # Write initial status
        write_status(sync_root,
            state='running',
            slot=', '.join(slot_names),
            pid=os.getpid(),
            started=datetime.now(timezone.utc).isoformat(),
            current_item='Starting...',
            current_index=0,
            total=0,  # updated per slot
            transcoded=0,
            failed=0,
            cancelled=False,
            final_cancelled=0,
            log_file=LOG_FILE,
            with_sync=args.sync,
        )
        # If we die for any reason other than a clean finish (exception,
        # SIGTERM from shutdown), don't leave state='running' behind.
        def _mark_interrupted():
            st_now = read_status(sync_root)
            if st_now and st_now.get('state') == 'running' \
                    and st_now.get('pid') == os.getpid():
                write_status(sync_root, state='interrupted',
                             current_item='Interrupted',
                             finished=datetime.now(timezone.utc).isoformat())
                try:
                    os.remove(os.path.join(sync_root, OPTIMIZED_DIR_NAME, '.cancel'))
                except OSError:
                    pass
        atexit.register(_mark_interrupted)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    results = []
    active: dict = {}   # cache dir -> ratingKeys some slot needs there

    # When running a single slot, still collect items from all other slots
    # so cleanup doesn't incorrectly mark their optimized files as stale.
    optimized_dir = os.path.join(sync_root, OPTIMIZED_DIR_NAME)
    for other_slot, other_cfg in slot_cfgs.items():
        if other_slot in slot_names or not other_cfg:
            continue
        other_items = collect_items_for_slot(plex_for(other_cfg), other_cfg)
        other_preset = slot_preset(other_cfg)
        other_skips = load_skips(preset_dir(optimized_dir, other_preset)) if other_preset else {}
        hdr_known   = load_hdr(optimized_dir)
        for rk, (_item, _src, codec, media) in other_items.items():
            if other_preset:
                qdir = preset_dir(optimized_dir, other_preset)
                action, _ = plan_preset(_item, other_preset, qdir, other_skips,
                                        bool(hdr_known.get(rk)))
                d = qdir if action in ('cached', 'transcode') else None
            else:
                d = target_dir_for(optimized_dir, None, codec, media, codec_fix_on)
            if d:
                active.setdefault(d, set()).add(rk)

    for slot_name in slot_names:
        print(f'\n{"=" * 60}')
        print(f'  Slot : {slot_name}')
        print(f'{"=" * 60}')
        cfg = slot_cfgs.get(slot_name)
        r = optimize_slot(slot_name, plex_for(cfg) if cfg else admin, plex_cfg,
                          dry_run=args.dry_run, sync_root=sync_root, config=cfg)
        results.append(r)
        for d, rk in r.get('targets', []):
            active.setdefault(d, set()).add(rk)

    print_summary(results, dry_run=args.dry_run)
    if args.dry_run:
        print_estimate(results, sync_root)

    # Cleanup stale cache entries
    print(f'\n{"=" * 60}')
    print('  Cache Cleanup')
    print(f'{"=" * 60}')
    n_removed = 0
    for d in cache_dirs(sync_root):
        if d == optimized_dir and not codec_fix_on and not active.get(d):
            continue   # codec optimization off: leave its old copies alone
        n_removed += cleanup_cache(d, active.get(d, set()), dry_run=args.dry_run)
    if n_removed == 0:
        print('  No stale files.')

    print(f'\nOptimized files cache: {os.path.join(sync_root, OPTIMIZED_DIR_NAME)}/')

    if not args.dry_run:
        total_failed = sum(len(r.get('failed', [])) for r in results)
        write_status(sync_root,
            state='complete',
            finished=datetime.now(timezone.utc).isoformat(),
            current_item='Cancelled' if _CANCELLED else 'Done',
            final_failed=total_failed,
            cancelled=_CANCELLED,
            final_cancelled=sum(len(r.get('cancelled', [])) for r in results),
        )
        cancel_path = os.path.join(sync_root, OPTIMIZED_DIR_NAME, '.cancel')
        if os.path.exists(cancel_path):
            try:
                os.remove(cancel_path)
            except Exception:
                pass

    # Chain into sync if requested (lock is still held, sync won't double-run).
    if args.sync and not args.dry_run and _CANCELLED:
        print('\n[CANCELLED] Skipping sync.')
    elif args.sync and not args.dry_run:
        _chain_sync(args)

    # Restore stdout from Tee
    if not args.dry_run and isinstance(sys.stdout, Tee):
        sys.stdout.close()
        sys.stdout = sys.__stdout__



if __name__ == '__main__':
    main()
