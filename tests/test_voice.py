import asyncio
import struct
from types import SimpleNamespace

import pytest
from nacl.secret import Aead

import hearing
import style
from cogs import music, voice
from hearing import Listener
from phrases import parse_command, pick_item, skip_count
from speech import HINT, is_speech

KEY = bytes(range(32))
ME, OTHER = 1, 2
PCM = b'\x01\x00' * 2 * hearing.FRAME_SAMPLES

@pytest.mark.parametrize('text, expected', [
    ("Don'Ju skip", ('skip', '')),
    ("Don't'Ju, skip.", ('skip', '')),
    ("Don'Ju's skip.", ('skip', '')),
    ("Don’Ju, next song please", ('skip', '')),
    ("Don'Ju skip this one", ('skip', '')),
    ("Hey Don'Ju, stop!", ('stop', '')),
    ("Don'Ju stop the music.", ('stop', '')),
    ("Don'Ju, skip all", ('skip', 'all')),
    ("Don'Ju, skip everything.", ('skip', 'everything')),
    ("Don'Ju, skip all the songs", ('skip', 'all')),
    ("Don'Ju, skip the whole queue", ('skip', 'all')),
    ("Don'Ju, skip the playlist", ('skip', 'playlist')),
    ("Don'Ju, skip the rest of the radio", ('skip', 'radio')),
    ("Don'Ju, skip this playlist please", ('skip', 'playlist')),
    ("Don'Ju, play the playlist road trip", ('playlist', 'road trip')),
    ("Don'Ju, play a reggae playlist", ('playlist', 'reggae')),
    ("Don'Ju, playlist chill vibes", ('playlist', 'chill vibes')),
    ("Don'Ju, play my road trip playlist please", ('playlist', 'road trip')),
    ("Don'Ju, remove the playlist", ('remove', 'the playlist')),
    ("Don'Ju, skip 3.", ('skip', '3')),
    ("Don'Ju, skip three songs.", ('skip', 'three')),
    ("Don'Ju, skip the next two songs.", ('skip', 'two')),
    ("Don'Ju, skip to.", ('skip', 'to')),
    ("Don'Ju, skip ahead 5 tracks please.", ('skip', '5')),
    ("Don'Ju, skip a couple of songs.", ('skip', 'couple')),
    ("Don'Ju, skip one.", ('skip', 'one')),
    ("Don'Ju, skip this one.", ('skip', '')),
    ("Don'Ju, skip the next one.", ('skip', 'one')),
    ("Don'Ju skip to the good part", ('unknown', 'skip to the good part')),
    ("Don Ju play Mona June", ('play', 'Mona June')),
    ("Don'Ju, play Radio Ga Ga", ('play', 'Radio Ga Ga')),
    ("Don'Ju, put on Oxygen by Dirty Heads.", ('play', 'Oxygen by Dirty Heads')),
    ("Don'Ju play something random", ('random', '')),
    ("Don'Ju play random", ('random', '')),
    ("Don'Ju radio Closer to the Sun", ('radio', 'Closer to the Sun')),
    ("Don'Ju, play a radio for Mona June", ('radio', 'Mona June')),
    ("Don'Ju play songs like Mona June", ('radio', 'Mona June')),
    ("Don'Ju, songs like Mona June.", ('radio', 'Mona June')),
    ("Don'Ju play some more music like Mona June", ('radio', 'Mona June')),
    ("Don'Ju more like Mona June", ('radio', 'Mona June')),
    ("Don'Ju, songs like This Love", ('radio', 'This Love')),
    ("Don'Ju radio That's Life", ('radio', "That's Life")),
    ("Don'Ju, start a radio for It Must Be Love", ('radio', 'It Must Be Love')),
    ("Don'Ju, radio.", ('radio', '')),
    ("Don'Ju make a radio bass nectar radio", ('radio', 'bass nectar')),
    ("Don'Ju, make a radio for Bassnectar.", ('radio', 'Bassnectar')),
    ("Don'Ju make me a Bassnectar radio", ('radio', 'Bassnectar')),
    ("Don'Ju start a radio Mona June", ('radio', 'Mona June')),
    ("Don'Ju, make a radio", ('radio', '')),
    ("Don'Ju, play reggae radio.", ('radio', 'Reggae')),
    ("Don'Ju, play some reggae", ('radio', 'Reggae')),
    ("Don'Ju, radio reggae", ('radio', 'Reggae')),
    ("Don'Ju, start a drum and bass radio", ('radio', 'Drum and bass')),
    ("Don'Ju, play some lo-fi music", ('radio', 'Lo-fi')),
    ("Don'Ju, radio for the genre country", ('radio', 'Country')),
    ("Don'Ju, play R&B", ('radio', 'R&B')),
    ("Don'Ju, make a hip-hop radio", ('radio', 'Hip hop')),
    ("Don'Ju, play songs like classic rock", ('radio', 'Classic rock')),
    ("Don'Ju, play Rock and Roll All Nite", ('play', 'Rock and Roll All Nite')),
    ("Don'Ju, play Pop Goes the Weasel", ('play', 'Pop Goes the Weasel')),
    ("Don'Ju, play Country Roads", ('play', 'Country Roads')),
    ("Don'Ju, play songs by Bassnectar.", ('radio', 'Bassnectar')),
    ("Don'Ju play some music by Bassnectar", ('radio', 'Bassnectar')),
    ("Don'Ju songs by Bassnectar", ('radio', 'Bassnectar')),
    ("Don'Ju play the artist Bassnectar", ('radio', 'Bassnectar')),
    ("Don'Ju artist radio Bassnectar", ('radio', 'Bassnectar')),
    ("Don'Ju, radio for the artist Bassnectar", ('radio', 'Bassnectar')),
    ("Don'Ju play Stand by Me", ('play', 'Stand by Me')),
    ("Don'Ju make a radio from this song", ('radio', '')),
    ("Don'Ju, radio Radio Ga Ga", ('radio', 'Radio Ga Ga')),
    ("Don'Ju play Turn Up the Radio", ('play', 'Turn Up the Radio')),
    ("Don'Ju stop the radio", ('unknown', 'stop the radio')),
    ("Don'Ju start radio", ('radio', '')),
    ("Don'Ju, play the radio", ('radio', '')),
    ("Don'Ju, radio this song", ('radio', '')),
    ("Don'Ju start a radio from this one", ('radio', '')),
    ("Don'Ju, play more like this.", ('radio', '')),
    ("Don'Ju more songs like this one please", ('radio', '')),
    ("Don'Ju play something like that", ('radio', '')),
    ("Don'Ju, what's playing?", ('playing', '')),
    ("Don'Ju, what song is this?", ('playing', '')),
    ("Don'Ju show me the queue", ('queue', '')),
    ("Don'Ju queue", ('queue', '')),
    ("Don'Ju was playing", ('playing', '')),
    ("Don'Ju, show me the stats", ('stats', '')),
    ("Don'Ju, what's next?", ('queue', '')),
    ("Don'Ju remove number two", ('remove', 'number two')),
    ("Don'Ju, stop listening", ('unlisten', '')),
    ("Don'Ju help", ('help', '')),
    # Addressed, but not a command: above all, these must not clear the queue
    ("Don'Ju stop being weird", ('unknown', 'stop being weird')),
    ("Don'Ju is broken again", ('unknown', 'is broken again')),
    ("Don'Ju skipped it", ('unknown', 'skipped it')),
    ("Don'Ju play", ('unknown', 'play')),
    ("Don'Ju.", ('unknown', '')),
    ("Don't you skip this song", None),
    ("Don't stop now", None),
    ("I think we should skip this one", None),
    ("Skip", None),
    ("", None),
])
def test_parse_command(text, expected):
    assert parse_command(text) == expected

