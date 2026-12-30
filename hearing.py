"""Hear one person in a voice channel (for the voice command trial).

discord.py only sends audio. This reads the packets it ignores: undo the
transport encryption, then Discord's end-to-end encryption (DAVE) with the
session discord.py already keeps. A frame only decrypts with the key of the
person who sent it, so trying just the chosen person's key is what keeps
everyone else's audio unread. Nothing is written to disk.
"""
import re
import threading
import time

import davey
import discord
from nacl.exceptions import CryptoError
from nacl.secret import Aead

OPUS_PAYLOAD_TYPE = 120
DAVE_MARKER = b'\xfa\xfa'  # the end of every end-to-end encrypted frame
FRAME_SAMPLES = 960  # 20 ms at 48 kHz
SAMPLE_BYTES = 4  # 16-bit stereo
SECOND_BYTES = 48000 * SAMPLE_BYTES
END_OF_SPEECH = 0.6  # seconds without audio; Discord sends none during silence
MIN_SPEECH = 0.3
MAX_SPEECH = 10
RETRY_OTHERS = 0.2  # how often to check whether an unknown stream is the chosen person

# How the speech model writes "Don'Ju" ("Don'Ju's", "Don't'Ju", "Don'Juice").
# "Don't you" is left out: people say that all the time.
COMMAND = re.compile(
    r"\W*(?:(?:hey|ok|okay)\W+)?don\W*t?\W*(?:ju|jew|joo|juice)(?:\W?s)?\W+(skip|stop|play)\b\W*(.*)",
    re.IGNORECASE)

def parse_command(text):
    """(command, rest) if the text is addressed to the bot, else None."""
    match = COMMAND.match(text)
    return (match[1].lower(), match[2].strip()) if match else None

class Listener:
    """Collects what one user says over a connected voice client."""

    def __init__(self, voice_client, user_id, decoder=None):
        self.connection = voice_client._connection
        self.user_id = user_id
        self.decoder = decoder or discord.opus.Decoder()
        self.lock = threading.Lock()  # packets arrive on discord.py's reader thread
        self.pcm = bytearray()
        self.last_frame = 0
        self.stream = None  # the RTP stream (SSRC) that is the chosen person
        self.others = {}  # other stream -> when to check it again
        self.sequence = self.timestamp = None
        self.packets = self.frames = self.errors = 0

    def start(self):
        self.connection.add_socket_listener(self.on_packet)

    def stop(self):
        self.connection.remove_socket_listener(self.on_packet)
        with self.lock:
            self.pcm.clear()

    def keep_alive(self):
        """Keep the UDP path open while no music is being sent."""
        try:
            self.connection.socket.sendto(bytes(8), (self.connection.endpoint_ip, self.connection.voice_port))
        except (OSError, AttributeError):
            pass  # reconnecting

    def on_packet(self, data):
        if len(data) < 17 or data[0] >> 6 != 2 or data[1] & 0x7f != OPUS_PAYLOAD_TYPE:
            return
        stream = int.from_bytes(data[8:12], 'big')
        now = time.monotonic()
        if stream != self.stream:
            if now < self.others.get(stream, 0):
                return
            self.others[stream] = now + RETRY_OTHERS
        self.packets += 1
        session = self.connection.dave_session
        try:
            payload = self.open_transport(data)
            # Anything not end-to-end encrypted is a silence frame
            if session is None or not payload.endswith(DAVE_MARKER):
                return
            frame = session.decrypt(self.user_id, davey.MediaType.audio, payload)
        except (CryptoError, ValueError, IndexError):
            # Someone else's audio, or keys changing as people come and go
            if stream == self.stream:
                self.errors += 1
            return
        self.stream = stream
        self.add_frame(frame, int.from_bytes(data[2:4], 'big'), int.from_bytes(data[4:8], 'big'), now)

    def open_transport(self, data):
        """The payload of an aead_xchacha20_poly1305_rtpsize packet."""
        extended = data[0] & 0x10
        header = 12 + 4 * (data[0] & 0x0f) + (4 if extended else 0)
        box = Aead(bytes(self.connection.secret_key))
        payload = box.decrypt(bytes(data[header:-4]), bytes(data[:header]), bytes(data[-4:]) + bytes(20))
        if extended:
            payload = payload[4 * int.from_bytes(data[header - 2:header], 'big'):]
        if data[0] & 0x20:  # padding, its length in the last byte
            payload = payload[:-payload[-1]]
        return payload

    def add_frame(self, frame, sequence, timestamp, now):
        if self.sequence is not None and (sequence - self.sequence) & 0xffff > 0x8000:
            return  # late, its place has passed
        try:
            pcm = self.decoder.decode(frame, fec=False)
        except discord.opus.OpusError:
            self.errors += 1
            return
        with self.lock:
            if self.pcm and self.timestamp is not None:
                # Fill short pauses, which Discord doesn't send
                gap = (timestamp - self.timestamp - FRAME_SAMPLES) & 0xffffffff
                if gap <= END_OF_SPEECH * 48000:
                    self.pcm += bytes(gap * SAMPLE_BYTES)
            self.sequence, self.timestamp = sequence, timestamp
            self.pcm += pcm
            self.last_frame = now
            self.frames += 1

    def take(self):
        """What was said (48 kHz stereo PCM) once the person stops talking, else None."""
        with self.lock:
            if not self.pcm:
                return None
            if time.monotonic() - self.last_frame < END_OF_SPEECH and len(self.pcm) < MAX_SPEECH * SECOND_BYTES:
                return None
            pcm = bytes(self.pcm)
            self.pcm.clear()
        return pcm if len(pcm) >= MIN_SPEECH * SECOND_BYTES else None
