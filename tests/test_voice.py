import asyncio
import struct
from types import SimpleNamespace

import discord
import pytest
from nacl.secret import Aead

import hearing
import playercard
import style
from cogs import music, playlists, voice
from hearing import Listener
from phrases import new_volume, parse_command, pick_item, seek_target, skip_count, song_numbers
from speech import HINT, is_speech
from radio import Radio
from tests.fakes import text_of
from people import People
from tests.test_stats import Store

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
    ("Don'Ju skip to the good part", ('jump', 'the good part')),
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
    ("Don'Ju stop the radio", ('skip', 'radio')),
    ("Don'Ju start radio", ('radio', '')),
    ("Don'Ju, play the radio", ('radio', '')),
    ("Don'Ju, radio this song", ('radio', '')),
    ("Don'Ju start a radio from this one", ('radio', '')),
    ("Don'Ju, play more like this.", ('more', 'this')),
    ("Don'Ju more songs like this one please", ('more', 'this')),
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
    ("Don'Ju, pause.", ('pause', '')),
    ("Don'Ju, pause the music please.", ('pause', '')),
    ("Don'Ju, resume.", ('resume', '')),
    ("Don'Ju, keep playing.", ('resume', '')),
    ("Don'Ju, continue.", ('resume', '')),
    ("Don'Ju, play it again.", ('replay', '')),
    ("Don'Ju, start over.", ('replay', '')),
    ("Don'Ju, play this song from the beginning.", ('replay', '')),
    ("Don'Ju, go back.", ('back', '')),
    ("Don'Ju, previous song.", ('back', '')),
    ("Don'Ju, play the last song.", ('back', '')),
    ("Don'Ju, back.", ('back', '')),
    ("Don'Ju, shuffle.", ('shuffle', '')),
    ("Don'Ju, shuffle the queue.", ('shuffle', '')),
    ("Don'Ju, mix it up.", ('shuffle', '')),
    ("Don'Ju, clear the queue.", ('clear', '')),
    ("Don'Ju, undo.", ('undo', '')),
    ("Don'Ju, skip the play list.", ('skip', 'playlist')),
    ("Don'Ju, skip ball.", ('skip', 'all')),
    ("Don'Ju, skip them all.", ('skip', 'all')),
    ("Don'Ju, play stick figure radio", ('radio', 'stick figure')),
    ("Don'Ju, play slightly stupid and stick figure reggae playlists but make it like a radio",
     ('radio', 'slightly stupid and stick figure reggae playlists')),
    ("Don'Ju, make it like a radio.", ('radio', '')),
    ("Don'Ju, make a playlist of what we play most.", ('makeplaylist', 'what we play most')),
    ("Don'Ju, make me a reggae playlist.", ('makeplaylist', 'reggae')),
    ("Don'Ju, save this as road trip.", ('saveplaylist', 'road trip')),
    ("Don'Ju, show the playlists.", ('playlists', '')),
    ("Don'Ju, add this to road trip.", ('addto', 'road trip')),
    ("Don'Ju, add this song to the road trip playlist.", ('addto', 'the road trip')),
    ("Don'Ju, put it in the playlist called gym, please.", ('addto', 'gym')),
    ("Don'Ju, add this to my queue.", ('unknown', 'add this to my queue')),
    ("Don'Ju, put this on repeat.", ('repeat', 'song')),
    ("Don'Ju, play more stick figure.", ('more', 'stick figure')),
    ("Don'Ju, less Sublime.", ('less', 'Sublime')),
    ("Don'Ju, no more Sublime.", ('less', 'no more Sublime')),
    ("Don'Ju, turn off the radio.", ('skip', 'radio')),
    ("Don'Ju, turn the radio off.", ('skip', 'radio')),
    ("Don'Ju, radio off.", ('skip', 'radio')),
    ("Don'Ju, end the radio.", ('skip', 'radio')),
    ("Don'Ju, turn on the radio.", ('radio', '')),
    ("Don'Ju, put on some radio.", ('radio', '')),
    ("Don'Ju, start a new radio.", ('radio', '')),
    ("Don'Ju, switch to reggae radio.", ('radio', 'Reggae')),
    ("Don'Ju, change the radio to Stick Figure.", ('radio', 'Stick Figure')),
    ("Don'Ju, switch to a country station.", ('radio', 'Country')),
    ("Don'Ju, switch to the next song.", ('unknown', 'switch to the next song')),
    ("Don'Ju, change it to 50.", ('unknown', 'change it to 50')),
    ("Don'Ju, what radio is this?", ('playing', '')),
    ("Don'Ju, play Radio Ga Ga.", ('play', 'Radio Ga Ga')),
    ("Don'Ju, skip song 3.", ('skip', 'song 3')),
    ("Don'Ju, skip song number three please.", ('skip', 'song number three')),
    ("Don'Ju, skip songs 5 to 10.", ('skip', 'songs 5 to 10')),
    ("Don'Ju, skip songs 5-10.", ('skip', 'songs 5-10')),
    ("Don'Ju, skip five through ten.", ('skip', 'five through ten')),
    ("Don'Ju, skip songs 2, 4 and 5.", ('skip', 'songs 2, 4 and 5')),
    ("Don'Ju, skip #3.", ('skip', '#3')),
    ("Don'Ju, skip 3.", ('skip', '3')),
    ("Don'Ju, skip three songs.", ('skip', 'three')),
    ("Don'Ju, skip the next 5 songs.", ('skip', '5')),
    ("Don'Ju, skip the song.", ('skip', '')),
    ("Don'Ju, skip to song 3.", ('jump', 'song 3')),
    ("Don'Ju skip 2 song 3", ('jump', 'song 3')),
    ("Don'Ju, skip two songs.", ('skip', 'two')),
    ("Don'Ju, remove songs 5 to 10.", ('remove', 'songs 5 to 10')),
    ("Don'Ju, play some Rekay.", ('radio', 'Reggae')),
    ("Don'Ju, no more of this.", ('less', 'this')),
    ("Don'Ju, play more than a feeling.", ('play', 'more than a feeling')),
    ("Don'Ju, play No More Tears.", ('play', 'No More Tears')),
    ("Don'Ju, play one more night.", ('play', 'one more night')),
    ("Don'Ju, play car radio.", ('play', 'car radio')),
    ("Don'Ju, play a song on the radio.", ('play', 'a song on the radio')),
    ("Don'Ju, play Radio Ga Ga.", ('play', 'Radio Ga Ga')),
    ("Don'Ju, stop repeatin.", ('unknown', 'stop repeatin')),
    ("Don'Ju, skip the play-list.", ('skip', 'playlist')),
    ("Don'Ju, play the play list road trip.", ('playlist', 'road trip')),
    ("Don'Ju, skip the play lists.", ('skip', 'playlist')),
    ("Don'Ju, shuffle the cube.", ('shuffle', '')),
    ("Don'Ju, lauder.", ('unknown', 'lauder')),
    ("Don'Ju, play Skip Ball.", ('play', 'Skip Ball')),
    ("Don'Ju, stop bit.", ('unknown', 'stop bit')),
    ("Don'Ju, undo that.", ('undo', '')),
    ("Don'Ju, bring it back.", ('undo', '')),
    ("Don'Ju, put them back please.", ('undo', '')),
    ("Don'Ju, repeat.", ('repeat', 'song')),
    ("Don'Ju, repeat this song.", ('repeat', 'song')),
    ("Don'Ju, loop the queue.", ('repeat', 'queue')),
    ("Don'Ju, repeat the playlist.", ('repeat', 'queue')),
    ("Don'Ju, stop repeating.", ('repeat', 'off')),
    ("Don'Ju, turn off repeat.", ('repeat', 'off')),
    ("Don'Ju, volume 80.", ('volume', '80')),
    ("Don'Ju, set the volume to 50%.", ('volume', '50')),
    ("Don'Ju, volume up.", ('volume', 'up')),
    ("Don'Ju, turn it down.", ('volume', 'down')),
    ("Don'Ju, turn the volume up to eighty.", ('volume', 'eighty')),
    ("Don'Ju, turn down the music.", ('volume', 'down')),
    ("Don'Ju, louder.", ('volume', 'louder')),
    ("Don'Ju, make it quieter please.", ('volume', 'quieter')),
    ("Don'Ju, mute.", ('volume', 'mute')),
    ("Don'Ju, skip 30 seconds.", ('seek', 'skip 30 seconds')),
    ("Don'Ju, go to 1:30.", ('seek', 'go to 1:30')),
    ("Don'Ju, make it more chill.", ('more', 'chill')),
    ("Don'Ju, upbeat vibes please.", ('more', 'upbeat')),
    ("Don'Ju, change the vibe to throwbacks.", ('more', 'throwbacks')),
    ("Don'Ju, back to normal.", ('more', 'normal')),
    ("Don'Ju, set the mood to chill.", ('more', 'chill')),
    ("Don'Ju, more chill.", ('more', 'chill')),
    ("Don'Ju, play Party Rock Anthem.", ('play', 'Party Rock Anthem')),
    ("Don'Ju, play party vibes.", ('play', 'party vibes')),
    ("Don'Ju, play Good Vibrations.", ('play', 'Good Vibrations')),
    ("Don'Ju, go to 1:10:30.", ('seek', 'go to 1:10:30')),
    ("Don'Ju, go to an hour and ten minutes.", ('seek', 'go to an hour and ten minutes')),
    ("Don'Ju, forward thirty seconds.", ('seek', 'forward thirty seconds')),
    ("Don'Ju, go back ten seconds.", ('seek', 'go back ten seconds')),
    ("Don'Ju, jump to number three.", ('jump', 'number three')),
    ("Don'Ju, skip to Mona June.", ('jump', 'Mona June')),
    ("Don'Ju, play Mona June from the queue.", ('jump', 'Mona June')),
    ("Don'Ju, play Mona June next.", ('playnext', 'Mona June')),
    ("Don'Ju, stop listening to me.", ('unlisten', 'me')),
    ("Don'Ju, stop listening please.", ('unlisten', '')),
    ("Don'Ju, leave the channel.", ('leave', '')),
    ("Don'Ju, disconnect.", ('leave', '')),
    ("Don'Ju, play Leave the Door Open.", ('play', 'Leave the Door Open')),
    ("Don'Ju, play Back in Black.", ('play', 'Back in Black')),
    ("Don'Ju, play Pause by Pitbull.", ('play', 'Pause by Pitbull')),
    ("Don'Ju, play Ten Minutes.", ('play', 'Ten Minutes')),
    ("Don'Ju, play Shuffle by Bombay Bicycle Club.", ('play', 'Shuffle by Bombay Bicycle Club')),
    ("Don'Ju, play Again by Lenny Kravitz.", ('play', 'Again by Lenny Kravitz')),
    # Addressed, but not a command: above all, these must not clear the queue
    ("Don'Ju stop being weird", ('unknown', 'stop being weird')),
    ("Don'Ju is broken again", ('unknown', 'is broken again')),
    ("Don'Ju skipped it", ('unknown', 'skipped it')),
    ("Don'Ju play", ('resume', '')),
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

