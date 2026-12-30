import asyncio
import os
import types
import weakref

import pytest

from cogs import music


@pytest.fixture
def songs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'songs'
    path.mkdir()
    return path


def add_song(songs, video_id, size, mtime):
    (songs / f'{video_id}.webm').write_bytes(b'x' * size)
    (songs / f'{video_id}.info.json').write_text('{}')
    os.utime(songs / f'{video_id}.webm', (mtime, mtime))


def cog(queued=(), playing=None):
    music_cog = object.__new__(music.Music)
    queue = asyncio.Queue()
    for video_id in queued:
        queue.put_nowait({'id': video_id})
    music_cog.players = {1: types.SimpleNamespace(current=playing, queue=queue)}
    return music_cog


def test_eviction_removes_oldest_songs_first_and_skips_queued(songs, monkeypatch):
    monkeypatch.setattr(music, 'CACHE_MAX_BYTES', 3000)
    for i, video_id in enumerate('abcd'):
        add_song(songs, video_id, 1000, 1000 + i)
    (songs / 'e.webm.part').write_bytes(b'x' * 10)
    cog(queued=['b']).cleanup_cache()
    assert sorted(os.listdir(songs)) == ['b.info.json', 'b.webm', 'd.info.json', 'd.webm', 'e.webm.part']


def test_no_eviction_under_the_limit(songs, monkeypatch):
    monkeypatch.setattr(music, 'CACHE_MAX_BYTES', 10_000)
    add_song(songs, 'a', 1000, 1000)
    cog().cleanup_cache()
    assert sorted(os.listdir(songs)) == ['a.info.json', 'a.webm']


def test_cache_stats(songs):
    add_song(songs, 'a', 1000, 1000)
    (songs / 'b.webm.part').write_bytes(b'x' * 10)
    assert music.cache_stats() == (1000 + 2 + 10, 1)


def test_trim_song_keeps_only_resume_fields():
    song = {'id': 'a', 'ext': 'webm', 'title': 't', 'formats': [{}] * 50, 'requested_by': 'me'}
    assert music.trim_song(song) == {'id': 'a', 'ext': 'webm', 'title': 't', 'requested_by': 'me'}


def test_music_cog_commands():
    names = {command.name for command in music.Music.__cog_app_commands__}
    assert names == {'play', 'radio', 'skip', 'stop', 'queue', 'cache', 'playing'}


def test_search_results_keep_youtube_order_with_cached_first():
    results = [{'title': t, 'is_cached': cached} for t, cached in
               [('Zebra', False), ('Apple', False), ('Mango', True), ('Banana', True)]]
    assert [r['title'] for r in music.cached_first(results)] == ['Mango', 'Banana', 'Zebra', 'Apple']


def test_fmt_duration():
    assert [music.fmt_duration(s) for s in (None, 0, 61, 599.6)] == ['?', '0:00', '1:01', '9:59']


def test_shorten():
    assert music.shorten('abcdef', 6) == 'abcdef'
    assert music.shorten('abcdefg', 6) == 'abc...'


def test_check_length_refuses_songs_over_ten_minutes():
    music.check_length({'duration': 600})
    music.check_length({})
    with pytest.raises(ValueError, match='10m 01s'):
        music.check_length({'duration': 601})


def test_cached_audio_and_read_info(songs):
    add_song(songs, 'a', 1000, 1000)
    (songs / 'b.webm.part').write_bytes(b'x' * 10)
    (songs / 'c.info.json').write_text('not json')
    assert music.cached_audio() == [('a', 'a.webm', 1000)]
    assert music.read_info('a') == {}
    assert music.read_info('c') is None
    assert music.read_info('missing') is None


