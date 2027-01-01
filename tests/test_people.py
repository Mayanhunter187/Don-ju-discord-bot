import asyncio
import itertools
import json
import types

import pytest

import people
import radiomenu
import tastecard
from cogs import music
from people import ASKED, FINISHED, HALF_LIFE, LESS, REPLAYED, SKIPPED, People, PersonTaste, Together, unknown_to
from phrases import MY_RADIO, parse_command
from radio import Radio, Taste
from tests.test_radio import ids, on, settle, tune  # noqa: F401 (on is a fixture)
from tests.test_stats import Store
from tests.test_voice import ME, room, say  # noqa: F401 (room is a fixture)

BROTHER = 77

def test_points_add_up_and_fade():
    taste = PersonTaste()
    taste.feel(tune('a', 'Sublime'), ASKED, now=1000)
    taste.feel(tune('b', 'Sublime - Topic'), FINISHED, now=1000)
    assert taste.points(taste.artists['sublime'], 1000) == 4 and taste.points(taste.songs['a'], 1000) == 3
    assert taste.points(taste.artists['sublime'], 1000 + HALF_LIFE) == 2
    # What's new counts more than what's old
    taste.feel(tune('c', 'Sublime'), ASKED, now=1000 + HALF_LIFE)
    assert taste.points(taste.artists['sublime'], 1000 + HALF_LIFE) == 5
    for _ in range(50):
        taste.feel(tune('a', 'Sublime'), ASKED, now=1000)
    assert taste.points(taste.songs['a'], 1000) == people.MOST

def test_a_skip_outweighs_having_let_it_play():
    taste = PersonTaste()
    for _ in range(5):
        taste.feel(tune('a', 'A'), FINISHED)
    taste.feel(tune('a', 'A'), SKIPPED)
    assert taste.disliked == {'a'} and taste.top_songs() == [] and taste.top_artists() == ['A']
    taste.feel(tune('a', 'A'), ASKED)  # asking for it does the opposite
    assert not taste.disliked and ids(taste.top_songs()) == ['a']

def test_it_keeps_what_says_most(monkeypatch):
    monkeypatch.setattr(people, 'SONGS_KEPT', 3)
    taste = PersonTaste()
    for video_id, points in (('a', ASKED), ('b', FINISHED), ('c', SKIPPED), ('d', ASKED)):
        taste.feel(tune(video_id, video_id), points)
    assert set(taste.songs) == {'a', 'c', 'd'}
    assert PersonTaste.from_dict(json.loads(json.dumps(taste.to_dict()))).to_dict() == taste.to_dict()

def test_forgetting_a_song_or_an_artist():
    taste = PersonTaste()
    taste.feel(tune('a', 'A'), ASKED)
    taste.feel(tune('b', 'A'), ASKED)
    taste.feel(tune('c', 'C'), ASKED)
    taste.forget_song('a')
    assert set(taste.songs) == {'b', 'c'} and round(taste.artist('A')) == 3
    taste.forget_song('c')
    assert taste.top_artists() == ['A']
    taste.forget_artist('A')
    assert not taste.songs and not taste.artists

def liking(artist, *songs, points=ASKED):
    taste = PersonTaste()
    for video_id in songs:
        taste.feel(tune(video_id, artist), points)
    return taste

def test_a_call_leans_to_what_they_share():
    one, two = liking('A', 'a1', 'a2'), liking('A', 'a3')
    two.feel(tune('b1', 'B'), ASKED)
    both = Together(Taste(), [one, two])
    assert both.score(tune('x', 'A')) > both.score(tune('x', 'B')) > both.score(tune('x', 'C')) == 0
    # What one of them keeps skipping comes last, however much the other likes it
    for video_id in ('s1', 's2', 's3', 's4'):
        two.feel(tune(video_id, 'A'), SKIPPED)
    both = Together(Taste(), [one, two])
    assert both.score(tune('x', 'A')) == -3 and both.never == {'s1', 's2', 's3', 's4'}
    # On their own it isn't
    assert Together(Taste(), [one]).score(tune('x', 'A')) > 0

def test_a_song_the_server_skipped_plays_for_who_likes_it():
    server = Taste(never=['a1', 'z'])
    assert Together(server, [liking('A', 'a1')]).never == {'z'} and Together(server, []).never == {'a1', 'z'}

