#!/usr/bin/env python3
"""
audit_optimized.py — READ-ONLY check of the max-quality copies in
{sync_root}/_optimized/<preset>/ against the current rules.

Copies made by older versions are always kept (finished work is never redone
on its own). This lists the ones worth deleting by hand:

  REDO  re-encoding with today's rules would make it at least 15% smaller
        (e.g. it was aimed at the preset's bitrate, above the source's).
        Delete it and the next optimize run makes a new one.
  DROP  the device no longer needs a copy: a version Plex already has fits
        (8-bit H.264/HEVC within the preset), or the source is 10-bit HDR.
        Delete it and the next sync links that version instead.
  KEEP  still the right file.

Nothing is changed: no files written, deleted or moved. It only reads the
configs, lists the cache folders and asks Plex about each item.

    python3 -B scripts/audit_optimized.py            # all devices with a preset
    python3 -B scripts/audit_optimized.py --slot GalaxyTabA7
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True

import plex_optimize as po  # noqa: E402
from quality_presets import (  # noqa: E402
    find_cached, load_hdr, plan_preset, preset_dir, slot_preset, target_video_kbps,
)

REDO_SAVING = 0.15   # only worth redoing if the new copy is this much smaller


def estimate_bytes(preset: dict, source_media, secs: float) -> float:
    """Expected size of a copy made today: VBR averages ~85% of the ceiling."""
    kbps = 0.85 * target_video_kbps(preset, source_media) + preset['audio_kbps']
    return kbps * 1000 / 8 * secs


def classify(item, preset: dict, copy_path: str, hdr: bool) -> tuple[str, str]:
    """(REDO|DROP|KEEP, reason) for one existing copy."""
    action, what = plan_preset(item, preset, None, None, hdr)   # as if no copy existed
    if action in ('fits', 'skipped'):
        why = 'source is 10-bit HDR: original kept' if hdr else 'an existing version fits'
        return 'DROP', why
    if what is None:
        return 'KEEP', 'no source found'
    secs = (getattr(item, 'duration', 0) or getattr(what, 'duration', 0) or 0) / 1000
    if not secs:
        return 'KEEP', 'unknown duration'
    have = os.path.getsize(copy_path)
    new = estimate_bytes(preset, what, secs)
    if new < have * (1 - REDO_SAVING):
        return 'REDO', f'~{new / 2**20:.0f} MB if redone'
    return 'KEEP', ''


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--slot', help='Only this device')
    args = ap.parse_args()

    plex_cfg  = po._load_global_plex_cfg()
    sync_root = plex_cfg.get('sync_root', '')
    opt_root  = os.path.join(sync_root, po.OPTIMIZED_DIR_NAME)
    names     = [args.slot] if args.slot else po.get_all_slot_names()
    host, token = po.load_plex_credentials({})
    admin = po.connect(host, token)
    hdr_known = load_hdr(opt_root)

    users: dict = {}
    def plex_for(cfg):
        user = ((cfg or {}).get('managed_user', '') or plex_cfg.get('managed_user', '')).strip()
        if user and user not in users:
            try:
                users[user] = admin.switchUser(user)
            except Exception:
                users[user] = admin
        return users.get(user, admin)

    seen: set = set()
    rows = []
    for name in names:
        cfg = po.load_slot_config(name)
        preset = slot_preset(cfg or {})
        if not preset:
            continue
        qdir = preset_dir(opt_root, preset)
        print(f'Checking {name} ({preset["label"]})...', file=sys.stderr)
        for rk, (item, _src, _codec, _media) in po.collect_items_for_slot(plex_for(cfg), cfg).items():
            if (qdir, rk) in seen:
                continue
            seen.add((qdir, rk))
            path = find_cached(qdir, rk)
            if not path:
                continue
            hdr = hdr_known.get(rk)
            if hdr is None:
                src = plan_preset(item, preset, None)[1]
                hdr = po._needs_hdr_check(src) and po._lookup_hdr(item, src)
            verdict, why = classify(item, preset, path, bool(hdr))
            rows.append((verdict, preset['key'], path, os.path.getsize(path), why))

    for verdict in ('REDO', 'DROP', 'KEEP'):
        group = [r for r in rows if r[0] == verdict]
        print(f'\n== {verdict}: {len(group)} file(s), '
              f'{sum(r[3] for r in group) / 2**30:.1f} GB')
        if verdict == 'KEEP':
            continue
        for _, key, path, size, why in sorted(group, key=lambda r: r[2]):
            print(f'  {key:<10} {size / 2**20:7.0f} MB  {os.path.basename(path)}  ({why})')

    todo = [r for r in rows if r[0] in ('REDO', 'DROP')]
    if todo:
        print('\n# To act on the list above (review first), run:')
        for r in sorted(todo, key=lambda r: r[2]):
            print(f'rm -v -- {shlex.quote(r[2])}')


if __name__ == '__main__':
    main()
