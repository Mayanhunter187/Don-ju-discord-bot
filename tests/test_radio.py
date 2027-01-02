import asyncio
import json
import types

import discord
import pytest

import playercard
import radiomenu
from cogs import music, playlists
from phrases import parse_command
from radio import BATCH, FEWER, LOW, Radio, Taste, vibe_named
from style import panel
from tests.test_voice import ME, names, room, say, song  # noqa: F401 (room is a fixture)

def tune(video_id, artist, title=None):
    return song(video_id, channel=artist, duration=200) | ({'title': title} if title else {})

def ids(songs):
    return [entry['id'] for entry in songs]

def test_a_batch_is_five_in_order_with_few_by_one_artist():
    radio = Radio({'genre': 'Reggae'}, '📻 Reggae')
    assert radio.add([tune(f'a{i}', 'A') for i in range(4)] + [tune(f'x{i}', f'X{i}') for i in range(6)]) == 10
    assert ids(radio.take(Taste())) == ['a0', 'a1', 'x0', 'x1', 'x2']
    assert ids(radio.take(Taste())) == ['a2', 'a3', 'x3', 'x4', 'x5'] and not radio.pool
    # A radio about them plays as many as it found, but never one twice
    radio = Radio({'artists': ['A']}, '📻 A')
    radio.add([tune(f'a{i}', 'A - Topic') for i in range(6)] + [tune('a0', 'A'), tune('again', 'A', 'A - Song a1 (Official Video)')])
    assert ids(radio.take(Taste())) == ['a0', 'a1', 'a2', 'a3', 'a4'] and radio.add([tune('a0', 'A')]) == 0

def test_taste_moves_songs_and_keeps_out_skipped_ones():
    taste = Taste()
    taste.dislike(tune('x0', 'X0'))
    taste.like(tune('other', 'X4'))
    radio = Radio({'genre': 'Reggae'}, 'r')
    radio.add([tune(f'x{i}', f'X{i}') for i in range(6)] + [tune('more', 'X0')])
    assert ids(radio.take(taste)) == ['x4', 'x1', 'x2', 'x3', 'x5']
    taste.like(tune('x0', 'X0'))
    assert not taste.never and not taste.artists.get('x0')
    for _ in range(9):
        taste.dislike(tune('x0', 'X0'))
    assert taste.artists['x0'] == -3 and taste.never == ['x0']

def test_a_radio_survives_a_restart_and_starts_over():
    radio = Radio({'song': 's', 'seeds': ['s']}, 'r', requested_by='Me')
    radio.add([tune(f'x{i}', f'X{i}') for i in range(12)])
    first = radio.take(Taste())
    radio.played(first[0])
    kept = Radio.from_dict(json.loads(json.dumps(radio.to_dict())))
    assert kept.to_dict() == radio.to_dict() and kept.group == first[0]['group'] and kept.good == ['x0']
    kept.take(Taste())
    kept.take(Taste())
    assert not kept.pool and not kept.take(Taste())
    kept.start_over()
    assert ids(kept.take(Taste())) == ['x0', 'x1', 'x2', 'x3', 'x4']

@pytest.fixture
def on(room):  # noqa: F811
    """A radio with plenty of songs, one playing and one waiting."""
    room.player.queue._queue.clear()
    radio = room.player.radio = Radio({'artists': ['Stick Figure'], 'seeds': ['seed']}, '📻 Stick Figure', requested_by='Me')
    radio.add([tune(f's{i}', 'Stick Figure') if i % 2 else tune(f'u{i}', 'Sublime') for i in range(40)])
    playing, waiting = radio.take(Taste(), 2)
    room.player.current = types.SimpleNamespace(data=playing, volume=1, title='Now', webpage_url='u', duration=200, thumbnail=None)
    room.player.playback_start_time = music.time.time() - 5
    room.player.queue.put_nowait(waiting)
    return room

async def settle():
    for _ in range(5):
        await asyncio.sleep(0)

async def test_five_more_when_few_are_left(on):
    assert len(on.queue()) == LOW
    on.music.keep_radio_going(on.player)
    on.music.keep_radio_going(on.player)  # once is enough
    await settle()
    assert len(on.queue()) == LOW + BATCH
    on.music.keep_radio_going(on.player)
    await settle()
    assert len(on.queue()) == LOW + BATCH and len(set(on.queue())) == LOW + BATCH

async def test_it_looks_for_more_and_tries_again(on, monkeypatch):
    monkeypatch.setattr(music, 'RADIO_WAIT', 0)
    tries = []

    async def more_songs(radio):
        tries.append(1)
        if len(tries) < 3:
            raise RuntimeError('YouTube is down')
        return [tune(f'n{i}', f'N{i}') for i in range(20)]

    on.music.more_songs = more_songs
    on.player.radio.pool = []
    on.music.keep_radio_going(on.player)
    await asyncio.sleep(0.05)
    assert on.queue()[1:] == ['n0', 'n1', 'n2', 'n3', 'n4'] and not on.player.radio.filling

async def test_nothing_new_plays_old_ones_again(on, monkeypatch):
    monkeypatch.setattr(music, 'RADIO_WAIT', 0)

    async def more_songs(radio):
        return []

    on.music.more_songs = more_songs
    radio = on.player.radio
    while radio.pool:
        radio.take(Taste())
    on.music.keep_radio_going(on.player)
    await asyncio.sleep(0.05)
    assert len(on.queue()) == LOW + BATCH

async def test_requests_go_before_the_radio(on):
    assert on.player.add([song('wish')]) == 1 and on.player.add([song('wish2')]) == 2
    assert on.queue()[:2] == ['wish', 'wish2'] and len(on.queue()) == 3

