"""Voice control: after /listen, "Don'Ju, skip" does what /skip does.

The bot only listens to people who turned it on for themselves, and only while
they're in its voice channel. On when VOICE_TRIAL=1 (the test bot).
"""
import asyncio
import contextlib
import logging
import os
import time
from types import SimpleNamespace

import discord
from discord import app_commands
from discord.ext import commands

import metrics
from cogs.music import item_key, item_title, queue_items, shorten
from hearing import Listener
from phrases import after_name, parse_command, pick_item
from speech import Speech
from style import card, err, icon

log = logging.getLogger(__name__)

KEEP_ALIVE = 5
AWAY_SECONDS = 5  # out of the bot's channel this long ends it
MAX_LISTENERS = 5  # they share one speech process
NOTICE_SECONDS = 15  # how long messages only meant for the speaker stay up

NO_MENTIONS = discord.AllowedMentions.none()

GUIDE = (
    "Start with **\"Don'Ju\"**, then:\n"
    "• **play** and a song name, or **play something random**\n"
    "• **radio** and an artist or a song name, or **songs by** an artist\n"
    "• **radio** or **more like this** for songs like the one playing\n"
    "• **skip** or **next**\n"
    "• **stop** (clears the queue, like /stop)\n"
    "• **what's playing**, **show the queue**, **stats**\n"
    "• **remove** and a song name, its number, **the radio** or **the playlist**\n"
    "• **stop listening**")

class VoiceInteraction:
    """Stands in for a slash command's interaction, so voice runs the same code.

    What was said goes on a card everyone sees. Where a slash command shows its
    progress in a private reply, voice shows it on that card, and then the song.
    """
    by_voice = True

    def __init__(self, bot, guild, channel, user, said=''):
        self.client = bot
        self.guild = guild
        self.channel = channel
        self.user = user
        self.said = said
        self.response = SimpleNamespace(defer=self.defer, send_message=self.send)
        self.followup = SimpleNamespace(send=self.send)
        self.message = None  # the card
        self.announced = False

    async def defer(self, **kwargs):
        pass

    async def send(self, content=None, *, embed=None, ephemeral=False, seconds=NOTICE_SECONDS, **kwargs):
        return await self.channel.send(content, embed=embed, delete_after=seconds if ephemeral else None)

    async def show(self, *lines, what='', embed=None):
        """Post the card, or change what's under the command."""
        said = discord.utils.escape_markdown(shorten(self.said, 200))
        shown = card('mic', f"{discord.utils.escape_markdown(self.user.display_name)} used a voice command{what}",
                     f"> Don'Ju{', ' + said if said else ''}", *lines)
        if embed:
            if embed.thumbnail.url:
                shown.set_thumbnail(url=embed.thumbnail.url)
            for field in embed.fields:
                shown.add_field(name=field.name, value=field.value, inline=field.inline)
        if self.message:
            with contextlib.suppress(discord.NotFound):
                return await self.message.edit(embed=shown)
        self.message = await self.channel.send(embed=shown)

    async def announce(self, embed, what):
        """Put what was queued on the card, under what was said."""
        self.announced = True
        # Without its own heading, which the card's replaces
        await self.show('', *embed.description.split('\n')[1:], what=f" to {what}", embed=embed)

    async def edit_original_response(self, *, content=None, embed=None, view=None):
        await self.show(content)

    async def delete_original_response(self):
        if not self.announced:
            await self.show()

