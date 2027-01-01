import asyncio
import json
import os
import types
import weakref
from types import SimpleNamespace

import discord
import pytest

import youtube
from cogs import music
from people import People
from tests.fakes import text_of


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
    player = object.__new__(music.MusicPlayer)
    vars(player).update(current=playing, queue=queue, loading=None, refresh=lambda: None, stops=[], history=[], radio=None, dropped_radio=None,
                        playback_start_time=None, paused_at=None, volume=.5, repeat='off', card=None, guild=types.SimpleNamespace(id=1))
    player.end_song = lambda **kwargs: player.stops.append(1)
    music_cog.players, music_cog.tastes = {1: player}, {}
    music_cog.people = People(None)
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
    assert names == {'play', 'playlist', 'radio', 'remove', 'skip', 'stop', 'queue', 'cache', 'stats', 'playing', 'pause', 'resume', 'back',
                     'replay', 'seek', 'jump', 'shuffle', 'repeat', 'volume', 'clear', 'undo', 'more', 'less', 'leave', 'mytaste'}


def test_search_results_keep_youtube_order_with_cached_first():
    results = [{'title': t, 'is_cached': cached} for t, cached in
               [('Zebra', False), ('Apple', False), ('Mango', True), ('Banana', True)]]
    assert [r['title'] for r in music.cached_first(results)] == ['Mango', 'Banana', 'Zebra', 'Apple']


def test_fmt_duration():
    assert [music.fmt_duration(s) for s in (None, 0, 61, 599.6, 3599, 4325)] == ['?', '0:00', '1:01', '9:59', '59:59', '1:12:05']


def test_shorten():
    assert music.shorten('abcdef', 6) == 'abcdef'
    assert music.shorten('abcdefg', 6) == 'abc...'


def test_check_length_refuses_what_is_over_an_hour_and_a_half():
    music.check_length({'duration': 5400, 'live_status': 'was_live'})
    music.check_length({})
    with pytest.raises(ValueError, match='1:30:01'):
        music.check_length({'duration': 5401})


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
    songs, skipped = music.playlist_songs([entry(str(i)) for i in range(140)])
    assert len(songs) == music.POOL_MAX
    assert skipped == 0
    assert len(music.playlist_songs([entry(str(i)) for i in range(140)], music.PLAYLIST_MAX_SONGS)[0]) == 100


def test_playlists_are_read_without_the_cookies(monkeypatch, tmp_path):
    cookies = tmp_path / 'cookies.txt'
    cookies.write_text('# Netscape HTTP Cookie File')
    monkeypatch.setattr(youtube, 'COOKIES_FILE', str(cookies))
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

        def sanitize_info(self, info):
            return info

    monkeypatch.setattr(youtube.yt_dlp, 'YoutubeDL', FakeYDL)
    assert youtube.playlist('url')['entries'] == [entry('a')]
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
        return {'id': 'a', 'ext': 'webm', 'duration': 5401}

    async def download(info):
        raise AssertionError('downloaded')

    monkeypatch.setattr(music, 'song_info', song_info)
    monkeypatch.setattr(music, 'download', download)
    with pytest.raises(ValueError, match='too long'):
        await full_cog().fetch_song({'id': 'a', 'webpage_url': 'url'})


class FakeInteraction:
    def __init__(self):
        self.guild = types.SimpleNamespace(id=1, voice_client=None)
        self.user = types.SimpleNamespace(id=1, name='me', display_name='me', mention='@me')
        self.channel = types.SimpleNamespace(send=self.send)
        self.sent = []
        self.status = None

    async def send(self, view, allowed_mentions):
        assert view.to_components() and not allowed_mentions.users
        self.sent.append(types.SimpleNamespace(description=text_of(view)))

    async def edit_original_response(self, content, **kwargs):
        self.status = content

    async def delete_original_response(self):
        self.status = None


async def test_queue_playlist_adds_songs_in_order_and_prefetches_only_the_next(monkeypatch):
    async def playlist_info(url):
        return {'title': 'Mix', 'webpage_url': url, 'playlist_count': 100,
                'entries': [entry('a'), entry('b'), entry('long', 5401), entry('c')]}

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
    assert '3 of 100 songs added' in interaction.sent[0].description
    assert 'Skipped 1 unavailable or over 1.5 hours' in interaction.sent[0].description
    assert interaction.status is None