@pytest.mark.parametrize('url, expected', [
    ('https://www.youtube.com/playlist?list=PL123', True),
    ('https://music.youtube.com/playlist?list=PL123&si=x', True),
    ('https://youtube.com/playlist/?list=PL123', True),
    ('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123', False),
    ('https://www.youtube.com/playlist', False),
    ('https://notyoutube.com/playlist?list=PL123', False),
    ('https://[bad/playlist?list=PL123', False),
    ('some search', False),
])
def test_is_playlist_url(url, expected):
    assert music.is_playlist_url(url) is expected


def entry(video_id, duration=200):
    return {'id': video_id, 'title': f'Song {video_id}', 'duration': duration}


def test_playlist_songs_skips_what_cannot_be_played():
    songs, skipped = music.playlist_songs([entry('a'), entry('long', 601), entry('private', None), entry('b', 600)])
    assert [song['id'] for song in songs] == ['a', 'b']
    assert skipped == 2
    assert songs[0]['webpage_url'] == 'https://www.youtube.com/watch?v=a'


def test_playlist_songs_stops_at_the_limit():
    songs, skipped = music.playlist_songs([entry(str(i)) for i in range(40)])
    assert len(songs) == music.PLAYLIST_MAX_SONGS
    assert skipped == 0


def test_playlists_are_read_without_the_cookies(monkeypatch, tmp_path):
    cookies = tmp_path / 'cookies.txt'
    cookies.write_text('# Netscape HTTP Cookie File')
    monkeypatch.setattr(music, 'COOKIES_FILE', str(cookies))
    used = {}

    class FakeYDL:
        def __init__(self, opts):
            used.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract_info(self, url, download):
            return {'entries': [entry('a'), None]}

    monkeypatch.setattr(music.yt_dlp, 'YoutubeDL', FakeYDL)
    assert music._read_playlist('url')['entries'] == [entry('a')]
    assert 'cookiefile' not in used


def full_cog(**kwargs):
    music_cog = cog(**kwargs)
    music_cog.song_store = None
    music_cog.fetch_locks = weakref.WeakValueDictionary()
    music_cog.prefetch_tasks = set()
    music_cog.save_state = lambda: None
    return music_cog


async def test_a_playlist_song_is_looked_up_once_and_keeps_its_requester(songs, monkeypatch):
    calls = []

    async def song_info(url):
        calls.append(('info', url))
        await asyncio.sleep(0)
        return {'id': 'a', 'ext': 'webm', 'title': 'Full', 'duration': 200, 'requested_by': 'other'}

    async def download(info):
        calls.append(('download', info['id']))
        await asyncio.sleep(0)
        add_song(songs, 'a', 10, 1000)

    monkeypatch.setattr(music, 'song_info', song_info)
    monkeypatch.setattr(music, 'download', download)
    song = {'id': 'a', 'title': 'Short', 'webpage_url': 'url', 'requested_by': 'me'}
    music_cog = full_cog()
    # The prefetch and the player asking at the same time
    assert await asyncio.gather(music_cog.fetch_song(song), music_cog.fetch_song(song)) == ['download', 'cache']
    assert calls == [('info', 'url'), ('download', 'a')]
    assert song['requested_by'] == 'me'
    assert song['title'] == 'Full'


async def test_a_too_long_song_is_not_downloaded(songs, monkeypatch):
    async def song_info(url):
        return {'id': 'a', 'ext': 'webm', 'duration': 601}

    async def download(info):
        raise AssertionError('downloaded')

    monkeypatch.setattr(music, 'song_info', song_info)
    monkeypatch.setattr(music, 'download', download)
    with pytest.raises(ValueError, match='Too Long'):
        await full_cog().fetch_song({'id': 'a', 'webpage_url': 'url'})


class FakeInteraction:
    def __init__(self):
        self.guild = types.SimpleNamespace(id=1)
        self.user = types.SimpleNamespace(name='me', mention='@me')
        self.channel = types.SimpleNamespace(send=self.send)
        self.sent = []
        self.status = None

    async def send(self, embed):
        self.sent.append(embed)

    async def edit_original_response(self, content, **kwargs):
        self.status = content

    async def delete_original_response(self):
        self.status = None


