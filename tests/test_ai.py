"""The optional AI server, with a made-up one that answers over HTTP."""
import types

import pytest
from aiohttp import web

import ai
from cogs import voice
from phrases import parse_command
from radio import artist_of, title_key
from tests.test_radio import on  # noqa: F401 (a fixture)
from tests.test_voice import room  # noqa: F401 (a fixture)


@pytest.fixture
async def server(monkeypatch):
    """Answers with `says`, and keeps what it was asked."""
    fake = types.SimpleNamespace(says='[]', status=200, asked=[], keys=[])

    async def answer(request):
        fake.asked.append(await request.json())
        fake.keys.append(request.headers.get('Authorization'))
        return web.json_response({'choices': [{'message': {'content': fake.says}}]}, status=fake.status)

    app = web.Application()
    app.router.add_post('/v1/chat/completions', answer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(ai, 'URL', f'http://127.0.0.1:{port}/v1')
    monkeypatch.setattr(ai, 'MODEL', 'm')
    monkeypatch.setattr(ai, 'KEY', 'k')
    yield fake
    await runner.cleanup()


@pytest.fixture
def ran(room, monkeypatch):  # noqa: F811
    """The commands that were run, with what their card says."""
    done = []

    async def run(command, interaction):
        done.append((command, interaction.said))

    monkeypatch.setattr(room.voice, 'run', run)
    return done


def heard(room, said):  # noqa: F811
    return parse_command(f"Don'Ju, {said}"), voice.VoiceInteraction(room.bot, room.guild, room.channel, room.user, said)


async def test_own_words_become_commands(room, ran, server):  # noqa: F811
    server.says = 'Sure: ```json\n["less Sublime", "more Rebelution"]\n```'
    await room.voice.respond(*heard(room, 'swap out the Sublime stuff for Rebelution'))
    assert ran == [(('less', 'Sublime'), 'swap out the Sublime stuff for Rebelution'), (('more', 'Rebelution'), 'more Rebelution')]
    [asked] = server.asked
    assert asked['messages'][1] == {'role': 'user', 'content': 'swap out the Sublime stuff for Rebelution'} and server.keys == ['Bearer k']


async def test_two_wishes_at_once(room, ran, server):  # noqa: F811
    server.says = '["less Sublime", "more Rebelution"]'
    await room.voice.respond(*heard(room, 'less Sublime and more Rebelution'))
    assert [command for command, _ in ran] == [('less', 'Sublime'), ('more', 'Rebelution')]


async def test_known_phrases_never_leave_the_bot(room, ran, server):  # noqa: F811
    for said in ('skip', 'more Sublime', 'add more Sublime to this radio', 'less Sublime', ''):
        await room.voice.respond(*heard(room, said))
    assert not server.asked and [command[0] for command, _ in ran] == ['skip', 'more', 'more', 'less', 'unknown']


@pytest.mark.parametrize('says', ['["stop"]', '["clear the queue"]', '["skip all"]', '["skip everything"]', '["skip the playlist"]', '["skip the queue"]',
                                  '["skip 100"]', '["skip songs 1 to 50"]', '["remove 1-500"]', '["remove 1 to 100"]', '["remove the radio"]', '["remove everything"]',
                                  '["leave"]', '["stop listening"]', '["save this as x"]', '["blah blah"]', '[]', 'no idea', '[1, null, {}]', '["skip"',
                                  '["' + 'x' * 500 + '"]', ''])
async def test_what_a_guess_may_not_do(room, ran, server, says):  # noqa: F811
    server.says = says
    await room.voice.respond(*heard(room, 'do something weird'))
    assert [command[0] for command, _ in ran] == ['unknown']


@pytest.mark.parametrize('says, command', [('skip 2', ('skip', '2')), ('remove 1-3', ('remove', '1-3')), ('remove Come Over', ('remove', 'Come Over')),
                                           ('turn off the radio', ('skip', 'radio'))])
async def test_what_a_guess_may_do(room, ran, server, says, command):  # noqa: F811
    server.says = f'["{says}"]'
    await room.voice.respond(*heard(room, 'do something weird'))
    assert [command for command, _ in ran] == [command]


async def test_it_does_at_most_three_things(room, ran, server):  # noqa: F811
    server.says = '["skip", "skip", "skip", "skip"]'
    await room.voice.respond(*heard(room, 'go nuts'))
    assert len(ran) == 3


async def test_a_server_that_is_down_or_missing_changes_nothing(room, ran, server, monkeypatch, caplog):  # noqa: F811
    server.status = 500
    await room.voice.respond(*heard(room, 'my secret wish'))
    await room.voice.respond(*heard(room, 'less Sublime and more Rebelution'))
    monkeypatch.setattr(ai, 'URL', 'http://127.0.0.1:1/v1')
    await room.voice.respond(*heard(room, 'my secret wish'))
    assert [command[0] for command, _ in ran] == ['unknown', 'less', 'unknown'] and 'secret' not in caplog.text
    asked = len(server.asked)
    monkeypatch.setattr(ai, 'URL', '')
    await room.voice.respond(*heard(room, 'my secret wish'))
    assert len(server.asked) == asked and not ai.enabled()


def typed(room):  # noqa: F811
    told = []

    async def send(content=None, **kwargs):
        told.append(content)

    async def defer(**kwargs):
        told.append('deferred')

    async def delete():
        told.append('deleted')

    return types.SimpleNamespace(client=room.bot, guild=room.guild, channel=room.channel, user=room.user, delete_original_response=delete,
                                 response=types.SimpleNamespace(send_message=send, defer=defer, is_done=lambda: False)), told


async def test_ask_does_it_and_says_who_asked(room):  # noqa: F811
    interaction, told = typed(room)
    await voice.Voice.ask.callback(room.voice, interaction, "Don'Ju, skip")
    card = room.channel.messages[-1].text
    assert told == ['deferred', 'deleted'] and 'asked: "skip"' in card and 'Me skipped a song' in card and 'voice command' not in card
    assert room.guild.voice_client.stopped == 1


async def test_ask_brings_the_bot_or_says_why_not(room, monkeypatch):  # noqa: F811
    room.guild.voice_client, asked = None, []

    async def queue_radio(interaction, search, include_song=True):
        asked.append(search)

    async def join(interaction):
        return bool(interaction.user.voice)

    monkeypatch.setattr(room.music, 'queue_radio', queue_radio)
    monkeypatch.setattr(room.music, 'join', join)
    room.player.current = None
    room.music.taste(9).started('Sublime', 'Sublime')
    interaction, _ = typed(room)
    await voice.Voice.ask.callback(room.voice, interaction, 'start a radio')
    assert asked == ['Sublime']
    interaction.user = types.SimpleNamespace(**{**vars(room.user), 'voice': None})
    await voice.Voice.ask.callback(room.voice, interaction, 'start a radio')
    assert asked == ['Sublime']


async def test_ask_is_for_those_listening(room):  # noqa: F811
    interaction, told = typed(room)
    interaction.user = types.SimpleNamespace(**{**vars(room.user), 'voice': None})
    await voice.Voice.ask.callback(room.voice, interaction, 'skip')
    assert 'Join my voice channel' in told[0] and not room.guild.voice_client.stopped


@pytest.mark.parametrize('said, command', [
    ('add more Sublime to this radio', ('more', 'Sublime')),
    ('I want to add more of Slightly Stoopid to this radio', ('more', 'Slightly Stoopid')),
    ("I'd like to hear more Sublime on this radio please", ('more', 'Sublime')),
    ('can you add some more ska to the radio', ('more', 'ska')),
    ('more Sublime on this radio', ('more', 'Sublime')),
    ('put in some more Sublime', ('more', 'Sublime')),
    ('more Sublime', ('more', 'Sublime')),
    ('add this to road trip', ('addto', 'road trip')),
    ('add more Sublime to road trip', ('unknown', 'add more Sublime to road trip')),
    ('add more Sublime to this radio station please', ('more', 'Sublime')),
    ('put in more Sublime next', ('playnext', 'in more Sublime')),
    ('add more Sublime and less Rebelution to this radio', ('unknown', 'add more Sublime and less Rebelution to this radio')),
    ('play More Than a Feeling', ('play', 'More Than a Feeling')),
])
def test_adding_to_the_radio(said, command):
    assert parse_command(f"Don'Ju, {said}") == command


@pytest.mark.parametrize('title, channel, artist', [
    ('Busy Signal - Come Over (Missing You) | Official Video', 'VP Records', 'Busy Signal'),
    ('Christopher Martin ft. Busy Signal – Let Her Go', 'Reggaeville', 'Christopher Martin'),
    ('Stick Figure - World on Fire', 'Stick Figure', 'Stick Figure'),
    ('World on Fire', 'Stick Figure - Topic', 'Stick Figure'),
    ('Bombastic - Remastered', 'ShaggyVEVO', 'Shaggy'),
    ('Superman', 'VP Records', 'VP Records'),
    ('Africa - Toto', 'TotoOfficial', 'Toto'),
    ('Wish You Were Here - Full Album', 'PinkFloydHD', 'PinkFloydHD'),
    ('Lit - Mono Version', 'KBong', 'KBong'),
    ('Lit - 2011 Remaster', 'KBong', 'KBong'),
    ('(Live) - Set', 'KEXP', 'KEXP'),
    ('Busy Signal - Come Over', None, 'Busy Signal'),
    (None, None, ''),
])
def test_who_a_song_is_by(title, channel, artist):
    found = artist_of({'title': title, 'channel': channel})
    assert found == artist and artist_of({'title': title, 'channel': found}) == found  # kept in people's taste


def test_songs_with_the_artist_last_stay_apart():
    first, second = ({'id': title, 'title': title, 'channel': 'Some Fan'} for title in ('Africa - Toto', 'Rosanna - Toto'))
    assert title_key(first) != title_key(second)


async def test_headings_say_who_did_it(room):  # noqa: F811
    for said, heading in (('shuffle', 'Me shuffled the queue'), ('volume 60', 'Me set the volume to 60%'), ('remove 1', 'Me removed a song from the queue'),
                          ('skip 2', 'Me skipped 2 songs'), ('undo', 'Me brought back 2 songs'), ('stop', 'Me stopped the music')):
        await voice.Voice.ask.callback(room.voice, typed(room)[0], said)
        assert heading in room.channel.messages[-1].text, said


async def test_my_radio_only_when_they_ask_for_theirs(room, ran, server):  # noqa: F811
    server.says = '["play my radio"]'
    await room.voice.respond(*heard(room, 'tickle my tanked'))  # what the speech model made of a mumble
    assert [command[0] for command, _ in ran] == ['unknown']
    await room.voice.respond(*heard(room, 'put something on that I like, you know, songs for me'))
    assert ran[-1][0][0] == 'myradio'