@pytest.mark.parametrize('said, expected', [
    ('1:30', 90), ('1:10:30', 4230), ('go to an hour and ten minutes', 4200), ('skip 2 hours', 7300), ('90', 90), ('+30', 130), ('-30', 70), ('go to 1:30', 90), ('skip 30 seconds', 130), ('forward thirty seconds', 130),
    ('go back ten seconds', 90), ('rewind 5 minutes', 0), ('go to one minute and twenty seconds', 80), ('skip to 40 seconds', 40),
    ('ahead a minute', 160), ('the chorus', None),
])
def test_seek_target(said, expected):
    assert seek_target(said, 100) == expected

@pytest.mark.parametrize('said, now, expected', [
    ('80', 100, 80), ('eighty', 100, 80), (30, 100, 30), ('up', 100, 125), ('louder', 190, 200), ('quieter', 10, 0), ('half', 100, 50), ('mute', 100, 0), ('500', 100, 200),
])
def test_new_volume(said, now, expected):
    assert new_volume(said, now) == expected

@pytest.mark.parametrize('said, expected', [
    ('song 3', [(3, 3)]), ('5-10', [(5, 10)]), ('songs ten to five', [(5, 10)]), ('song two', [(2, 2)]), ('song to', [(2, 2)]),
    ('songs two to for', [(2, 4)]), ('3 and 7', [(3, 3), (7, 7)]), ('1 to 3 and 6', [(1, 3), (6, 6)]), ('the third one', [(3, 3)]),
    ('number one', [(1, 1)]), ('99 problems', None), ('', None), ('the last one', None),
])
def test_song_numbers(said, expected):
    assert song_numbers(said) == expected