async def test_both_bots_add_to_the_same_list():
    store = Store()
    main, test = People(store), People(store)
    await asyncio.gather(main.load([ME]), test.load([ME]))
    main.feel(ME, tune('a', 'A'), ASKED)
    test.feel(ME, tune('b', 'B'), ASKED)
    await main.save()
    await test.save()
    assert set(store.objects['taste-1.json']['songs']) == {'a', 'b'} and not main.waiting[ME]
    await main.save()  # nothing is counted twice
    assert store.objects['taste-1.json']['songs']['a']['points'] == ASKED
    assert set(main.taste(ME).songs) == {'a'}  # until it looks again
    main.read_at.clear()
    assert await main.load([ME]) and set(main.taste(ME).songs) == {'a', 'b'}

async def test_nothing_is_lost_while_the_store_is_down():
    store = Store()
    store.up = False
    known = People(store)
    known.feel(ME, tune('a', 'A'), ASKED)
    assert not await known.load([ME])
    await known.save()
    assert ids(known.taste(ME).top_songs()) == ['a'] and not await known.forget(ME)
    store.up = True
    await known.save()
    assert set(store.objects['taste-1.json']['songs']) == {'a'}

async def test_what_comes_in_while_saving_waits_for_the_next_time():
    store = Store()
    known = People(store)
    write = store.write_json

    async def slow(key, data):
        known.feel(ME, tune('b', 'B'), ASKED)
        return await write(key, data)

    store.write_json = slow
    known.feel(ME, tune('a', 'A'), ASKED)
    await known.save()
    assert [event[0]['id'] for event in known.waiting[ME]] == ['b'] and set(known.taste(ME).songs) == {'a', 'b'}

async def test_a_slow_store_does_not_hold_up_the_radio(monkeypatch):
    monkeypatch.setattr(people, 'LOAD_TIMEOUT', 0.01)
    store = Store()

    async def never(key):
        await asyncio.sleep(60)

    store.read_json = never
    known = People(store)
    assert not await known.load([ME]) and ME in known.tried_at

async def test_taking_back_a_skip():
    known = People(Store())
    known.feel(ME, tune('a', 'A'), FINISHED)
    known.feel(ME, tune('a', 'A'), SKIPPED)
    known.take_back(ME, tune('a', 'A'), SKIPPED)
    assert ids(known.taste(ME).top_songs()) == ['a'] and known.taste(ME).artist('A') == pytest.approx(1)
    # Stored already: then it's as if nothing was said, not a like
    known.feel(ME, tune('b', 'B'), LESS)
    await known.save()
    known.take_back(ME, tune('b', 'B'), LESS)
    assert not known.taste(ME).disliked and ids(known.taste(ME).top_songs()) == ['a'] and abs(known.taste(ME).artist('B')) < 0.01
    # A song they liked is liked as before
    known.feel(ME, tune('a', 'A'), SKIPPED)
    await known.save()
    known.take_back(ME, tune('a', 'A'), SKIPPED)
    assert ids(known.taste(ME).top_songs()) == ['a'] and known.taste(ME).artist('A') == pytest.approx(1, abs=0.02)
    # One they made it forget meanwhile stays forgotten
    known.feel(ME, tune('c', 'C'), SKIPPED)
    await known.forget(ME)
    known.take_back(ME, tune('c', 'C'), SKIPPED)
    assert not known.taste(ME).songs and not known.taste(ME).artists

async def test_taking_back_a_skip_while_it_is_being_stored():
    store = Store()
    known = People(store)
    write = store.write_json

    async def slow(key, data):
        known.take_back(ME, tune('a', 'A'), SKIPPED)
        return await write(key, data)

    known.feel(ME, tune('a', 'A'), SKIPPED)
    store.write_json = slow
    await known.save()
    store.write_json = write
    await known.save()
    assert not PersonTaste.from_dict(store.objects['taste-1.json']).disliked and not known.sending

def test_forgetting_a_song_keeps_the_dislike_of_its_artist():
    taste = liking('A', 's1', 's2', 's3', points=SKIPPED)
    taste.feel(tune('a', 'A'), ASKED)
    taste.forget_song('a')
    assert taste.avoided() == ['A']

def test_a_song_that_cannot_be_played_is_not_kept():
    taste = PersonTaste()
    taste.feel({'id': 'long', 'title': 'Live set'}, ASKED)
    assert not taste.songs

# ---- in the bot

def feelings(on, user_id=ME):  # noqa: F811
    return [(entry.get('id') or entry['channel'], points) for entry, points, *_ in on.music.people.waiting.get(user_id, [])]