@pytest.mark.parametrize('said', ["stop the radio", "skip the playlist", "skip all", "stop", "clear the queue"])
async def test_ending_it_and_undo(on, said):
    radio = on.player.radio
    await say(on, f"Don'Ju, {said}")
    await settle()
    assert on.player.radio is None and not on.queue()
    await say(on, "Don'Ju, undo")
    await settle()
    assert on.player.radio is radio and len(on.queue()) >= 1

async def test_stopping_the_radio_leaves_a_requested_song_on(on):
    on.player.current.data = song('wish')
    stopped = on.guild.voice_client.stopped
    assert 'stopped the radio' not in (said := await say(on, "Don'Ju, stop the radio")) and 'skipped' in said
    assert on.guild.voice_client.stopped == stopped and not on.queue() and on.player.radio is None

async def test_an_early_skip_counts_and_a_late_one_does_not(on):
    playing = on.player.current.data
    await say(on, "Don'Ju, skip")
    assert on.music.taste(9).never == [playing['id']]
    await say(on, "Don'Ju, undo")
    assert not on.music.taste(9).never
    on.player.playback_start_time -= 60
    await say(on, "Don'Ju, skip")
    assert not on.music.taste(9).never and on.player.radio
    await say(on, "Don'Ju, play it again")
    assert on.music.taste(9).artists

async def test_less_of_an_artist(on):
    said = await say(on, "Don'Ju, no more sub lime")
    await settle()
    assert 'no more Sublime' in said and len(on.queue()) == LOW + BATCH  # the one swapped, and the next five
    assert not any(entry['channel'] == 'Sublime' for entry in [*on.player.queue._queue, *on.player.radio.pool])
    on.player.radio = None
    assert "no radio on" in await say(on, "Don'Ju, less Sublime")

async def test_less_is_not_none(on):
    waiting = [tune(f'w{i}', 'Sublime') | {'group': on.player.radio.group} for i in range(4)]
    on.player.queue._queue.extend(waiting)
    said = await say(on, "Don'Ju, less Sublime")
    await settle()
    assert 'less Sublime' in said and 'now and then' in said and on.player.radio.bias == {'Sublime': FEWER}
    for _ in range(3):  # also later on
        songs = [entry['channel'] for entry in on.player.queue._queue]
        assert len(songs) >= BATCH and songs.count('Sublime') in (1, 2)
        on.player.queue._queue.clear()
        on.music.keep_radio_going(on.player, now=True)
        await settle()
    await say(on, "Don'Ju, no more Sublime")
    assert on.player.radio.bias == {'Sublime': -1}

async def test_more_is_mixed_in(on):
    """"I don't want the entire radio to be a sublime. Just elements of that"."""
    async def find_radio(what):
        return types.SimpleNamespace(recipe={'artists': ['Rebelution']}, name='Rebelution', songs=[tune(f'r{i}', 'Rebelution') for i in range(20)])

    on.music.find_radio = find_radio
    await say(on, "Don'Ju, more Rebelution")
    for _ in range(3):
        songs = [entry['channel'] for entry in on.player.queue._queue]
        assert len(songs) >= BATCH and 2 <= songs.count('Rebelution') <= 3
        on.player.queue._queue.clear()
        on.music.keep_radio_going(on.player, now=True)
        await settle()

async def test_more_of_an_artist(on):
    async def find_radio(what):
        assert what == 'KBong'
        return types.SimpleNamespace(recipe={'artists': ['KBong'], 'seeds': ['k0']}, name='KBong', songs=[tune(f'k{i}', 'KBong') for i in range(6)])

    on.music.find_radio = find_radio
    assert 'added KBong to the radio' in await say(on, "Don'Ju, play more KBong")
    await settle()
    assert on.queue() == ['k0', 'k1', 's1', 'u2', 's3']  # mixed in

def test_like_whom():
    assert music.like_whom('chill reggae like Stick Figure') == 'Stick Figure' and music.like_whom('songs like Badfish') == 'Badfish'
    for title in ('Smells Like Teen Spirit', 'Like a Rolling Stone', 'Move like Jagger'):
        assert music.like_whom(title) == title

async def test_saving_and_playing_a_playlist(on, monkeypatch):
    on.player.history = [dict(tune('old', 'A'), group=on.player.radio.group), tune('else', 'B')]
    said = await say(on, "Don'Ju, save this as Road Trip")
    assert 'saved the playlist Road Trip' in said
    [saved] = on.music.song_store.objects['playlists-9.json'].values()
    assert ids(saved['songs']) == ['old', on.player.current.data['id'], *on.queue()] and saved['by'] == ME
    assert set(saved['songs'][0]) <= {'id', 'title', 'webpage_url', 'duration', 'channel'}
    assert '**Road Trip**' in await say(on, "Don'Ju, show the playlists")
    on.player.radio = None
    on.player.queue._queue.clear()

    async def join(interaction):
        return True

    on.music.join = join
    for way in ("play the playlist road trips", "play road trip"):
        on.player.queue._queue.clear()
        assert 'Playlist added' in await say(on, f"Don'Ju, {way}")
        assert len(on.queue()) == 3