async def test_skipping_by_number(room):
    stopped = room.guild.voice_client.stopped
    said = await say(room, "Don'Ju, skip song 2")
    assert 'skipped a song from the queue' in said and 'Song b' in said and room.queue() == ['a', 'c', 'd']
    assert 'skipped 2 songs' in await say(room, "Don'Ju, skip songs 2 to 9") and room.queue() == ['a']
    assert room.guild.voice_client.stopped == stopped  # the song goes on
    assert 'only 1 waiting' in await say(room, "Don'Ju, skip song 4") and room.queue() == ['a']
    await say(room, "Don'Ju, undo")
    assert room.queue() == ['c', 'd', 'a']
    assert "couldn't find" in await say(room, "Don'Ju, remove song 8") and len(room.queue()) == 3
    await say(room, "Don'Ju, remove song 1 and 3")
    assert room.queue() == ['d']

async def test_the_queue_shows_a_radio_as_one_item(room):
    text = await say(room, "Don'Ju, show the queue")
    assert '`1.` Song a' in text and '`2-3` **📻 Bee (2 songs)**' in text and 'Next: Song b' in text and '`4.` Song d' in text
    assert 'Song c' not in text and 'From' not in text
    room.player.current.data = song('now', group='g', group_name='📻 Bee')
    for i in range(20):
        room.player.queue.put_nowait(song(f'x{i}'))
    text = await say(room, "Don'Ju, show the queue")
    assert 'From 📻 Bee' in text and '`16.` Song x11' in text and 'Song x12' not in text and 'and 8 more songs' in text
    assert '`5.` Song x0' in (card := room.music.player_card(room.player)[0].description) and 'Song x1' not in card and 'and 19 more in Queue' in card

async def test_leave_is_typed_and_keeps_the_queue(room):
    replies = []

    async def answer(text=None, *, view=None, **kwargs):
        replies.append(text or text_of(view))

    def person(user_id):
        return SimpleNamespace(guild=room.guild, user=SimpleNamespace(id=user_id, mention='<@1>', display_name='Me'),
                               response=SimpleNamespace(send_message=answer, is_done=lambda: False))

    leave = music.Music.leave.callback
    assert '/leave' in await say(room, "Don'Ju, leave") and room.guild.voice_client  # never by voice
    await leave(room.music, person(77))
    assert 'People are listening' in replies[-1] and room.guild.voice_client
    await leave(room.music, person(ME))
    assert 'Me sent me out of General' in replies[-1] and '/undo' in replies[-1]
    assert not room.guild.voice_client and not room.music.players
    assert [s['id'] for s in room.music.left_queues[9][0]] == ['now', 'a', 'b', 'c', 'd']
    await leave(room.music, person(ME))
    assert 'not in a voice channel' in replies[-1]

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
    def __init__(self, log, content=None, embed=None, delete_after=None, view=None):
        self.log = log
        self.channel = log
        self.id = id(self)
        self.view = view
        self.text = content or (text_of(view) if view else embed.description)
        self.delete_after = delete_after
        self.deleted = False

    async def edit(self, *, view, allowed_mentions=None):
        view.to_components()
        self.view = view
        self.text = text_of(view)

    async def delete(self, *, delay=None):
        self.deleted = True
        self.log.messages.remove(self)

class Channel:
    id = 6

    def __init__(self):
        self.messages = []

    async def send(self, content=None, *, embed=None, view=None, delete_after=None, allowed_mentions=None):
        if view:
            view.to_components()  # fails when Discord wouldn't take it
            assert not allowed_mentions.users  # panels notify, embeds don't
        self.messages.append(Message(self, content, embed, delete_after, view))
        return self.messages[-1]

class VoiceClient:
    def __init__(self, channel):
        self.channel = channel
        self.stopped = 0

    def is_connected(self): return True
    def is_playing(self): return True
    def is_paused(self): return False
    def stop(self): self.stopped += 1
    def pause(self): pass
    def resume(self): pass
    async def disconnect(self, *, force): self.guild.voice_client = None

def song(video_id, **extra):
    return {'id': video_id, 'title': f'Song {video_id}', 'webpage_url': f'https://www.youtube.com/watch?v={video_id}', **extra}

@pytest.fixture
async def room(monkeypatch):
    """The real music cog, playing, with three items queued, and someone in the channel."""
    cog = object.__new__(music.Music)
    cog.players, cog.voice_rooms, cog.voice_prefs, cog.left_queues, cog.tastes = {}, {}, {}, {}, {}
    cog.stats = SimpleNamespace(plays=lambda song_id: 2)
    cog.save_state = lambda: None
    cog.prefetch_next = lambda player: None

    bot = SimpleNamespace(get_cog=lambda name: {'Music': cog, 'Voice': spoken, 'Playlists': library}[name],
                          loop=SimpleNamespace(create_task=asyncio.ensure_future), voice_clients=[])
    cog.bot = bot
    cog.prefetch_tasks, cog.song_store = set(), Store()
    cog.people = People(cog.song_store)
    spoken, library = voice.Voice(bot), playlists.Playlists(bot)
    spot = SimpleNamespace(id=5, name='General', members=[])
    guild = SimpleNamespace(id=9, name='Home', voice_client=VoiceClient(spot))
    guild.voice_client.guild = guild
    user = SimpleNamespace(id=ME, name='me', display_name='Me', mention='<@1>', bot=False, guild=guild, voice=SimpleNamespace(channel=spot))
    spot.members += [user, SimpleNamespace(id=99, bot=True)]
    channel = Channel()

    async def no_loop(self):
        pass

    monkeypatch.setattr(music.MusicPlayer, 'player_loop', no_loop)
    player = cog.players[9] = music.MusicPlayer(bot, guild, channel)
    for item in (song('a'), song('b', group='g', group_name='📻 Bee'), song('c', group='g', group_name='📻 Bee'), song('d')):
        player.queue.put_nowait(item)
    player.current = SimpleNamespace(title='Now', webpage_url='u', thumbnail=None, duration=60, requested_by='me',
                                     is_cached=True, volume=.5, data=song('now'))
    player.playback_start_time = music.time.time() - 20
    return SimpleNamespace(voice=spoken, music=cog, bot=bot, guild=guild, user=user, channel=channel, player=player,
                           queue=lambda: [s['id'] for s in player.queue._queue])

async def say(room, text):
    await room.voice.run(parse_command(text), voice.VoiceInteraction(room.bot, room.guild, room.channel, room.user))
    return room.channel.messages[-1].text if room.channel.messages else None

