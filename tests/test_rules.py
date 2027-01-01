"""Who may change the music, what happens to a song nobody waits for, and that nothing fails silently."""
import asyncio
import types

import discord
import pytest

import pressed
import queuemenu
import radiomenu
from cogs import music
from playercard import Control
from style import panel
from tests.fakes import text_of
from tests.test_radio import on, press_of  # noqa: F401
from tests.test_voice import room, song  # noqa: F401

PLAYER_LOOP = music.MusicPlayer.player_loop  # the fixture takes it away


def command(room, name, *, user=None, guild=True, kind=discord.InteractionType.application_command):  # noqa: F811
    """A typed command, and what its sender was told."""
    told = []

    async def send(content=None, *, embed=None, view=None, ephemeral=False, **kwargs):
        told.append(content or (text_of(view) if view else embed.description))

    async def nothing(**kwargs):
        pass

    answer = types.SimpleNamespace(send_message=send, defer=nothing, is_done=lambda: False)
    return types.SimpleNamespace(guild=room.guild if guild else None, user=user or room.user, channel=room.channel, client=room.bot, type=kind,
                                 command=types.SimpleNamespace(name=name, qualified_name=name), response=answer,
                                 followup=types.SimpleNamespace(send=send)), told


def stranger(channel=None):
    return types.SimpleNamespace(id=5, display_name='Stranger', mention='<@5>', voice=channel and types.SimpleNamespace(channel=channel))


async def test_only_listeners_change_the_music(room):  # noqa: F811
    elsewhere = stranger(types.SimpleNamespace(id=77, name='Elsewhere'))
    for cmd in room.music.__cog_app_commands__:
        for person in (stranger(), elsewhere):
            interaction, told = command(room, cmd.name, user=person)
            may = await room.music.interaction_check(interaction)
            assert may == (cmd.name in music.OPEN_TO_ALL), cmd.name
            assert may or 'Join my voice channel first' in told[0] and 'General' in told[0]
        assert await room.music.interaction_check(command(room, cmd.name)[0])
    # Nobody has the bot yet, so the commands say what's needed themselves
    vc, room.guild.voice_client = room.guild.voice_client, None
    assert await room.music.interaction_check(command(room, 'play', user=stranger())[0])
    room.guild.voice_client = vc
    interaction, told = command(room, 'playlists', user=elsewhere)  # a menu comes here too
    interaction.channel = types.SimpleNamespace(id=1234)
    assert not await room.music.join(interaction) and 'Join my voice' in told[0] and room.player.channel is room.channel
    interaction.response.is_done = lambda: True  # the menu closed already
    assert not await room.music.join(interaction) and 'Join my voice' in told[1]


async def playing(room, fetch):  # noqa: F811
    """The real player loop, with this in place of the download."""
    async def ready():
        pass

    room.bot.wait_until_ready, room.bot.is_closed = ready, lambda: False
    room.music.fetch_song = fetch
    room.player.current = None
    task = asyncio.create_task(PLAYER_LOOP(room.player))
    await asyncio.sleep(0.02)
    return task


@pytest.mark.parametrize('how', ['skip', 'stop', 'jump', 'back'])
async def test_a_song_that_loads_makes_way_at_once(room, how):  # noqa: F811
    started, ended = [], []

    async def fetch(wanted):
        started.append(wanted['id'])
        try:
            await asyncio.sleep(30)
        finally:
            ended.append(wanted['id'])

    task = await playing(room, fetch)
    assert started == ['a']
    room.player.history = [song('old')]
    press = pressed.Press(press_of(room)[0])
    if how == 'jump':
        menu = queuemenu.QueueMenu(room.music, 9)
        menu.children[0]._values = [str(len(menu.children[0].options) - 1)]
        await menu.children[0].callback(press_of(room)[0])
    else:
        await getattr(music.Music, how).callback(room.music, press)
    await asyncio.sleep(0.02)
    after = {'skip': (['a', 'b'], ['c', 'd']), 'stop': (['a'], []), 'jump': (['a', 'd'], ['a', 'b', 'c']), 'back': (['a', 'old'], ['a', 'b', 'c', 'd'])}
    assert (started, room.queue()) == after[how] and ended == ['a']
    assert not room.channel.messages  # no error about a song nobody waits for
    task.cancel()
    await asyncio.wait([task])
    assert task.cancelled() and ended == started


async def test_a_download_that_fails_says_why_in_plain_words(room):  # noqa: F811
    async def fetch(wanted):
        if wanted['id'] == 'a':
            raise RuntimeError('ERROR: [youtube] a: Private video. Sign in if you have been granted access ' + 'x' * 3000)
        await asyncio.sleep(30)

    task = await playing(room, fetch)
    [said] = [message.text for message in room.channel.messages]
    assert 'Song a' in said and 'That video is private.' in said and 'ERROR' not in said and len(said) < 300
    assert room.player.loading['id'] == 'b'
    task.cancel()


