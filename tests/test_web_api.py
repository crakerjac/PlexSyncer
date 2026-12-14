"""
API tests for plexsyncer_web.py using a fake Plex server (no real Plex needed).

    pip install pytest flask waitress
    python3 -m pytest tests/
"""
import importlib
import json
import sys
import types

import pytest


class _Item:
    """Mimics a partial plexapi object: attributes come from the listing XML."""
    def __init__(self, rk, title, year, unwatched=None, seasons=None, genres=(), **xml):
        self.ratingKey, self.title, self.genre_names = rk, title, genres
        attrib = {'year': str(year), **{k: str(v) for k, v in xml.items()}}
        if unwatched is not None:
            attrib.update(leafCount='10', viewedLeafCount=str(10 - unwatched), childCount=str(seasons))
        self._data = types.SimpleNamespace(attrib=attrib)


class _Section:
    def __init__(self, key, title, typ, items):
        self.key, self.title, self.type, self._items = key, title, typ, items

    def all(self):
        return self._items

    def searchShows(self):
        return self._items

    def listFilterChoices(self, field):
        assert field == 'genre'
        return [types.SimpleNamespace(title=g) for g in sorted({g for i in self._items for g in i.genre_names})]

    def search(self, genre=None):
        return [i for i in self._items if genre in i.genre_names]


class _Library:
    def __init__(self):
        self._s = [
            _Section(1, 'Movies', 'movie', [
                _Item(1, 'Arrival', 2016, genres=('Drama', 'Sci-Fi'), audienceRating=7.9,
                      audienceRatingImage='imdb://image.rating', viewCount=2, addedAt=1700000000),
                _Item(2, 'The Iron Giant', 1999, genres=('Animation',), rating=9.6,
                      ratingImage='rottentomatoes://image.rating.ripe', viewOffset=120000)]),
            _Section(2, 'TV Shows', 'show', [_Item(3, 'Severance', 2022, 9, 2), _Item(4, 'The Bear', 2022, 0, 3)]),
            _Section(3, 'Music', 'artist', []),
        ]

    def sections(self):
        return self._s

    def sectionByID(self, key):
        return next(s for s in self._s if s.key == int(key))


class _Playlist:
    def __init__(self, rk, title, n):
        self.ratingKey, self.title, self.leafCount = rk, title, n


class FakePlexServer:
    friendlyName = 'Test NAS'

    def __init__(self, host, token, timeout=None):
        if token != 'good':
            raise RuntimeError('401 Unauthorized')
        self.library = _Library()

    def switchUser(self, user):
        return self

    def myPlexAccount(self):
        return types.SimpleNamespace(users=lambda: [types.SimpleNamespace(title='Kids', home=True)])

    def playlists(self, playlistType=None):
        return [_Playlist(10, 'Kids Car', 24), _Playlist(11, 'Empty', 0)]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    fake = types.ModuleType('plexapi.server')
    fake.PlexServer = FakePlexServer
    monkeypatch.setitem(sys.modules, 'plexapi', types.ModuleType('plexapi'))
    monkeypatch.setitem(sys.modules, 'plexapi.server', fake)
    web = importlib.import_module('plexsyncer_web')
    web = importlib.reload(web)
    configs = tmp_path / 'configs'
    configs.mkdir()
    (tmp_path / 'sync').mkdir()
    monkeypatch.setattr(web, 'CONFIGS_DIR', str(configs))
    monkeypatch.setattr(web, 'STATE_DIR', str(configs / '_state'))
    monkeypatch.setattr(web, 'PLEX_CONFIG', str(configs / 'plex.json'))
    (configs / 'plex.json').write_text(json.dumps({'token': 'good', 'sync_root': str(tmp_path / 'sync')}))
    (configs / 'Pixel8.json').write_text(json.dumps({
        'slot_name': 'Pixel8',
        'selections': {'movies': ['Arrival'], 'playlists': [], 'shows': {'Severance': {'next': 3}}}}))
    web.get_admin(reconnect=True)
    return web.app.test_client(), configs