async def test_only_the_maker_changes_or_deletes_a_playlist(on):
    library = on.bot.get_cog('Playlists')
    await library.save_as(types.SimpleNamespace(guild=on.guild, user=types.SimpleNamespace(id=5, display_name='Kai')), 'Mine', [tune('a', 'A')])
    assert 'already has a playlist called that' in await say(on, "Don'Ju, save this as mine")
    sent = []

    async def send(content=None, **kwargs):
        sent.append(content)

    async def defer(**kwargs):
        pass

    def person(user_id, manages=False):
        return types.SimpleNamespace(guild=on.guild, user=types.SimpleNamespace(id=user_id), permissions=types.SimpleNamespace(manage_guild=manages),
                                     response=types.SimpleNamespace(defer=defer), followup=types.SimpleNamespace(send=send))

    delete = library.deleteplaylist.callback
    await delete(library, person(ME), 'Mine')
    assert 'Only **Kai**' in sent[-1] and await library.load(9)
    await delete(library, person(5), 'Mines')  # not a guess
    assert "no playlist called that" in sent[-1]
    await delete(library, person(ME, manages=True), 'Mine')
    assert 'Deleted **Mine**' in sent[-1] and not await library.load(9)

async def test_a_store_that_is_down_never_loses_playlists(on):
    await say(on, "Don'Ju, save this as one")
    on.music.song_store.up = False
    assert "can't reach" in await say(on, "Don'Ju, save this as two")
    assert "can't reach" in await say(on, "Don'Ju, show the playlists")
    on.music.song_store.up = True
    await say(on, "Don'Ju, save this as three")
    assert set(on.music.song_store.objects['playlists-9.json']) == {'one', 'three'}

async def test_making_a_playlist(on):
    async def find_radio(what):
        assert what == 'reggae'
        return types.SimpleNamespace(recipe={'genre': 'Reggae'}, name='Reggae', songs=[tune(f'r{i}', f'R{i}') for i in range(40)])

    on.music.find_radio = find_radio
    assert 'made the playlist Reggae' in await say(on, "Don'Ju, make a playlist of reggae")
    assert len(on.music.song_store.objects['playlists-9.json']['reggae']['songs']) == playlists.MADE_SONGS

    async def cached_info(video_id):
        return tune(video_id, 'A') if video_id != 'gone' else None

    on.music.cached_info = cached_info
    on.music.tastes.clear()
    on.music.stats = types.SimpleNamespace(saved={'songs': {'a': 3, 'b': 9, 'c': 1}}, songs=playlists.Counter(d=5), other_songs=playlists.Counter(gone=20, e=2, a=4))
    assert 'made the playlist Most played' in await say(on, "Don'Ju, make a playlist of what we play most")
    assert ids(on.music.song_store.objects['playlists-9.json']['mostplayed']['songs']) == ['b', 'a', 'd', 'e', 'c']

@pytest.mark.parametrize('what, most', [('what we play most', True), ('our favorites', True), ('our most played songs', True), ('the top songs', True), ('what we listen to the most', True),
                                        ('Taylor Swift top songs', False), ('my favorite Queen songs', False),
                                        ('reggae', False), ('Stick Figure', False)])
def test_most_played(what, most):
    assert bool(playlists.MOST_PLAYED.fullmatch(what)) == most

def test_steering_is_not_a_song_title():
    assert parse_command("Don'Ju, play more like this") == ('more', 'this')
    assert parse_command("Don'Ju, play something like this") == ('radio', '')

async def test_the_radio_and_taste_are_saved(on):
    saved = {}
    del on.music.save_state
    on.music.frozen, on.music.store = False, types.SimpleNamespace(save=saved.update)
    on.player.guild.voice_client.channel.id = 5
    on.music.taste(9).dislike(tune('x', 'X'))
    on.music.save_state()
    state = json.loads(json.dumps(saved))['9']
    assert Radio.from_dict(state['radio']).group == on.player.radio.group and Taste.from_dict(state['taste']).never == ['x']
    assert state['queue'][0]['channel']

async def test_requests_are_not_starved_after_a_shuffle(on):
    radio_song = on.player.queue._queue[0]
    on.player.queue._queue.append(song('wish'))
    assert on.player.add([song('wish2')]) == 3
    on.music.keep_radio_going(on.player)
    await settle()
    assert on.queue()[:3] == [radio_song['id'], 'wish', 'wish2'] and len(on.queue()) == 3 + BATCH

async def test_stop_the_radio_leaves_the_playlist_on_top_of_it(on):
    on.player.current.data = song('mine', group='p', group_name='P')
    on.player.add([song('mine2', group='p', group_name='P')])
    await say(on, "Don'Ju, stop the radio")
    assert on.player.radio is None and on.queue() == ['mine2']

async def test_skipping_while_it_looks_for_more(on):
    gate = asyncio.Event()

    async def more_songs(radio):
        await gate.wait()
        return [tune(f'n{i}', f'N{i}') for i in range(20)]

    on.music.more_songs = more_songs
    on.player.radio.pool = on.player.radio.pool[:6]
    on.music.keep_radio_going(on.player)
    await settle()
    on.music.drop(on.player, on.player.from_radio())
    on.music.changed(on.player)
    gate.set()
    await settle()
    await settle()
    assert len(on.queue()) == BATCH

async def test_it_waits_before_trying_again_when_there_is_nothing(on, monkeypatch):
    monkeypatch.setattr(music, 'RADIO_WAIT', 0)
    tries = []

    async def more_songs(radio):
        tries.append(1)
        raise RuntimeError('down')

    on.music.more_songs = more_songs
    on.player.radio.pool, on.player.radio.past = [], []
    on.player.queue._queue.clear()
    on.music.keep_radio_going(on.player)
    await asyncio.sleep(0.05)
    before = len(tries)
    on.music.keep_radio_going(on.player)
    await asyncio.sleep(0.05)
    assert len(tries) == before and not on.player.radio.filling
    on.player.radio.retry_at = 0
    on.music.keep_radio_going(on.player)
    await asyncio.sleep(0.05)
    assert len(tries) > before