async def test_queue_playlist_says_when_it_cannot_be_read(monkeypatch):
    async def playlist_info(url):
        raise RuntimeError('private')

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    interaction = FakeInteraction()
    await music_cog.queue_playlist(interaction, 'https://www.youtube.com/playlist?list=PL123')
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
        assert query == 'ytsearch10:some song'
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


async def test_youtube_calls_run_in_their_own_process(monkeypatch, tmp_path):
    fake = tmp_path / 'fake.py'
    monkeypatch.setattr(music.youtube, '__file__', str(fake))

    fake.write_text("import json, sys; print(json.dumps({'result': json.load(sys.stdin)}))")
    assert await music._run_youtube('extract', 'é', {'download': False}) == ['extract', 'é', {'download': False}]

    fake.write_text("print('{\"error\": \"Private video\"}')")
    with pytest.raises(RuntimeError, match='Private video'):
        await music._run_youtube('extract')

    fake.write_text("import sys; sys.exit(9)")
    with pytest.raises(RuntimeError, match='exit code 9'):
        await music._run_youtube('extract')

    fake.write_text("import time; time.sleep(60)")
    monkeypatch.setattr(music, 'YTDL_TIMEOUT', 0.2)
    with pytest.raises(RuntimeError, match='too long'):
        await music._run_youtube('extract')


async def test_youtube_reports_errors_as_json():
    # A call that doesn't exist fails without reaching YouTube
    with pytest.raises(RuntimeError, match='nope'):
        await music._run_youtube('nope')


def grouped(video_id, group):
    return {'id': video_id, 'title': f'Song {video_id}', 'duration': 60, 'group': group, 'group_name': f'📻 {group}'}


def queue_with(music_cog, songs):
    player = music_cog.players[1]
    for song in songs:
        player.queue.put_nowait(song)
    return player


def test_queue_items_treat_a_group_as_one():
    songs = [entry('a'), grouped('b', 'g1'), grouped('c', 'g1'), grouped('d', 'g2'), entry('e')]
    items = music.queue_items(songs)
    assert [[song['id'] for song in item] for item in items] == [['a'], ['b', 'c'], ['d'], ['e']]
    assert [music.item_title(item) for item in items] == ['Song a', '📻 g1 (2 songs)', '📻 g2 (1 song)', 'Song e']

    def found(choice):
        return ''.join(song['id'] for song in music.find_songs(songs, choice))

    assert (found('group:g1'), found('song:e'), found('2'), found('2-4'), found('song 1 and 5'), found('4 to 99')) == ('bc', 'e', 'b', 'bcd', 'ae', 'de')
    assert [found(bad) for bad in ('0', '6', 'x', '', 'song:x', 'group:x')] == [''] * 6


def test_group_survives_being_saved():
    assert music.trim_song(grouped('a', 'g'))['group'] == 'g'


class FakeResponse:
    def __init__(self):
        self.embed = self.content = None

    def is_done(self):
        return False

    async def send_message(self, content=None, view=None, ephemeral=False, allowed_mentions=None):
        assert view is None or view.to_components() and not allowed_mentions.users
        self.content, self.embed = content, view and types.SimpleNamespace(description=text_of(view))


async def run_remove(songs, item, playing=None):
    music_cog = full_cog(playing=playing and types.SimpleNamespace(data=playing))
    prefetched = []

    async def prefetch(song):
        prefetched.append(song['id'])

    music_cog.prefetch = prefetch
    player = queue_with(music_cog, songs)
    stops = player.stops
    interaction = FakeInteraction()
    interaction.guild.voice_client = object()
    interaction.response = FakeResponse()
    await music.Music.remove.callback(music_cog, interaction, item)
    await asyncio.sleep(0)
    return [song['id'] for song in player.queue._queue], len(stops), prefetched, interaction.response


async def test_remove_a_group_takes_all_its_songs_and_leaves_the_playing_one():
    songs = [grouped('b', 'g1'), grouped('c', 'g1'), entry('d')]
    left, stops, prefetched, response = await run_remove(songs, 'group:g1', playing=entry('a'))
    assert (left, stops, prefetched) == (['d'], 0, ['d'])
    assert '**📻 g1 (2 songs)**' in response.embed.description


