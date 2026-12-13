"""
quality_presets.py

Per-device "max quality" presets, shared by plex_optimize.py (which makes the
smaller copies), plex_hardlink_sync.py (which links them) and the web UI.

A device (slot) opts in with "max_quality": "<preset key>" in its config.
Files above the preset's resolution or bitrate are converted into
{sync_root}/_optimized/<preset key>/, shared by every device on that preset.
"""

from __future__ import annotations

import os
from typing import Optional

# Bitrates are the total (video + audio) in kbps, the way Plex labels its own
# optimize presets. Order is the order the UI lists them.
QUALITY_PRESETS = {
    '720p-3000': {'label': '720p · 3 Mbps',     'height': 720, 'kbps': 3000, 'audio_kbps': 128},
    '720p-2000': {'label': '720p · 2 Mbps',     'height': 720, 'kbps': 2000, 'audio_kbps': 128},
    '480p-1500': {'label': '480p · 1.5 Mbps',   'height': 480, 'kbps': 1500, 'audio_kbps': 128},
    '360p-720':  {'label': '360p · 720 kbps',   'height': 360, 'kbps': 720,  'audio_kbps': 96},
}

# Leeway before a file counts as "too big": a 1.6 Mbps file on a 1.5 Mbps
# preset, or a 486-line rip on a 480p preset, isn't worth re-encoding.
BITRATE_SLACK = 1.15
HEIGHT_SLACK  = 1.10

_RESOLUTION_HEIGHTS = {'4k': 2160, '2k': 1440, '1080': 1080, '720': 720,
                       '576': 576, '480': 480, 'sd': 480}


def get_preset(key: Optional[str]) -> Optional[dict]:
    """The preset dict for a key, or None for 'Original' / unknown keys."""
    if not key:
        return None
    p = QUALITY_PRESETS.get(key)
    return dict(p, key=key) if p else None


def slot_preset(slot_config: dict) -> Optional[dict]:
    return get_preset((slot_config or {}).get('max_quality'))


def preset_dir(optimized_dir: str, preset: dict) -> str:
    return os.path.join(optimized_dir, preset['key'])


def video_kbps(preset: dict) -> int:
    return preset['kbps'] - preset['audio_kbps']


def pick_best_media(item):
    """Lowest-bitrate media version, file size as tiebreaker (same rule as sync)."""
    try:
        return min(
            item.media,
            key=lambda m: (
                m.bitrate or 999_999,
                m.parts[0].size if m.parts and m.parts[0].size else float('inf'),
            ),
        )
    except (IndexError, AttributeError, ValueError, TypeError):
        return None


def media_height(media) -> Optional[int]:
    h = getattr(media, 'height', None)
    if h:
        try:
            return int(h)
        except (TypeError, ValueError):
            pass
    res = str(getattr(media, 'videoResolution', '') or '').lower()
    return _RESOLUTION_HEIGHTS.get(res)


def media_width(media) -> Optional[int]:
    w = getattr(media, 'width', None)
    try:
        return int(w) if w else None
    except (TypeError, ValueError):
        return None


def exceeds_preset(media, preset: Optional[dict]) -> bool:
    """True if this media version is bigger than the preset allows."""
    if not preset or media is None:
        return False
    h = media_height(media)
    if h and h > preset['height'] * HEIGHT_SLACK:
        return True
    try:
        br = int(getattr(media, 'bitrate', 0) or 0)
    except (TypeError, ValueError):
        br = 0
    return br > preset['kbps'] * BITRATE_SLACK


def parse_ffmpeg_env(spec: Optional[str]) -> dict:
    """Parse the "transcode_env" setting: space-separated KEY=VALUE pairs
    (shell-style quoting allowed) added to ffmpeg's environment only, e.g.
        LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu LIBVA_DRIVER_NAME=iHD
    Raises ValueError on anything that isn't KEY=VALUE."""
    import re
    import shlex
    env = {}
    for tok in shlex.split(spec or ''):
        key, sep, val = tok.partition('=')
        if not sep or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
            raise ValueError(f'"{tok}" is not KEY=VALUE')
        env[key] = val
    return env


def find_cached(directory: Optional[str], rk: str) -> Optional[str]:
    """Path of a finished converted copy for ratingKey rk in directory, if any."""
    if not directory or not os.path.isdir(directory):
        return None
    suffix = f'_{rk}.mp4'
    for f in os.listdir(directory):
        if f.endswith(suffix):
            path = os.path.join(directory, f)
            try:
                if os.path.getsize(path) > 0:
                    return path
            except OSError:
                pass
    return None