async def test_queue_playlist_adds_songs_in_order_and_prefetches_only_the_next(monkeypatch):
    async def playlist_info(url):
        return {'title': 'Mix', 'webpage_url': url, 'playlist_count': 100,
                'entries': [entry('a'), entry('b'), entry('long', 900), entry('c')]}

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog(playing=object())
    prefetched = []

    async def prefetch(song):
        prefetched.append(song['id'])

    music_cog.prefetch = prefetch
    interaction = FakeInteraction()
    await music_cog.queue_playlist(interaction, 'https://www.youtube.com/playlist?list=PL1')
    await asyncio.sleep(0)
    queued = list(music_cog.players[1].queue._queue)
    assert [song['id'] for song in queued] == ['a', 'b', 'c']
    assert {song['requested_by'] for song in queued} == {'me'}
    assert prefetched == ['a']
    assert interaction.sent[0].fields[0].value == '3 of 100'
    assert interaction.sent[0].footer.text == 'Skipped 1 unavailable or over 10 minutes'
    assert interaction.status is None


async def test_queue_playlist_says_when_it_cannot_be_read(monkeypatch):
    async def playlist_info(url):
        raise RuntimeError('private')

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    interaction = FakeInteraction()
    await music_cog.queue_playlist(interaction, 'url')
    assert music_cog.players[1].queue.empty()
    assert "Couldn't read that playlist" in interaction.status


@pytest.mark.parametrize('url, expected', [
    ('https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5', 'dQw4w9WgXcQ'),
    ('https://music.youtube.com/watch?v=dQw4w9WgXcQ', 'dQw4w9WgXcQ'),
    ('https://youtu.be/dQw4w9WgXcQ?si=x', 'dQw4w9WgXcQ'),
    ('https://www.youtube.com/shorts/dQw4w9WgXcQ', 'dQw4w9WgXcQ'),
    ('https://www.youtube.com/watch?v=short', None),
    ('https://www.youtube.com/playlist?list=PL123', None),
    ('https://example.com/watch?v=dQw4w9WgXcQ', None),
])
def test_youtube_video_id(url, expected):
    assert music.youtube_video_id(url) == expected


async def run_radio(monkeypatch, search, entries):
    read = []

    async def playlist_info(url):
        read.append(url)
        return {'title': 'Mix', 'entries': entries}

    async def extract_info(query, **kwargs):
        assert query == 'ytsearch1:some song'
        return {'entries': [{'id': 'dQw4w9WgXcQ'}]}

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    monkeypatch.setattr(music, 'extract_info', extract_info)
    music_cog = full_cog()
    interaction = FakeInteraction()
    await music_cog.queue_radio(interaction, search)
    return read, [song['id'] for song in music_cog.players[1].queue._queue], interaction


@pytest.mark.parametrize('search', ['some song', 'https://youtu.be/dQw4w9WgXcQ'])
async def test_radio_queues_the_song_and_its_mix(monkeypatch, search):
    read, queued, interaction = await run_radio(monkeypatch, search, [entry('dQw4w9WgXcQ'), entry('b'), entry('c')])
    assert read == ['https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ']
    assert queued == ['dQw4w9WgXcQ', 'b', 'c']
    assert 'Song dQw4w9WgXcQ' in interaction.sent[0].description
    assert interaction.status is None


@pytest.mark.parametrize('search, entries, message', [
    ('some song', [entry('dQw4w9WgXcQ')], 'no similar songs'),
    ('some song', [], 'no similar songs'),
    ('https://example.com/x', [entry('b')], "isn't a link"),
])
async def test_radio_says_why_it_queued_nothing(monkeypatch, search, entries, message):
    _, queued, interaction = await run_radio(monkeypatch, search, entries)
    assert queued == []
    assert message in interaction.status