async def test_remove_a_group_that_is_playing_skips_its_song_too():
    left, stops, _, _ = await run_remove([grouped('b', 'g1'), entry('d')], 'group:g1', playing=grouped('a', 'g1'))
    assert (left, stops) == (['d'], 1)


async def test_remove_one_song_leaves_its_duplicate():
    left, stops, _, _ = await run_remove([entry('a'), entry('b'), entry('a')], 'song:a')
    assert (left, stops) == (['b', 'a'], 0)


async def test_remove_something_that_is_gone():
    left, stops, _, response = await run_remove([entry('a')], 'group:gone')
    assert (left, stops) == (['a'], 0)
    assert "isn't in the queue" in response.content


async def test_remove_suggests_items_by_number_and_name():
    music_cog = full_cog()
    queue_with(music_cog, [entry('a'), grouped('b', 'g1'), grouped('c', 'g1')])
    choices = await music_cog.remove_choices(FakeInteraction(), '')
    assert [(c.name, c.value) for c in choices] == [
        ('📻 g1 (2 songs)', 'group:g1'), ('1. Song a', 'song:a'), ('2. Song b', 'song:b'), ('3. Song c', 'song:c')]
    assert [c.value for c in await music_cog.remove_choices(FakeInteraction(), 'G1')] == ['group:g1']


async def test_radio_songs_form_one_group(monkeypatch):
    async def playlist_info(url):
        return {'title': 'Mix', 'entries': [entry('dQw4w9WgXcQ'), entry('b'), entry('c')]}

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    await music_cog.queue_radio(FakeInteraction(), 'https://youtu.be/dQw4w9WgXcQ')
    items = music.queue_items(music_cog.players[1].queue._queue)
    assert [music.item_title(item) for item in items] == ['📻 Song dQw4w9WgXcQ (3 songs)']


async def test_radio_from_the_current_song_leaves_it_out(monkeypatch):
    async def playlist_info(url):
        return {'title': 'Mix', 'entries': [entry('dQw4w9WgXcQ'), entry('b'), entry('c')]}

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    await music_cog.queue_radio(FakeInteraction(), 'https://youtu.be/dQw4w9WgXcQ', include_song=False)
    assert [song['id'] for song in music_cog.players[1].queue._queue] == ['b', 'c']


async def test_join_says_when_the_voice_server_cannot_be_reached():
    sent = []

    async def nothing(**kwargs):
        pass

    async def send(content=None, **kwargs):
        sent.append(content)

    async def connect():
        raise TimeoutError

    music_cog = full_cog()
    channel = SimpleNamespace(name='General', connect=connect, permissions_for=lambda me: discord.Permissions.all(), user_limit=0)
    music_cog.get_player = lambda interaction: SimpleNamespace()
    interaction = SimpleNamespace(
        channel=None,
        response=SimpleNamespace(defer=nothing), followup=SimpleNamespace(send=send),
        guild=SimpleNamespace(voice_client=None, me=None), user=SimpleNamespace(voice=SimpleNamespace(channel=channel)))
    assert await music_cog.join(interaction) is False
    assert "couldn't connect" in sent[-1]


@pytest.mark.parametrize('number, text', [
    (0, '0'), (950, '950'), (1000, '1K'), (29188, '29.2K'), (999_960, '1M'), (3_814_978, '3.8M'), (2_500_000_000, '2.5B'),
])
def test_fmt_count(number, text):
    assert music.fmt_count(number) == text


def test_song_stats_on_a_card(songs):
    facts = {'id': 'a', 'view_count': 3_814_978, 'like_count': 29188, 'comment_count': 0, 'upload_date': '20190920',
             'channel': 'The Movement - Topic', 'by_voice': True}
    assert music.song_stats(facts, 1) == '-# 3.8M views  •  29.2K likes  •  2019  •  played 1 time'
    assert music.artist_line(facts) == 'The Movement'
    # After a restart only the song's info.json has them, and it can't say who queued it
    (songs / 'a.info.json').write_text(json.dumps(facts | {'artists': ['A', 'B'], 'album': 'Set Sail', 'release_year': 2008}))
    kept = {'id': 'a', 'requested_by': 'Me'}
    assert 'A, B' in music.artist_line(kept) and 'Set Sail' in music.artist_line(kept)
    assert music.song_stats(kept, 0).endswith('2008')
    assert 'voice' not in music.queued_by(kept) and 'voice' in music.queued_by(kept | {'by_voice': True})
    # Nothing known
    assert music.artist_line({'id': 'b'}) is None and music.queued_by({}) is None
    assert music.song_stats({'id': 'b'}, 0) == ''