TITLES = ["Dirty Heads - Oxygen (Official Video)", "📻 Mona June - Slightly Stoopid (12 songs)", "Radio Ga Ga", "📃 Road trip (9 songs)"]

@pytest.mark.parametrize('said, expected', [
    ("number two", 1), ("2", 1), ("the first one", 0), ("the last one", 3), ("oxygen", 0), ("Mona June", 1),
    ("the radio", 1), ("the playlist", 3), ("radio gaga ga", 2), ("slightly stupid", 1),
    ("number nine", None), ("Bohemian Rhapsody", None), ("the", None),
])
def test_pick_item(said, expected):
    assert pick_item(TITLES, said) == expected

def test_pick_item_from_an_empty_queue():
    assert pick_item([], "number one") is None

def test_noise_is_not_speech():
    assert is_speech("Don'Ju skip", 0.04, -0.3)
    # What the model makes of a hum and of thumps
    assert not is_speech(HINT, 0.90, -0.9)
    assert not is_speech("You", 0.57, -2.2)
    assert not is_speech("Don'Ju skip stop play", 0.1, -0.2)
    assert not is_speech("", 0, 0)

class FakeSession:
    """Frames look like <user id><audio>marker; only the sender's key opens one."""
    tried = 0

    def decrypt(self, user_id, media_type, payload):
        self.tried += 1
        if payload[0] != user_id:
            raise ValueError("Failed to decrypt")
        return payload[1:-2]