async def test_skip_and_stop(room):
    assert 'skipped' in await say(room, "Don'Ju, skip")
    assert room.guild.voice_client.stopped == 1
    assert room.queue() == ['a', 'b', 'c', 'd']
    assert 'Me stopped the music' in await say(room, "Don'Ju, stop")
    assert room.guild.voice_client.stopped == 2
    assert room.queue() == []

async def test_skip_several(room):
    said = await say(room, "Don'Ju, skip three songs")
    assert 'skipped 3 songs' in said and 'Song a' in said and 'Song b' in said and 'Song c' not in said and '2 left' in said
    assert room.queue() == ['c', 'd'] and room.guild.voice_client.stopped == 1
    # More than there are skips them all
    said = await say(room, "Don'Ju, skip 50")
    assert 'skipped 3 songs' in said and 'queue is empty' in said
    assert room.queue() == []

@pytest.mark.parametrize('said, count', [('all', 'all'), ('Everything', 'all'), ('radio', 'radio'), ('', 1), ('3', 3), ('Two', 2), ('to', 2), ('couple', 2), ('twenty', 20), ('0', 1)])
def test_skip_count(said, count):
    assert skip_count(said) == count

async def test_skip_a_playlist_or_everything(room):
    # The song playing isn't from one
    assert "isn't from a playlist" in await say(room, "Don'Ju, skip the playlist")
    assert room.queue() == ['a', 'b', 'c', 'd'] and not room.guild.voice_client.stopped
    room.music.players[9].current.data['group'] = 'g'
    assert 'skipped 3 songs' in await say(room, "Don'Ju, skip the playlist")
    assert room.queue() == ['a', 'd'] and room.guild.voice_client.stopped == 1
    assert 'queue is empty' in await say(room, "Don'Ju, skip all")
    assert room.queue() == [] and room.guild.voice_client.stopped == 2

async def test_playing_and_queue(room):
    assert 'Now playing' in await say(room, "Don'Ju, what's playing?")
    assert room.player.card.text.startswith('-# ▶️ Now playing\n### [Song now](u)') and '`0:20 / 1:00`' in room.player.card.text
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

@pytest.mark.parametrize('queued, place', [(True, '#5 in the queue'), (False, 'Playing now')])
async def test_one_card_has_what_was_said_and_the_song(room, monkeypatch, queued, place):
    found = song('dQw4w9WgXcQ', duration=60, thumbnail='https://i.ytimg.com/x.jpg', channel='Artist', view_count=3_814_978, like_count=29188)

    async def extract_info(query, **kwargs):
        return {'entries': [found]}

    async def cached_info(video_id):
        return dict(found)

    monkeypatch.setattr(music, 'extract_info', extract_info)
    room.music.cached_info = cached_info
    if not queued:
        room.player.current = None
        while not room.music.players[9].queue.empty():
            room.music.players[9].queue.get_nowait()
    interaction = voice.VoiceInteraction(room.bot, room.guild, room.channel, room.user, 'play Mona June')
    await room.voice.respond(('play', 'Mona June'), interaction)
    [card] = room.channel.messages
    lines = card.text.split('\n')
    assert '**Me** used a voice command: "Don\'Ju, play Mona June"' in lines[0]
    assert 'Song dQw4w9WgXcQ' in card.text and 'Artist' in card.text and place in card.text
    # A song that starts now has these on the player card
    assert ('3.8M views  •  29.2K likes  •  played 2 times' in card.text) == queued
    assert any(isinstance(item, discord.ui.Thumbnail) for item in card.view.walk_children()) == queued


async def test_voice_shows_who_queued_a_song(room, monkeypatch):
    async def playlist_info(url):
        return {'title': 'Mix', 'entries': [song('dQw4w9WgXcQ', duration=60), song('b', duration=60)]}

    monkeypatch.setattr(music, 'playlist_info', playlist_info)
    room.music.players[9].current.webpage_url = 'https://youtu.be/dQw4w9WgXcQ'
    said = await say(room, "Don'Ju, radio")
    assert '**Me** used a voice command' in said and '### 📻 More songs like this' in said and 'Songs like **' in said and '1 songs' not in said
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
    player.current.webpage_url = 'https://www.youtube.com/watch?v=now'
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

async def test_each_command_has_one_card(room):
    for said, shown in (("skip", 'Me skipped a song'), ("pause", 'Me paused the music'), ("resume", 'Me resumed the music'), ("volume 80", 'Me set the volume to 80%'),
                        ("shuffle", 'Me shuffled the queue'), ("repeat", 'Me put this song on repeat'), ("stop", 'Me stopped the music'), ("undo", 'Me brought back 5 songs')):
        room.channel.messages.clear()
        room.player.card = None
        interaction = voice.VoiceInteraction(room.bot, room.guild, room.channel, room.user, said)
        await room.voice.respond(parse_command(f"Don'Ju, {said}"), interaction)
        [card] = room.channel.messages
        assert f'"Don\'Ju, {said}"' in card.text and shown in card.text and ' by <@1>' not in card.text
        assert card.delete_after == (None if said in ('skip', 'stop', 'undo') else voice.BRIEF_SECONDS)

async def test_pause_keeps_the_position(room):
    await say(room, "Don'Ju, pause")
    room.player.paused_at -= 5
    assert room.player.paused and room.player.position() == pytest.approx(15, abs=1)
    text = room.music.player_card(room.player)[0].description
    assert '-# ⏸️ Paused' in text and '`0:15 / 1:00`' in text
    assert 'paused already' in await say(room, "Don'Ju, pause")
    await say(room, "Don'Ju, resume")
    assert not room.player.paused and room.player.position() == pytest.approx(15, abs=1)
    assert "isn't paused" in await say(room, "Don'Ju, resume")

async def test_stop_can_be_undone(room):
    await say(room, "Don'Ju, stop")
    assert room.queue() == []
    room.player.current = None
    await say(room, "Don'Ju, undo")
    assert room.queue() == ['now', 'a', 'b', 'c', 'd']
    assert 'nothing to bring back' in await say(room, "Don'Ju, undo")

async def test_moving_around(room):
    await say(room, "Don'Ju, go back ten seconds")
    assert room.player.seek_position == pytest.approx(10, abs=1) and room.queue()[0] == 'now' and not room.player.remember
    room.player.queue.get_nowait()
    assert 'only 1:00 long' in await say(room, "Don'Ju, go to 2:30")
    assert room.queue()[0] == 'a'
    await say(room, "Don'Ju, jump to the radio")
    assert room.queue() == ['b', 'c', 'a', 'd']
    assert 'no song to go back to' in await say(room, "Don'Ju, back")
    room.player.history = [song('old')]
    await say(room, "Don'Ju, back")
    assert room.queue() == ['old', 'now', 'b', 'c', 'a', 'd']
    await say(room, "Don'Ju, clear the queue")
    assert room.queue() == []