def result(video_id, channel, title=None, duration=200):
    return {'id': video_id, 'title': title or f'Song {video_id}', 'duration': duration, 'channel': channel}


@pytest.mark.parametrize('search, channels, artist', [
    ('bass nectar', ['Bassnectar', 'Bassnectar', 'Just EDM'], 'Bassnectar'),
    ('slightly stupid', ['Slightly Stoopid', 'Surfdog Records', 'Slightly Stoopid - Topic'], 'Slightly Stoopid'),
    ('Mona June', ['Slightly Stoopid', 'Slightly Stoopid'], None),
    ('Oxygen', ['Oxygen', 'Dirty Heads', 'Someone'], None),  # one channel of that name isn't enough
    ('x', [], None), ('x', [None, None], None),
])
def test_find_artist(search, channels, artist):
    assert music.find_artist(search, [{'channel': channel} for channel in channels]) == artist


async def test_an_artist_radio_mixes_their_songs_with_similar_ones(monkeypatch):
    tries = []

    async def extract_info(query, **kwargs):
        return {'entries': [result('a', 'Bass'), result('album', 'Bass', duration=3000), result('b', 'Bass'), result('x', 'Fan')]}

    async def playlist_info(url):
        tries.append(url[-1])
        if tries == ['a']:
            raise RuntimeError('empty')  # YouTube does this now and then
        return {'entries': [result('a', 'Bass'), result('s1', 'Other'), result('s2', 'Third'), result('clip', 'Third', duration=20),
                            result('a2', 'Bass - Topic', 'Bass - Song a (Official Video)')]}

    monkeypatch.setattr(music, 'extract_info', extract_info)
    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    interaction = FakeInteraction()
    await music_cog.queue_radio(interaction, 'bass')
    # The two take turns; the album, the clip and the second copy of "Song a" are left out
    assert [song['id'] for song in music_cog.players[1].queue._queue] == ['a', 's1', 'b', 's2']
    assert 'Artist radio' in interaction.sent[0].description and 'similar artists' in interaction.sent[0].description


@pytest.mark.parametrize('search, names', [
    ('slightly stupid and stick figure reggae', ['slightly stupid', 'stick figure']),
    ('Bassnectar, Tipper & Clozee', ['Bassnectar', 'Tipper', 'Clozee']), ('Stick Figure', ['Stick Figure']), ('drum and bass', ['drum and bass']),
])
def test_artist_names(search, names):
    assert music.artist_names(search) == names
    assert music.radio_topic(search + ' playlists') == search and music.radio_topic('radio') == 'radio'


async def test_a_radio_for_two_artists(monkeypatch):
    async def extract_info(query, **kwargs):
        if ' and ' in query:
            return {'entries': [result('z', 'Fan')]}
        name = 'Slightly Stoopid' if 'stupid' in query else 'Stick Figure'
        return {'entries': [result(f'{name[:2]}{i}', name) for i in range(3)]}

    async def playlist_info(url):
        return {'entries': [result('same', 'Third'), result(url[-3:] + 'x', 'Fourth')]}

    monkeypatch.setattr(music, 'extract_info', extract_info)
    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    interaction = FakeInteraction()
    await music_cog.queue_radio(interaction, 'slightly stupid and stick figure reggae playlists')
    queued = [song['id'] for song in music_cog.players[1].queue._queue]
    assert queued[:2] == ['Sl0', 'St0'] and len(queued) == len(set(queued))
    assert '**Slightly Stoopid + Stick Figure** and similar artists' in interaction.sent[0].description


