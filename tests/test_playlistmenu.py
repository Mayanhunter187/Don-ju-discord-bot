import types

import pytest

import playercard
from cogs.music import PLAYLIST_MAX_SONGS
from style import panel
from tests.test_radio import ids, on, tune  # noqa: F401 (on is a fixture)
from tests.test_voice import ME, room, say  # noqa: F401 (room is a fixture)

KAI = 5


class Someone:
    """Presses buttons of the menu, and has what it shows."""
    def __init__(self, on, user_id=ME, manages=False):  # noqa: F811
        self.on, self.manages = on, manages
        self.user = types.SimpleNamespace(id=user_id, display_name='Kai' if user_id == KAI else 'Me', voice=on.user.voice, mention=f'<@{user_id}>')
        self.embed = self.view = self.form = None
        self.told = []

    def interaction(self):
        done = []

        async def defer(**kwargs):
            assert not done  # Discord takes one answer
            done.append(1)

        async def change(content=None, embed=None, view=None):
            self.embed, self.view = embed, view
            if content:
                self.told.append(content)
            if view:
                assert view.to_components() and len(embed.description) <= 4096

        async def edit(**kwargs):
            await defer()
            await change(**kwargs)

        async def modal(form):
            await defer()
            self.form = form

        async def message(content=None, **kwargs):
            await defer()
            self.told.append(content)

        async def send(content=None, **kwargs):
            assert done
            self.told.append(content)

        async def delete():
            self.view = None

        on = self.on  # noqa: F811
        return types.SimpleNamespace(
            guild=on.guild, channel=on.channel, user=self.user, client=on.bot, permissions=types.SimpleNamespace(manage_guild=self.manages),
            response=types.SimpleNamespace(defer=defer, edit_message=edit, send_modal=modal, send_message=message, is_done=lambda: bool(done)),
            followup=types.SimpleNamespace(send=send), edit_original_response=change, delete_original_response=delete)

    async def open(self):
        library = self.on.bot.get_cog('Playlists')
        await library.playlists.callback(library, self.interaction())
        return self

    def labels(self):
        return [item.label for item in self.view.children if hasattr(item, 'label')]

    async def press(self, label):
        button = next(item for item in self.view.children if getattr(item, 'label', None) == label)
        assert not button.disabled
        await button.callback(self.interaction())

    async def pick(self, *values):
        menu = next(item for item in self.view.children if hasattr(item, 'options'))
        assert set(values) <= {option.value for option in menu.options}
        menu._values = list(values)
        await menu.callback(self.interaction())

    async def fill(self, *values):
        for field, value in zip(self.form.fields, values, strict=True):
            field._value = value
        await self.form.on_submit(self.interaction())


@pytest.fixture
async def trip(on):  # noqa: F811
    """A playlist of 20 songs that Kai made."""
    async def join(interaction):
        await interaction.response.defer()
        return True

    on.music.join = join
    await on.bot.get_cog('Playlists').save_as(Someone(on, KAI).interaction(), 'Road Trip', [tune(f't{i}', f'T{i}') for i in range(20)])
    return on


def kept(on, key='roadtrip'):  # noqa: F811
    return ids(on.music.song_store.objects['playlists-9.json'][key]['songs'])


async def test_opening_and_playing_one(trip):
    me = await Someone(trip).open()
    assert "Your server's playlists" in me.embed.description and me.labels() == ["Save what's on", "Make a new one"]
    await me.pick('roadtrip')
    assert '20 songs  •  by Kai' in me.embed.description and '`15.` ' in me.embed.description and '`16.` ' not in me.embed.description
    assert me.labels() == ['Play', 'Shuffle play', 'Add this song', 'All playlists', 'Previous songs', 'Next songs']  # not theirs to change
    await me.press('Next songs')
    assert '`20.` ' in me.embed.description and 'Page 2 of 2' in me.embed.description
    trip.player.radio = None
    trip.player.queue._queue.clear()
    await me.press('Play')
    assert trip.queue() == [f't{i}' for i in range(20)] and me.view is None
    await me.open()
    await me.pick('roadtrip')
    trip.player.queue._queue.clear()
    await me.press('Shuffle play')
    assert sorted(trip.queue()) == sorted(kept(trip)) and trip.queue() != kept(trip)


async def test_playing_needs_a_voice_channel(trip):
    me = await Someone(trip).open()
    await me.pick('roadtrip')
    me.user.voice = None
    await me.press('Play')
    assert 'Join a voice channel' in me.told[-1]


async def test_anyone_adds_the_song_that_is_on(trip):
    me = await Someone(trip).open()
    await me.pick('roadtrip')
    await me.press('Add this song')
    assert kept(trip)[-1] == trip.player.current.data['id'] and 'Added **' in me.embed.description and '`21.` ' in me.embed.description
    await me.press('Add this song')
    assert 'in it already' in me.told[-1] and len(kept(trip)) == 21
    trip.player.current = None
    await me.press('Add this song')
    assert 'Nothing is playing' in me.told[-1]


