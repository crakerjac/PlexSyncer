"""
Per-device max quality: preset rules, optimizer routing/cleanup, sync linking,
and the web API. No Plex or ffmpeg needed.

    python3 -m pytest tests/
"""
import json
import os
import types

import pytest

import quality_presets as qp
from test_web_api import client  # noqa: F401 — fake-Plex app fixture


def _media(height=1080, bitrate=8000, codec='h264', width=None, path='/src/x.mkv'):
    part = types.SimpleNamespace(file=path, size=1)
    return types.SimpleNamespace(height=height, width=width or (height or 0) * 16 // 9, bitrate=bitrate,
                                 videoCodec=codec, videoResolution=str(height), parts=[part],
                                 duration=1_320_000)


def _movie(rk, title, media):
    return types.SimpleNamespace(TYPE='movie', ratingKey=rk, title=title, year=2020,
                                 media=[media], duration=1_320_000)


P480 = qp.get_preset('480p-1500')


def _ver(w, h, kbps, size, codec='h264', path=None, plex=False, profile=None):
    """One version of an item, Plex-optimized (proxyType 42) or original."""
    part = types.SimpleNamespace(file=path or f'/src/{w}x{h}_{kbps}.mp4', size=size)
    return types.SimpleNamespace(height=h, width=w, bitrate=kbps, videoCodec=codec, videoProfile=profile,
                                 videoResolution=str(h), parts=[part], duration=1_320_000,
                                 proxyType=42 if plex else None, target='TopNotFamily-3Mbps' if plex else None)


def _item(rk, title, *versions):
    return types.SimpleNamespace(TYPE='movie', ratingKey=rk, title=title, year=2020,
                                 media=list(versions), duration=1_320_000)


P720 = qp.get_preset('720p-3000')
GB = 1_000_000_000


def test_exceeds_preset():
    assert qp.exceeds_preset(_media(1080, 8000), P480)            # too tall and too fat
    assert qp.exceeds_preset(_media(480, 4000), P480)             # right size, too fat
    assert not qp.exceeds_preset(_media(480, 1600), P480)         # within the slack
    assert not qp.exceeds_preset(_media(576, 1200), P480)         # a little over: left alone
    assert not qp.exceeds_preset(_media(720, 1200), P480)         # one step up: left alone
    assert qp.exceeds_preset(_media(1080, 1200), P480)            # two steps up: scaled
    assert qp.exceeds_preset(_media(480, 1200, codec='mpeg4'), P480)   # can't play: converted
    assert not qp.exceeds_preset(_media(1080, 8000), None)        # Original = never
    m = _media(None, 900); m.height = None; m.width = None; m.videoResolution = '1080'
    assert qp.exceeds_preset(m, P480)                             # falls back to videoResolution
    # 720p · 3 Mbps: 1080p at 2-3 Mbps is fine as is, 4K isn't, nor is a fat 1080p
    assert not qp.exceeds_preset(_ver(1920, 798, 2637, 1), P720)
    assert not qp.exceeds_preset(_ver(1920, 1040, 1994, 1), P720)
    assert qp.exceeds_preset(_ver(3840, 1600, 2000, 1), P720)
    assert qp.exceeds_preset(_ver(1920, 780, 5000, 1), P720)
    assert qp.get_preset('bogus') is None and qp.get_preset('') is None


