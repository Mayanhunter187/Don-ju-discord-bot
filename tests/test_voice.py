import asyncio
import struct
from types import SimpleNamespace

import pytest
from nacl.secret import Aead

import hearing
from cogs import voice
from hearing import Listener, parse_command
from speech import HINT, is_speech

KEY = bytes(range(32))
ME, OTHER = 1, 2
PCM = b'\x01\x00' * 2 * hearing.FRAME_SAMPLES

@pytest.mark.parametrize('text, expected', [
    ("Don'Ju skip", ('skip', '')),
    ("Don't'Ju, skip.", ('skip', '')),
    ("Don'Ju's skip.", ('skip', '')),
    ("Hey Don'Ju, stop!", ('stop', '')),
    ("Don Ju play Mona June", ('play', 'Mona June')),
    ("Don't you skip this song", None),
    ("Don't stop now", None),
    ("I think we should skip this one", None),
    ("Don'Ju is broken again", None),
    ("Don'Ju skipped it", None),
    ("", None),
])
def test_parse_command(text, expected):
    assert parse_command(text) == expected

def test_noise_is_not_speech():
    assert is_speech("Don'Ju skip", 0.04, -0.3)
    # What the model made of a hum and of thumps
    assert not is_speech(HINT, 0.90, -0.9)
    assert not is_speech("You", 0.57, -2.2)
    assert not is_speech(HINT + '.', 0.1, -0.2)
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
    def __init__(self):
        self.contents = []

    async def edit(self, content):
        self.contents.append(content)

def test_session_reports_and_never_logs_speech(monkeypatch, caplog):
    said = ["Don'Ju skip", "Don't tell anyone", ""]
    clips = [b'x'] * 3

    class Heard:
        packets = frames = 5
        errors = 0
        stopped = False
        def __init__(self, vc, user_id):
            assert user_id == ME
        def start(self): pass
        def stop(self): Heard.stopped = True
        def keep_alive(self): pass
        def take(self): return clips.pop() if clips else None

    async def transcribe(pcm):
        return said.pop(0)

    async def run():
        cog = voice.Voice(None)
        stop, message = asyncio.Event(), Message()
        asyncio.get_running_loop().call_later(0.6, stop.set)
        vc = SimpleNamespace(is_connected=lambda: True)
        await cog.session(vc, ME, SimpleNamespace(transcribe=transcribe), message, stop)
        return message.contents

    monkeypatch.setattr(voice, 'Listener', Heard)
    caplog.set_level('DEBUG')
    contents = asyncio.run(run())
    assert "✅ **skip**: Don'Ju skip" in contents[-1]
    assert "not for me: Don't tell anyone" in contents[-1]
    assert contents[-1].startswith("🔇")
    assert Heard.stopped
    assert "3 clips, 1 commands" in caplog.text
    assert "tell anyone" not in caplog.text

def test_only_loads_for_the_trial(monkeypatch):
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
