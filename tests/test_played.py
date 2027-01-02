import asyncio
from types import SimpleNamespace

import pytest
from discord.components import _component_factory
from discord.ui.view import ViewStore

import played
from cogs import music
from tests.test_voice import Message, play_through, room, song, text_of  # noqa: F401


def logs(room):  # noqa: F811
    return [message for message in room.channel.messages if 'Played' in message.text]

def finish(room, *ids, by=None, **extra):  # noqa: F811
    for song_id in ids:
        room.player.cut, room.player.ended_by = bool(by), by
        room.player.add_to_log(song(song_id, **extra), 45)

async def test_played_songs_stay_in_the_chat(room):  # noqa: F811
    await room.player.show_card()
    finish(room, 'a', requested_by='Kaiser')
    await room.player.show_card(repost=True)
    finish(room, 'b', by="Skipped by **Me**", group='g', group_name='📻 Reggae')
    await room.player.show_card(repost=True)
    [log] = logs(room)  # one message while nobody chats
    assert room.channel.messages == [log, room.player.card]
    assert 'Song a' in log.text and 'Queued by **Kaiser**' in log.text and log.text.index('Song a') < log.text.index('Song b')
    assert 'From the radio' in log.text and 'Skipped by **Me** at 0:45' in log.text

    await room.channel.send('chat')  # what people said stays between the songs
    finish(room, 'c')
    await room.player.show_card(repost=True)
    assert [('Song a' in message.text, 'Song c' in message.text) for message in logs(room)] == [(True, False), (False, True)]

async def test_a_full_log_starts_another(room):  # noqa: F811
    for number in range(played.LOG_SONGS + 1):
        finish(room, 'same' if number < 2 else f's{number}')
        await room.player.show_card(repost=True)
    first, second = logs(room)
    assert first.text.count('Song ') == played.LOG_SONGS and second.text.count('Song ') == 1

async def test_the_log_looks_like_the_other_cards(room):  # noqa: F811
    for song_id, by in (('a', None), ('b', "Skipped by **Me**"), ('a', None)):
        finish(room, song_id, by=by, group='g', group_name='📻 Fred | Live', channel='Fred', thumbnail='https://x/a.jpg')
    finish(room, 'c', requested_by='Kaiser', by_voice=True, thumbnail=None)
    title, *songs, last, row = played.log_panel(room.player.to_log).to_components()[0]['components']
    assert [part['accessory']['media']['url'] for part in songs] == ['https://x/a.jpg'] * 3
    heading, artist, small = songs[1]['components'][0]['content'].split('\n')
    assert heading.startswith('**[Song b](') and artist == 'Fred'
    assert small.startswith('-# ') and small.endswith('From the radio  •  Skipped by **Me** at 0:45')
    assert last['content'].endswith('-# Queued by **Kaiser**')  # a song without a cover
    [menu] = row['components']
    assert [option['value'] for option in menu['options']] == ['c', 'b', 'a']  # Discord refuses one that's there twice

async def test_leaving_does_not_try_the_next_song(room):  # noqa: F811
    player, seen = room.player, []
    player.task = asyncio.create_task(asyncio.sleep(60))

    async def disconnect(force):
        await asyncio.sleep(0)
        seen.append(player.task.cancelled())

    room.guild.voice_client.disconnect = disconnect
    await room.music.cleanup(room.guild, "Bye")
    assert seen == [True]

async def test_the_loop_logs_who_skipped(room, monkeypatch):  # noqa: F811
    def ended(player, n):
        if n == 1:
            player.cut, player.ended_by = True, "Skipped by **Me**"
        return n == 3

    await play_through(room, monkeypatch, ended)
    [log] = logs(room)
    a, b = log.text.split('Song b')
    assert 'Song a' in a and 'Skipped by **Me**' in a and 'Skipped' not in b

def pressed(room, message, custom_id, kind, values):  # noqa: F811
    """What Discord sends for a press on a message."""
    told = []

    async def defer(**kwargs):
        response.done = True

    async def answer(content=None, **kwargs):
        told.append(content)

    response = SimpleNamespace(done=False, is_done=lambda: response.done, defer=defer, send_message=answer)
    room.bot.active = asyncio.Event()
    room.bot.active.set()
    shown = SimpleNamespace(flags=SimpleNamespace(components_v2=True, ephemeral=False), id=message.id,
                            components=[_component_factory(part, None) for part in message.view.to_components()])
    return SimpleNamespace(message=shown, client=room.bot, guild=room.guild, user=room.user, channel=room.channel, response=response,
                           followup=SimpleNamespace(send=answer), data={'custom_id': custom_id, 'component_type': kind, 'values': list(values)}), told

async def press(room, song_id):  # noqa: F811
    """Through discord.py itself, on a log it doesn't remember sending."""
    [log] = logs(room)
    store = ViewStore(SimpleNamespace())
    store.add_dynamic_items(played.MoreLike)
    interaction, told = pressed(room, log, 'don-ju:more-like', 3, [song_id])
    store.dispatch_view(3, interaction.data['custom_id'], interaction)
    for _ in range(50):
        await asyncio.sleep(0.01)
    return told

@pytest.mark.parametrize('on', [True, False])
async def test_more_like_a_played_song(room, monkeypatch, on):  # noqa: F811
    finish(room, 'old')
    await room.player.show_card(repost=True)
    room.player.history = [song('old', channel='Stick Figure')]
    room.player.radio = music.Radio({'seeds': ['x'], 'song': 'x'}, '📻 x') if on else None
    asked = []

    async def songs_like(song):
        asked.append(song['id'])
        return [dict(id=f'm{i}', title=f'M{i}', webpage_url=f'u{i}', channel=f'C{i}') for i in range(8)]

    async def queue_radio(interaction, search, include_song=True):
        asked.append((search, include_song))

    room.music.songs_like, room.music.queue_radio = songs_like, queue_radio
    assert await press(room, 'old') == []
    if on:
        assert asked == ['old'] and 'm0' in room.queue()
        assert room.player.note[0].startswith('**<@1>**') and 'More like Song old' in room.player.note[0]
    else:
        assert asked == [(song('old')['webpage_url'], False)]

async def test_only_from_the_voice_channel(room):  # noqa: F811
    finish(room, 'old')
    await room.player.show_card(repost=True)
    room.user.voice = None
    assert 'Join my voice channel' in (await press(room, 'old'))[0]
    room.guild.voice_client = None
    assert 'Join a voice channel first' in (await press(room, 'old'))[0]