class FakeDecoder:
    def decode(self, frame, *, fec):
        return PCM

def packet(user, sequence, *, stream=None, audio=b'audio', payload=None, extended=False, padding=0):
    payload = payload or bytes([user]) + audio + hearing.DAVE_MARKER
    first = 0x80
    extra = b''
    if extended:
        first |= 0x10
        extra = b'\xbe\xde' + struct.pack('>H', 2)
        payload = bytes(8) + payload
    if padding:
        first |= 0x20
        payload += bytes(padding - 1) + bytes([padding])
    header = struct.pack('>BBHII', first, 0x80 | hearing.OPUS_PAYLOAD_TYPE, sequence & 0xffff,
                         sequence * hearing.FRAME_SAMPLES, stream or user * 100) + extra
    nonce = struct.pack('>I', sequence)
    return header + Aead(KEY).encrypt(payload, header, nonce + bytes(20)).ciphertext + nonce

@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=100.0)
    monkeypatch.setattr(hearing.time, 'monotonic', lambda: now.t)
    return now

@pytest.fixture
def listener(clock):
    connection = SimpleNamespace(secret_key=list(KEY), dave_session=FakeSession())
    return Listener(SimpleNamespace(_connection=connection), ME, decoder=FakeDecoder())

def test_hears_only_the_chosen_person(listener, clock):
    for i in range(20):
        listener.on_packet(packet(ME, i))
        listener.on_packet(packet(OTHER, i))
        clock.t += 0.02
    assert listener.frames == 20
    assert listener.stream == ME * 100
    assert listener.take() is None  # still talking
    clock.t += hearing.END_OF_SPEECH
    assert listener.take() == PCM * 20
    assert listener.take() is None

def test_reads_extended_and_padded_packets(listener):
    listener.on_packet(packet(ME, 1, extended=True))
    listener.on_packet(packet(ME, 2, padding=5))
    listener.on_packet(packet(ME, 3, extended=True, padding=3))
    assert (listener.frames, listener.errors) == (3, 0)

def test_ignores_silence_other_packets_and_bad_data(listener):
    listener.on_packet(packet(ME, 1, payload=b'\xf8\xff\xfe'))
    listener.on_packet(b'\x81\xc9' + bytes(30))  # RTCP
    listener.on_packet(b'short')
    listener.on_packet(packet(ME, 2)[:-6] + b'broken')
    listener.connection.dave_session = None
    listener.on_packet(packet(ME, 3, stream=7))
    assert listener.frames == 0

def test_fills_pauses_and_drops_late_frames(listener, clock):
    for sequence in (10, 13, 12):
        listener.on_packet(packet(ME, sequence))
    assert bytes(listener.pcm) == PCM + bytes(2 * len(PCM)) + PCM