@pytest.mark.parametrize('error, words', [
    ("Sign in to confirm your age. This video may be inappropriate for some users.", 'old enough'), ("Sign in to confirm you\u2019re not a bot", 'turning me away'),
    ("HTTP Error 429: Too Many Requests", 'turning me away'), ("Video unavailable. This video is not available in your country", 'from where I am'),
    ("YouTube took too long to answer", 'too long'), ("Video unavailable", "isn't available"), ("anything else", 'Try again'),
])
def test_reasons(error, words):
    assert words in music.explain(RuntimeError(error))


async def test_a_song_that_cannot_be_looked_up(room, monkeypatch):  # noqa: F811
    edits = []

    async def edit(content=None, **kwargs):
        edits.append(content)

    async def song_info(url):
        raise RuntimeError('ERROR: ' + 'x' * 2500)

    async def cached_info(video_id):
        pass

    monkeypatch.setattr(music, 'song_info', song_info)
    room.music.cached_info = cached_info
    await room.music.queue_song(types.SimpleNamespace(edit_original_response=edit), 'https://www.youtube.com/watch?v=aaaaaaaaaaa')
    assert "Couldn't get that song" in edits[-1] and 'xxx' not in edits[-1]


async def test_the_queue_shows_while_a_song_loads(room):  # noqa: F811
    room.player.current, room.player.loading = None, song('next')
    await Control('queue', room.player).callback(press_of(room)[0])
    embed, rows = room.music.player_card(room.player)
    assert 'Song next](' in embed.description and 'getting it ready' in embed.description and '`1.` Song a' in embed.description and '5 songs' in embed.description
    assert [button.label for button in rows[1]] == ['Back to now playing', 'Play or remove a song'] and panel(embed, *rows).to_components()


async def test_a_press_that_fails_says_so(on):  # noqa: F811
    async def broken(*args):
        raise RuntimeError('oops')

    on.music.set_vibe = broken
    interaction, sent = press_of(on)
    await next(item for item in radiomenu.RadioMenu(on.music, 9).children if getattr(item, 'vibe', None) == 'chill').callback(interaction)
    assert sent[0] == 'deleted' and 'Something went wrong' in sent[1]
    for failing in (pressed.Menu().on_error, pressed.Form(title='x').on_error):
        for answered in (False, True):
            interaction, sent = press_of(on)
            if answered:
                await interaction.response.defer()
            await failing(interaction, RuntimeError('oops'), *([None] if failing.__self__.__class__ is pressed.Menu else []))
            assert 'Something went wrong' in sent[0]


async def test_a_command_that_fails_says_so_and_none_work_in_messages(room):  # noqa: F811
    import main
    interaction, told = command(room, 'play')
    await main.on_app_command_error(interaction, RuntimeError('oops'))
    assert 'Something went wrong' in told[0]
    interaction, told = command(room, 'play')
    await main.on_app_command_error(interaction, discord.app_commands.CheckFailure())
    assert not told  # the check said it
    tree = types.SimpleNamespace(client=types.SimpleNamespace(active=asyncio.Event()))
    tree.client.active.set()
    interaction, told = command(room, 'play', guild=False)
    assert not await main.CommandTree.interaction_check(tree, interaction) and 'only work in a server' in told[0]
    interaction, told = command(room, 'play', guild=False, kind=discord.InteractionType.autocomplete)
    assert not await main.CommandTree.interaction_check(tree, interaction) and not told
    contexts = main.bot.tree.allowed_contexts
    assert contexts.guild and not contexts.dm_channel and not contexts.private_channel


@pytest.mark.parametrize('missing, limit, words', [
    ('connect', 0, 'not allowed to join'), ('view_channel', 0, 'not allowed to join'), ('speak', 0, 'not allowed to play sound'),
    ('move_members', 1, 'is full'), (None, 1, "couldn't join"), (None, 0, "couldn't join")])
async def test_a_channel_it_cannot_join(room, missing, limit, words):  # noqa: F811
    async def connect():
        assert not missing
        raise discord.ClientException('no')

    may = discord.Permissions.all()
    if missing:
        setattr(may, missing, False)
    room.guild.voice_client, room.guild.me = None, None
    channel = types.SimpleNamespace(id=5, name='Private', connect=connect, permissions_for=lambda me: may, user_limit=limit, members=[1])
    interaction, told = command(room, 'play', user=stranger(channel))
    assert await room.music.join(interaction) is False and words in told[-1]