async def test_a_radio_whose_songs_fail_gives_up(on):
    for _ in range(music.RADIO_FAILURES - 1):
        await on.player.failed()
    assert on.player.radio
    await on.player.failed()
    assert on.player.radio is None and not on.queue()

async def test_more_of_a_genre_is_mixed_in_even_if_it_was_found_before(on):
    radio = on.player.radio
    late = radio.pool[-3:]

    async def find_radio(what):
        return types.SimpleNamespace(recipe={'genre': 'Dub'}, name='Dub', songs=[*late, tune('d1', 'D1'), tune('d2', 'D2')])

    on.music.find_radio = find_radio
    await say(on, "Don'Ju, play more dub")
    await settle()
    assert on.queue()[0] == late[0]['id'] and len({*on.queue()} & {*ids(late), 'd1', 'd2'}) == 4

def mix_of(monkeypatch, *songs):
    async def song_mix(video_id):
        return {'entries': [tune(video_id, 'whoever'), *songs]}

    monkeypatch.setattr(music, 'song_mix', song_mix)

@pytest.mark.parametrize('said', ["less like this", "no more like this", "less songs like this", "less of this song", "no more of this", "fewer songs like this"])
async def test_less_like_this_skips_it_and_puts_similar_songs_off(on, monkeypatch, said):
    on.player.current.data.update(id='bad', channel='KBong', title='Lit')
    on.player.radio.pool = [tune('sim1', 'A'), tune('kb', 'KBong'), tune('sf', 'Stick Figure'), tune('x1', 'X'), tune('x2', 'Y')]
    on.player.queue._queue.clear()
    on.player.queue._queue.extend(dict(tune(name, artist), group=on.player.radio.group) for name, artist in (('sim2', 'B'), ('kb2', 'KBong'), ('fine', 'C')))
    mix_of(monkeypatch, tune('sim1', 'A'), tune('sim2', 'B'), tune('sf', 'Stick Figure'))
    text = await say(on, f"Don'Ju, {said}")
    assert 'less like Lit - KBong' in text and 'Skipped it' in text and 'new song' in text
    assert on.guild.voice_client.stopped and on.player.dropped[0]['id'] == 'bad'
    assert 'bad' in on.music.taste(9).never and on.player.radio.bias == {'KBong': -1}
    waiting = on.queue()
    assert waiting[0] == 'fine' and not {'kb', 'kb2'} & set(waiting) and 'sf' in waiting[:3]
    assert waiting.index('sf') < min((waiting.index(name) for name in ('sim1', 'sim2') if name in waiting), default=99)

async def test_less_like_this_keeps_the_artist_the_radio_is_about(on, monkeypatch):
    on.player.current.data.update(channel='Stick Figure', title='Bad One')
    mix_of(monkeypatch)
    assert 'Songs like it come later' in await say(on, "Don'Ju, less like this")
    assert not on.player.radio.bias
    assert 'less Stick Figure' in await say(on, "Don'Ju, less of this artist")
    assert on.player.radio.bias == {'Stick Figure': -1}

async def test_more_like_this_goes_by_the_song(on, monkeypatch):
    on.player.current.data.update(id='good', channel='KBong', title='Lit')
    on.player.radio.bias = {'KBong': -1, 'Pepper': 1}
    mix_of(monkeypatch, *(tune(f'm{i}', f'M{i}') for i in range(8)))
    group = on.player.radio.group
    text = await say(on, "Don'Ju, more like this")
    assert 'more like Lit - KBong' in text and '5 new songs up next' in text
    assert on.queue() == ['m0', 'm1', 'm2', 'm3', 'm4'] and on.player.radio.group == group  # the same radio
    assert on.player.radio.bias == {'Pepper': 1} and 'good' in on.player.radio.good

async def test_more_like_this_uses_the_artist_when_youtube_has_no_mix(on, monkeypatch):
    on.player.current.data['channel'] = 'KBong'
    mix_of(monkeypatch)

    async def find_radio(what):
        assert what == 'KBong'
        return types.SimpleNamespace(recipe={'artists': ['KBong'], 'seeds': ['k0']}, name='KBong', songs=[tune(f'k{i}', 'KBong') for i in range(6)])

    on.music.find_radio = find_radio
    assert 'more KBong' in await say(on, "Don'Ju, more like this")
    assert on.queue()[0] == 'k0' and on.player.radio.bias == {'KBong': 1}
    on.player.current = None
    for said in ("more like this", "less like this"):
        assert 'Nothing is playing' in await say(on, f"Don'Ju, {said}")

async def test_the_card_says_who_asked_for_a_song_before_the_radio(on):
    on.player.add([dict(song('wish'), requested_by='Kai_x')])
    text = on.music.player_card(on.player)[0].description
    assert 'Song wish • **Kai\\_x**' in text and text.count(' • **') == 1
    on.player.radio = None
    assert 'Kai' not in on.music.player_card(on.player)[0].description.split('Up next')[1]

async def test_less_of_a_genre_says_it_cannot(on):
    assert "only leave out artists" in await say(on, "Don'Ju, less dubstep")

async def test_steering_while_the_queue_repeats(on):
    on.player.repeat = 'queue'
    on.player.queue._queue.clear()
    on.player.queue._queue.extend(dict(tune(name, artist), group=on.player.radio.group) for name, artist in (('q1', 'Sublime'), ('q2', 'KBong')))
    await say(on, "Don'Ju, no more Sublime")
    await settle()
    assert on.queue() == ['q2']