def test_very_short_and_very_long_clips(listener, clock):
    listener.on_packet(packet(ME, 1))
    clock.t += 1
    assert listener.take() is None
    assert not listener.pcm
    listener.pcm += bytes(hearing.MAX_SPEECH * hearing.SECOND_BYTES)
    listener.last_frame = clock.t
    assert listener.take()

def test_finds_the_person_again_on_a_new_stream(listener, clock):
    listener.on_packet(packet(ME, 1))
    listener.on_packet(packet(ME, 900, stream=555))
    assert listener.stream == 555

class Message:
    def __init__(self, log, content=None, embed=None, delete_after=None):
        self.log = log
        self.embed = embed
        self.text = content or embed.description
        self.delete_after = delete_after
        self.deleted = False

    async def edit(self, *, content=None, embed=None):
        self.embed = embed
        self.text = content or embed.description

    async def delete(self, *, delay=None):
        self.deleted = True

class Channel:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, *, embed=None, delete_after=None, allowed_mentions=None):
        self.messages.append(Message(self, content, embed, delete_after))
        return self.messages[-1]

class VoiceClient:
    def __init__(self, channel):
        self.channel = channel
        self.stopped = 0

    def is_connected(self): return True
    def is_playing(self): return True
    def is_paused(self): return False
    def stop(self): self.stopped += 1

def song(video_id, **extra):
    return {'id': video_id, 'title': f'Song {video_id}', 'webpage_url': f'https://www.youtube.com/watch?v={video_id}', **extra}

@pytest.fixture
def room():
    """The real music cog, playing, with three items queued, and someone in the channel."""
    cog = object.__new__(music.Music)
    queue = asyncio.Queue()
    for item in (song('a'), song('b', group='g', group_name='📻 Bee'), song('c', group='g', group_name='📻 Bee'), song('d')):
        queue.put_nowait(item)
    current = SimpleNamespace(title='Now', webpage_url='u', thumbnail=None, duration=60, requested_by='me',
                              is_cached=True, data=song('now'))
    cog.players = {9: SimpleNamespace(current=current, queue=queue, playback_start_time=None)}
    cog.voice_rooms = {}
    cog.stats = SimpleNamespace(plays=lambda song_id: 2)
    cog.save_state = lambda: None
    cog.prefetch_next = lambda player: None
    bot = SimpleNamespace(get_cog=lambda name: cog)
    cog.bot = bot
    spot = SimpleNamespace(name='General', members=[])
    guild = SimpleNamespace(id=9, voice_client=VoiceClient(spot))
    user = SimpleNamespace(id=ME, name='me', display_name='Me', mention='<@1>', bot=False, guild=guild, voice=SimpleNamespace(channel=spot))
    spot.members += [user, SimpleNamespace(id=99, bot=True)]
    channel = Channel()
    return SimpleNamespace(voice=voice.Voice(bot), music=cog, bot=bot, guild=guild, user=user, channel=channel,
                           queue=lambda: [s['id'] for s in queue._queue])

async def say(room, text):
    await room.voice.run(parse_command(text), voice.VoiceInteraction(room.bot, room.guild, room.channel, room.user))
    return room.channel.messages[-1].text if room.channel.messages else None

async def test_skip_and_stop(room):
    assert 'Skipped' in await say(room, "Don'Ju, skip")
    assert room.guild.voice_client.stopped == 1
    assert room.queue() == ['a', 'b', 'c', 'd']
    assert 'Stopped' in await say(room, "Don'Ju, stop")
    assert room.guild.voice_client.stopped == 2
    assert room.queue() == []

async def test_skip_several(room):
    said = await say(room, "Don'Ju, skip three songs")
    assert 'Skipped 3 songs' in said and 'Song a' in said and 'Song b' in said and 'Song c' not in said and '2 left' in said
    assert room.queue() == ['c', 'd'] and room.guild.voice_client.stopped == 1
    # More than there are skips them all
    said = await say(room, "Don'Ju, skip 50")
    assert 'Skipped 3 songs' in said and 'queue is empty' in said
    assert room.queue() == []