def test_a_genre_radio_leaves_out_a_mix_unlike_the_others():
    reggae = [[result(f'{i}-{j}', f'Reggae {j}') for j in range(6)] for i in range(3)]
    songs = music.genre_mix([*reggae, [result(f'x{j}', f'Other {j}') for j in range(6)]])
    assert songs and all(song['channel'].startswith('Reggae') for song in songs)
    assert music.genre_mix([]) == [] and len(music.genre_mix([reggae[0]])) == 6


async def test_a_genre_radio_prefers_what_the_mixes_share(monkeypatch):
    async def extract_info(query, **kwargs):
        assert 'Reggae' in query
        return {'entries': [result(f'seed{i}', f'Seed {i}', duration=3600) for i in range(6)] + [result('song', 'X')]}

    async def playlist_info(url):
        seed = url.split('RD')[1]
        assert seed.startswith('seed')
        shared = [result(f's{i}', f'Shared {i}') for i in range(20)] + [result(f'same{i}', 'One Band') for i in range(5)]
        return {'entries': shared + [result(f'{seed}-{i}', f'{seed} {i}') for i in range(20)]}

    monkeypatch.setattr(music, 'extract_info', extract_info)
    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    interaction = FakeInteraction()
    await music_cog.queue_radio(interaction, 'some reggae music')
    queued = [song['id'] for song in music_cog.players[1].queue._queue]
    assert len(queued) == music.BATCH
    found = queued + [song['id'] for song in music_cog.players[1].radio.pool]
    assert len(found) == len(set(found)) == music.POOL_MAX
    assert {f's{i}' for i in range(20)} <= set(found) and sum(song.startswith('same') for song in found) == 2
    assert 'Reggae radio' in interaction.sent[0].description


async def test_a_playlist_by_name_takes_the_first_with_songs(monkeypatch):
    read = []

    async def playlist_info(url):
        read.append(url)
        if 'results?' in url:
            assert 'search_query=road+trip' in url
            return {'entries': [{'url': 'https://www.youtube.com/watch?v=x'}] + [
                {'url': f'https://www.youtube.com/playlist?list={i}'} for i in ('private', 'onemix', 'good', 'more')]}
        name = url.split('=')[1]
        if name == 'private':
            raise RuntimeError('private')
        entries = [entry('mix', 5000)] if name == 'onemix' else [entry(f's{i}') for i in range(120)]
        return {'title': 'Road Trip', 'webpage_url': url, 'playlist_count': 120, 'entries': entries}

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    music_cog = full_cog()
    interaction = FakeInteraction()
    await music_cog.queue_playlist(interaction, 'road trip')
    assert music_cog.players[1].queue.qsize() == 100 and read[-1].endswith('=good')
    assert '100 of 120 songs added' in interaction.sent[0].description

    async def nothing(url):
        return {'entries': []}

    monkeypatch.setattr(music, 'playlist_info', nothing)
    await music_cog.queue_playlist(interaction, 'asdf')
    assert "Couldn't find a playlist" in interaction.status


class FakeStore:
    kube = None

    def __init__(self, state=None):
        self.state = state or {}

    def save(self, state):
        self.state = state

    async def load(self):
        return self.state

    async def flush(self):
        pass


async def test_shutdown_saves_the_position_then_leaves_voice(monkeypatch):
    left = []

    class VC:
        channel = types.SimpleNamespace(id=7)

        async def disconnect(self, force):
            left.append(music_cog.store.state)

    vc = VC()
    music_cog = cog(queued=['b'], playing=types.SimpleNamespace(data=entry('a')))
    music_cog.frozen = False
    music_cog.voice_prefs = {}
    music_cog.store = FakeStore()
    music_cog.bot = types.SimpleNamespace(voice_clients=[vc])
    player = music_cog.players[1]
    player.guild = types.SimpleNamespace(voice_client=vc)
    player.channel = types.SimpleNamespace(id=8)
    player.playback_start_time = music.time.time() - 42.3
    player.task = asyncio.create_task(asyncio.sleep(60))
    await music_cog.shutdown()
    queue = left[0][1]['queue']
    assert [song['id'] for song in queue] == ['a', 'b']
    assert queue[0]['_resume_position'] == pytest.approx(42.3, abs=0.3)
    await asyncio.sleep(0)
    assert player.task.cancelled()
    music_cog.save_state()  # frozen: the saved state is the new replica's now
    assert music_cog.store.state is left[0]