def test_heard_songs_leave_the_pool_and_old_state_loads():
    radio = Radio.from_dict({'recipe': {'genre': 'Reggae'}, 'name': 'r', 'from_the_future': 1})
    radio.add([tune('a', 'A'), tune('b', 'B')])
    radio.hear([tune('a', 'A')])
    assert ids(radio.pool) == ['b']
    taste = Taste.from_dict({'never': ['x'], 'other': 1})
    for i in range(300):
        taste.count({'id': 'top'})
        taste.count({'id': str(i)})
    assert taste.never == ['x'] and taste.plays['top'] == 300 and len(taste.plays) == 200

async def test_too_much_state_drops_what_can_be_found_again(on, monkeypatch):
    saved = {}
    del on.music.save_state
    on.music.frozen, on.music.store = False, types.SimpleNamespace(save=saved.update)
    on.player.guild.voice_client.channel.id = 5
    monkeypatch.setattr(music, 'STATE_MAX', 3000)
    on.music.save_state()
    assert saved[9]['radio']['pool'] == [] and saved[9]['queue'] and on.player.radio.pool

async def test_the_songs_played_most_here(on):
    library = on.bot.get_cog('Playlists')

    async def cached_info(video_id):
        return tune(video_id, 'A')

    on.music.cached_info = cached_info
    on.music.stats = types.SimpleNamespace(saved={'songs': {'else': 99}}, songs=playlists.Counter(), other_songs=playlists.Counter())
    on.music.taste(9).plays = {'a': 1, 'b': 5, 'c': 2, 'd': 2, 'e': 2}
    assert ids(await library.most_played(9))[0] == 'b'

async def test_names_with_other_numbers_or_markdown(on):
    library = on.bot.get_cog('Playlists')
    who = types.SimpleNamespace(guild=on.guild, user=types.SimpleNamespace(id=5, display_name='Kai'))
    assert await library.save_as(who, '80s [rock](http://x.co)', [tune('a', 'A')]) == '80s rockhttp://x.co'
    await library.save_as(who, '80s rock', [tune('a', 'A')])
    assert await library.find(9, '80 s rocks') and not await library.find(9, '90s rock')

async def test_clear_ends_a_radio_with_nothing_waiting(on):
    on.player.queue._queue.clear()
    await say(on, "Don'Ju, clear the queue")
    assert on.player.radio is None

def test_radios_are_remembered():
    taste = Taste()
    for name in ('a', 'b', 'a', *'cdefghi'):
        taste.started(name, f'search {name}')
    kept = Taste.from_dict(json.loads(json.dumps(taste.to_dict())))
    assert [name for name, _ in kept.radios] == list('acdefghi') and kept.radios[0] == ['a', 'search a']

async def test_the_menu_offers_the_song_the_artist_recent_ones_and_genres(on):
    on.player.current.data.update(channel='KBong - Topic', title='Lit', webpage_url='u')
    on.music.taste(9).started('Reggae', 'Reggae')
    on.music.taste(9).started('Sublime', 'Sublime')
    offered = radiomenu.suggestions(on.music, 9)
    assert [(label, what) for label, what, *_ in offered[:5]] == [
        ('My radio', 'Songs you like, with a few new ones'), ('Lit - KBong', "Like the song that's on"), ('KBong', "The artist that's on"), ('Sublime', 'Played here before'), ('Reggae', 'Played here before')]
    assert [label for label, *_ in offered].count('Reggae') == 1 and offered[1][2] == 'u' and len(offered) <= 25

async def test_the_menu_keeps_genres_and_earlier_radios_apart(on):
    taste = on.music.taste(9)
    for name, search in (('Stick Figure', 'Stick Figure'), ('Reggae', 'Reggae'), ('Sublime', 'Sublime'),
                         ('Paramore - All I Wanted (Official Audio)', 'https://www.youtube.com/watch?v=p')):
        taste.started(name, search)
    genres, before = radiomenu.offered(on.music, 9)
    assert before == [('Songs like Paramore - All I Wanted', 'https://www.youtube.com/watch?v=p'), ('Sublime', 'Sublime')]  # not the one that's on
    assert [label for label, _ in genres] == list(radiomenu.GENRES)
    on.player.radio = Radio({'genre': 'Reggae'}, '📻 Reggae')
    genres, before = radiomenu.offered(on.music, 9)
    assert 'Reggae' not in dict(genres) and ('Stick Figure', 'Stick Figure') in before
    on.player.radio = Radio({'song': 'p'}, '📻 Paramore - All I Wanted (Official Audio)')
    assert 'Songs like Paramore - All I Wanted' not in dict(radiomenu.offered(on.music, 9)[1])
    assert 'Playing now: **songs like Paramore - All I Wanted**' in radiomenu.menu_card(on.music, 9).description
    on.player.radio = Radio({'person': 1, 'seeds': []}, '📻 My radio')
    menu = radiomenu.RadioMenu(on.music, 9)
    assert menu.to_components() and menu.mine not in menu.children
    on.player.radio = None
    assert 'Start a radio' in radiomenu.menu_card(on.music, 9).description and radiomenu.RadioMenu(on.music, 9).to_components()

async def test_picking_from_the_menu_starts_it(on):
    asked, sent = [], []

    async def queue_radio(interaction, search):
        asked.append(search)

    async def join(interaction):
        return True

    async def send(content=None, embed=None, view=None, ephemeral=False):
        sent.append((content or embed.description, view, ephemeral))

    on.music.queue_radio, on.music.join = queue_radio, join
    on.player.current.data['webpage_url'] = 'u'
    interaction = types.SimpleNamespace(guild=on.guild, user=on.user, response=types.SimpleNamespace(send_message=send))
    await music.Music.radio.callback(on.music, interaction)  # without a name
    [(content, menu, private)] = sent
    assert 'Edit radio\nPlaying now: **Stick Figure**' in content and private
    assert [len(row['components']) for row in menu.to_components()] == [5, 1, 3]  # nothing played before, so no list of that
    await menu.mine.callback(interaction)
    [genres] = [item for item in menu.children if isinstance(item, radiomenu.Radios)]
    genres._values = [str(len(genres.radios) - 1)]
    await genres.callback(interaction)
    assert asked == ['my radio', 'Chillout']
    on.user.voice = None
    await genres.callback(interaction)
    assert 'Join a voice channel' in sent[-1][0] and len(asked) == 2

