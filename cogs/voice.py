"""Voice control: "Don'Ju, skip" does what /skip does.

It's on for everyone in the bot's voice channel whenever the bot is in one. People are
told before they're listened to, and anyone can opt out. "Don'Ju, stop listening" or
/listen turns it off until someone turns it on again. On when VOICE_TRIAL=1.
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
NOTICE_SECONDS = 20  # how long a card stays when nothing came of the command
RETRY_SECONDS = 15  # after a failure; doubles each time, up to RETRY_MAX
RETRY_MAX = 600
WORKING_SECONDS = 60  # listening this long means it works again
NO_MENTIONS = discord.AllowedMentions.none()
GUIDE = (
    "Start with **\"Don'Ju\"**, then:\n"
    "\n**Play**\n"
    "• **play** and a song name, or **play something random**\n"
    "• **play** a song name **next** to put it first\n"
    "• **play the playlist** and a name\n"
    "• **radio** and a genre, an artist or a song name, or **play some reggae**\n"
    "• **more like this** for songs like the one playing\n"
    "\n**Control**\n"
    "• **pause**, **resume**, **back**, **play it again**\n"
    "• **skip**, **skip 3**, **skip the playlist**, **skip all**\n"
    "• **go to 1:30**, **forward 30 seconds**, **back 10 seconds**\n"
    "• **louder**, **quieter**, **volume 80**, **mute**\n"
    "• **repeat** this song, **repeat the queue**, **stop repeating**\n"
    "• **stop** clears everything, **undo** brings it back\n"
    "\n**Queue**\n"
    "• **show the queue**, **what's playing**, **stats**\n"
    "• **shuffle**, **clear the queue**\n"
    "• **skip to** or **remove** and a song name, its number, **the radio** or **the playlist**\n"
    "\n**Listening**\n"
    "• **stop listening** for everyone, **stop listening to me** for just you")


class VoiceInteraction:
    """Stands in for a slash command's interaction, so voice runs the same code.

    Each voice command has one card everyone sees: who said what, and under it what came of it.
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
        self.done = False  # the card has the outcome

    async def defer(self, **kwargs):
        pass

    async def send(self, content=None, *, embed=None, ephemeral=False, seconds=NOTICE_SECONDS, **kwargs):
        """Put a command's answer on the card. What a slash command shows only the person goes away again."""
        self.done = True
        lines = [content]
        if embed:
            heading, *lines = embed.description.split('\n')
            lines = [f"**{heading.removeprefix('### ')}**", *lines]
        await self.show('', *lines, embed=embed, seconds=seconds if ephemeral else None)

    async def show(self, *lines, what='', embed=None, seconds=None):
        """Post the card, or change what's under the command."""
        said = discord.utils.escape_markdown(shorten(self.said, 200))
        shown = card('mic', f"{discord.utils.escape_markdown(self.user.display_name)} used a voice command{what}",
                     f"> Don'Ju{', ' + said if said else ''}", *lines)
        if embed:
            shown.color = embed.color
            if embed.thumbnail.url:
                shown.set_thumbnail(url=embed.thumbnail.url)
            for field in embed.fields:
                shown.add_field(name=field.name, value=field.value, inline=field.inline)
        if self.message:
            with contextlib.suppress(discord.NotFound):
                await self.message.edit(embed=shown, **({'delete_after': seconds} if seconds else {}))
                return
        self.message = await self.channel.send(embed=shown, delete_after=seconds)

    async def announce(self, embed, what):
        """Put what was queued on the card, under what was said."""
        self.done = True
        # Without its own heading, which the card's replaces
        await self.show('', *embed.description.split('\n')[1:], what=f" to {what}", embed=embed)

    async def edit_original_response(self, *, content=None, embed=None, view=None):
        await self.show(content)

    async def delete_original_response(self):
        if not self.done:
            await self.show()


