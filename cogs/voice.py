"""Voice control: after /listen, "Don'Ju, skip" does what /skip does.

One /listen turns it on for everyone in the bot's voice channel. People are told
before they're listened to, and anyone can opt out. On when VOICE_TRIAL=1 (the test bot).
"""
import asyncio
import contextlib
import logging
import os
import time
from types import SimpleNamespace
from typing import Literal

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
MAX_LISTENERS = 10  # they share one speech process
WATCH_SECONDS = 1  # how often to look for people who joined
STALE_SECONDS = 8  # don't act on something said this long ago
NOTICE_SECONDS = 15  # how long messages only meant for the speaker stay up

NO_MENTIONS = discord.AllowedMentions.none()

GUIDE = (
    "Start with **\"Don'Ju\"**, then:\n"
    "• **play** and a song name, or **play something random**\n"
    "• **play the playlist** and a name\n"
    "• **radio** and a genre, an artist or a song name, or **play some reggae**\n"
    "• **radio** or **more like this** for songs like the one playing\n"
    "• **skip** or **next**, or **skip 3**, **skip the playlist** or **skip all**\n"
    "• **stop** (clears the queue, like /stop)\n"
    "• **what's playing**, **show the queue**, **stats**\n"
    "• **remove** and a song name, its number, **the radio** or **the playlist**\n"
    "• **stop listening** (to you)")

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
        self.rooms = {}  # guild id -> where voice control is on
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

    @app_commands.command(name="listen", description="Turns voice control on or off for everyone in the voice channel")
    @app_commands.describe(who="\"just me\" stops or starts listening to only you, while it's on")
    @app_commands.guild_only()
    async def listen(self, interaction: discord.Interaction, who: Literal['everyone', 'just me'] = 'everyone'):
        """Start or stop listening to the people in the voice channel."""
        user = interaction.user
        guild = interaction.guild
        vc = guild.voice_client
        if not user.voice or (vc and vc.channel != user.voice.channel):
            return await interaction.response.send_message(err("Join my voice channel first!"), ephemeral=True)

        room = self.rooms.get(guild.id)
        if who == 'just me':
            if not room:
                return await interaction.response.send_message(err("Voice control is off. **/listen** turns it on."), ephemeral=True)
            return await interaction.response.send_message(self.leave_out(guild, room, user, user.id not in room.off),
                                                           allowed_mentions=NO_MENTIONS)
        if room:
            room.stop.set()
            return await interaction.response.send_message(f"{icon('mic_off')} Voice control is off.")

        # Acknowledges the command, and joins if needed
        if not await self.music.join(interaction):
            return
        # For everyone, so they know the bot hears them and how to use it. Replies to
        # the command are private, so this is a message of its own.
        await interaction.channel.send(embed=card(
            'mic', f"Voice control is on for everyone in {discord.utils.escape_markdown(user.voice.channel.name)}",
            "Give me a few seconds to get ready.\n", GUIDE,
            "-# I listen for \"Don'Ju\" from everyone in the channel, also those who join later. What you say to me "
            "after it is shown here; the rest is thrown away and no audio is saved.",
            "-# Don't want that? Say \"Don'Ju, stop listening\" or use **/listen just me**. "
            "**/listen** turns it off for everyone."))
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        self.open_room(guild, interaction.channel, told={member.id for member in self.people(guild)})

    @commands.Cog.listener()
    async def on_playback_restored(self, guild, channel, saved):
        """After an update or restart, carry on where voice control was on."""
        if saved:
            self.open_room(guild, channel, off=set(saved['off']), told=set(saved['told']))

    def people(self, guild):
        """The people in the bot's voice channel."""
        vc = guild.voice_client
        return [member for member in vc.channel.members if not member.bot] if vc else []

    def open_room(self, guild, channel, *, off=(), told=()):
        if guild.id not in self.rooms:
            # off: who doesn't want to be heard. told: who knows it's on.
            room = SimpleNamespace(channel=channel, off=set(off), told=set(told), stop=asyncio.Event())
            self.rooms[guild.id] = room
            self.spawn(self.watch(guild, room))

    async def watch(self, guild, room):
        """Listen to whoever is in the bot's channel, until it's turned off or the bot leaves."""
        self.music.voice_rooms[guild.id] = room
        self.music.save_state()
        last_here = time.monotonic()
        try:
            while not room.stop.is_set():
                if guild.voice_client:
                    last_here = time.monotonic()
                elif time.monotonic() - last_here > AWAY_SECONDS:
                    break
                for member in self.people(guild):
                    if member.id in room.off or (guild.id, member.id) in self.sessions or len(self.sessions) >= MAX_LISTENERS:
                        continue
                    if member.id not in room.told:
                        await self.tell(room, member)
                    self.begin(guild, room, member)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(WATCH_SECONDS):
                        await room.stop.wait()
        finally:
            for (guild_id, _), stop in self.sessions.items():
                if guild_id == guild.id:
                    stop.set()
            del self.rooms[guild.id]
            self.music.voice_rooms.pop(guild.id, None)
            self.music.save_state()

    async def tell(self, room, member):
        """Nobody is listened to without being told."""
        await room.channel.send(
            f"{icon('mic')} {member.mention} voice control is on in your channel: I listen for **\"Don'Ju\"**, and what you say "
            "to me after it is shown here. No audio is saved. Say **\"Don'Ju, help\"** for what I can do, or "
            "**\"Don'Ju, stop listening\"** and I won't listen to you.",
            allowed_mentions=discord.AllowedMentions(users=[member]))
        room.told.add(member.id)
        self.music.save_state()

    def leave_out(self, guild, room, user, out):
        """Stop, or start again, listening to one person. Returns what to tell everyone."""
        name = discord.utils.escape_markdown(user.display_name)
        if out:
            room.off.add(user.id)
            if stop := self.sessions.get((guild.id, user.id)):
                stop.set()
        else:
            room.off.discard(user.id)
        self.music.save_state()
        if out:
            return f"{icon('mic_off')} I'm not listening to **{name}** anymore. **/listen just me** turns it back on."
        return f"{icon('mic')} I'm listening to **{name}** again."

    async def respond(self, command, interaction):
        # Everyone sees what was said to the bot, whatever comes of it
        with contextlib.suppress(discord.HTTPException):
            await interaction.show()
        await self.run(command, interaction)

    def begin(self, guild, room, user):
        key = (guild.id, user.id)
        if key not in self.sessions:
            self.sessions[key] = asyncio.Event()
            self.spawn(self.session(guild, room, user, self.sessions[key]))

    def in_channel(self, user):
        vc = user.guild.voice_client
        return bool(vc and user.voice and user.voice.channel == vc.channel)

    async def session(self, guild, room, user, stop):
        """Listen to one person until they stop it or leave."""
        channel = room.channel
        vc = guild.voice_client
        listener = Listener(vc, user.id)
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
                    # Several people talking at once can get ahead of it
                    if time.monotonic() - now > STALE_SECONDS:
                        continue
                    text = await self.speech.transcribe(pcm)
                command = parse_command(text)
                if not command:
                    continue
                commands_heard += 1
                interaction = VoiceInteraction(self.bot, guild, channel, user, after_name(text))
                if command[0] == 'unlisten':
                    await interaction.show()
                    await channel.send(self.leave_out(guild, room, user, True), allowed_mentions=NO_MENTIONS)
                    break
                # In the background: finding a song takes seconds, and "skip" shouldn't wait for it
                self.spawn(self.respond(command, interaction))
        except Exception as e:
            log.warning(f"Voice control failed: {e!r}")
            if not room.stop.is_set():
                room.stop.set()
                with contextlib.suppress(discord.HTTPException):
                    await channel.send(err("Voice control stopped working. Use /listen to try again."))
        finally:
            listener.stop()
            del self.sessions[guild.id, user.id]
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
        for stop in [*(room.stop for room in self.rooms.values()), *self.sessions.values()]:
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
            if name == 'skip':
                await music.skip.callback(music, interaction, argument)
            elif name in ('stop', 'playing', 'queue', 'stats'):
                slash = {'stop': music.stop, 'playing': music.now_playing,
                         'queue': music.queue_info, 'stats': music.stats_info}
                await slash[name].callback(music, interaction)
            elif name in ('play', 'random', 'radio', 'playlist'):
                async with self.adding.setdefault(interaction.guild.id, asyncio.Lock()):
                    if name == 'play':
                        await music.play_first(interaction, argument)
                    elif name == 'playlist':
                        await music.playlist.callback(music, interaction, argument)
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