async def test_shuffle_keeps_a_radio_together(room):
    await say(room, "Don'Ju, shuffle")
    queue = room.queue()
    assert sorted(queue) == ['a', 'b', 'c', 'd'] and abs(queue.index('b') - queue.index('c')) == 1

async def test_nothing_said_makes_it_leave(room):
    assert "don't leave" in await say(room, "Don'Ju, leave")
    assert room.guild.voice_client and room.player.current and not room.guild.voice_client.stopped

@pytest.mark.parametrize('minutes, people, stays', [(6, True, True), (29, True, True), (31, True, False), (4, False, True), (6, False, False)])
async def test_it_waits_longer_while_people_are_there(room, minutes, people, stays):
    room.player.current = None
    while not room.player.queue.empty():
        room.player.queue.get_nowait()
    if not people:
        room.user.voice.channel.members.pop(0)
    room.player.active_at = music.time.monotonic() - minutes * 60
    await room.music.check_idle(room.player)
    assert bool(room.guild.voice_client) == stays

async def test_leaves_when_idle_or_alone(room, monkeypatch):
    members = room.user.voice.channel.members
    old = music.time.monotonic() - music.QUIET_SECONDS - 1

    async def left():
        room.player.active_at = old
        await room.music.check_idle(room.player)
        return room.guild.voice_client is None

    assert not await left()  # playing to someone
    vc = room.guild.voice_client
    members.pop(0)
    room.player.active_at = music.time.monotonic() - 60
    await room.music.check_idle(room.player)
    assert room.guild.voice_client  # nobody there, but not for long
    assert await left() and not room.music.players  # playing to nobody
    assert [s['id'] for s in room.music.left_queues[9][0]] == ['now', 'a', 'b', 'c', 'd']

    members.insert(0, room.user)
    room.guild.voice_client = vc
    room.music.players[9] = room.player
    room.player.current = SimpleNamespace(data=song('now'))
    room.player.paused_at = 1
    assert not await left()  # paused with a queue still counts as in use
    room.player.current = room.player.paused_at = None
    while not room.player.queue.empty():
        room.player.queue.get_nowait()
    assert await left()

class Source(SimpleNamespace):
    def cleanup(self): pass

async def play_through(room, monkeypatch, ended, fetch=None):
    """Run the real player loop; ended(player, song id) is called while each song plays and ends it."""
    monkeypatch.undo()
    played = []

    async def fetch_song(info):
        return 'cache'

    async def presence(**kwargs):
        pass

    def create(data, **kwargs):
        return Source(title=data['title'], webpage_url='u', thumbnail=None, duration=60, is_cached=True, origin='cache',
                      data=data, seek=kwargs['seek_offset'], volume=None)

    async def ready():
        pass

    room.music.fetch_song = fetch or fetch_song
    room.music.stats.song_started = lambda song_id: None
    room.bot.wait_until_ready = ready
    room.bot.is_closed = lambda: False
    room.bot.change_presence = presence
    room.bot.loop.call_soon_threadsafe = lambda call: call()
    monkeypatch.setattr(music.YTDLSource, 'create_from_data', create)
    vc = room.guild.voice_client
    done = asyncio.Event()

    def play(source, after):
        vc.stop = lambda: after(None)
        played.append((source.data['id'], round(source.seek)))

        async def later():
            await asyncio.sleep(0.01)
            if ended(room.player, len(played)):
                done.set()
            else:
                after(None)

        asyncio.ensure_future(later())

    vc.play = play
    room.player.current = None
    task = asyncio.ensure_future(room.player.player_loop())
    async with asyncio.timeout(5):
        await done.wait()
    task.cancel()
    return played

async def test_the_loop_repeats_goes_back_and_seeks(room, monkeypatch):
    def ended(player, n):
        if n == 1:
            player.repeat = 'song'
        if n == 2:
            player.repeat = 'queue'
        if n == 3:  # repeats 'a' last, plays b
            player.repeat = 'off'
            player.seek_position = 30
            player.put_front([player.current.data])
            player.cut, player.remember = True, False
        return n == 5

    played = await play_through(room, monkeypatch, ended)
    assert played == [('a', 0), ('a', 0), ('b', 0), ('b', 30), ('c', 0)]
    assert room.queue() == ['d', 'a'] and [s['id'] for s in room.player.history] == ['a', 'b']

def names(rows):
    return [item.name for row in rows for item in row]

async def test_one_player_card(room):
    await room.player.show_card(repost=True)
    first = room.player.card
    await room.channel.send('chat')
    await room.player.show_card()  # a change while the song plays
    assert room.player.card is first
    room.player.current = SimpleNamespace(data=song('next'), volume=1, title='Next', webpage_url='u', duration=60, thumbnail=None)
    await room.player.show_card()
    second = room.player.card
    assert second is not first and first.deleted and 'Song next' in second.text and room.channel.messages[-1] is second
    playing, room.player.current = room.player.current, None
    await room.player.show_card()
    assert second.deleted and 'Nothing is playing' in room.player.card.text and len(room.channel.messages) == 2
    room.player.current = playing
    room.player.say('⏭️ Skipped by <@1>')
    text = room.music.player_card(room.player)[0].description
    assert 'Skipped by <@1>' in text and '**Up next**\n`1.` Song a\n`2.` Song b\n`3.` Song c\n`4.` Song d\n-# Say "skip song 2"' in text and 'Volume' not in text and 'Repeating' not in text
    room.player.volume *= 1.5
    room.player.repeat, room.music.prefs(9).on = 'song', False
    text = room.music.player_card(room.player)[0].description
    assert 'Volume 150%' in text and 'Repeating this song' in text and 'Voice control is off' in text
    room.music.prefs(9).on = True
    room.player.current = None
    embed, rows = room.music.player_card(room.player)
    assert 'Nothing is playing' in embed.description and names(rows) == ['radio', 'playlists', 'listen']
    room.player.dropped = [song('x')]
    assert names(room.music.player_card(room.player)[1]) == ['radio', 'playlists', 'undo', 'listen']