@pytest.mark.parametrize('said, count', [('all', 'all'), ('Everything', 'all'), ('radio', 'playlist'), ('', 1), ('3', 3), ('Two', 2), ('to', 2), ('couple', 2), ('twenty', 20), ('0', 1)])
def test_skip_count(said, count):
    assert skip_count(said) == count

async def test_skip_a_playlist_or_everything(room):
    # The song playing isn't from one
    assert "isn't from a playlist" in await say(room, "Don'Ju, skip the playlist")
    assert room.queue() == ['a', 'b', 'c', 'd'] and not room.guild.voice_client.stopped
    room.music.players[9].current.data['group'] = 'g'
    assert 'Skipped 3 songs' in await say(room, "Don'Ju, skip the playlist")
    assert room.queue() == ['a', 'd'] and room.guild.voice_client.stopped == 1
    assert 'queue is empty' in await say(room, "Don'Ju, skip all")
    assert room.queue() == [] and room.guild.voice_client.stopped == 2

async def test_playing_and_queue(room):
    assert 'Now playing' in await say(room, "Don'Ju, what's playing?")
    text = await say(room, "Don'Ju, show the queue")
    assert 'Bee (2 songs)' in text and '5 songs' in text

async def test_remove(room):
    assert 'Bee (2 songs)' in await say(room, "Don'Ju, remove the radio")
    assert room.queue() == ['a', 'd']
    await say(room, "Don'Ju, remove number two")
    assert room.queue() == ['a']
    assert "couldn't find" in await say(room, "Don'Ju, remove Bohemian Rhapsody")
    assert room.queue() == ['a']

async def test_play_queues_the_first_playable_match(room, monkeypatch):
    asked = []

    async def extract_info(query, **kwargs):
        asked.append(query)
        return {'entries': [{'id': 'long', 'duration': 9999}, {'id': 'good', 'duration': 100}, {'id': 'other', 'duration': 100}]}

    async def queue_song(interaction, url):
        asked.append(url)
        await interaction.delete_original_response()

    monkeypatch.setattr(music, 'extract_info', extract_info)
    room.music.queue_song = queue_song
    said = await say(room, "Don'Ju, play Mona June")
    assert asked == ['ytsearch5:Mona June', 'https://www.youtube.com/watch?v=good']
    assert 'Looking for' not in said and len(room.channel.messages) == 1

@pytest.mark.parametrize('queued, what, place', [(True, 'queue up a song', '#5 in the queue'), (False, 'play a song', 'Playing now')])
async def test_one_card_has_what_was_said_and_the_song(room, monkeypatch, queued, what, place):
    found = song('dQw4w9WgXcQ', duration=60, thumbnail='https://i.ytimg.com/x.jpg', channel='Artist', view_count=3_814_978, like_count=29188)

    async def extract_info(query, **kwargs):
        return {'entries': [found]}

    async def cached_info(video_id):
        return dict(found)

    monkeypatch.setattr(music, 'extract_info', extract_info)
    room.music.cached_info = cached_info
    if not queued:
        room.guild.voice_client.is_playing = lambda: False
        while not room.music.players[9].queue.empty():
            room.music.players[9].queue.get_nowait()
    interaction = voice.VoiceInteraction(room.bot, room.guild, room.channel, room.user, 'play Mona June')
    await room.voice.respond(('play', 'Mona June'), interaction)
    [card] = room.channel.messages
    lines = card.text.split('\n')
    assert f'Me used a voice command to {what}' in lines[0] and lines[1] == "> Don'Ju, play Mona June"
    assert 'Song dQw4w9WgXcQ' in card.text and 'Artist' in card.text and place in card.text
    assert [(f.name, f.value) for f in card.embed.fields] == [('Views', '3.8M'), ('Likes', '29.2K'), ("Played by Don'Ju", '2 times')]
    assert card.embed.thumbnail.url