def test_state_and_libraries(client):
    c, _ = client
    state = c.get('/api/state').get_json()
    assert state['connected'] and state['server_name'] == 'Test NAS'
    assert [s['name'] for s in state['slots']] == ['Pixel8']
    assert 'token' not in state['config'] and state['config']['has_token']
    libs = c.get('/api/libraries?slot=Pixel8').get_json()
    assert [l['title'] for l in libs['libraries']] == ['Movies', 'TV Shows']  # music skipped
    assert libs['playlists'] == 1                                             # empty playlist skipped
    shows = c.get('/api/libraries/2/items').get_json()['items']
    # sorted ignoring leading articles: "The Bear" sorts under B
    assert [s['title'] for s in shows] == ['The Bear', 'Severance']
    bear = shows[0]
    assert (bear['unwatched'], bear['seasons'], bear['watched']) == (0, 3, 'watched')
    assert shows[1]['watched'] == 'progress'   # Severance: 1 of 10 watched


def test_movie_fields_and_genres(client):
    c, _ = client
    movies = {m['title']: m for m in c.get('/api/libraries/1/items').get_json()['items']}
    assert movies['Arrival']['rating'] == 7.9 and movies['Arrival']['ratingSource'] == 'imdb'
    assert movies['Arrival']['watched'] == 'watched' and movies['Arrival']['addedAt'] == 1700000000
    assert movies['The Iron Giant']['ratingSource'] == 'rt' and movies['The Iron Giant']['watched'] == 'progress'
    assert c.get('/api/libraries/1/genres').get_json()['genres'] == ['Animation', 'Drama', 'Sci-Fi']
    assert c.get('/api/libraries/1/genres?genre=Drama').get_json()['keys'] == ['1']
    assert c.get('/api/libraries/99/genres').status_code == 404


def test_legacy_show_config_is_normalized(client):
    c, _ = client
    slot = c.get('/api/slots/Pixel8').get_json()
    assert slot['selections']['shows']['Severance'] == {'mode': 'next_unwatched', 'count': 3}


def test_save_writes_worker_format(client):
    c, configs = client
    r = c.put('/api/slots/Pixel8', json={'selections': {
        'movies': ['The Iron Giant', 'Arrival'], 'playlists': ['Kids Car'],
        'shows': {'The Bear': {'mode': 'seasons', 'season': [3, 2, '2']}, 'Severance': {'mode': 'all'}}}})
    assert r.status_code == 200
    saved = json.loads((configs / 'Pixel8.json').read_text())
    assert saved['selections'] == {
        'movies': ['Arrival', 'The Iron Giant'], 'playlists': ['Kids Car'],
        'shows': {'The Bear': {'mode': 'seasons', 'season': [2, 3]}, 'Severance': {'mode': 'all'}}}


def test_rejects_bad_input(client):
    c, _ = client
    assert c.put('/api/slots/Pixel8', json={'selections': {'shows': {'X': {'mode': 'bogus'}}}}).status_code == 400
    assert c.post('/api/slots', json={'name': '../evil'}).status_code == 400
    assert c.post('/api/slots', json={'name': 'plex'}).status_code == 400
    assert c.get('/api/slots/..%2Fplex').status_code in (400, 404)
    assert c.put('/api/settings', json={'transcode_quality': 99}).status_code == 400


def test_settings_keep_token_and_budget(client):
    c, configs = client
    c.put('/api/settings', json={'subtitle_languages': ['en', 'es'], 'token': ''})
    cfg = json.loads((configs / 'plex.json').read_text())
    assert cfg['token'] == 'good' and cfg['subtitle_languages'] == ['en', 'es']
    c.patch('/api/slots/Pixel8', json={'budget_gb': 64})
    assert json.loads((configs / 'Pixel8.json').read_text())['storage_budget_gb'] == 64