class Voice(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.rooms = {}  # guild id -> where it's listening now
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

    @app_commands.command(name="listen", description="Turns voice control off or on again for the voice channel")
    @app_commands.describe(who="\"just me\" stops or starts listening to only you")
    @app_commands.guild_only()
    async def listen(self, interaction: discord.Interaction, who: Literal['everyone', 'just me'] = 'everyone'):
        """Start or stop listening to the people in the voice channel."""
        user = interaction.user
        guild = interaction.guild
        prefs = self.music.prefs(guild.id)
        # Opting out works from anywhere, also before the bot is in a channel
        if who == 'just me':
            return await interaction.response.send_message(
                embed=self.leave_out(guild, user, user.id not in prefs.off), allowed_mentions=NO_MENTIONS)
        vc = guild.voice_client
        if not user.voice or (vc and vc.channel != user.voice.channel):
            return await interaction.response.send_message(err("Join my voice channel first!"), ephemeral=True)
        if vc:
            return await self.toggle(interaction)
        prefs.on = True
        # Acknowledges the command and joins, which starts it (on_voice_joined)
        if await self.music.join(interaction):
            with contextlib.suppress(discord.HTTPException):
                await interaction.delete_original_response()

    async def toggle(self, interaction):
        """Turn voice control off, or on again, for everyone. Also the button on the player card."""
        guild = interaction.guild
        if self.music.prefs(guild.id).on:
            return await interaction.response.send_message(embed=self.turn_off(guild))
        self.music.prefs(guild.id).on = True
        await interaction.response.send_message(embed=card('mic', "Voice control is on", "I'm listening for **\"Don'Ju\"** again."))
        self.open_room(guild, interaction.channel)
        self.changed(guild)

    def turn_off(self, guild):
        """Stop listening to everyone. Returns the card that says so."""
        self.music.prefs(guild.id).on = False
        if room := self.rooms.get(guild.id):
            room.stop.set()
        self.changed(guild)
        return card('mic_off', "I stopped listening", "**/listen** or the microphone button on the player turns it back on.")

    def changed(self, guild):
        self.music.save_state()
        if player := self.music.players.get(guild.id):
            player.refresh()

    @commands.Cog.listener()
    async def on_voice_joined(self, guild, channel, restored):
        """The bot got into a voice channel: listen there, unless it was turned off."""
        if not self.music.prefs(guild.id).on:
            return
        if not restored:
            # For everyone, so they know the bot hears them and how to use it
            told = {member.id for member in self.people(guild)}
            try:
                await channel.send(embed=card(
                    'mic', f"Listening in {discord.utils.escape_markdown(guild.voice_client.channel.name)}",
                    "Say **\"Don'Ju\"** and what you want, like **play Mona June**, **skip**, **louder** or **more like this**. "
                    "**\"Don'Ju, help\"** shows everything.",
                    "-# I listen to everyone in the channel, also those who join later. What you say to me after "
                    "\"Don'Ju\" is shown here; the rest is thrown away and no audio is saved.",
                    "-# Don't want that? Say \"Don'Ju, stop listening to me\" or use **/listen just me**. "
                    "**/listen** turns it off for everyone."))
                self.music.prefs(guild.id).told |= told
            except (discord.HTTPException, AttributeError) as e:
                log.warning(f"Could not say that voice control is on: {e!r}")
        self.open_room(guild, channel)

    def people(self, guild):
        """The people in the bot's voice channel."""
        vc = guild.voice_client
        return [member for member in vc.channel.members if not member.bot] if vc else []

    def open_room(self, guild, channel):
        room = self.rooms.get(guild.id)
        if room and not room.stop.is_set():
            return
        room = SimpleNamespace(channel=channel, stop=asyncio.Event(), failures=0, retry_at=0)
        self.rooms[guild.id] = room
        self.spawn(self.watch(guild, room))

    def channel(self, guild, room):
        """Where the bot's cards go: the text channel it was last used in."""
        player = self.music.players.get(guild.id)
        return getattr(player, 'channel', None) or room.channel

    async def watch(self, guild, room):
        """Listen to whoever is in the bot's channel, until it's turned off or the bot leaves."""
        prefs = self.music.prefs(guild.id)
        last_here = time.monotonic()
        try:
            while not room.stop.is_set():
                now = time.monotonic()
                if guild.voice_client:
                    last_here = now
                elif now - last_here > AWAY_SECONDS:
                    break
                for member in self.people(guild) if now >= room.retry_at else []:
                    if member.id in prefs.off or (guild.id, member.id) in self.sessions or len(self.sessions) >= MAX_LISTENERS:
                        continue
                    try:
                        if member.id not in prefs.told:
                            await self.tell(guild, room, member)
                    except Exception as e:
                        log.warning(f"Could not tell someone they're heard, so not listening: {e!r}")
                        self.failed(room)
                        break
                    self.begin(guild, room, member)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(WATCH_SECONDS):
                        await room.stop.wait()
        finally:
            room.stop.set()
            if self.rooms.get(guild.id) is room:
                del self.rooms[guild.id]

    def failed(self, room):
        """Wait before trying again, longer each time."""
        room.retry_at = time.monotonic() + min(RETRY_SECONDS * 2 ** room.failures, RETRY_MAX)
        room.failures += 1

    async def tell(self, guild, room, member):
        """Nobody is listened to without being told."""
        await self.channel(guild, room).send(
            f"{icon('mic')} {member.mention} I listen for **\"Don'Ju\"** in your voice channel, and what you say "
            "to me after it is shown here. No audio is saved. Say **\"Don'Ju, help\"** for what I can do, or "
            "**\"Don'Ju, stop listening to me\"** and I won't listen to you.",
            allowed_mentions=discord.AllowedMentions(users=[member]))
        self.music.prefs(guild.id).told.add(member.id)
        self.music.save_state()

    def leave_out(self, guild, user, out):
        """Stop, or start again, listening to one person. Returns the card that says so."""
        prefs = self.music.prefs(guild.id)
        name = discord.utils.escape_markdown(user.display_name)
        if out:
            prefs.off.add(user.id)
            if stop := self.sessions.get((guild.id, user.id)):
                stop.set()
        else:
            prefs.off.discard(user.id)
        self.music.save_state()
        if out:
            return card('mic_off', f"I'm not listening to {name} anymore", "**/listen just me** turns it back on.")
        return card('mic', f"I'm listening to {name} again")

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
        vc = guild.voice_client
        listener = Listener(vc, user.id)
        clips = commands_heard = 0
        log.info("Voice control started")
        try:
            await self.start_speech()
            listener.start()
            next_keep_alive = 0
            started = last_here = time.monotonic()
            while not stop.is_set() and not room.stop.is_set():
                await asyncio.sleep(0.1)
                now = time.monotonic()
                if self.in_channel(user) and guild.voice_client is vc:
                    last_here = now
                elif now - last_here > AWAY_SECONDS:
                    break
                if room.failures and now - started > WORKING_SECONDS:
                    room.failures = 0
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
                # Someone else may have turned it off meanwhile
                if not command or stop.is_set() or room.stop.is_set():
                    continue
                commands_heard += 1
                interaction = VoiceInteraction(self.bot, guild, self.channel(guild, room), user, after_name(text))
                if player := self.music.players.get(guild.id):
                    player.active_at = now
                # In the background: finding a song takes seconds, and "skip" shouldn't wait for it
                self.spawn(self.respond(command, interaction))
        except Exception as e:
            log.warning(f"Voice control failed, trying again later: {e!r}")
            first = not room.failures
            # Several people's sessions can fail together; that's one failure
            if time.monotonic() >= room.retry_at:
                self.failed(room)
            if first:
                with contextlib.suppress(discord.HTTPException):
                    await self.channel(guild, room).send(err("Voice control isn't working right now. I'll keep trying."),
                                                         delete_after=60)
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
        plain = {'stop': music.stop, 'playing': music.now_playing, 'queue': music.queue_info, 'stats': music.stats_info,
                 'pause': music.pause, 'resume': music.resume, 'back': music.back, 'replay': music.replay,
                 'shuffle': music.shuffle, 'clear': music.clear, 'undo': music.undo}
        with_argument = {'skip': music.skip, 'seek': music.seek, 'repeat': music.repeat}
        try:
            if name in plain:
                await plain[name].callback(music, interaction)
            elif name in with_argument:
                await with_argument[name].callback(music, interaction, argument)
            elif name == 'volume':
                await music.change_volume(interaction, argument)
            elif name in ('play', 'playnext', 'random', 'radio', 'playlist'):
                async with self.adding.setdefault(interaction.guild.id, asyncio.Lock()):
                    if name == 'play':
                        await music.play_first(interaction, argument)
                    elif name == 'playnext':
                        await music.play_first(interaction, argument, front=True)
                    elif name == 'playlist':
                        await music.playlist.callback(music, interaction, argument)
                    elif name == 'random':
                        await music.play.callback(music, interaction, 'random')
                    elif argument:
                        await music.radio.callback(music, interaction, argument)
                    else:
                        await self.radio_from_current(interaction)
            elif name in ('remove', 'jump'):
                await self.pick(interaction, argument, music.remove if name == 'remove' else music.jump)
            elif name == 'unlisten':
                user = interaction.user
                notice = self.leave_out(interaction.guild, user, True) if argument else self.turn_off(interaction.guild)
                await interaction.send(embed=notice)
            elif name == 'leave':
                await interaction.send("I don't leave when told by voice, so it can't happen by accident. "
                                       "I go by myself after 5 minutes without music or people.", ephemeral=True)
            elif name == 'help':
                await interaction.send(embed=card('mic', "What you can say", GUIDE), ephemeral=True, seconds=90)
            else:
                reply = "I don't know that one." if argument else "Yes?"
                await interaction.send(f"{icon('mic')} {reply} Say **\"Don'Ju, help\"** for what I can do.", ephemeral=True)
        except Exception as e:
            metrics.COMMAND_ERRORS.labels(f'voice_{name}').inc()
            log.error(f"Voice command {name} failed: {e!r}")
            with contextlib.suppress(discord.HTTPException):
                await interaction.send(err("Something went wrong with that."), ephemeral=True)

    async def radio_from_current(self, interaction):
        player = self.music.players.get(interaction.guild.id)
        if not player or not player.current:
            return await interaction.send(err("Nothing is playing. Say **radio** and a song name."), ephemeral=True)
        # It's playing already, so only the similar songs are added
        await self.music.queue_radio(interaction, player.current.webpage_url, include_song=False)

    async def pick(self, interaction, argument, command):
        """Run a command on the queue item someone means."""
        player = self.music.players.get(interaction.guild.id)
        items = queue_items(player.queue._queue) if player else []
        index = pick_item([item_title(item) for item in items], argument)
        if index is None:
            said = discord.utils.escape_markdown(shorten(argument, 100))
            return await interaction.send(err(f"I couldn't find \"{said}\" in the queue."), ephemeral=True)
        await command.callback(self.music, interaction, item_key(items[index]))


async def setup(bot):
    if os.getenv('VOICE_TRIAL') == '1':
        await bot.add_cog(Voice(bot))