async def test_adding_by_voice(trip):
    assert 'Added to Road Trip' in await say(trip, "Don'Ju, add this to my road trips")
    assert len(kept(trip)) == 21
    assert 'in it already' in await say(trip, "Don'Ju, add this song to the road trip playlist")
    assert "don't know a playlist called **gym**" in await say(trip, "Don'Ju, add this to gym")
    assert 'Say which playlist' in await say(trip, "Don'Ju, add this to the playlist")
    full = trip.music.song_store.objects['playlists-9.json']['roadtrip']
    full['songs'] = [tune(f'f{i}', 'F') for i in range(PLAYLIST_MAX_SONGS)]
    assert "It's full" in await say(trip, "Don'Ju, add this to road trip")


async def test_the_maker_removes_renames_and_deletes(trip):
    library = trip.bot.get_cog('Playlists')
    kai = await Someone(trip, KAI).open()
    await kai.pick('roadtrip')
    await kai.press('Next songs')
    await kai.press('Remove songs')
    await kai.press('Never mind')
    await kai.press('Remove songs')
    await kai.pick('0', '1', '2', '3', '4')  # the whole second page
    assert kept(trip) == [f't{i}' for i in range(15)] and 'Took out 5 songs' in kai.embed.description and '`15.` ' in kai.embed.description
    await kai.press('Remove songs')
    await kai.pick(*map(str, range(15)))
    assert 'Delete the playlist instead' in kai.told[-1] and len(kept(trip)) == 15
    await kai.press('Never mind')

    await library.save_as(Someone(trip).interaction(), 'Gym', [tune('g', 'G')])
    await kai.press('Rename')
    await kai.fill('GYM')
    assert 'already a playlist called that' in kai.told[-1]
    await kai.fill('Beach *days*')
    assert set(await library.load(9)) == {'gym', 'beachdays'} and 'Beach days' in kai.embed.description
    await kai.press('Delete')
    await kai.press('Keep it')
    await kai.press('Delete')
    await kai.press('Delete it')
    assert set(await library.load(9)) == {'gym'} and 'Deleted **Beach days**' in kai.embed.description


async def test_others_cannot_change_it_unless_they_manage_the_server(trip):
    library = trip.bot.get_cog('Playlists')
    for work in (library.delete(Someone(trip).interaction(), 'roadtrip'), library.rename(Someone(trip).interaction(), 'roadtrip', 'x'),
                 library.take_out(Someone(trip).interaction(), 'roadtrip', ['t0'])):
        with pytest.raises(ValueError, match='Only'):
            await work
    boss = await Someone(trip, manages=True).open()
    await boss.pick('roadtrip')
    assert 'Delete' in boss.labels() and len(kept(trip)) == 20


async def test_saving_and_making_from_the_menu(trip):
    me = await Someone(trip).open()
    await me.press("Save what's on")
    await me.fill('Tonight')
    assert kept(trip, 'tonight') and "Saved what's on now" in me.embed.description and 'Rename' in me.labels()
    await me.press('All playlists')
    await me.press("Save what's on")
    await me.fill('tonight')
    assert 'already have a playlist called **Tonight**' in me.told[-1]  # not overwritten by accident

    async def find_radio(what):
        if what == 'nothing':
            raise ValueError("I don't know that.")
        return types.SimpleNamespace(recipe={'genre': 'Reggae'}, name='Reggae', songs=[tune(f'r{i}', f'R{i}') for i in range(40)])

    trip.music.find_radio = find_radio
    await me.press('Make a new one')
    await me.fill('nothing', '')
    assert "don't know that" in me.told[-1] and 'Make a new one' in me.labels()  # the menu is back
    await me.press('Make a new one')
    await me.fill('reggae', '')
    assert len(kept(trip, 'reggae')) == 25 and 'Made it' in me.embed.description
    for name, told in (('', None), ('REGGAE', 'already have a playlist called **Reggae**')):
        await me.press('All playlists')
        await me.press('Make a new one')
        await me.fill('reggae', name)
        assert 'Reggae 2' in me.embed.description if not told else told in me.told[-1]
    assert set(await trip.bot.get_cog('Playlists').load(9)) == {'roadtrip', 'tonight', 'reggae', 'reggae2'}


async def test_when_it_is_gone_or_the_store_is_down(trip):
    me = await Someone(trip).open()
    await me.pick('roadtrip')
    await trip.bot.get_cog('Playlists').delete(Someone(trip, KAI).interaction(), 'roadtrip')
    for label in ('Play', 'Add this song', 'Next songs'):
        await me.press(label)
        assert 'no playlist called that' in me.told[-1]
    trip.music.song_store.up = False
    await me.press('All playlists')
    assert "can't reach" in me.told[-1]
    await me.open()
    assert "can't reach" in me.told[-1]


