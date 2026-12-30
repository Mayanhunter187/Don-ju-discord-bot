"""Speech to text, in its own process so it never holds up the audio.

Run as a script it loads the model, prints {"ready": true}, then answers each
clip on stdin (4-byte little-endian length, then 48 kHz 16-bit stereo PCM) with
one JSON line. Audio and text stay in memory; neither is logged.
"""
import asyncio
import json
import os
import struct
import sys

MODEL_DIR = os.getenv('WHISPER_MODEL_DIR', '/opt/whisper')
THREADS = 2
START_TIMEOUT = 60
CLIP_TIMEOUT = 20
# Without the name as a hint the model writes "Don'Juice"
HINT = "Don'Ju skip stop play radio queue remove"

def is_speech(text, no_speech_prob, avg_logprob):
    """False for noise, where the model tends to repeat the hint or make things up."""
    # A few words of the hint in its own order is it repeating the hint
    return bool(text) and no_speech_prob < 0.5 and avg_logprob > -1 and 'skip stop' not in text

class Speech:
    """The parent's side: one running speech process."""

    def __init__(self):
        self.process = None

    async def start(self):
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, __file__, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        async with asyncio.timeout(START_TIMEOUT):
            await self.answer()

    async def answer(self):
        line = await self.process.stdout.readline()
        if not line:
            raise RuntimeError("The speech process stopped")
        return json.loads(line)

    async def transcribe(self, pcm):
        """The text, or '' if it wasn't speech."""
        async with asyncio.timeout(CLIP_TIMEOUT):
            self.process.stdin.write(struct.pack('<I', len(pcm)) + pcm)
            await self.process.stdin.drain()
            return (await self.answer())['text']

    async def stop(self):
        if self.process and self.process.returncode is None:
            self.process.kill()
            await self.process.wait()

def main():
    os.nice(10)
    import numpy as np
    from faster_whisper import WhisperModel

    model = WhisperModel(MODEL_DIR, device='cpu', compute_type='int8', cpu_threads=THREADS, local_files_only=True)

    def transcribe(pcm):
        samples = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        # Stereo 48 kHz to mono 16 kHz
        audio = samples[:len(samples) // 6 * 6].reshape(-1, 6).mean(axis=1)
        segments, _ = model.transcribe(audio, language='en', beam_size=1, condition_on_previous_text=False,
                                       without_timestamps=True, hotwords=HINT)
        texts = [s.text.strip() for s in segments if is_speech(s.text.strip(), s.no_speech_prob, s.avg_logprob)]
        return ' '.join(texts)

    transcribe(bytes(48000 * 4))  # the first run is slower
    print(json.dumps({'ready': True}), flush=True)
    while header := sys.stdin.buffer.read(4):
        pcm = sys.stdin.buffer.read(struct.unpack('<I', header)[0])
        print(json.dumps({'text': transcribe(pcm)}), flush=True)

if __name__ == '__main__':
    main()