async def test_voice_shows_who_queued_a_song(room, monkeypatch):
    async def playlist_info(url):
        return {'title': 'Mix', 'entries': [song('dQw4w9WgXcQ', duration=60), song('b', duration=60)]}

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    room.music.players[9].current.webpage_url = 'https://youtu.be/dQw4w9WgXcQ'
    said = await say(room, "Don'Ju, radio")
    assert 'Me used a voice command to queue up a radio' in said and 'Songs like **' in said and '1 songs' not in said
    assert len(room.channel.messages) == 1
    assert room.music.players[9].queue._queue[-1]['by_voice'] is True

async def test_play_without_results_says_so(room, monkeypatch):
    async def extract_info(query, **kwargs):
        return {'entries': []}

    monkeypatch.setattr(music, 'extract_info', extract_info)
    assert "Couldn't find anything" in await say(room, "Don'Ju, play asdfgh")
    assert len(room.channel.messages) == 1

async def test_radio_random_and_errors(room):
    calls = []

    async def queue_radio(interaction, search):
        calls.append(search)

    room.music.queue_radio = queue_radio
    await say(room, "Don'Ju, radio Mona June")
    assert calls == ['Mona June']

    async def broken(interaction, search):
        raise RuntimeError

    room.music.queue_radio = broken
    assert 'Something went wrong' in await say(room, "Don'Ju, radio Mona June")

async def test_radio_from_the_current_song(room):
    calls = []

    async def queue_radio(interaction, search, include_song=True):
        calls.append((search, include_song))

    room.music.queue_radio = queue_radio
    player = room.music.players[room.guild.id]
    player.current = SimpleNamespace(webpage_url='https://www.youtube.com/watch?v=now', title='Now')
    await say(room, "Don'Ju, more like this")
    assert calls == [('https://www.youtube.com/watch?v=now', False)]
    player.current = None
    assert 'Nothing is playing' in await say(room, "Don'Ju, radio")
    assert len(calls) == 1

async def test_unknown_and_help_are_removed_again(room):
    assert "don't know that one" in await say(room, "Don'Ju is broken again")
    assert 'stop listening' in await say(room, "Don'Ju, help")
    assert all(message.delete_after for message in room.channel.messages)
    assert room.queue() == ['a', 'b', 'c', 'd']

class FakeSpeech:
    started = stopped = 0

    def __init__(self):
        self.process = SimpleNamespace(returncode=None)

    async def start(self): FakeSpeech.started += 1
    async def stop(self): FakeSpeech.stopped += 1
    async def transcribe(self, pcm): return pcm

@pytest.fixture
def ears(monkeypatch):
    """Whatever is put in here gets 'said'."""
    said = []

    class Heard:
        packets = frames = errors = 0
        def __init__(self, vc, user_id): pass
        def start(self): pass
        def stop(self): pass
        def keep_alive(self): pass
        def take(self): return said.pop(0) if said else None

    FakeSpeech.started = FakeSpeech.stopped = 0
    monkeypatch.setattr(voice, 'Listener', Heard)
    monkeypatch.setattr(voice, 'Speech', FakeSpeech)
    return said

async def wait_for(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.02)

def other(room):
    return SimpleNamespace(id=OTHER, name='other', display_name='Other', mention='<@2>', bot=False, guild=room.guild,
                           voice=SimpleNamespace(channel=room.user.voice.channel))