def test_plan_uses_every_version(tmp_path):
    qdir = str(tmp_path / '720p-3000')
    # The Odyssey: the original already fits and is smaller than Plex's copy
    orig = _ver(1920, 798, 2637, 1.70 * GB)
    plexv = _ver(1280, 532, 3224, 2.08 * GB, plex=True)
    assert qp.plan_preset(_item(1, 'Odyssey', orig, plexv), P720, qdir) == ('fits', orig)
    # 4K original, Plex made a 720p copy that fits: use Plex's copy
    uhd = _ver(3840, 2160, 15000, 20 * GB)
    p720 = _ver(1280, 720, 3100, 2.5 * GB, plex=True)
    assert qp.plan_preset(_item(2, 'UHD', uhd, p720), P720, qdir) == ('fits', p720)
    # Nothing fits: re-encode from the original, never from Plex's transcode
    p1080 = _ver(1920, 1080, 8000, 6 * GB, plex=True)
    assert qp.plan_preset(_item(3, 'UHD2', p1080, uhd), P720, qdir) == ('transcode', uhd)
    # Two originals: the lighter one that's still tall enough
    hd = _ver(1920, 1080, 9000, 7 * GB)
    assert qp.plan_preset(_item(4, 'Both', uhd, hd), P720, qdir) == ('transcode', hd)
    # A copy we already made always wins, even when a version would fit now
    os.makedirs(qdir)
    open(os.path.join(qdir, 'Odyssey_1.mp4'), 'w').write('done last night')
    assert qp.plan_preset(_item(1, 'Odyssey', orig, plexv), P720, qdir)[0] == 'cached'
    # Never aim above the source
    assert qp.target_video_kbps(P720, _ver(3840, 1600, 2000, 1)) == 1400
    assert qp.target_video_kbps(P720, uhd) == 3000 - 128


def test_optimizer_routing_and_cleanup(tmp_path):
    import plex_optimize as po
    root = str(tmp_path / '_optimized')
    big, small, divx = _media(1080, 8000), _media(480, 1200), _media(480, 1200, codec='mpeg4')
    t = lambda m, codec, preset, fix: po.target_dir_for(root, preset, codec, m, fix, item=_item(5, 'X', m))
    # capped slot: big files and bad codecs go to the preset dir
    assert t(big, 'h264', P480, False) == os.path.join(root, '480p-1500')
    assert t(divx, 'mpeg4', P480, False) == os.path.join(root, '480p-1500')
    assert t(small, 'h264', P480, False) is None
    # uncapped slot: only codec fixes, and only when that feature is on
    assert t(big, 'h264', None, True) is None
    assert t(divx, 'mpeg4', None, True) == root
    assert t(divx, 'mpeg4', None, False) is None
    # a copy made before the rules changed stays in use, so cleanup keeps it
    os.makedirs(os.path.join(root, '480p-1500'))
    open(os.path.join(root, '480p-1500', 'X_5.mp4'), 'w').write('x')
    assert t(small, 'h264', P480, False) == os.path.join(root, '480p-1500')

    pdir = tmp_path / '_optimized' / '480p-1500'
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / 'X_5.mp4').unlink()
    for name in ('Bluey S01E01_100.mp4', 'Bluey S01E02_101.mp4', 'notes.txt'):
        (pdir / name).write_text('x')
    assert po.cleanup_cache(str(pdir), {'100'}, dry_run=True) == 1
    assert (pdir / 'Bluey S01E02_101.mp4').exists()
    assert po.cleanup_cache(str(pdir), {'100'}) == 1
    assert sorted(os.listdir(pdir)) == ['Bluey S01E01_100.mp4', 'notes.txt']
    assert str(pdir) in po.cache_dirs(str(tmp_path))


def test_optimize_slot_dry_run_estimate(tmp_path, capsys):
    import plex_optimize as po
    items = {
        '1': (_movie(1, 'Big', _media(1080, 8000)), '/src/big.mkv', 'h264', _media(1080, 8000)),
        '2': (_movie(2, 'Small', _media(480, 1200)), '/src/small.mp4', 'h264', _media(480, 1200)),
    }
    cfg = {'sync_root': str(tmp_path)}
    r = po.optimize_slot('Kids', None, cfg, dry_run=True, sync_root=str(tmp_path),
                         config={'max_quality': '480p-1500'}, all_items=items)
    assert [i['rk'] for i in r['would_do']] == ['1'] and [i['rk'] for i in r['compatible']] == ['2']
    po.record_speed(str(tmp_path), '480p-1500', 1320, 132)   # 10x realtime
    po.print_estimate([r], str(tmp_path))
    out = capsys.readouterr().out
    assert '[ESTIMATE] files=1 video_secs=1320 work_secs=132' in out