async def test_starting_a_radio_with_nothing_on_plays_the_last_one(on):
    asked = []

    async def queue_radio(interaction, search, include_song=True):
        asked.append(search)
        await interaction.send('ok')

    async def join(interaction):
        return True

    on.music.queue_radio, on.music.join = queue_radio, join
    on.player.current = None
    assert 'Nothing is playing' in await say(on, "Don'Ju, start a radio")
    on.music.taste(9).started('Sublime', 'Sublime')
    await say(on, "Don'Ju, start a radio")
    assert asked == ['Sublime']

async def test_the_card_says_which_radio_is_on(on):
    on.player.radio.bias = {'Sublime': FEWER, 'KBong': 1}
    embed, rows = on.music.player_card(on.player)
    assert embed.description.endswith('\n---\n📻 **Radio:** Stick Figure')
    assert 'Less Sublime  •  More KBong' in radiomenu.menu_card(on.music, 9).description
    assert names(rows) == ['back', 'pause', 'skip', 'more', 'less', 'queue', 'radio', 'playlists', 'options', 'stop']
    assert panel(embed, *rows).to_components() and [button.label for button in rows[1]] == ['More like this', 'Less like this']
    on.player.radio = Radio({'song': 's', 'vibe': 'chill'}, '📻 Pearl Jam - Black (Official Audio)')
    assert on.music.player_card(on.player)[0].description.endswith('📻 **Radio:** songs like Pearl Jam - Black  •  🌊 Chill')
    on.player.radio = None
    assert names(on.music.player_card(on.player)[1]) == ['back', 'pause', 'skip', 'queue', 'radio', 'playlists', 'options', 'stop']

async def test_the_radio_button_says_edit_while_one_is_on(on):
    def label():
        return next(button.label for row in on.music.player_card(on.player)[1] for button in row if button.name == 'radio')

    assert label() == 'Edit radio'
    on.player.radio = None
    assert label() == 'Radio'

async def test_anyone_listening_can_edit_a_radio_someone_else_started(on, monkeypatch):
    on.player.radio.requested_by = 'Me'
    playlists_of(monkeypatch, [])
    friend = types.SimpleNamespace(**{**vars(on.user), 'id': 77, 'mention': '<@77>', 'display_name': 'Friend'})
    interaction, sent = press_of(on)
    interaction.user = friend
    await playercard.Control('radio').callback(interaction)
    assert 'Pick a mood' in sent[0]
    interaction, sent = press_of(on)
    interaction.user = friend
    await radiomenu.RadioMenu(on.music, 9).end.callback(interaction)
    assert not on.player.radio and '<@77>' in on.player.note[0]

async def pick_mood(on, interaction, vibe):
    menu = radiomenu.RadioMenu(on.music, 9)
    await next(button for button in menu.children if getattr(button, 'vibe', None) == vibe).callback(interaction)

def press_of(on, **response):
    """An interaction from the player card, and what was sent back."""
    sent = []
    on.bot.active = asyncio.Event()
    on.bot.active.set()

    async def reply(content=None, embed=None, **kwargs):
        sent.append(content or embed.description)

    done = []

    async def defer(**kwargs):
        assert not done  # Discord takes one answer
        done.append(1)

    async def delete():
        sent.append('deleted')

    answer = types.SimpleNamespace(is_done=lambda: bool(done), send_message=reply, defer=defer)
    return types.SimpleNamespace(client=on.bot, guild=on.guild, channel=on.channel, user=on.user, response=answer,
                                 followup=types.SimpleNamespace(send=reply), delete_original_response=delete), sent

async def test_the_mood_menu_shows_the_mood_and_goes_away(on, monkeypatch):
    on.player.radio.recipe['vibe'] = 'old'
    green = [button.label for button in radiomenu.RadioMenu(on.music, 9).children if getattr(button, 'style', None) == discord.ButtonStyle.green]
    assert green == ['Throwbacks']
    interaction, sent = press_of(on)
    await playercard.Control('mood').callback(interaction)
    assert 'Pick a mood' in sent[0]  # from a card before the update
    playlists_of(monkeypatch, [])
    interaction, sent = press_of(on)
    await pick_mood(on, interaction, 'deep')
    assert sent[0] == 'deleted' and 'stays as it was' in sent[1] and on.player.radio.recipe['vibe'] == 'old'
    interaction, sent = press_of(on)
    on.user.voice = None
    await pick_mood(on, interaction, 'deep')
    assert len(sent) == 1 and 'Join my voice' in sent[0]

async def test_the_radio_menu_stops_it_or_starts_one_like_the_song(on):
    def labels():
        menu = radiomenu.RadioMenu(on.music, 9)
        assert menu.to_components()
        return [item.label for item in menu.children if isinstance(item, discord.ui.Button)]

    assert 'Stop the radio' in labels() and 'Songs like this one' not in labels()
    interaction, sent = press_of(on)
    await radiomenu.RadioMenu(on.music, 9).end.callback(interaction)
    assert sent[0] == 'deleted' and not on.player.radio and '<@1>' in on.player.note[0]
    assert labels() == ['Songs I like', 'Type an artist or song', 'Songs like this one']
    asked = []

    async def more(music, press, what):
        asked.append(what)

    on.music.more = types.SimpleNamespace(callback=more)
    await radiomenu.RadioMenu(on.music, 9).like.callback(press_of(on)[0])
    assert asked == ['this']
    on.player.current.data['is_live'] = True
    assert labels() == ['Songs I like', 'Type an artist or song']