async def test_the_bar_moves_every_second(room):
    await room.player.show_card()
    card, seen = room.player.card, []
    edit = card.edit

    async def count(**kwargs):
        await edit(**kwargs)
        seen.append(card.text.split('`')[1])

    card.edit = count
    task = asyncio.create_task(room.player.tick(room.player.current))
    await asyncio.sleep(2.6)
    first, second = (int(text.split(' /')[0][-2:]) for text in seen[:2])
    assert second == first + 1 and len(seen) in (2, 3)
    room.player.pause()
    amount = len(seen)
    await asyncio.sleep(1.2)
    assert len(seen) == amount
    room.player.resume()

    # It stands still when the card is gone, and never posts one
    async def gone(**kwargs):
        raise discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'no')

    card.edit = gone
    await asyncio.wait_for(task, 3)
    assert room.channel.messages == [card]

async def test_a_note_goes_off_the_card_again(room, monkeypatch):
    monkeypatch.setattr(music, 'NOTE_SECONDS', -0.9)
    refreshed = []
    room.player.refresh = lambda: refreshed.append(1)
    room.player.say('Skipped')
    await wait_for(lambda: len(refreshed) == 2)
    room.player.say('Skipped')
    await room.player.close('Bye')
    await asyncio.sleep(0.2)
    assert len(refreshed) == 3

def test_buttons_say_what_they_do(room):
    def labels():
        return [b.label for row in [*room.music.player_card(room.player)[1], options()] for b in row]

    def options():
        return next(row for row in playercard.options_panel(room.music, 9).walk_children() if isinstance(row, discord.ui.ActionRow)).children

    assert labels() == ['Back', 'Pause', 'Skip', 'Queue', 'Radio', 'Playlists', 'Options', 'Stop', 'Shuffle', 'Repeat: off', 'Stop listening']
    room.player.paused_at, room.player.repeat = 1, 'song'
    room.music.prefs(9).on = False
    assert {'Resume', 'Repeat: song', 'Start listening'} <= set(labels())

async def test_the_card_stays_at_the_bottom(room, monkeypatch):
    monkeypatch.setattr(music, 'SINK_QUIET', 0.02)
    monkeypatch.setattr(music, 'SINK_LATEST', 0.1)
    await room.player.show_card()
    first = room.player.card
    first.id = 10

    async def post(message_id, channel=room.channel):
        await room.music.on_message(SimpleNamespace(id=message_id, channel=channel, guild=room.guild))

    await post(10)  # the card itself
    await post(11, SimpleNamespace(id=1))
    await room.music.on_message(SimpleNamespace(id=12, channel=room.channel, guild=None))
    assert room.player.sink_task is None
    await post(13)
    await post(14)
    await asyncio.sleep(0.015)
    assert room.player.card is first  # not until it's quiet
    await asyncio.sleep(0.08)
    second = room.player.card
    assert second is not first and first.deleted and room.channel.messages[-1] is second and room.player.sink_task is None

    second.id = 20
    for message_id in range(21, 40):  # a chat that doesn't stop
        await post(message_id)
        await asyncio.sleep(0.01)
    assert room.player.card is not second

    room.player.card.id = 50
    await post(51)
    room.player.card.id = 52  # a new song's card came first
    third = room.player.card
    await asyncio.sleep(0.08)
    assert room.player.card is third
    room.player.current = room.player.loading = None
    await post(60)
    assert room.player.sink_task is None  # nothing is playing

async def test_a_card_from_before_the_panels_is_replaced(room):
    await room.player.show_card()
    old = room.player.card

    async def edit(**kwargs):
        raise discord.HTTPException(SimpleNamespace(status=400, reason='Bad Request'), 'no')

    old.edit = edit
    await room.player.show_card()
    assert old.deleted and room.channel.messages == [room.player.card]

async def test_a_slow_command_says_it_is_working(room, monkeypatch):
    monkeypatch.setattr(voice, 'STATUS_AFTER', 0.02)
    go = asyncio.Event()

    async def radio(interaction, search):
        await interaction.edit_original_response(content='Tuning')
        await go.wait()
        await interaction.send('Tuned')

    room.music.queue_radio = radio
    interaction = voice.VoiceInteraction(room.bot, room.guild, room.channel, room.user, 'radio x')
    task = asyncio.create_task(room.voice.respond(('radio', 'x'), interaction))
    await wait_for(lambda: room.channel.messages)
    assert 'Tuning' in room.channel.messages[0].text
    go.set()
    await task
    assert ['Tuned' in message.text for message in room.channel.messages] == [True]

def test_a_long_card_still_fits():
    view = style.panel(style.card('queue', 'Long', *['x' * 90] * 60), [playercard.Control('queue')])
    assert len(text_of(view)) < 4000 and view.to_components()

async def test_buttons(room):
    replies = []
    room.bot.active = asyncio.Event()

    def press(name):
        response = SimpleNamespace(is_done=lambda: bool(replies))

        async def reply(content=None, *, embed=None, view=None, ephemeral=False, allowed_mentions=None):
            replies.append(content or (embed.description if embed else text_of(view)))

        async def defer(**kwargs):
            pass

        response.send_message, response.defer = reply, defer
        replies.clear()
        interaction = SimpleNamespace(client=room.bot, guild=room.guild, channel=room.channel, user=room.user, response=response, edit_original_response=reply, delete_original_response=defer)
        return interaction, next(b for b in buttons.children if b.name == name)

    buttons = playercard.PlayerButtons()
    assert buttons.is_persistent()
    interaction, _ = press('skip')
    assert not await buttons.interaction_check(interaction)  # the other replica answers
    room.bot.active.set()
    assert await buttons.interaction_check(interaction)

    async def find_radio(what):
        assert what == 'KBong'
        return SimpleNamespace(recipe={'artists': ['KBong'], 'seeds': ['k0']}, name='KBong', songs=[song(f'k{i}') for i in range(6)])

    async def songs_like(what):
        tuning.append(room.player.note)
        return [song(f'm{i}') for i in range(6)]

    tuning = []
    room.music.find_radio, room.music.songs_like = find_radio, songs_like
    for name in playercard.BUTTONS:
        room.player.current = room.player.current or SimpleNamespace(title='Now', duration=60, thumbnail=None, volume=1)
        room.player.current.data = song('now', channel='KBong')
        room.player.current.webpage_url = 'u'
        room.player.radio = Radio({'artists': ['KBong'], 'seeds': ['k0']}, '📻 KBong')
        room.player.note = None
        interaction, button = press(name)
        await button.callback(interaction)
        assert not any('went wrong' in reply for reply in replies), name
        if name not in ('back', 'queue', 'shuffle', 'radio', 'options', 'mood', 'playlists', 'nowplaying', 'pick', 'close'):
            assert room.player.note and '<@1>' in room.player.note[0], name
        if name == 'more':
            assert 'Tuning the radio' in tuning[0][0]  # finding songs takes a few seconds
            assert 'More like Song now' in room.player.note[0] and room.player.note[0].endswith('More like Song now - KBong • 5 new songs up next')
        if name == 'less':
            assert 'Less like Song now' in room.player.note[0]
    assert not room.music.prefs(9).on
    room.user.voice = None
    assert not await buttons.interaction_check(press('skip')[0]) and 'Join my voice channel' in replies[0]