def test_transcode_command_scales_and_caps(tmp_path, monkeypatch):
    import plex_optimize as po
    cmds = []
    monkeypatch.setattr(po, '_vaapi_available', lambda d: True)
    monkeypatch.setattr(po, '_run_ffmpeg', lambda cmd, dst: cmds.append(cmd) or False)
    monkeypatch.setattr(po, '_cancel_requested', lambda: False)
    j = ' '.join
    vf = lambda c: c[c.index('-vf') + 1]
    # needs scaling: all-GPU first, with the bigger scaler pool, failing fast
    po.transcode_file('/src/in.mkv', str(tmp_path / 'o.mp4'), preset=P480,
                      media=_media(796, 8000, width=1920), hw_decode=True)
    full, enc_only, x264 = cmds
    assert j(full).startswith('ffmpeg -y -xerror -hwaccel vaapi')
    assert vf(full) == 'scale_vaapi=w=1158:h=480:format=nv12:extra_hw_frames=32'
    assert '-maxrate 1372k' in j(full) and '-b:a 128k' in j(full)
    assert vf(enc_only) == 'scale=-2:480,format=nv12,hwupload' and '-xerror' not in enc_only
    assert vf(x264) == 'scale=-2:480' and '-crf 23 -maxrate 1372k' in j(x264)
    cmds.clear()
    # right size, too high a bitrate: GPU path still converts to 8-bit nv12, no resize
    po.transcode_file('/src/in.mkv', str(tmp_path / 'o.mp4'), preset=P480,
                      media=_media(480, 6000), hw_decode=True)
    assert len(cmds) == 3 and vf(cmds[0]) == 'scale_vaapi=format=nv12:extra_hw_frames=32'
    cmds.clear()
    # a source-limited ceiling replaces the preset's
    po.transcode_file('/src/in.mkv', str(tmp_path / 'o.mp4'), preset=P720,
                      media=_ver(3840, 1600, 2000, 1), hw_decode=True, target_kbps=1400)
    assert '-b:v 1190k -maxrate 1400k -bufsize 2800k' in j(cmds[0])
    assert vf(cmds[0]) == 'scale_vaapi=w=1728:h=720:format=nv12:extra_hw_frames=32'
    cmds.clear()
    # old codec (hw_decode=False): skips the GPU-decode tier
    po.transcode_file('/src/in.avi', str(tmp_path / 'o.mp4'), preset=P480,
                      media=_media(576, 1200, codec='mpeg4'), hw_decode=False)
    assert len(cmds) == 2 and 'scale_vaapi' not in j(cmds[0])
    cmds.clear()
    # codec fix: no scaling, constant quality, global audio bitrate
    po.transcode_file('/src/in.avi', str(tmp_path / 'o.mp4'), media=_media(480, 1200, codec='mpeg4'))
    assert len(cmds) == 2 and vf(cmds[0]) == 'format=nv12,hwupload'
    assert '-global_quality 23' in j(cmds[0]) and '-b:a 256k' in j(cmds[0])


def test_ffmpeg_env(monkeypatch):
    import plex_optimize as po
    assert qp.parse_ffmpeg_env('') == {}
    assert qp.parse_ffmpeg_env('LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu  LIBVA_DRIVER_NAME=iHD') == {
        'LD_LIBRARY_PATH': '/usr/lib/x86_64-linux-gnu', 'LIBVA_DRIVER_NAME': 'iHD'}
    assert qp.parse_ffmpeg_env('A="x y"') == {'A': 'x y'}
    for bad in ('nope', '1A=b', '=b', 'rm -rf'):
        with pytest.raises(ValueError):
            qp.parse_ffmpeg_env(bad)
    seen = {}
    class P:
        returncode = 0
        def __init__(self, cmd, **kw):
            seen.update(kw)
            open(cmd[-1], 'w').write('x')
        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(po.subprocess, 'Popen', P)
    po.set_ffmpeg_env('LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu')
    try:
        import tempfile, os
        dst = os.path.join(tempfile.mkdtemp(), 'o.mp4')
        assert po._run_ffmpeg(['ffmpeg', dst], dst)
        assert seen['env']['LD_LIBRARY_PATH'] == '/usr/lib/x86_64-linux-gnu'
        assert seen['env']['PATH'] == os.environ['PATH']          # rest of env kept
    finally:
        po.set_ffmpeg_env('')
    assert po._FFMPEG_ENV is None