async def test_keep_playing_songs_like_this_starts_a_radio(on, monkeypatch):
    async def join(press):
        return True

    on.music.join = join
    on.player.radio = None
    on.player.queue._queue.clear()
    on.player.current.data.update(id='now', title='Black', channel='Pearl Jam', webpage_url='https://www.youtube.com/watch?v=nownownowno')
    mix_of(monkeypatch, *(tune(f'm{i}', f'M{i}') for i in range(8)))
    [keep] = on.music.player_card(on.player)[1][1]
    assert keep.label == 'Keep playing songs like this'
    await keep.callback(press_of(on)[0])
    assert on.player.radio and on.queue()[:2] == ['m0', 'm1'] and on.player.note[0].startswith('**<@1>**') and 'More songs like this' in on.player.note[0]
    assert '**Radio:** songs like' in on.music.player_card(on.player)[0].description

async def test_a_radio_started_by_voice_is_on_the_card(on, monkeypatch):
    async def find_radio(what):
        return types.SimpleNamespace(recipe={'genre': what}, name=what, title='Radio', description='', songs=[tune(f'r{i}', f'R{i}') for i in range(20)], seed=None)

    async def join(interaction):
        return True

    on.music.find_radio, on.music.join = find_radio, join
    playlists_of(monkeypatch, [tune(f'c{i}', f'C{i}') for i in range(30)])
    for said, line in (("play some reggae", '**Radio:** Reggae'), ("make it more chill", '**Radio:** Reggae  •  🌊 Chill')):
        await say(on, f"Don'Ju, {said}")
        assert on.music.player_card(on.player)[0].description.endswith(line)

def playlists_of(monkeypatch, songs):
    looked = []

    async def find_playlists(search):
        looked.append(search)
        return [f'{search} {i}' for i in range(5)]

    async def playlist_info(url):
        return {'entries': [dict(entry) for entry in songs]}

    monkeypatch.setattr(music, 'find_playlists', find_playlists)
    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    return looked

async def test_a_vibe_swaps_the_songs_and_stays(on, monkeypatch):
    looked = playlists_of(monkeypatch, [tune(f'c{i}', f'C{i}') for i in range(30)])
    on.player.radio.recipe = {'genre': 'Reggae'}
    on.player.add([song('wish')])
    interaction, _ = press_of(on)
    await pick_mood(on, interaction, 'chill')
    await settle()
    assert looked == ['chill Reggae'] and on.player.radio.recipe == {'genre': 'Reggae', 'vibe': 'chill'}
    assert on.queue()[0] == 'wish' and len(on.queue()) == 6 and all(name[0] == 'c' for name in on.queue()[1:])
    assert on.player.note[0].startswith('**<@1>**') and 'Mood: chill' in on.player.note[0] and '5 new songs' in on.player.note[0]
    assert all(entry['id'][0] == 'c' for entry in on.player.radio.pool)  # the next ones too
    await on.music.find_more(on.player.radio)
    assert looked == ['chill Reggae'] * 2
    assert Radio.from_dict(json.loads(json.dumps(on.player.radio.to_dict()))).recipe['vibe'] == 'chill'

    async def genre_songs(genre):
        return [tune(f'n{i}', f'N{i}') for i in range(20)]

    on.music.genre_songs = genre_songs
    assert 'set the mood to normal' in await say(on, "Don'Ju, back to normal")
    assert 'vibe' not in on.player.radio.recipe and on.queue()[1][0] == 'n'

async def test_a_vibe_without_songs_changes_nothing(on, monkeypatch):
    playlists_of(monkeypatch, [])
    before, recipe = on.queue(), dict(on.player.radio.recipe)
    assert 'stays as it was' in await say(on, "Don'Ju, make it more upbeat")
    assert on.queue() == before and on.player.radio.recipe == recipe
    on.player.radio = None
    interaction, sent = press_of(on)
    await playercard.Control('mood').callback(interaction)
    assert 'Start a radio' in sent[0]

async def test_what_a_vibe_looks_for(on, monkeypatch):
    def topics(recipe, name='📻 Lit'):
        return on.music.topics(Radio(recipe, name))

    assert topics({'artists': ['A', 'B'], 'seeds': []}) == ['A', 'B'] and topics({'song': 's', 'topic': 'KBong'}) == ['KBong']
    assert topics({'song': 's'}) == ['Lit']  # from before vibes
    for i in range(4):
        on.music.people.feel(ME, tune(f'k{i}', f'K{i % 2}'), 3)
    assert set(topics({'person': ME, 'seeds': []})) == {'K0', 'K1'}
    playlists_of(monkeypatch, [tune(f'c{i}', f'C{i}') for i in range(9)])
    songs = await on.music.vibe_songs(Radio({'person': ME, 'seeds': []}, 'r'), 'old')
    assert len(songs) == 9 and all(entry['new'] for entry in songs)

def test_vibe_names():
    assert [vibe_named(said) for said in ('Chill', 'upbeat music', 'old school', 'deep cuts', 'normal', 'chill reggae', 'Chillout', '')] == [
        'chill', 'upbeat', 'old', 'deep', '', None, None, None]

async def test_options_go_back_to_the_player(on):
    last = playercard.options_panel(on.music, 9).to_components()[0]['components'][-1]['components']
    assert [button['label'] for button in last] == ['Back to the player']
    interaction, sent = press_of(on)
    await playercard.Control('close').callback(interaction)
    assert sent == ['deleted'] and on.player.note is None  # nobody else needs to hear about it