async def test_it_learns_from_what_people_do(on):  # noqa: F811
    playing = on.player.current.data
    await say(on, "Don'Ju, play it again")
    await say(on, "Don'Ju, skip")
    await say(on, "Don'Ju, undo")
    assert feelings(on) == [(playing['id'], REPLAYED)]
    await say(on, "Don'Ju, skip")
    on.player.playback_start_time -= 60
    await say(on, "Don'Ju, skip")  # late, so it says nothing
    await say(on, "Don'Ju, less Sublime")  # less isn't dislike
    await say(on, "Don'Ju, no more Sublime")
    assert feelings(on) == [(playing['id'], REPLAYED), (playing['id'], SKIPPED), ('Sublime', LESS)]

async def test_a_finished_song_counts_for_who_was_there(on):  # noqa: F811
    def someone(user_id, **extra):
        return types.SimpleNamespace(id=user_id, bot=False, **extra)

    members = on.guild.voice_client.channel.members
    members += [someone(BROTHER), someone(5, voice=types.SimpleNamespace(self_deaf=True)), someone(6)]  # 6 came in later
    done = tune('x', 'X')
    on.player.cut = False
    on.player.there = [ME, BROTHER, 5]
    on.music.heard(on.player, done, 3)  # it broke off
    on.player.repeat = 'song'
    on.music.heard(on.player, done, 200)
    on.player.repeat = 'off'
    on.player.cut = True
    on.music.heard(on.player, done, 200)
    assert not on.music.people.waiting
    on.player.cut = False
    on.music.heard(on.player, done, 199)
    assert feelings(on) == feelings(on, BROTHER) == [('x', FINISHED)] and not any(feelings(on, other) for other in (5, 6, 99))

async def test_asking_for_a_song_counts_but_not_a_random_one(on, monkeypatch):  # noqa: F811
    async def cached_info(video_id):
        return tune(video_id, 'Sublime')

    on.music.cached_info = cached_info
    interaction = music_interaction(on)
    await on.music.queue_song(interaction, 'https://www.youtube.com/watch?v=aaaaaaaaaaa')
    await on.music.queue_song(interaction, 'https://www.youtube.com/watch?v=bbbbbbbbbbb', wanted=False)
    assert feelings(on) == [('aaaaaaaaaaa', ASKED)] and on.queue()[:2] == ['aaaaaaaaaaa', 'bbbbbbbbbbb']

def music_interaction(on):  # noqa: F811
    from cogs import voice
    return voice.VoiceInteraction(on.bot, on.guild, on.channel, on.user, 'x')

@pytest.fixture
def mine(on, monkeypatch):  # noqa: F811
    """Someone who likes ten songs, and a YouTube that knows new ones."""
    for i in range(10):
        on.music.people.feel(ME, tune(f'k{i}', f'K{i}'), ASKED)

    new = itertools.count()

    async def song_mix(video_id):
        return {'entries': [tune('k1', 'K1'), *(tune(f'n{i}', f'N{i}') for i in itertools.islice(new, 20))]}

    async def join(interaction):
        return True

    monkeypatch.setattr(music, 'song_mix', song_mix)
    on.music.join = join
    on.player.history = []
    return on

async def test_my_radio_is_four_known_songs_to_a_new_one(mine):
    said = await say(mine, "Don'Ju, play my radio")
    await settle()
    radio = mine.player.radio
    assert "Your own radio" in said and radio.name == "📻 Me's radio" and radio.recipe['person'] == ME
    first = mine.queue()[:5]
    assert [video_id[0] for video_id in first] == ['k', 'k', 'k', 'k', 'n']
    assert not mine.music.taste(9).radios  # someone else's "start a radio" doesn't play it
    # After a restart it still knows whose it is, and what they like comes again after a while
    radio = mine.player.radio = Radio.from_dict(json.loads(json.dumps(radio.to_dict())))
    played, searches = [*first], []
    for _ in range(12):
        mine.music.bring_back(radio)
        if radio.runs_low(5):
            searches.append(1)
            await mine.music.find_more(radio)
        played += ids(radio.take(mine.music.together(mine.guild, radio)))
    assert len(searches) <= 4
    assert len(played) == 65 and sum(video_id[0] == 'k' for video_id in played[25:]) >= 15
    assert all(played[i] not in played[max(i - 15, 0):i] for i in range(len(played)))