def test_web_ffmpeg_env_setting(client):
    c, configs = client
    assert c.put('/api/settings', json={'transcode_env': 'rm -rf'}).status_code == 400
    r = c.put('/api/settings', json={'transcode_env': 'LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu'})
    assert r.status_code == 200 and r.get_json()['transcode_env'] == 'LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu'
    assert json.loads((configs / 'plex.json').read_text())['transcode_env'].startswith('LD_LIBRARY_PATH=')


def test_ffmpeg_failure_report(tmp_path, monkeypatch, capsys):
    import plex_optimize as po
    log = tmp_path / 'ff.log'
    monkeypatch.setattr(po, 'FFMPEG_ERROR_LOG', str(log))
    out = """[AVHWDeviceContext @ 0x1] libva: dlopen of /usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so failed: undefined symbol
frame=  100 fps=50 q=-0.0 size=1kB time=00:00:04
[vf#0:0 @ 0x2] Error while filtering: Cannot allocate memory
Failed to inject frame into filter network: Cannot allocate memory
[aac @ 0x3] Qavg: 647.850
Conversion failed!"""
    po._report_ffmpeg_failure(['ffmpeg', '-i', '/a b.mkv'], 244, out)
    printed = capsys.readouterr().out
    assert 'code 244' in printed and 'Cannot allocate memory' in printed
    assert 'iHD_drv_video' not in printed and 'Qavg' not in printed and 'frame=' not in printed
    saved = log.read_text()
    assert '"/a b.mkv"' in saved and 'iHD_drv_video' in saved   # full output kept


def test_sync_prefers_preset_copy_and_swaps_links(tmp_path, capsys):
    import plex_hardlink_sync as hs
    src_dir = tmp_path / 'media'; src_dir.mkdir()
    orig = src_dir / 'Big.mp4'; orig.write_text('original')
    opt_root = tmp_path / '_optimized'
    qdir = opt_root / '480p-1500'; qdir.mkdir(parents=True)
    sync_dir = tmp_path / 'Kids'
    item = _movie(7, 'Big', _media(1080, 8000, path=str(orig)))
    items = {'7': (item, str(orig), 'mp4')}

    # 1st sync: no copy yet -> original is linked and reported as pending
    hs.sync_slot_dir(str(sync_dir), items, 'sid', 'NAS', optimized_dir=str(opt_root),
                     preset=P480, quality_dir=str(qdir))
    dst = sync_dir / 'Movies' / 'Big (2020)' / 'Big (2020).mp4'
    assert os.path.samefile(dst, orig)
    assert '[QUALITY] 1 file(s) not yet optimized to 480p · 1.5 Mbps' in capsys.readouterr().out

    # optimizer ran -> 2nd sync swaps the same-named link to the small copy
    (qdir / 'Big_7.mp4').write_text('small')
    hs.sync_slot_dir(str(sync_dir), items, 'sid', 'NAS', optimized_dir=str(opt_root),
                     preset=P480, quality_dir=str(qdir))
    out = capsys.readouterr().out
    assert os.path.samefile(dst, qdir / 'Big_7.mp4')
    assert 'replaced with optimized copy' in out and '[QUALITY]' not in out


def test_web_max_quality(client):
    c, configs = client
    state = c.get('/api/state').get_json()
    assert [p['key'] for p in state['quality_presets']] == list(qp.QUALITY_PRESETS)
    assert state['slots'][0]['max_quality'] == ''
    assert c.patch('/api/slots/Pixel8', json={'max_quality': '480p-1500'}).get_json()['max_quality'] == '480p-1500'
    saved = json.loads((configs / 'Pixel8.json').read_text())
    assert saved['max_quality'] == '480p-1500'
    # saving the queue keeps it
    c.put('/api/slots/Pixel8', json={'selections': {'movies': ['Arrival']}})
    assert json.loads((configs / 'Pixel8.json').read_text())['max_quality'] == '480p-1500'
    assert c.patch('/api/slots/Pixel8', json={'max_quality': 'bogus'}).status_code == 400
    c.patch('/api/slots/Pixel8', json={'max_quality': ''})
    assert 'max_quality' not in json.loads((configs / 'Pixel8.json').read_text())


