"""Streams that are live: they play straight from their address and have no end."""
import types

import pytest

from cogs import music
from people import ASKED
from tests.test_radio import on, tune  # noqa: F401 (on is a fixture)
from tests.test_voice import ME, play_through, room, say, song  # noqa: F401 (room is a fixture)

def stream(video_id='live', **extra):
    return song(video_id, ext='mp4', is_live=True, **extra)

@pytest.fixture
def youtube(monkeypatch):
    """What YouTube says about the stream; each lookup is counted."""
    says = types.SimpleNamespace(data=stream(url='https://x/sound', acodec=None, vcodec='none'), lookups=0)

    async def song_info(url):
        says.lookups += 1
        if isinstance(says.data, Exception):
            raise says.data
        return dict(says.data)

    monkeypatch.setattr(music, 'song_info', song_info)
    monkeypatch.setattr(music, 'live_urls', {})
    monkeypatch.setattr(music, 'LIVE_WAIT', 0)
    return says

def fetch(room, info):  # noqa: F811
    room.music.fetch_locks = {}
    return room.music.fetch_song(info)

async def test_it_is_looked_up_once_and_not_downloaded(room, youtube, monkeypatch):  # noqa: F811
    made = []
    monkeypatch.setattr(music.discord, 'FFmpegPCMAudio', lambda where, **options: made.append((where, options)) or music.discord.AudioSource())
    info = music.trim_song(stream())
    assert info['is_live']  # also after a restart
    assert await fetch(room, info) == 'live' and await fetch(room, info) == 'live' and youtube.lookups == 1
    music.YTDLSource.create_from_data(info, seek_offset=500)
    [(where, options)] = made
    assert where == 'https://x/sound' and '-reconnect' in options['before_options'] and '-ss' not in options['before_options']
    music.live_urls['live'] = ('old', music.time.monotonic() - music.LIVE_URL_SECONDS - 1)
    await fetch(room, info)
    assert youtube.lookups == 2 and music.live_urls['live'][0] == 'https://x/sound'

async def test_a_stream_that_ended_plays_as_the_recording(room, youtube):  # noqa: F811
    youtube.data = song('live', ext='webm', duration=3600, is_live=False)

    async def fetch_file(info):
        return 'download'

    room.music._fetch_song = fetch_file
    info = stream()
    assert await fetch(room, info) == 'download' and not info['is_live'] and info['ext'] == 'webm'
    youtube.data = song('live', ext='webm', duration=6000)
    with pytest.raises(ValueError, match='too long'):
        await fetch(room, stream())

@pytest.mark.parametrize('lasted, still_on, stopped, joins', [(100, True, False, True), (5, True, False, False), (100, False, False, False), (100, True, True, False)])
async def test_it_joins_again_when_it_breaks_off(room, youtube, lasted, still_on, stopped, joins):  # noqa: F811
    if not still_on:
        youtube.data = RuntimeError('gone')
    if stopped:
        async def song_info(url):
            room.player.loading = None
            return youtube.data

        music.song_info = song_info
    before = room.queue()
    assert await room.player.join_again(stream(), lasted) == joins
    assert room.queue() == (['live'] if joins else []) + before and room.player.loading is None and not room.player.rejoining
    assert youtube.lookups == (music.LIVE_TRIES if not still_on else 1 if joins else 0)
    assert bool(room.player.note) == (not joins and not stopped)

async def test_the_loop_joins_again_then_goes_on(room, monkeypatch):  # noqa: F811
    room.player.put_front([stream()])
    asked = []

    async def join_again(self, entry, lasted):
        asked.append(entry['id'])
        if len(asked) == 1:
            self.put_front([entry])
        return len(asked) == 1

    def ended(player, n):
        player.join_again = types.MethodType(join_again, player)
        return n == 3

    assert await play_through(room, monkeypatch, ended) == [('live', 0), ('live', 0), ('a', 0)]
    assert [entry['id'] for entry in room.player.history] == ['live']

async def test_the_card_and_controls_of_a_stream(room):  # noqa: F811
    room.player.current.data, room.player.current.duration = stream(), None
    text = room.music.player_card(room.player)[0].description
    assert '🔴 **LIVE**' in text and '<t:' in text and 'when you skip the stream' in text
    assert "nowhere to jump" in await say(room, "Don'Ju, go to 1:30")
    assert 'LIVE' in await say(room, "Don'Ju, show the queue")
    room.player.pause()
    stopped = room.guild.voice_client.stopped
    await say(room, "Don'Ju, resume")  # goes back to what's on now
    assert room.queue()[0] == 'live' and room.guild.voice_client.stopped == stopped + 1

async def test_nobody_learns_from_a_stream(room):  # noqa: F811
    room.music.people.feel(ME, stream(), ASKED)
    room.player.there = [ME]
    room.music.heard(room.player, stream(), 4000)
    taste = room.music.taste(9)
    taste.like(stream(channel='X'))
    taste.dislike(stream(channel='X'))
    taste.count(stream())
    assert not room.music.people.waiting and not taste.never and not taste.plays and not taste.artists

@pytest.mark.parametrize('said', ["go back", "jump to song 2", "skip"])
async def test_choosing_something_else_while_it_joins_again(room, youtube, monkeypatch, said):  # noqa: F811
    room.player.history = [song('old')]
    room.player.current = None
    vc = room.guild.voice_client
    vc.is_playing = lambda: False

    async def song_info(url):
        await say(room, f"Don'Ju, {said}")
        return youtube.data

    monkeypatch.setattr(music, 'song_info', song_info)
    assert not await room.player.join_again(stream(), 100)
    assert room.queue()[0] == {'go back': 'old', 'jump to song 2': 'b', 'skip': 'a'}[said] and 'live' not in room.queue()

@pytest.mark.parametrize('repeat', ['song', 'queue'])
async def test_a_stream_that_is_over_is_not_repeated(room, monkeypatch, repeat):  # noqa: F811
    room.player.put_front([stream()])
    room.player.repeat = repeat
    assert await play_through(room, monkeypatch, lambda player, n: n == 2) == [('live', 0), ('a', 0)]
    assert 'live' not in room.queue()

async def test_the_recording_starts_at_the_beginning(room, monkeypatch):  # noqa: F811
    async def fetch_song(info):
        info['is_live'] = False
        return 'download'

    room.player.put_front([stream()])
    room.player.seek_position = 500
    assert await play_through(room, monkeypatch, lambda player, n: True, fetch_song) == [('live', 0)]


async def test_streams_and_a_radio_in_the_queue(on):  # noqa: F811
    def stream(video_id):
        return tune(video_id, 'NASA') | {'duration': None, 'is_live': True}

    player = on.player
    player.add([stream('iss'), tune('asked', 'Me')])
    plain, full = on.music.player_card(player)[0].description, on.music.queue_card(player, []).description
    assert '`1.` Song iss - NASA • `LIVE`' in plain and '`2.` Song asked' in plain  # before the radio's
    assert '• `LIVE`' in full and '`3.` **📻 Stick Figure (1 song)**' in full
    assert 'without the live streams' in full and ' left' not in full and 'when you skip' not in full
    player.current.data = stream('lofi')
    player.current.duration = None
    for text in (on.music.player_card(player)[0].description, on.music.queue_card(player, []).description):
        assert '**Up next**, when you skip the stream or it ends' in text
    library = on.bot.get_cog('Playlists')
    assert [entry['id'] for entry in library.on_now(9)] == ['asked', player.from_radio()[0]['id']]