async def test_session_acts_and_never_logs_speech(room, ears, caplog):
    caplog.set_level('DEBUG')
    ears += ["Don't tell anyone", "Don'Ju skip", "", "Don'Ju what about secrets", "Don'Ju stop listening"]
    room.voice.open_room(room.guild, room.channel, told={ME})
    room.voice.open_room(room.guild, room.channel, told={ME})  # a second time changes nothing
    await wait_for(lambda: FakeSpeech.stopped)
    assert room.guild.voice_client.stopped == 1
    assert (FakeSpeech.started, FakeSpeech.stopped) == (1, 1)
    assert "4 clips, 3 commands" in caplog.text
    # Everyone sees what was said to the bot, and nothing else
    heard = [message.text for message in room.channel.messages if 'Me used a voice command' in message.text]
    assert [text.split('> ')[1].split('\n')[0] for text in heard] == ["Don'Ju, skip", "Don'Ju, what about secrets", "Don'Ju, stop listening"]
    assert not any('tell anyone' in message.text for message in room.channel.messages)
    assert "tell anyone" not in caplog.text and "secrets" not in caplog.text
    # Still on for others, but never again for this person
    assert room.voice.rooms[9].off == {ME}
    await asyncio.sleep(0.1)
    assert not room.voice.sessions
    await room.voice.cog_unload()

@pytest.fixture
def listen(room, monkeypatch):
    monkeypatch.setattr(voice, 'WATCH_SECONDS', 0.05)
    room.replies = []

    async def reply(text, *, ephemeral=False, **kwargs):
        room.replies.append((text, ephemeral))

    async def join(interaction):
        return True

    async def delete():
        pass

    room.music.join = join
    interaction = SimpleNamespace(user=room.user, guild=room.guild, channel=room.channel, delete_original_response=delete,
                                  response=SimpleNamespace(send_message=reply))
    return lambda who='everyone': room.voice.listen.callback(room.voice, interaction, who)

async def test_listen_is_for_everyone_in_the_channel(room, ears, listen):
    await listen()
    assert 'everyone in General' in room.channel.messages[0].text and 'more like this' in room.channel.messages[0].text
    await wait_for(lambda: set(room.voice.sessions) == {(9, ME)})  # not the bot
    assert len(room.channel.messages) == 1

    # Someone who joins later is told first, once
    late = other(room)
    room.user.voice.channel.members.append(late)
    await wait_for(lambda: set(room.voice.sessions) == {(9, ME), (9, OTHER)})
    assert [message.text for message in room.channel.messages if '<@2>' in message.text] and len(room.channel.messages) == 2

    # One person can opt out, and in again
    await listen('just me')
    await wait_for(lambda: set(room.voice.sessions) == {(9, OTHER)})
    await asyncio.sleep(0.15)
    assert set(room.voice.sessions) == {(9, OTHER)} and "not listening to **Me**" in room.replies[-1][0]
    await listen('just me')
    await wait_for(lambda: len(room.voice.sessions) == 2)

    await listen()
    assert 'Voice control is off' in room.replies[-1][0] and not room.replies[-1][1]
    await wait_for(lambda: not room.voice.sessions and not room.voice.rooms and FakeSpeech.stopped)
    assert not room.music.voice_rooms
    await listen('just me')
    assert 'Voice control is off' in room.replies[-1][0]

async def test_listen_needs_you_in_the_channel(room, ears, listen):
    room.user.voice = None
    await listen()
    assert 'Join my voice channel' in room.replies[-1][0] and not room.voice.rooms

async def test_nobody_is_heard_before_being_told(room, ears, monkeypatch):
    async def send(*args, **kwargs):
        raise RuntimeError('no permission')

    room.channel.send = send
    room.voice.open_room(room.guild, room.channel)
    await wait_for(lambda: not room.voice.rooms)
    assert not room.voice.sessions and not FakeSpeech.started

async def test_a_crash_turns_it_off_with_one_message(room, ears, monkeypatch, listen):
    async def start(self):
        raise RuntimeError('no model')

    monkeypatch.setattr(FakeSpeech, 'start', start)
    room.user.voice.channel.members.append(other(room))
    await listen()
    await wait_for(lambda: not room.voice.rooms and not room.voice.sessions)
    assert sum('stopped working' in message.text for message in room.channel.messages) == 1

async def test_session_ends_when_the_person_leaves(room, ears, monkeypatch):
    monkeypatch.setattr(voice, 'AWAY_SECONDS', 0.2)
    room.voice.open_room(room.guild, room.channel, told={ME})
    await wait_for(lambda: FakeSpeech.started)
    room.user.voice.channel.members.clear()
    room.user.voice = None
    await wait_for(lambda: not room.voice.sessions)
    room.guild.voice_client = None  # and the bot too
    await wait_for(lambda: not room.voice.rooms)