class Voice(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.sessions = {}  # (guild id, user id) -> event that ends the session
        self.tasks = set()  # keeps them from being garbage collected
        self.speech = None
        self.speech_lock = asyncio.Lock()  # one clip at a time
        self.adding = {}  # guild id -> lock, so songs queue in the order they were asked for

    @property
    def music(self):
        return self.bot.get_cog('Music')

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @app_commands.command(name="listen", description="Turns voice control on or off for you: say \"Don'Ju, skip\"")
    @app_commands.guild_only()
    async def listen(self, interaction: discord.Interaction):
        """Start or stop listening to the person who asked."""
        user = interaction.user
        guild = interaction.guild
        running = self.sessions.get((guild.id, user.id))
        if running:
            running.set()
            return await interaction.response.send_message(self.off(user), allowed_mentions=NO_MENTIONS)
        if len(self.sessions) >= MAX_LISTENERS:
            return await interaction.response.send_message(
                f"{icon('error')} I can only listen to {MAX_LISTENERS} people at a time.", ephemeral=True)
        vc = guild.voice_client
        if not user.voice or (vc and vc.channel != user.voice.channel):
            return await interaction.response.send_message(err("Join my voice channel first!"), ephemeral=True)

        # Acknowledges the command, and joins if needed
        if not await self.music.join(interaction):
            return
        # For everyone, so they know who the bot hears and how to use it. Replies to
        # the command are private, so this is a message of its own.
        await interaction.channel.send(embed=card(
            'mic', f"Voice control is on for {discord.utils.escape_markdown(user.display_name)}",
            "Give me a few seconds to get ready.\n", GUIDE,
            "-# I only hear people who use /listen. What they say to me after \"Don'Ju\" is shown here; "
            "no audio is saved. It ends when they leave the channel or use /listen again."))
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        self.begin(guild, interaction.channel, user)

    @commands.Cog.listener()
    async def on_playback_restored(self, guild, channel, user_ids):
        """After an update or restart, keep listening to the people who had it on."""
        for user_id in user_ids:
            user = guild.get_member(user_id)
            if user and self.in_channel(user):
                self.begin(guild, channel, user)

    def off(self, user):
        return f"{icon('mic_off')} Voice control is off for {discord.utils.escape_markdown(user.display_name)}."

    async def respond(self, command, interaction):
        # Everyone sees what was said to the bot, whatever comes of it
        with contextlib.suppress(discord.HTTPException):
            await interaction.show()
        await self.run(command, interaction)

    def begin(self, guild, channel, user):
        key = (guild.id, user.id)
        if key not in self.sessions:
            self.sessions[key] = asyncio.Event()
            self.spawn(self.session(guild, channel, user, self.sessions[key]))

    def in_channel(self, user):
        vc = user.guild.voice_client
        return bool(vc and user.voice and user.voice.channel == vc.channel)

    async def session(self, guild, channel, user, stop):
        """Listen to one person until they stop it or leave."""
        vc = guild.voice_client
        listener = Listener(vc, user.id)
        listeners = self.music.listeners.setdefault(guild.id, set())
        listeners.add(user.id)
        self.music.save_state()
        clips = commands_heard = 0
        log.info("Voice control started")
        try:
            await self.start_speech()
            listener.start()
            next_keep_alive = 0
            last_here = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.1)
                now = time.monotonic()
                if self.in_channel(user) and guild.voice_client is vc:
                    last_here = now
                elif now - last_here > AWAY_SECONDS:
                    break
                if now >= next_keep_alive:
                    listener.keep_alive()
                    next_keep_alive = now + KEEP_ALIVE
                pcm = listener.take()
                if not pcm:
                    continue
                clips += 1
                async with self.speech_lock:
                    text = await self.speech.transcribe(pcm)
                command = parse_command(text)
                if not command:
                    continue
                commands_heard += 1
                interaction = VoiceInteraction(self.bot, guild, channel, user, after_name(text))
                if command[0] == 'unlisten':
                    await interaction.show()
                    await channel.send(self.off(user), allowed_mentions=NO_MENTIONS)
                    break
                # In the background: finding a song takes seconds, and "skip" shouldn't wait for it
                self.spawn(self.respond(command, interaction))
        except Exception as e:
            log.warning(f"Voice control failed: {e!r}")
            with contextlib.suppress(discord.HTTPException):
                await channel.send(err(f"Voice control stopped working for {user.display_name}. Use /listen to try again."),
                                   delete_after=NOTICE_SECONDS)
        finally:
            listener.stop()
            del self.sessions[guild.id, user.id]
            listeners.discard(user.id)
            self.music.save_state()
            if not self.sessions:
                await self.stop_speech()
            # Counts only: what was said is never logged
            log.info(f"Voice control ended: {listener.packets} packets, {listener.frames} frames heard, "
                     f"{listener.errors} errors, {clips} clips, {commands_heard} commands")

    async def start_speech(self):
        async with self.speech_lock:
            if self.speech and self.speech.process.returncode is None:
                return
            speech = Speech()
            try:
                await speech.start()
            except BaseException:
                await speech.stop()
                raise
            self.speech = speech

    async def stop_speech(self):
        async with self.speech_lock:
            # Someone may have turned it on again meanwhile
            if self.speech and not self.sessions:
                await self.speech.stop()
                self.speech = None

    async def cog_unload(self):
        for stop in self.sessions.values():
            stop.set()
        if self.speech:
            await self.speech.stop()

    async def run(self, command, interaction):
        """Do what was asked, through the slash command's own code."""
        name, argument = command
        metrics.COMMANDS.labels(f'voice_{name}').inc()
        log.info(f"Voice command: {name}")
        music = self.music
        try:
            if name in ('skip', 'stop', 'playing', 'queue', 'stats'):
                slash = {'skip': music.skip, 'stop': music.stop, 'playing': music.now_playing,
                         'queue': music.queue_info, 'stats': music.stats_info}
                await slash[name].callback(music, interaction)
            elif name in ('play', 'random', 'radio'):
                async with self.adding.setdefault(interaction.guild.id, asyncio.Lock()):
                    if name == 'play':
                        await music.play_first(interaction, argument)
                    elif name == 'random':
                        await music.play.callback(music, interaction, 'random')
                    elif argument:
                        await music.radio.callback(music, interaction, argument)
                    else:
                        await self.radio_from_current(interaction)
            elif name == 'remove':
                await self.remove(interaction, argument)
            elif name == 'help':
                await interaction.send(embed=card('mic', "What you can say", GUIDE), ephemeral=True, seconds=60)
            else:
                reply = "I don't know that one." if argument else "Yes?"
                await interaction.send(f"{icon('mic')} {reply} Say **\"Don'Ju, help\"** for what I can do.", ephemeral=True)
        except Exception as e:
            metrics.COMMAND_ERRORS.labels(f'voice_{name}').inc()
            log.error(f"Voice command {name} failed: {e!r}")
            with contextlib.suppress(discord.HTTPException):
                await interaction.send(err(f"Something went wrong with that {name}."), ephemeral=True)

    async def radio_from_current(self, interaction):
        player = self.music.players.get(interaction.guild.id)
        if not player or not player.current:
            return await interaction.send(err("Nothing is playing. Say **radio** and a song name."), ephemeral=True)
        # It's playing already, so only the similar songs are added
        await self.music.queue_radio(interaction, player.current.webpage_url, include_song=False)

    async def remove(self, interaction, argument):
        player = self.music.players.get(interaction.guild.id)
        items = queue_items(player.queue._queue) if player else []
        index = pick_item([item_title(item) for item in items], argument)
        if index is None:
            said = discord.utils.escape_markdown(shorten(argument, 100))
            return await interaction.send(err(f"I couldn't find \"{said}\" in the queue."), ephemeral=True)
        await self.music.remove.callback(self.music, interaction, item_key(items[index]))

async def setup(bot):
    if os.getenv('VOICE_TRIAL') == '1':
        await bot.add_cog(Voice(bot))