async def test_session_acts_and_never_logs_speech(room, ears, caplog):
    caplog.set_level('DEBUG')
    room.music.prefs(9).told.add(ME)
    ears += ["Don't tell anyone", "Don'Ju skip", "", "Don'Ju what about secrets", "Don'Ju stop listening to me"]
    room.voice.open_room(room.guild, room.channel)
    room.voice.open_room(room.guild, room.channel)  # a second time changes nothing
    await wait_for(lambda: FakeSpeech.stopped)
    assert room.guild.voice_client.stopped == 1
    assert (FakeSpeech.started, FakeSpeech.stopped) == (1, 1)
    assert "4 clips, 3 commands" in caplog.text
    # Everyone sees what was said to the bot, and nothing else
    heard = [message.text for message in room.channel.messages if '**Me** used a voice command' in message.text]
    assert [text.split('command: "')[1].split('\n')[0].strip('"') for text in heard] == ["Don'Ju, skip", "Don'Ju, what about secrets", "Don'Ju, stop listening to me"]
    assert not any('tell anyone' in message.text for message in room.channel.messages)
    assert "tell anyone" not in caplog.text and "secrets" not in caplog.text
    # Still on for others, but never again for this person
    assert room.music.prefs(9).off == {ME} and room.music.prefs(9).on
    await asyncio.sleep(0.1)
    assert not room.voice.sessions and room.voice.rooms
    await room.voice.cog_unload()

async def test_stop_listening_is_for_everyone(room, ears, monkeypatch):
    monkeypatch.setattr(voice, 'WATCH_SECONDS', 0.05)
    room.music.prefs(9).told |= {ME, OTHER}
    room.user.voice.channel.members.append(other(room))
    room.voice.open_room(room.guild, room.channel)
    await wait_for(lambda: len(room.voice.sessions) == 2)
    ears.append("Don'Ju stop listening")
    await wait_for(lambda: not room.voice.sessions and not room.voice.rooms)
    assert not room.music.prefs(9).on and 'I stopped listening' in room.channel.messages[0].text
    # It stays off when the bot joins again
    await room.voice.on_voice_joined(room.guild, room.channel, False)
    assert not room.voice.rooms

@pytest.fixture
def listen(room, monkeypatch):
    monkeypatch.setattr(voice, 'WATCH_SECONDS', 0.05)
    room.replies = []

    async def reply(text=None, *, view=None, ephemeral=False, **kwargs):
        room.replies.append((text or text_of(view), ephemeral))

    async def join(interaction):
        room.guild.voice_client = room.vc
        await room.voice.on_voice_joined(room.guild, room.channel, False)
        return True

    async def delete():
        pass

    room.vc, room.guild.voice_client = room.guild.voice_client, None
    room.music.join = join
    interaction = SimpleNamespace(user=room.user, guild=room.guild, channel=room.channel, delete_original_response=delete,
                                  response=SimpleNamespace(send_message=reply, is_done=lambda: False))
    return lambda who='everyone': room.voice.listen.callback(room.voice, interaction, who)

async def test_listens_to_everyone_as_soon_as_it_joins(room, ears, listen):
    await room.music.join(None)
    assert 'Listening in General' in room.channel.messages[0].text and 'no audio is saved' in room.channel.messages[0].text
    await wait_for(lambda: set(room.voice.sessions) == {(9, ME)})  # not the bot
    assert len(room.channel.messages) == 1

    # Someone who joins later is told first, once
    room.user.voice.channel.members.append(other(room))
    await wait_for(lambda: set(room.voice.sessions) == {(9, ME), (9, OTHER)})
    assert [message.text for message in room.channel.messages if '<@2>' in message.text] and len(room.channel.messages) == 2

    # One person can opt out, and in again
    await listen('just me')
    await wait_for(lambda: set(room.voice.sessions) == {(9, OTHER)})
    await asyncio.sleep(0.15)
    assert set(room.voice.sessions) == {(9, OTHER)} and "not listening to Me" in room.replies[-1][0]
    await listen('just me')
    await wait_for(lambda: len(room.voice.sessions) == 2)

    await listen()
    assert 'I stopped listening' in room.replies[-1][0] and not room.replies[-1][1]
    await wait_for(lambda: not room.voice.sessions and not room.voice.rooms and FakeSpeech.stopped)
    await listen()
    await wait_for(lambda: len(room.voice.sessions) == 2)
    assert 'Voice control is on' in room.replies[-1][0]
    await room.voice.cog_unload()

async def test_listen_brings_the_bot_in_and_turns_it_on(room, ears, listen):
    room.music.prefs(9).on = False
    await listen()
    await wait_for(lambda: room.voice.sessions)
    assert room.music.prefs(9).on and room.guild.voice_client
    await room.voice.cog_unload()

async def test_listen_needs_you_in_the_channel(room, ears, listen):
    room.user.voice = None
    await listen()
    assert 'Join my voice channel' in room.replies[-1][0] and not room.voice.rooms
    # But anyone can opt out from anywhere
    await listen('just me')
    assert room.music.prefs(9).off == {ME}

async def test_nobody_is_heard_before_being_told(room, ears, monkeypatch):
    monkeypatch.setattr(voice, 'WATCH_SECONDS', 0.02)
    monkeypatch.setattr(voice, 'RETRY_SECONDS', 0.02)

    async def send(*args, **kwargs):
        raise RuntimeError('no permission')

    works, room.channel.send = room.channel.send, send
    room.voice.open_room(room.guild, room.channel)
    await asyncio.sleep(0.2)
    assert not room.voice.sessions and not FakeSpeech.started
    room.channel.send = works
    await wait_for(lambda: room.voice.sessions)
    assert room.music.prefs(9).told == {ME}
    await room.voice.cog_unload()

