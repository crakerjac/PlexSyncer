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


# Video codecs Android can't direct-play reliably; shared by the optimizer and sync.
INCOMPATIBLE_VIDEO_CODECS = {
    'mpeg4', 'msmpeg4v3', 'msmpeg4v2', 'msmpeg4v1', 'mpeg2video', 'mpeg1video',
    'wmv3', 'wmv2', 'wmv1', 'vc1', 'theora', 'rv40', 'rv30', 'flv1', 'vp6f',
    'indeo5', 'cinepak', 'mjpeg', 'prores', 'dnxhd', 'huffyuv',
}

# A file one resolution step above the preset (1080p on a 720p preset, 720p on
# 480p) still plays fine on an old tablet, so resolution alone only forces a
# re-encode past that: 4K on a 720p preset, 1080p on 480p.
RESOLUTION_STEP = 1.5

# When we do re-encode, aim no higher than this share of the source's bitrate,
# so a 2 Mbps 4K file never comes back as a 3 Mbps 720p file.
SOURCE_BITRATE_SHARE = 0.7

# A new copy must be at least this much smaller than the smallest version
# Plex already has, or it's thrown away and the smaller file is used.
MIN_SAVING = 0.10

SKIP_FILE = '.not_smaller.json'


def is_incompatible(codec) -> bool:
    return bool(codec) and str(codec).lower() in INCOMPATIBLE_VIDEO_CODECS


# What a capped device should get as is: formats an older tablet decodes in
# hardware. Software decoding plays a 10-bit HEVC film fine on a Galaxy Tab A7
# but costs battery, so those get an 8-bit H.264 copy. Exception: HDR sources
# (see HDR_FILE): PlexSyncer can't convert HDR colours yet, and the player does
# it properly from the original, so those keep the original.
HW_FRIENDLY_CODECS = {'h264', 'hevc'}
HDR_FILE = '.hdr.json'


def is_high_bit_depth(media) -> bool:
    """10-bit or 4:2:2/4:4:4 video, from Plex's profile ("main 10", "high 10")."""
    prof = str(getattr(media, 'videoProfile', '') or '').lower()
    return any(t in prof for t in ('10', '12', '4:2:2', '4:4:4', 'rext'))


def is_hw_friendly(media, hdr: bool = False) -> bool:
    """8-bit H.264 or HEVC. A high-bit-depth HDR file counts as fine (hdr=True)."""
    codec = str(getattr(media, 'videoCodec', '') or '').lower()
    if codec not in HW_FRIENDLY_CODECS:
        return False
    return hdr or not is_high_bit_depth(media)


def media_bitrate(media) -> int:
    try:
        return int(getattr(media, 'bitrate', 0) or 0)
    except (TypeError, ValueError):
        return 0


def media_size(media) -> float:
    try:
        size = media.parts[0].size
        return float(size) if size else float('inf')
    except (IndexError, AttributeError, TypeError):
        return float('inf')


def media_file(media) -> Optional[str]:
    try:
        return media.parts[0].file or None
    except (IndexError, AttributeError, TypeError):
        return None


def is_plex_optimized(media) -> bool:
    """A Plex "Optimize" copy (proxyType 42), not an original file."""
    return bool(getattr(media, 'proxyType', None) or getattr(media, 'target', None))


def fits_preset(media, preset: Optional[dict], hdr: bool = False) -> bool:
    """True if this version can go to a device on this preset as it is:
    hardware-friendly codec, bitrate and resolution within the preset."""
    if not preset or media is None:
        return True
    if not is_hw_friendly(media, hdr):
        return False
    if media_bitrate(media) > preset['kbps'] * BITRATE_SLACK:
        return False
    max_h = preset['height'] * RESOLUTION_STEP * HEIGHT_SLACK
    max_w = preset['height'] * 16 / 9 * RESOLUTION_STEP * HEIGHT_SLACK
    h, w = media_height(media), media_width(media)
    return not ((h and h > max_h) or (w and w > max_w))


def exceeds_preset(media, preset: Optional[dict]) -> bool:
    """True if this one version is too big for the preset."""
    return bool(preset) and media is not None and not fits_preset(media, preset)


def _versions(item) -> list:
    try:
        return [m for m in item.media if media_file(m)]
    except (AttributeError, TypeError):
        return []