async def test_carries_on_when_the_bot_reconnects(room, ears, monkeypatch):
    monkeypatch.setattr(voice, 'AWAY_SECONDS', 0.2)
    monkeypatch.setattr(voice, 'WATCH_SECONDS', 0.05)
    room.voice.open_room(room.guild, room.channel, told={ME})
    await wait_for(lambda: room.voice.sessions)
    first = room.voice.sessions[9, ME]
    room.guild.voice_client = VoiceClient(room.user.voice.channel)
    await wait_for(lambda: room.voice.sessions.get((9, ME), first) is not first)
    await room.voice.cog_unload()
    await wait_for(lambda: not room.voice.sessions and not room.voice.rooms)

async def test_listening_carries_on_after_a_restart(room, ears):
    room.user.voice.channel.members.append(other(room))
    await room.voice.on_playback_restored(room.guild, room.channel, None)
    assert not room.voice.rooms
    await room.voice.on_playback_restored(room.guild, room.channel, {'off': [OTHER], 'told': [ME, OTHER]})
    await wait_for(lambda: list(room.voice.sessions) == [(9, ME)])
    assert not room.channel.messages
    await room.voice.cog_unload()
    await wait_for(lambda: not room.voice.sessions and not room.voice.rooms)

async def test_saved_state_keeps_voice_control(room):
    saved = []
    del room.music.save_state
    room.music.frozen = False
    room.music.store = SimpleNamespace(save=saved.append)
    room.music.players[9].guild = SimpleNamespace(voice_client=SimpleNamespace(channel=SimpleNamespace(id=5)))
    room.music.players[9].channel = SimpleNamespace(id=6)
    room.music.save_state()
    room.music.voice_rooms = {9: SimpleNamespace(off={OTHER}, told={ME, OTHER})}
    room.music.save_state()
    assert [state[9]['voice_control'] for state in saved] == [None, {'off': [OTHER], 'told': [ME, OTHER]}]

def test_only_loads_when_turned_on(monkeypatch):
    added = []

    async def add_cog(cog):
        added.append(cog)

    bot = SimpleNamespace(add_cog=add_cog)
    monkeypatch.delenv('VOICE_TRIAL', raising=False)
    asyncio.run(voice.setup(bot))
    assert not added
    monkeypatch.setenv('VOICE_TRIAL', '1')
    asyncio.run(voice.setup(bot))
    assert len(added) == 1

def test_every_icon_has_a_picture():
    assert sorted(path.stem for path in style.ICONS.iterdir()) == sorted(style.LOOK)

async def test_icons_are_uploaded_once(monkeypatch):
    monkeypatch.setattr(style, 'uploaded', {})
    emojis = []

    class Emoji(SimpleNamespace):
        def __str__(self): return f'<:{self.name}:1>'

    async def fetch():
        return list(emojis)

    async def create(*, name, image):
        assert len(name) <= 32 and len(image) < 256 * 1024
        emojis.append(Emoji(name=name))
        return emojis[-1]

    client = SimpleNamespace(fetch_application_emojis=fetch, create_application_emoji=create)
    assert style.icon('skip') == '⏭️'
    await style.load_icons(client)
    await style.load_icons(client)
    assert len(emojis) == len(style.LOOK)
    assert style.icon('skip').startswith('<:dj_skip_')
    assert style.decorate('📻 Bee').startswith('<:dj_radio_')

@pytest.mark.parametrize('position, knob', [(0, 0), (50, 6), (100, 11), (400, 11)])
def test_progress_bar(monkeypatch, position, knob):
    monkeypatch.setattr(style, 'uploaded', {name: f'[{name}]' for name in style.LOOK})
    parts = style.progress_bar(position, 100).strip('[]').split('][')
    assert len(parts) == style.BAR_LENGTH
    assert parts.index('bar_knob') == knob