async def test_a_crash_says_so_once_and_it_tries_again(room, ears, monkeypatch):
    monkeypatch.setattr(voice, 'WATCH_SECONDS', 0.02)
    monkeypatch.setattr(voice, 'RETRY_SECONDS', 0.05)
    works, tries = FakeSpeech.start, []

    async def start(self):
        tries.append(1)
        raise RuntimeError('no model')

    monkeypatch.setattr(FakeSpeech, 'start', start)
    room.music.prefs(9).told |= {ME, OTHER}
    room.user.voice.channel.members.append(other(room))
    room.voice.open_room(room.guild, room.channel)
    await wait_for(lambda: len(tries) >= 5)
    assert sum("isn't working" in message.text for message in room.channel.messages) == 1
    monkeypatch.setattr(FakeSpeech, 'start', works)
    await wait_for(lambda: FakeSpeech.started and len(room.voice.sessions) == 2)
    await room.voice.cog_unload()

async def test_session_ends_when_the_person_leaves(room, ears, monkeypatch):
    monkeypatch.setattr(voice, 'AWAY_SECONDS', 0.2)
    room.music.prefs(9).told.add(ME)
    room.voice.open_room(room.guild, room.channel)
    await wait_for(lambda: FakeSpeech.started)
    room.user.voice.channel.members.clear()
    room.user.voice = None
    await wait_for(lambda: not room.voice.sessions)
    room.guild.voice_client = None  # and the bot too
    await wait_for(lambda: not room.voice.rooms)
    assert room.music.prefs(9).on

async def test_carries_on_when_the_bot_reconnects(room, ears, monkeypatch):
    monkeypatch.setattr(voice, 'AWAY_SECONDS', 0.2)
    monkeypatch.setattr(voice, 'WATCH_SECONDS', 0.05)
    room.music.prefs(9).told.add(ME)
    room.voice.open_room(room.guild, room.channel)
    await wait_for(lambda: room.voice.sessions)
    first = room.voice.sessions[9, ME]
    room.guild.voice_client = VoiceClient(room.user.voice.channel)
    await wait_for(lambda: room.voice.sessions.get((9, ME), first) is not first)
    await room.voice.cog_unload()
    await wait_for(lambda: not room.voice.sessions and not room.voice.rooms)

@pytest.mark.parametrize('saved, on, heard', [
    ({'off': [OTHER], 'told': [ME, OTHER]}, True, [(9, ME)]),  # saved by the version before
    ({'on': False, 'off': [], 'told': [ME]}, False, []),
    (None, True, None),
])
async def test_everything_carries_on_after_an_update(room, ears, monkeypatch, saved, on, heard):
    room.user.voice.channel.members.append(other(room))
    music_cog, guild = room.music, room.guild
    music_cog.players.clear()
    data = {'voice_channel': 5, 'text_channel': 6, 'queue': [song('x', _resume_position=12.5), song('y')], 'voice_control': saved,
            'paused': True, 'volume': .4, 'repeat': 'queue', 'card': 77}

    async def load():
        return {'9': data, '10': {'voice_channel': None, 'text_channel': None, 'queue': [], 'voice_control': {'on': True, 'off': [3], 'told': []}}}

    async def ready():
        pass

    joined = []
    music_cog.store = SimpleNamespace(load=load)
    room.bot.wait_until_ready, room.bot.warmed_up = ready, True
    room.bot.get_guild = lambda guild_id: guild if guild_id == 9 else None
    room.bot.dispatch = lambda *event: joined.append(event)
    room.channel.get_partial_message = lambda message_id: SimpleNamespace(id=message_id)
    guild.get_channel = {5: room.user.voice.channel, 6: room.channel}.get
    await music_cog.load_state()
    player = music_cog.players[9]
    assert (player.seek_position, player.start_paused, player.volume, player.repeat, player.card.id) == (12.5, True, .4, 'queue', 77)
    assert player.queue.qsize() == 2 and joined == [('voice_joined', guild, room.channel, True)]
    assert music_cog.prefs(9).on is on and music_cog.prefs(10).off == {3}
    if heard is not None:
        await room.voice.on_voice_joined(*joined[0][1:])
        await asyncio.sleep(0.05)
        assert list(room.voice.sessions) == heard and not room.channel.messages
        await room.voice.cog_unload()

async def test_saved_state(room):
    saved = []
    del room.music.save_state
    room.music.frozen = False
    room.music.store = SimpleNamespace(save=saved.append)
    room.music.prefs(9).off.add(OTHER)
    room.music.prefs(10).on = False
    room.player.queue._queue.clear()
    room.music.save_state()
    [state] = saved
    assert state[9]['voice_control'] == {'on': True, 'off': [OTHER], 'told': []} and state[10]['voice_control']['on'] is False
    assert (state[9]['voice_channel'], state[9]['text_channel'], len(state[9]['queue'])) == (5, 6, 1)
    assert state[9]['queue'][0]['_resume_position'] == pytest.approx(20, abs=1)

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

@pytest.mark.parametrize('position, knob', [(0, 0), (50, 4), (100, 8), (400, 8)])
def test_progress_bar(monkeypatch, position, knob):
    monkeypatch.setattr(style, 'uploaded', {name: f'[{name}]' for name in style.LOOK})
    parts = style.progress_bar(position, 100).strip('[]').split('][')
    assert len(parts) == style.BAR_LENGTH
    assert parts.index('bar_knob') == knob


@pytest.mark.parametrize('search, expected', [('Fred Again', 'song'), ('Fred Again boiler room', 'set'), ('Fred Again live set', 'set'), ('lofi girl live stream', 'live')])
async def test_a_voice_search_gets_a_whole_set_only_if_it_sounds_like_one(search, expected, monkeypatch):
    async def extract_info(query, **kwargs):
        return {'entries': [{'id': 'set', 'duration': 3600}, {'id': 'song', 'duration': 200},
                            {'id': 'live', 'live_status': 'is_live'}]}

    async def ignore(**kwargs):
        pass

    async def queue_song(interaction, url, **kwargs):
        queued.append(url.split('=')[1])

    queued = []
    monkeypatch.setattr(music, 'extract_info', extract_info)
    cog = SimpleNamespace(queue_song=queue_song)
    await music.Music.play_first(cog, SimpleNamespace(edit_original_response=ignore), search)
    assert queued == [expected]

async def test_leaving_does_not_try_the_next_song(room):
    player, seen = room.player, []
    player.task = asyncio.create_task(asyncio.sleep(60))

    async def disconnect(force):
        await asyncio.sleep(0)
        seen.append(player.task.cancelled())

    room.guild.voice_client.disconnect = disconnect
    await room.music.cleanup(room.guild, "Bye")
    assert seen == [True]
