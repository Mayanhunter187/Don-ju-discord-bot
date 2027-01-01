"""The queue's menu, the search results and /help."""
import types

import discord

import queuemenu
from cogs import help as help_cog
from cogs import music
from guide import BASICS, GUIDE
from tests.test_radio import on, press_of, tune  # noqa: F401
from tests.test_voice import room  # noqa: F401 (the fixture on needs it)


def lists(menu):
    return [[option.label for option in item.options] for item in menu.children]


async def choose(menu, which, interaction, *places):
    picker = menu.children[which]
    picker._values = [str(place) for place in places]
    await picker.callback(interaction)


async def test_playing_and_removing_from_the_queue_menu(on):  # noqa: F811
    same = tune('twice', 'Me')
    on.player.add([dict(same), tune('b', 'Me'), dict(same)])  # one song can be in the queue twice
    menu = queuemenu.QueueMenu(on.music, 9)
    assert menu.to_components() and lists(menu)[1][:3] == ['1. Song twice - Me', '2. Song b - Me', '3. Song twice - Me']
    assert any('📻' in label for label in lists(menu)[0]) and not any('📻' in label for label in lists(menu)[1])
    interaction, _ = press_of(on)
    await choose(menu, 1, interaction, 1, 2)
    assert on.queue()[0] == 'twice' and 'b' not in on.queue() and on.queue().count('twice') == 1
    assert on.player.note[0].startswith('**<@1>**') and 'Removed 2 songs' in on.player.note[0] and [song['id'] for song in on.player.dropped] == ['b', 'twice']
    interaction, sent = press_of(on)
    await choose(menu, 1, interaction, 1)  # an old menu, and that one is gone
    assert "isn't in the queue anymore" in sent[0]
    on.guild.voice_client = on.guild.voice_client or types.SimpleNamespace()
    menu = queuemenu.QueueMenu(on.music, 9)
    last = len(lists(menu)[1])
    wanted = on.queue()[-1]
    await choose(menu, 0, press_of(on)[0], len(lists(menu)[0]) - 1)
    assert on.queue()[0] == wanted and len(on.queue()) == last and 'Jumped ahead' in on.player.note[0]


async def test_an_empty_or_long_queue_in_the_menu(on):  # noqa: F811
    on.player.queue._queue.clear()
    menu = queuemenu.QueueMenu(on.music, 9)
    assert menu.to_components() and all(item.disabled for item in menu.children)
    on.player.add([tune(f's{i}', 'Me', 'x' * 200) for i in range(40)])
    menu = queuemenu.QueueMenu(on.music, 9)
    assert menu.to_components() and [len(labels) for labels in lists(menu)] == [25, 25] and 'the first 25' in menu.children[1].placeholder


async def test_search_results_are_numbered():
    found = [{'title': 'A *song* ' + 'x' * 200, 'url': f'https://www.youtube.com/watch?v={i}', 'channel': 'Some_channel', 'length': '3:00', 'is_cached': i == 1} for i in range(5)]
    embed = music.search_card('so*ng', found)
    assert len(embed.description) < 4000 and '`5.` **[' in embed.description and embed.description.count('Starts at once') == 1
    assert 'so\\*ng' in embed.description and 'Some\\_channel  •  3:00' in embed.description
    edits, queued, me = [], [], object()

    async def edit(**kwargs):
        edits.append(kwargs)

    async def queue_song(interaction, url):
        queued.append(url)

    async def defer():
        pass

    view = music.SearchView(types.SimpleNamespace(queue_song=queue_song), me, found, types.SimpleNamespace(edit=edit))
    rows = [[button['label'] for button in row['components']] for row in view.to_components()]
    assert rows == [['1', '2', '3', '4', '5'], ['Cancel']]
    await view.on_timeout()
    assert edits[0]['view'] is None and 'closed' in edits[0]['embed'].description
    button = next(item for item in view.children if item.label == '2')
    await button.callback(types.SimpleNamespace(user=me, response=types.SimpleNamespace(defer=defer)))
    assert queued == [found[1]['url']] and view.is_finished()


async def test_help_has_every_command():
    listed = {name.split()[0] for _, _, commands in help_cog.TOPICS.values() for name, _ in commands}
    text = str(help_cog.TOPICS)
    for command in music.Music.__cog_app_commands__:
        assert command.name in listed or f'/{command.name}' in text or command.name == 'cache', command.name
    for voice in (True, False):
        menu = help_cog.HelpMenu(voice)
        assert menu.to_components() and ('voice' in menu.topics) == voice and len(help_cog.start_card(voice).description) < 4000
    shown = []

    async def edit_message(embed, view):
        shown.append((embed.description, view))

    menu = help_cog.HelpMenu(True)
    menu.pick._values = ['voice']
    await menu.pick.callback(types.SimpleNamespace(response=types.SimpleNamespace(edit_message=edit_message)))
    assert GUIDE in shown[0][0] and len(shown[0][0]) < 4096 and [option.value for option in menu.pick.options if option.default] == ['voice']
    assert len(BASICS) < len(GUIDE) / 3 and isinstance(menu.pick, discord.ui.Select)