def test_web_parsers():
    import plexsyncer_web as web
    s = web.parse_sync_output(['  [QUALITY] 3 file(s) not yet optimized to 480p · 1.5 Mbps — sent'])
    assert s['quality_pending'] == 3
    assert web.parse_estimate(['x', '[ESTIMATE] files=4 video_secs=5280']) == {'files': 4, 'video_secs': 5280}
    assert web.parse_estimate(['nothing']) is None


def test_optimize_slot_numbers_files_x_of_y(tmp_path, monkeypatch, capsys):
    """Every file to transcode is numbered [i/N] and the status file tracks it."""
    import plex_optimize as po
    items = {str(rk): (_movie(rk, f'Big {rk}', _media(1080, 8000)), f'/src/big{rk}.mkv', 'h264', _media(1080, 8000))
             for rk in (1, 2, 3)}
    items['9'] = (_movie(9, 'Small', _media(480, 1200)), '/src/small.mp4', 'h264', _media(480, 1200))
    statuses = []
    monkeypatch.setattr(po, 'write_status', lambda root, **kw: statuses.append(kw))
    monkeypatch.setattr(po, 'record_speed', lambda *a, **k: None)

    def fake_transcode(src, dst, *a, **k):
        open(dst, 'w').close()
        return True
    monkeypatch.setattr(po, 'transcode_file', fake_transcode)
    r = po.optimize_slot('Kids', None, {'sync_root': str(tmp_path)}, dry_run=False, sync_root=str(tmp_path),
                         config={'max_quality': '480p-1500'}, all_items=items)
    out = capsys.readouterr().out
    assert len(r['transcoded']) == 3 and [i['rk'] for i in r['compatible']] == ['9']
    assert '3 file(s) to transcode' in out
    assert [line.split('Transcoding:')[0].strip() for line in out.splitlines() if 'Transcoding:' in line] == \
        ['⚡ [1/3]', '⚡ [2/3]', '⚡ [3/3]']
    progress = [(s['current_index'], s['total']) for s in statuses if 'current_index' in s]
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_not_smaller_copy_is_dropped_and_remembered(tmp_path, monkeypatch, capsys):
    """A re-encode that isn't 10% smaller than what Plex has is thrown away,
    remembered, and the device gets the smaller file. Not retried next run."""
    import plex_optimize as po
    import plex_hardlink_sync as hs
    uhd_file = tmp_path / 'uhd.mkv'; uhd_file.write_text('4k')
    uhd = _ver(3840, 2160, 3000, 1000, path=str(uhd_file))
    item = _item(8, 'Tiny4K', uhd)
    items = {'8': (item, str(uhd_file), 'h264', uhd)}
    monkeypatch.setattr(po, 'record_speed', lambda *a, **k: None)
    monkeypatch.setattr(po, 'write_status', lambda *a, **k: None)
    seen = {}

    def fake_transcode(src, dst, *a, **k):
        seen.update(k, src=src)
        open(dst, 'w').write('x' * 950)        # only 5% smaller
        return True
    monkeypatch.setattr(po, 'transcode_file', fake_transcode)
    cfg = {'sync_root': str(tmp_path)}
    r = po.optimize_slot('Tab', None, cfg, sync_root=str(tmp_path),
                         config={'max_quality': '720p-3000'}, all_items=items)
    qdir = tmp_path / '_optimized' / '720p-3000'
    assert [i['rk'] for i in r['not_smaller']] == ['8'] and not r['transcoded']
    assert seen['src'] == str(uhd_file) and seen['target_kbps'] == 2100
    assert not list(qdir.glob('*.mp4')) and 'Not worth it' in capsys.readouterr().out
    # next run: not redone
    r = po.optimize_slot('Tab', None, cfg, dry_run=True, sync_root=str(tmp_path),
                         config={'max_quality': '720p-3000'}, all_items=items)
    assert not r['would_do'] and [i['rk'] for i in r['compatible']] == ['8']
    # sync links the original and doesn't call it pending
    hs.sync_slot_dir(str(tmp_path / 'Tab'), {'8': (item, str(uhd_file), 'mkv')}, 'sid', 'NAS',
                     optimized_dir=str(tmp_path / '_optimized'), preset=P720, quality_dir=str(qdir))
    assert '[QUALITY]' not in capsys.readouterr().out