def test_create_and_delete_device(client):
    c, configs = client
    assert c.post('/api/slots', json={'name': 'Car-Tablet'}).status_code == 201
    assert (configs / 'Car-Tablet.json').exists()
    assert c.delete('/api/slots/Car-Tablet').status_code == 200
    assert not (configs / 'Car-Tablet.json').exists()


def test_parse_sync_output():
    import plexsyncer_web as web
    s = web.parse_sync_output([
        'Pruning stale files... [removed 4]',
        '  [COMPAT] 2 incompatible file(s) — run Optimize',
        '  + Movies/Dune (2021)/Dune (2021).mkv (4210.6 MB)',
        '  + Movies/Dune (2021)/Dune (2021).en.srt',
        '  [WARNING] Show not found: "Nope"',
        'Videos : 1 new, 38 existing, 0 errors',
        'Subs   : 1 new, 21 existing, 0 errors',
        'Manifest written: 42 item(s) -> /x/manifest.json',
    ])
    assert (s['new'], s['existing'], s['errors'], s['pruned'], s['incompatible']) == (1, 38, 0, 4, 2)
    assert s['manifest_items'] == 42 and s['subs_new'] == 1
    assert len(s['added']) == 1 and s['added'][0]['mb'] == 4210.6
    assert s['warnings'] == ['[WARNING] Show not found: "Nope"']


def test_sync_later_waits_until_free(client, monkeypatch):
    import plexsyncer_web as web
    c, configs = client
    monkeypatch.setattr(web, 'PENDING_FILE', str(configs / '_state' / 'pending_syncs.json'))
    monkeypatch.setattr(web, '_ensure_watcher', lambda: None)   # drive it by hand
    web._pending.clear()
    started = []
    monkeypatch.setattr(web, 'start_job', lambda kind, slot: started.append((kind, slot)))
    busy = {'v': True}
    monkeypatch.setattr(web, 'is_busy', lambda: busy['v'])

    r = c.post('/api/slots/Pixel8/sync-later').get_json()
    assert r == {'queued': True, 'started': False} and not started
    assert json.loads((configs / '_state' / 'pending_syncs.json').read_text()) == ['Pixel8']
    assert c.get('/api/slots/Pixel8').get_json()['sync_pending'] is True

    assert web.run_pending_once() is None            # still busy: nothing starts
    busy['v'] = False
    assert web.run_pending_once() == 'Pixel8'
    assert started == [('sync', 'Pixel8')]
    assert web._pending == [] and json.loads((configs / '_state' / 'pending_syncs.json').read_text()) == []


def test_sync_later_starts_now_when_free_and_cancel(client, monkeypatch):
    import plexsyncer_web as web
    c, configs = client
    monkeypatch.setattr(web, 'PENDING_FILE', str(configs / '_state' / 'pending_syncs.json'))
    monkeypatch.setattr(web, '_ensure_watcher', lambda: None)
    web._pending.clear()
    started = []
    monkeypatch.setattr(web, 'start_job', lambda kind, slot: started.append(slot))
    monkeypatch.setattr(web, 'is_busy', lambda: False)
    assert c.post('/api/slots/Pixel8/sync-later').get_json() == {'queued': False, 'started': True}
    assert started == ['Pixel8']

    monkeypatch.setattr(web, 'is_busy', lambda: True)
    c.post('/api/slots/Pixel8/sync-later')
    assert c.delete('/api/slots/Pixel8/sync-later').get_json() == {'queued': False}
    assert web._pending == []
    c.post('/api/slots/Pixel8/sync-later')
    c.delete('/api/slots/Pixel8')                     # deleting the device drops it too
    assert web._pending == []


def test_queued_sync_survives_restart(client, monkeypatch):
    import plexsyncer_web as web
    c, configs = client
    path = configs / '_state' / 'pending_syncs.json'
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(['Pixel8', 'Gone-Device']))
    monkeypatch.setattr(web, 'PENDING_FILE', str(path))
    web._load_pending()
    assert web._pending == ['Pixel8']                  # unknown devices are dropped