def smallest_media(item, playable_only: bool = False, hdr: bool = False):
    """Smallest version; with playable_only, only hardware-friendly versions."""
    vs = _versions(item)
    if playable_only:
        vs = [m for m in vs if is_hw_friendly(m, hdr)]
    return min(vs, key=lambda m: (media_size(m), media_bitrate(m) or 999_999)) if vs else None


def smallest_fitting(item, preset: dict, hdr: bool = False):
    """Smallest version Plex already has (original or Plex-optimized) that fits."""
    fits = [m for m in _versions(item) if fits_preset(m, preset, hdr)]
    return min(fits, key=lambda m: (media_size(m), media_bitrate(m) or 999_999)) if fits else None


def pick_source_media(item, preset: dict):
    """The version to re-encode from: an original, never a Plex transcode
    (unless that's all there is). The lightest one still at least the preset's
    height, else the tallest."""
    vs = _versions(item)
    originals = [m for m in vs if not is_plex_optimized(m)] or vs
    if not originals:
        return None
    tall = [m for m in originals if (media_height(m) or 0) >= preset['height']]
    if tall:
        return min(tall, key=lambda m: (media_bitrate(m) or 999_999, media_size(m)))
    return max(originals, key=lambda m: (media_height(m) or 0, media_bitrate(m)))


def target_video_kbps(preset: dict, source_media) -> int:
    """Video bitrate ceiling for a re-encode: the preset's, or a share of the
    source's bitrate when that's lower. HEVC/VP9/AV1 pack about half again
    more picture per bit than H.264, so those sources get their full bitrate."""
    vk = video_kbps(preset)
    br = media_bitrate(source_media) if source_media is not None else 0
    codec = str(getattr(source_media, 'videoCodec', '') or '').lower()
    share = 1.0 if codec in ('hevc', 'vp9', 'av1') else SOURCE_BITRATE_SHARE
    return min(vk, max(200, int(br * share))) if br else vk


def load_skips(directory: Optional[str]) -> dict:
    """ratingKey -> {"src_size": bytes} for items whose re-encode came out no
    smaller than what Plex already had. Retried if the source file changes."""
    import json
    if not directory:
        return {}
    try:
        with open(os.path.join(directory, SKIP_FILE)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def add_skip(directory: str, rk: str, src_size, out_size, smallest_size) -> None:
    import json
    data = load_skips(directory)
    data[str(rk)] = {'src_size': src_size, 'out_size': out_size, 'smallest': smallest_size}
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, SKIP_FILE + '.tmp')
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, os.path.join(directory, SKIP_FILE))


def load_hdr(optimized_dir: Optional[str]) -> dict:
    """ratingKey -> True/False: whether a high-bit-depth source is HDR.
    Filled by the optimizer (one Plex lookup per such file), read by sync."""
    import json
    if not optimized_dir:
        return {}
    try:
        with open(os.path.join(optimized_dir, HDR_FILE)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_hdr(optimized_dir: str, data: dict) -> None:
    import json
    os.makedirs(optimized_dir, exist_ok=True)
    tmp = os.path.join(optimized_dir, HDR_FILE + '.tmp')
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, os.path.join(optimized_dir, HDR_FILE))


def plan_preset(item, preset: dict, quality_dir: Optional[str],
                skips: Optional[dict] = None, hdr: bool = False) -> tuple:
    """What a device on this preset gets for one item. hdr: the item's
    high-bit-depth source is HDR (keep it rather than wash out its colours).
      ('cached',    path)   a copy we already made: always kept, never redone
      ('fits',      media)  an existing version that fits: link it as is
      ('skipped',   media)  re-encoding didn't save space: link the smallest
                            playable version
      ('transcode', media)  make a copy from this source version
    """
    rk = str(getattr(item, 'ratingKey', ''))
    cached = find_cached(quality_dir, rk)
    if cached:
        return 'cached', cached
    fit = smallest_fitting(item, preset, hdr)
    if fit is not None:
        return 'fits', fit
    src = pick_source_media(item, preset)
    skip = (skips or {}).get(rk)
    playable = smallest_media(item, playable_only=True, hdr=hdr)
    if skip and src is not None and playable is not None and skip.get('src_size') == media_size(src):
        return 'skipped', playable
    return 'transcode', src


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