async def test_with_enough_songs_it_stays_four_to_one(mine):
    for i in range(10, 40):
        mine.music.people.feel(ME, tune(f'k{i}', f'K{i}'), ASKED)
    found = await mine.music.my_radio(mine.user)
    radio = Radio(found.recipe, found.name)
    radio.add_favourites(found.songs)
    searches = []
    for _ in range(15):
        mine.music.bring_back(radio)
        if radio.runs_low(5):
            searches.append(1)
            await mine.music.find_more(radio)
        assert [video_id[0] for video_id in ids(radio.take(mine.music.together(mine.guild, radio)))].count('k') >= 4

async def test_a_new_song_they_like_is_not_new_anymore(mine):
    mine.music.people.feel(ME, dict(tune('n1', 'N1'), new=True), FINISHED)
    assert not any(song.get('new') for song in mine.music.people.taste(ME).top_songs())

async def test_a_saved_playlist_goes_before_my_radio(mine):
    songs = [tune('p1', 'P')]
    mine.music.song_store.objects['playlists-9.json'] = {'mymix': {'name': 'My mix', 'by': 1, 'by_name': 'Me', 'songs': songs}}
    await say(mine, "Don'Ju, play my mix")
    assert 'p1' in mine.queue()
    lists = mine.music.song_store.objects['playlists-9.json']
    lists['songs'] = dict(lists.pop('mymix'), name='songs', songs=[tune('p2', 'P')])  # how voice control saves "my songs"
    mine.bot.get_cog('Playlists').seen.clear()
    await say(mine, "Don'Ju, play my songs")
    assert 'p2' in mine.queue()
    await say(mine, "Don'Ju, play my favorites")
    assert mine.player.radio.recipe['person'] == ME

async def test_a_misheard_name_is_not_a_favourite(on):  # noqa: F811
    await say(on, "Don'Ju, less talking please")
    assert not feelings(on)

async def test_leaving_saves_what_was_learned(on):  # noqa: F811
    on.music.people.feel(ME, tune('a', 'A'), ASKED)
    await on.music.save_people()
    assert 'taste-1.json' in on.music.song_store.objects

async def test_my_radio_minds_who_else_is_there(mine):
    mine.music.people.feel(BROTHER, tune('k3', 'K3'), SKIPPED)
    mine.guild.voice_client.channel.members.append(types.SimpleNamespace(id=BROTHER, bot=False))
    found = await mine.music.my_radio(mine.user)
    radio = Radio(found.recipe, found.name)
    radio.add(found.songs)
    assert 'k3' not in ids(radio.take(mine.music.together(mine.guild, radio), 30))

async def test_more_like_this_works_on_my_radio(mine):
    await say(mine, "Don'Ju, play my radio")

    async def songs_like(song):
        return [tune(f'm{i}', f'M{i}') for i in range(20)]

    mine.music.songs_like = songs_like
    await say(mine, "Don'Ju, more like this")
    assert mine.queue() == ['m0', 'm1', 'm2', 'm3', 'm4']

async def test_my_radio_says_when_it_knows_too_little(on):  # noqa: F811
    on.music.people.feel(ME, tune('a', 'A'), ASKED)
    radio = on.player.radio
    with pytest.raises(ValueError, match="don't know what you like yet"):
        await on.music.my_radio(on.user)
    on.music.people.stored.clear()
    on.music.people.read_at.clear()
    on.music.song_store.up = False
    with pytest.raises(ValueError, match="can't reach"):
        await on.music.my_radio(on.user)
    assert on.player.radio is radio

async def test_my_radio_plays_without_youtube(mine, monkeypatch):
    async def down(video_id):
        raise RuntimeError('YouTube is down')

    monkeypatch.setattr(music, 'song_mix', down)
    assert len((await mine.music.my_radio(mine.user)).songs) == 10

def test_new_songs_are_new_to_them():
    taste = liking('A', 'a1')
    for video_id in ('s1', 's2'):
        taste.feel(tune(video_id, 'Bad'), SKIPPED)
    assert ids(unknown_to(taste, [tune('a1', 'A'), tune('again', 'A', 'A - Song a1 (Lyrics)'), tune('b', 'Bad'), tune('n', 'N')])) == ['n']

