"""Voice command trial: /listen shows you what the bot hears you say.

It only listens to the person who ran it, for a few minutes, and only reports:
it doesn't act on commands yet. On when VOICE_TRIAL=1 (the test bot).
"""
import logging
import os
import time
import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from hearing import Listener, parse_command
from speech import Speech

log = logging.getLogger(__name__)

LISTEN_SECONDS = 300
KEEP_ALIVE = 5
SHOW_LINES = 8

class Voice(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.sessions = {}  # user id -> event that ends the session

    @app_commands.command(name="listen", description="Trial: listens to you for 5 minutes and shows you what it heard")
    @app_commands.guild_only()
    async def listen(self, interaction: discord.Interaction):
        """Start listening to the person who asked, or stop if already listening to them."""
        user = interaction.user
        if user.id in self.sessions:
            self.sessions[user.id].set()
            return await interaction.response.send_message("🔇 Stopped listening.", ephemeral=True)
        if self.sessions:
            return await interaction.response.send_message(
                "❌ I'm already listening to someone else. Try again in a few minutes.", ephemeral=True)
        vc = interaction.guild.voice_client
        if not user.voice or (vc and vc.channel != user.voice.channel):
            return await interaction.response.send_message("❌ Join my voice channel first!", ephemeral=True)

        stop = self.sessions[user.id] = asyncio.Event()
        speech = Speech()
        try:
            # Acknowledges the command, and joins if needed
            if not await self.bot.get_cog('Music').join(interaction):
                return
            message = await interaction.followup.send("🎙️ Getting ready to listen...", ephemeral=True, wait=True)
            try:
                await speech.start()
                await self.session(interaction.guild.voice_client, user.id, speech, message, stop)
            except Exception as e:
                log.warning(f"Voice trial failed: {e!r}")
                await message.edit(content="❌ Listening failed, so I stopped. The bot's log says why.")
        finally:
            del self.sessions[user.id]
            await speech.stop()

    async def session(self, vc, user_id, speech, message, stop):
        listener = Listener(vc, user_id)
        lines = []
        clips = commands_heard = 0
        await message.edit(content=self.text(lines))
        log.info("Voice trial started")
        listener.start()
        try:
            ends = time.monotonic() + LISTEN_SECONDS
            next_keep_alive = 0
            while time.monotonic() < ends and vc.is_connected() and not stop.is_set():
                await asyncio.sleep(0.1)
                if time.monotonic() >= next_keep_alive:
                    listener.keep_alive()
                    next_keep_alive = time.monotonic() + KEEP_ALIVE
                pcm = listener.take()
                if not pcm:
                    continue
                clips += 1
                started = time.monotonic()
                text = await speech.transcribe(pcm)
                if not text:
                    continue
                command = parse_command(text)
                commands_heard += bool(command)
                lines.append(self.line(text, command, time.monotonic() - started))
                await message.edit(content=self.text(lines))
        finally:
            listener.stop()
            # Counts only: what was said is never logged
            log.info(f"Voice trial ended: {listener.packets} packets, {listener.frames} frames heard, "
                     f"{listener.errors} errors, {clips} clips, {commands_heard} commands")
        note = "" if listener.frames else "\n⚠️ I never heard you. Were you muted?"
        await message.edit(content=self.text(lines, ended=True) + note)

    def line(self, text, command, seconds):
        said = discord.utils.escape_markdown(text[:150])
        return f"{f'✅ **{command[0]}**' if command else '▫️ not for me'}: {said} `({seconds:.1f}s)`"

    def text(self, lines, ended=False):
        head = "🔇 **Stopped listening.**" if ended else (
            "🎙️ **Listening to you, and only you, for 5 minutes.**\n"
            "Say \"Don'Ju, skip\", \"Don'Ju, stop\" or \"Don'Ju, play\" and a song. "
            "I'll show what I heard, but won't do it yet. Only you see this, and nothing is saved. "
            "Use /listen again to stop.")
        return '\n'.join([head, *lines[-SHOW_LINES:]])

async def setup(bot):
    if os.getenv('VOICE_TRIAL') == '1':
        await bot.add_cog(Voice(bot))
