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


def test_exceeds_preset():
    assert qp.exceeds_preset(_media(1080, 8000), P480)            # too tall and too fat
    assert qp.exceeds_preset(_media(480, 4000), P480)             # right size, too fat
    assert not qp.exceeds_preset(_media(480, 1600), P480)         # within the slack
    assert not qp.exceeds_preset(_media(486, 1200), P480)         # 486-line rip is fine
    assert qp.exceeds_preset(_media(576, 1200), P480)             # PAL DVD gets scaled
    assert not qp.exceeds_preset(_media(1080, 8000), None)        # Original = never
    m = _media(None, 900); m.height = None; m.videoResolution = '720'
    assert qp.exceeds_preset(m, P480)                             # falls back to videoResolution
    assert qp.get_preset('bogus') is None and qp.get_preset('') is None


def test_optimizer_routing_and_cleanup(tmp_path):
    import plex_optimize as po
    root = str(tmp_path / '_optimized')
    big, small, divx = _media(1080, 8000), _media(480, 1200), _media(480, 1200, codec='mpeg4')
    # capped slot: big files and bad codecs go to the preset dir
    assert po.target_dir_for(root, P480, 'h264', big, False) == os.path.join(root, '480p-1500')
    assert po.target_dir_for(root, P480, 'mpeg4', divx, False) == os.path.join(root, '480p-1500')
    assert po.target_dir_for(root, P480, 'h264', small, False) is None
    # uncapped slot: only codec fixes, and only when that feature is on
    assert po.target_dir_for(root, None, 'h264', big, True) is None
    assert po.target_dir_for(root, None, 'mpeg4', divx, True) == root
    assert po.target_dir_for(root, None, 'mpeg4', divx, False) is None

    pdir = tmp_path / '_optimized' / '480p-1500'
    pdir.mkdir(parents=True)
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