def test_sync_links_fitting_plex_version(tmp_path, capsys):
    import plex_hardlink_sync as hs
    src = tmp_path / 'media'; src.mkdir()
    big = src / 'UHD.mkv'; big.write_text('4k')
    small = src / 'UHD-plex.mp4'; small.write_text('720')
    item = _item(9, 'UHD', _ver(3840, 2160, 15000, 20 * GB, path=str(big)),
                 _ver(1280, 720, 3100, 2.5 * GB, path=str(small), plex=True))
    qdir = tmp_path / '_optimized' / '720p-3000'
    hs.sync_slot_dir(str(tmp_path / 'Tab'), {'9': (item, str(big), 'mkv')}, 'sid', 'NAS',
                     optimized_dir=str(tmp_path / '_optimized'), preset=P720, quality_dir=str(qdir))
    dst = tmp_path / 'Tab' / 'Movies' / 'UHD (2020)' / 'UHD (2020).mp4'
    assert os.path.samefile(dst, small) and '[QUALITY]' not in capsys.readouterr().out


def test_unplayable_version_never_wins_on_size(tmp_path, monkeypatch):
    """A smaller version the device can't play doesn't make our copy 'not worth it'."""
    import plex_optimize as po
    uhd_file = tmp_path / 'uhd.mkv'; uhd_file.write_text('4k')
    uhd = _ver(3840, 2160, 20000, 10_000, path=str(uhd_file))
    divx = _ver(640, 272, 1000, 500, codec='mpeg4')          # tiny, but unplayable
    items = {'6': (_item(6, 'Mixed', uhd, divx), str(uhd_file), 'h264', uhd)}
    monkeypatch.setattr(po, 'record_speed', lambda *a, **k: None)
    monkeypatch.setattr(po, 'write_status', lambda *a, **k: None)
    monkeypatch.setattr(po, 'transcode_file',
                        lambda src, dst, *a, **k: open(dst, 'w').write('x' * 2000) and True)
    r = po.optimize_slot('Tab', None, {'sync_root': str(tmp_path)}, sync_root=str(tmp_path),
                         config={'max_quality': '720p-3000'}, all_items=items)
    assert [i['rk'] for i in r['transcoded']] == ['6'] and not r['not_smaller']
    assert qp.smallest_media(items['6'][0], playable_only=True) is uhd