async def test_options_are_made_again_after_a_press(on):
    interaction, _ = press_of(on)
    views = []

    async def edit_message(view):
        views.append(view)

    interaction.response.edit_message = edit_message
    interaction.message = types.SimpleNamespace(flags=types.SimpleNamespace(ephemeral=True))
    await playercard.Control('repeat', on.player).callback(interaction)
    assert on.player.repeat == 'song'
    labels = [item.label for item in views[0].walk_children() if getattr(item, 'label', None)]
    assert 'Repeat: song' in labels

async def test_the_last_vibe_picked_wins(on, monkeypatch):
    slow = asyncio.Event()

    async def more_songs(radio):
        vibe = radio.recipe.get('vibe')
        if vibe == 'chill':
            await slow.wait()
        return [tune(f'{vibe}{i}', f'{vibe}{i}') for i in range(20)]

    on.music.more_songs = more_songs
    first = asyncio.ensure_future(pick_mood(on, press_of(on)[0], 'chill'))
    await settle()
    await pick_mood(on, press_of(on)[0], 'old')
    slow.set()
    await first
    assert on.player.radio.recipe['vibe'] == 'old' and all(name.startswith('old') for name in on.queue())

async def test_going_back_and_forth_between_vibes_never_runs_dry(on, monkeypatch):
    playlists_of(monkeypatch, [tune(f'c{i}', f'C{i}') for i in range(12)])
    for _ in range(6):
        for vibe in ('chill', 'upbeat'):
            await on.music.set_vibe(playercard.Press(press_of(on)[0]), vibe)
            assert len(on.queue()) >= BATCH and len(set(on.queue())) == len(on.queue())
            on.player.queue._queue.popleft()
    assert not any(entry['id'][0] in 'su' for entry in on.player.radio.past)

async def test_a_vibe_while_the_queue_repeats_replaces_the_songs(on, monkeypatch):
    playlists_of(monkeypatch, [tune(f'c{i}', f'C{i}') for i in range(30)])
    on.player.repeat = 'queue'
    for vibe in ('chill', 'upbeat', 'old'):
        await on.music.set_vibe(playercard.Press(press_of(on)[0]), vibe)
    assert len(on.queue()) == BATCH

def many_sets(search, count=6):
    return [{'id': f'set{i}', 'title': f'DJ {i} | Boiler Room: City', 'channel': 'Boiler Room', 'duration': 3600} for i in range(count)]

async def test_a_kind_of_set_is_not_just_the_first_one(on, monkeypatch):
    asked = []

    async def extract_info(what, **kwargs):
        return {'entries': many_sets(what)}

    async def song_mix(video_id):
        asked.append(video_id)
        return {'entries': [tune(f'{video_id}-{i}', f'{video_id}{i}') for i in range(5)]}

    monkeypatch.setattr(music, 'extract_info', extract_info)
    monkeypatch.setattr(music, 'song_mix', song_mix)
    found = await on.music.find_radio('boiler room')
    assert found.name == 'Boiler Room' and len(set(asked)) == music.GENRE_SEEDS and 'song' not in found.recipe
    assert len({song['id'].split('-')[0] for song in found.songs[:4]}) == 4  # one of each in turn
    assert radiomenu.search_of(Radio(found.recipe, found.name)) == 'Boiler Room'
    assert not music.sets_named('DJ 1 Boiler Room', many_sets('')) and not music.sets_named('boiler room', many_sets('', 2))

async def test_what_people_add_stays_on_the_radio(on, monkeypatch):
    async def find_radio(what):
        return types.SimpleNamespace(recipe={'topic': 'Boiler Room', 'seeds': ['s1']}, name='Boiler Room', songs=[tune(f'b{i}', f'DJ {i}') for i in range(20)])

    async def genre_songs(genre):
        return [tune(f'g{i}', f'G{i}') for i in range(6)]

    async def topic_songs(seeds):
        return [tune(f'n{i}', f'N{i}') for i in range(6)]

    on.music.find_radio, on.music.genre_songs, on.music.topic_songs = find_radio, genre_songs, topic_songs
    radio = on.player.radio
    radio.recipe, radio.name = {'genre': 'Reggae'}, '📻 Reggae'
    text = await say(on, "Don'Ju, add more boiler room to this radio")
    assert 'added Boiler Room to the radio' in text and 'Mixed in with Reggae from now on' in text
    assert sum(name.startswith('b') for name in on.queue()) == 4 and 'Reggae + Boiler Room' in music.radio_line(radio)
    assert [song['id'] for song in (await on.music.more_songs(radio))[:4]] == ['g0', 'n0', 'g1', 'n1']  # also when it looks for more
    radio = on.player.radio = Radio.from_dict(radio.to_dict())
    on.music.keep_radio_going = lambda player: None
    assert 'took Boiler Room off the radio' in await say(on, "Don'Ju, less boiler room")
    assert not any(name.startswith('b') for name in [*on.queue(), *ids(radio.pool)]) and radio.recipe == {'genre': 'Reggae', 'added': []}

def test_adding_what_it_plays_already_changes_nothing():
    for recipe in ({'genre': 'Reggae'}, {'artists': ['KBong', 'Lit'], 'seeds': []}):
        radio = Radio(recipe, 'r')
        radio.mix_in('x', {'artists': ['kbong']} if 'artists' in recipe else {'genre': 'Reggae'})
        assert radio.recipe == recipe
    for name in 'abcda':
        radio.mix_in(name, {'genre': name})
    assert [more['name'] for more in radio.recipe['added']] == ['c', 'd', 'a']