@pytest.mark.parametrize('said, expected', [
    ("play my radio", ('myradio', '')), ("start my radio please", ('myradio', '')), ("my radio", ('myradio', '')),
    ("play my music", ('myradio', '')), ("play my favorite songs", ('myradio', '')), ("play something I like", ('myradio', '')),
    ("play some music I'd like", ('myradio', '')), ("change the radio to my radio", ('myradio', '')), ("switch to my radio", ('myradio', '')),
    ("what do I like", ('taste', '')), ("what's my taste", ('taste', '')), ("show me my taste in music", ('taste', '')),
    ("what kind of music do I like", ('taste', '')), ("stop my radio", ('skip', 'radio')),
    ("play what I like about you", ('play', 'what I like about you')), ("play my girl", ('play', 'my girl')),
    ("play that's what I like", ('play', "that's what I like")), ("play the one I love", ('play', 'the one I love')),
    ("play my playlist road trip", ('playlist', 'road trip')), ("play my favorite things", ('play', 'my favorite things')),
])
def test_phrases(said, expected):
    command, argument = parse_command(f"Don'Ju, {said}")
    assert (command, argument if command != 'myradio' else '') == expected

# ---- the card

def pressed(on, sent):  # noqa: F811
    async def send(content=None, *, embed=None, view=None, ephemeral=False):
        assert ephemeral
        sent.append((embed.description if embed else content, view))

    async def edit(*, embed, view):
        view.to_components()
        sent.append((embed.description, view))

    async def defer(**kwargs):
        pass

    return types.SimpleNamespace(guild=on.guild, user=on.user, followup=types.SimpleNamespace(send=send), edit_original_response=edit,
                                 response=types.SimpleNamespace(defer=defer, edit_message=edit))

async def test_the_card_shows_what_it_knows_and_forgets(on):  # noqa: F811
    sent = []
    known = on.music.people
    interaction = pressed(on, sent)
    await music.Music.mytaste.callback(on.music, interaction)
    assert "don't know yet" in sent[-1][0] and sent[-1][1] is None
    for video_id in ('a1', 'a2'):
        known.feel(ME, tune(video_id, 'A_A'), ASKED)
        known.feel(ME, tune('s' + video_id, 'Bad'), SKIPPED)
    known.feel(ME, tune('b1', 'B'), ASKED)
    await music.Music.mytaste.callback(on.music, interaction)
    text, menu = sent[-1]
    assert '**Artists**\nA\\_A, B' in text and '**You keep skipping**\nBad' in text and 'Song a1' in text and menu.to_components()

    async def press(button, choice=None):
        if choice is not None:
            menu.pick._values = [str([label for label, *_ in menu.offered].index(choice))]
        await button.callback(interaction)
        return sent[-1][0]

    assert '**You keep skipping**' not in await press(menu.pick, 'Bad')
    text = await press(menu.pick, 'A_A')
    assert 'Forgot A\\_A' in text and 'Song a1' not in text and 'Song b1' in text
    assert set(on.music.song_store.objects['taste-1.json']['artists']) == {'b'}
    on.music.song_store.up = False
    assert "can't reach" in await press(menu.pick, 'B') and 'Song b1' in sent[-1][0]
    on.music.song_store.up = True
    assert "can't be undone" in await press(menu.start_over) and 'Song b1' in await press(menu.keep_it)
    await press(menu.start_over)
    assert "don't know yet" in await press(menu.forget_all) and not menu.children
    assert on.music.song_store.objects['taste-1.json'] == {'artists': {}, 'songs': {}}

async def test_voice_does_not_show_it_to_everyone(on):  # noqa: F811
    assert '/mytaste' in await say(on, "Don'Ju, what do I like?")

async def test_the_menus_offer_my_radio(mine, monkeypatch):
    assert radiomenu.suggestions(mine.music, 9)[0][2] == MY_RADIO
    asked = []

    async def start(music_cog, interaction, search, include_song=True):
        asked.append(search)

    monkeypatch.setattr(radiomenu, 'start', start)
    for i in range(12):  # the menu holds 25
        for artist in range(3):
            mine.music.people.feel(ME, tune(f'z{i}{artist}', f'Z{i}'), SKIPPED)
    menu = tastecard.TasteMenu(mine.music, ME)
    assert len(menu.offered) <= 25 and menu.to_components() and 'Stays off your radio' in tastecard.taste_card(mine.music, mine.music.people.taste(ME)).description
    await menu.play.callback(None)
    assert asked == [MY_RADIO]


def test_a_whole_set_is_liked_but_not_played_on_a_radio():
    taste = PersonTaste()
    for video_id, duration in (('song', 200), ('set', 3600)):
        taste.feel({'id': video_id, 'title': video_id, 'duration': duration, 'channel': 'DJ', 'webpage_url': 'x'}, ASKED)
    assert {song['id'] for song in taste.top_songs()} == {'song', 'set'}
    assert [song['id'] for song in taste.favourites(5)] == ['song']