def test_ten_bit_gets_a_hardware_friendly_copy_unless_hdr(tmp_path, monkeypatch, capsys):
    """10-bit HEVC plays in software on a Tab A7 (battery), so capped devices get
    an 8-bit H.264 copy, at the source's full bitrate. HDR keeps the original."""
    import plex_optimize as po
    import plex_hardlink_sync as hs
    qdir = str(tmp_path / '_optimized' / '720p-3000')
    obs = _ver(1624, 1080, 2400, 1865 * 2**20, codec='hevc', profile='main 10')
    hevc8 = _ver(1920, 1080, 2400, 1, codec='hevc', profile='main')
    assert qp.plan_preset(_item(1, 'Obsession', obs), P720, qdir) == ('transcode', obs)
    assert qp.plan_preset(_item(1, 'Obsession', obs), P720, qdir, hdr=True) == ('fits', obs)
    assert qp.plan_preset(_item(2, 'Eight', hevc8), P720, qdir)[0] == 'fits'
    assert not qp.fits_preset(_ver(1920, 1080, 2000, 1, codec='h264', profile='high 10'), P720)
    assert not qp.fits_preset(_ver(1920, 1080, 2000, 1, codec='av1'), P720)
    assert qp.target_video_kbps(P720, obs) == 2400              # HEVC source: full bitrate
    assert qp.target_video_kbps(P720, _ver(3840, 1600, 2000, 1)) == 1400   # H.264: 70%

    # optimizer: one HDR lookup, remembered; SDR -> copy, HDR -> original
    f1, f2 = tmp_path / 'obs.mkv', tmp_path / 'hdr.mkv'
    f1.write_text('a'); f2.write_text('b')
    sdr = _ver(1624, 1080, 2400, 1865 * 2**20, codec='hevc', profile='main 10', path=str(f1))
    hdr = _ver(1920, 800, 2400, 1900 * 2**20, codec='hevc', profile='main 10', path=str(f2))
    items = {'1': (_item(1, 'Obsession', sdr), str(f1), 'hevc', sdr),
             '3': (_item(3, 'Dune', hdr), str(f2), 'hevc', hdr)}
    looked = []
    monkeypatch.setattr(po, '_lookup_hdr', lambda item, m: looked.append(item.ratingKey) or item.ratingKey == 3)
    monkeypatch.setattr(po, 'record_speed', lambda *a, **k: None)
    monkeypatch.setattr(po, 'write_status', lambda *a, **k: None)
    made = []
    monkeypatch.setattr(po, 'transcode_file', lambda src, dst, *a, **k: made.append((src, k['target_kbps']))
                        or open(dst, 'w').write('x') and True)
    cfg = {'sync_root': str(tmp_path)}
    r = po.optimize_slot('Tab', None, cfg, sync_root=str(tmp_path),
                         config={'max_quality': '720p-3000'}, all_items=items)
    assert made == [(str(f1), 2400)] and [i['rk'] for i in r['transcoded']] == ['1']
    assert 'Kept original (HDR, 10-bit): Dune' in capsys.readouterr().out
    assert qp.load_hdr(str(tmp_path / '_optimized')) == {'1': False, '3': True}
    po.optimize_slot('Tab', None, cfg, dry_run=True, sync_root=str(tmp_path),
                     config={'max_quality': '720p-3000'}, all_items=items)
    assert sorted(looked) == [1, 3]                              # not looked up again

    # sync: HDR original linked as is, nothing reported pending
    hs.sync_slot_dir(str(tmp_path / 'Tab'), {'3': (items['3'][0], str(f2), 'mkv')}, 'sid', 'NAS',
                     optimized_dir=str(tmp_path / '_optimized'), preset=P720, quality_dir=qdir)
    assert '[QUALITY]' not in capsys.readouterr().out


def test_audit_classifies_existing_copies(tmp_path):
    """scripts/audit_optimized.py: REDO a copy aimed above its source, DROP one
    whose source now fits or is 10-bit HDR, KEEP one that's still right."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'audit_optimized', os.path.join(os.path.dirname(__file__), '..', 'scripts', 'audit_optimized.py'))
    audit = importlib.util.module_from_spec(spec); spec.loader.exec_module(audit)
    def copy(name, mb):
        p = tmp_path / name; p.touch(); os.truncate(p, int(mb * 2**20)); return str(p)   # sparse
    secs = 1320
    sponge = _item(1, 'SpongeBob', _ver(512, 368, 1200, 99 * 2**20, codec='mpeg4'))
    sponge.duration = secs * 1000
    assert audit.classify(sponge, P480, copy('a.mp4', 210), False)[0] == 'REDO'
    sunshine = _item(2, 'Eternal Sunshine', _ver(1920, 1040, 1994, 1539 * 2**20))
    assert audit.classify(sunshine, P720, copy('b.mp4', 1918), False)[0] == 'DROP'
    obs = _item(3, 'Obsession', _ver(1624, 1080, 2400, 1865 * 2**20, codec='hevc', profile='main 10'))
    obs.duration = 6_518_000
    assert audit.classify(obs, P720, copy('c.mp4', 1900), False)[0] == 'KEEP'
    assert audit.classify(obs, P720, copy('d.mp4', 1969), True) == ('DROP', 'source is 10-bit HDR: original kept')