async def test_preload_gets_the_playing_song_and_the_next(monkeypatch):
    music_cog = full_cog()
    music_cog.store = FakeStore({'1': {'queue': [entry('a'), entry('b'), entry('c')]}})
    fetched = []

    async def fetch_song(song):
        fetched.append(song['id'])

    music_cog.fetch_song = fetch_song
    await music_cog.preload()
    assert fetched == ['a', 'b']


async def test_only_the_active_replica_answers_commands():
    import main
    client = types.SimpleNamespace(active=asyncio.Event())
    tree = types.SimpleNamespace(client=client)
    interaction = types.SimpleNamespace(guild=object())
    assert not await main.CommandTree.interaction_check(tree, interaction)
    client.active.set()
    assert await main.CommandTree.interaction_check(tree, interaction)


@pytest.mark.parametrize('title, channel, name, heading', [
    ('Sublime - Pawn Shop (Official Video)', 'SublimeVEVO', 'Sublime - Pawn Shop', 'Pawn Shop'),
    ('Better Man', 'Pepper - Topic', 'Better Man - Pepper', 'Better Man'),
    ('Stick Figure – "Old Sunrise" (Official Music Video)', 'Stick Figure', 'Stick Figure – "Old Sunrise"', 'Old Sunrise'),
    ('Clocks [Official 4K Video] (Live)', 'Coldplay', 'Clocks (Live) - Coldplay', 'Clocks (Live)'),
    ('Song (feat. Someone)', 'X', 'Song (feat. Someone) - X', 'Song (feat. Someone)'),
    ('(Official Video)', 'X', '(Official Video) - X', '(Official Video)'),
    ('AC/DC - Thunderstruck', 'Some Label', 'AC/DC - Thunderstruck', 'AC/DC - Thunderstruck'),
    ('Mine', None, 'Mine', 'Mine'),
])
def test_titles_on_cards(title, channel, name, heading):
    song = {'title': title, 'channel': channel}
    assert music.song_name(song) == name and music.song_heading(song) == heading


def test_a_title_cannot_format_the_card():
    assert music.link('a [b](c) *d*', 'u') == r'[a \[b\](c) \*d\*](u)' and music.decorate('x_y') == r'x\_y'


def test_live_streams_play_from_youtube_and_twitch_once_they_are_on():
    for song in ({'is_live': True}, {'is_live': True, 'extractor_key': 'Youtube'}, {'is_live': True, 'extractor_key': 'TwitchStream'}):
        music.check_length(song)
    with pytest.raises(ValueError, match='only play live streams from'):
        music.check_length({'is_live': True, 'extractor_key': 'Generic'})
    with pytest.raises(ValueError, match="hasn't started"):
        music.check_length({'live_status': 'is_upcoming'})

def test_a_stream_uses_only_its_sound_or_else_the_smallest_picture():
    def kind(name, height, sound, url='https://x/'):
        return {'url': url + name, 'height': height, 'vcodec': 'avc1' if height else 'none', 'acodec': sound}

    big, small, mute, sound = kind('big', 1080, 'mp4a'), kind('small', 144, 'mp4a'), kind('mute', 144, 'none'), kind('sound', None, None)
    assert music.live_sound(big | {'formats': [mute, small, big, sound]}) == 'https://x/sound'
    assert music.live_sound(big | {'formats': [mute, small, big]}) == 'https://x/small'
    with pytest.raises(ValueError, match='sound of that stream'):
        music.live_sound(kind('file', None, None, 'file:///etc/'))

def test_whole_sets_play_from_a_playlist_but_not_on_a_radio():
    entries = [entry('song'), entry('set', 3600), entry('longer', 5401)]
    assert [song['id'] for song in music.playlist_songs(entries)[0]] == ['song']
    songs, skipped = music.playlist_songs(entries, music.PLAYLIST_MAX_SONGS, music.MAX_SONG_SECONDS)
    assert [song['id'] for song in songs] == ['song', 'set'] and skipped == 1
    assert not music.playable(entry('set', 3600)) and music.playable(entry('song'))