async def test_a_full_server_and_long_titles_fit(trip):
    library = trip.bot.get_cog('Playlists')
    long = [tune(f'{i:011}', 'A', '*' * 200) | {'webpage_url': f'https://www.youtube.com/watch?v={i:011}'} for i in range(20)]
    for i in range(49):
        await library.save_as(Someone(trip).interaction(), f'{i:02}' + 'x' * 58, long)
    me = await Someone(trip).open()
    assert [len(item.options) for item in me.view.children if hasattr(item, 'options')] == [25, 25]
    await me.pick('00' + 'x' * 58)
    await me.press('Remove songs')


async def test_the_button_on_the_card_opens_it(trip):
    me = Someone(trip)
    await playercard.Control('playlists').callback(me.interaction())
    assert "Your server's playlists" in me.embed.description


async def test_only_what_was_shown_is_deleted(trip):
    kai = await Someone(trip, KAI).open()
    await kai.pick('roadtrip')
    me = await Someone(trip).open()
    await me.pick('roadtrip')
    await me.press('Add this song')
    await kai.press('Delete')
    assert 'It has 21 songs' in kai.embed.description  # not the 20 it had when Kai opened it
    trip.player.current.data = tune('later', 'L')
    await me.press('Add this song')
    await kai.press('Delete it')
    assert 'I kept it' in kai.told[-1] and len(kept(trip)) == 22
    await kai.press('Keep it')
    await kai.press('Delete')
    await kai.press('Delete it')
    assert not await trip.bot.get_cog('Playlists').load(9)


async def test_a_failed_write_changes_nothing(trip):
    kai = await Someone(trip, KAI).open()
    await kai.pick('roadtrip')
    trip.music.song_store.writes = False
    await kai.press('Add this song')
    assert "can't reach" in kai.told[-1]
    await kai.press('Delete')
    await kai.press('Delete it')
    assert "can't reach" in kai.told[-1]
    trip.music.song_store.writes = True
    assert len(kept(trip)) == len((await trip.bot.get_cog('Playlists').load(9, fresh=False))['roadtrip']['songs']) == 20


async def test_adding_by_voice_when_it_cannot(trip):
    library = trip.bot.get_cog('Playlists')
    await library.save_as(Someone(trip).interaction(), 'Party playlist', [tune('p', 'P')])
    assert 'Added to Party playlist' in await say(trip, "Don'Ju, add this to the party playlist")
    trip.player.current.data['is_live'] = True
    assert 'live stream' in await say(trip, "Don'Ju, add this to road trip")
    library.seen.clear()
    trip.music.song_store.up = False
    assert "can't reach" in await say(trip, "Don'Ju, add this to road trip")


async def test_names_that_do_not_fit_a_menu(trip):
    with pytest.raises(ValueError, match='too long'):
        await trip.bot.get_cog('Playlists').save_as(Someone(trip).interaction(), '\u0130' * 60, [tune('a', 'A')])


async def test_the_queue_button_switches_the_card(trip):
    player = trip.player
    shown = []

    async def show_card():
        shown.append(trip.music.player_card(player))

    player.show_card = show_card
    trip.player.add([tune('asked', 'Someone', 'Wanted')])
    for i in range(12):
        player.queue.put_nowait(tune(f'r{i}', f'R{i}') | {'group': player.radio.group, 'group_name': player.radio.name})
    await playercard.Control('queue').callback(Someone(trip).interaction())
    embed, rows = shown[-1]
    text = embed.description
    assert player.show_queue and '### ' in text and 'Queue' in text and '0:05 / 3:20' in text
    assert '`1.` ' in text and 'Wanted' in text and '`11.` ' in text and 'and 3 more in it' in text  # the radio's songs are listed too
    assert [button.label for button in rows[0]] == ['Pause', 'Skip', 'Shuffle']
    assert [button.label for button in rows[1]] == ['Back to now playing', 'Play or remove a song']
    assert panel(embed, *rows).to_components()
    player.say('Shuffled by someone')
    assert 'Shuffled by someone' in trip.music.player_card(player)[0].description
    await playercard.Control('nowplaying').callback(Someone(trip).interaction())
    assert not player.show_queue and 'Now playing' in shown[-1][0].description


async def test_a_long_queue_fits_on_the_card(trip):
    trip.player.queue._queue.clear()
    trip.player.show_queue = True
    for i in range(100):
        trip.player.queue.put_nowait(tune(f'{i:011}', 'A', '*' * 200) | {'webpage_url': f'https://www.youtube.com/watch?v={i:011}', 'group': f'g{i // 12}', 'group_name': '*' * 80})
    embed, _ = trip.music.player_card(trip.player)
    assert len(embed.description) <= 3900 and 'more song' in embed.description and 'left' in embed.description
