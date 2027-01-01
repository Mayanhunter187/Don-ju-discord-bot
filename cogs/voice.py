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

import ai
import metrics
from cogs.music import find_songs, queue_choices, shorten
from guide import BASICS
from hearing import Listener
from phrases import MY_RADIO, after_name, parse_command, pick_item, song_numbers, two_wishes
from pressed import outside
from speech import Speech
from style import LOOK, NO_MENTIONS, card, err, icon, panel, reply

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
STATUS_AFTER = 1  # seconds; what's quicker doesn't need a "Looking that up..."
# Cards for these go away after a minute: the player card shows how things are now
BRIEF = {'pause', 'resume', 'seek', 'volume', 'repeat', 'shuffle', 'playing', 'unlisten'}
BRIEF_SECONDS = 60
BRINGS_MUSIC = {'play', 'playnext', 'random', 'radio', 'myradio', 'playlist', 'more'}


class VoiceInteraction:
    """Stands in for a slash command's interaction, so voice runs the same code.

    Each voice command has one card everyone sees: who said what, and under it what came of it.
    A card is replaced instead of changed, which Discord would mark as "(edited)".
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
        self.seconds = None  # how long the outcome stays
        self.waiting = None
        self.doing = ''

    async def defer(self, **kwargs):
        pass

    async def send(self, content=None, *, embed=None, ephemeral=False, seconds=NOTICE_SECONDS, **kwargs):
        """Put a command's answer on the card. What a slash command shows only the person goes away again."""
        self.done = True
        old = self.message
        self.message = await self.post(embed or discord.Embed(description=content, color=LOOK['error' if ephemeral else 'mic'][1]),
                                       seconds if ephemeral else self.seconds)
        if old:
            await self.remove(old)

    def who(self):
        said = discord.utils.escape_markdown(shorten(self.said, 200))
        return (f"-# {icon('mic')} **{discord.utils.escape_markdown(self.user.display_name)}** used a voice command: "
                f"\"Don'Ju{', ' + said if said else ''}\"")

    def another(self, said):
        """For the next command, when someone asked for more than one thing at once."""
        also = type(self)(self.client, self.guild, self.channel, self.user, said)
        also.who = lambda: f"-# Also for **{discord.utils.escape_markdown(self.user.display_name)}**: {discord.utils.escape_markdown(shorten(said, 200))}"
        return also

    async def post(self, embed, seconds=None):
        shown = discord.Embed(description='\n'.join(filter(None, [self.who(), embed.description])), color=embed.color)
        for field in embed.fields:
            shown.add_field(name=field.name, value=field.value)
        if embed.thumbnail.url:
            shown.set_thumbnail(url=embed.thumbnail.url)
        return await self.channel.send(view=panel(shown), delete_after=seconds, allowed_mentions=NO_MENTIONS)

    async def remove(self, message):
        with contextlib.suppress(discord.HTTPException):
            await message.delete()

    def status(self, doing=''):
        """Show what was said and what's being done about it, unless that's over in a moment."""
        self.doing = doing or self.doing

        async def show():
            await asyncio.sleep(STATUS_AFTER)
            if self.done:
                return
            with contextlib.suppress(discord.HTTPException):
                message = await self.post(discord.Embed(description=self.doing, color=LOOK['mic'][1]))
                if self.done:  # meanwhile
                    await self.remove(message)
                else:
                    self.message = message

        if self.waiting is None:
            self.waiting = asyncio.create_task(show())

    async def edit_original_response(self, *, content=None, embed=None, view=None):
        if content and content.startswith(icon('error')):
            await self.send(content, ephemeral=True)
        elif not self.done:
            self.status(content)

    async def delete_original_response(self):
        if not self.done:
            await self.send()


class TypedInteraction(VoiceInteraction):
    """The same for /ask."""
    by_voice = 'typed'  # gets the same card, but nobody said it out loud

    def who(self):
        return (f"-# {icon('music')} **{discord.utils.escape_markdown(self.user.display_name)}** asked: "
                f"\"{discord.utils.escape_markdown(shorten(self.said, 200))}\"")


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

    @property
    def library(self):
        return self.bot.get_cog('Playlists')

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
            return await reply(interaction, self.leave_out(guild, user, user.id not in prefs.off))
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
            return await reply(interaction, self.turn_off(guild))
        self.music.prefs(guild.id).on = True
        await reply(interaction, card('mic', "Voice control is on", "I'm listening for **\"Don'Ju\"** again."))
        self.open_room(guild, interaction.channel)
        self.changed(guild)

    def turn_off(self, guild):
        """Stop listening to everyone. Returns the card that says so."""
        self.music.prefs(guild.id).on = False
        if room := self.rooms.get(guild.id):
            room.stop.set()
        self.changed(guild)
        return card('mic_off', "I stopped listening", "**/listen** or Options on the player turns it back on.")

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
                await channel.send(allowed_mentions=NO_MENTIONS, view=panel(card(
                    'mic', f"Listening in {discord.utils.escape_markdown(guild.voice_client.channel.name)}",
                    "Say **\"Don'Ju\"** and what you want, like **play Mona June** or **skip**. **\"Don'Ju, help\"** shows the rest.",
                    "-# Everyone in the channel is heard. What you say after \"Don'Ju\" is shown here, and no audio is saved. "
                    "Not for you? Use **/listen just me** or say \"Don'Ju, stop listening to me\".")))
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
        interaction.status()
        for each, its_interaction in await self.work_out(command, interaction):
            await self.run(each, its_interaction)

    async def work_out(self, command, interaction):
        """[(command, interaction)] to run. Asks the AI server, if there is one, when the phrases don't cover it."""
        name, argument = command
        if ai.enabled() and ((name == 'unknown' and argument) or two_wishes(command)):
            interaction.status(f"{icon('searching')} **Working out what you mean...**")
            if found := await ai.commands_for(interaction.said):
                return [(each, interaction.another(phrase) if i else interaction) for i, (phrase, each) in enumerate(found)]
        return [(command, interaction)]

    @app_commands.command(name="ask", description="Ask for something in your own words")
    @app_commands.describe(what="For example: add more Sublime to this radio")
    async def ask(self, interaction: discord.Interaction, what: app_commands.Range[str, 1, 200]):
        """What voice control does, but typed."""
        if await outside(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        said = after_name(what) or what.strip()
        typed = TypedInteraction(self.bot, interaction.guild, interaction.channel, interaction.user, said)
        try:
            await self.respond(parse_command(f"Don'Ju, {said}"), typed)
        finally:
            # Everyone sees the card; this was only for Discord
            with contextlib.suppress(discord.HTTPException):
                await interaction.delete_original_response()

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
        interaction.seconds = BRIEF_SECONDS if name in BRIEF else None
        music = self.music
        plain = {'stop': music.stop, 'playing': music.now_playing, 'queue': music.queue_info, 'stats': music.stats_info,
                 'pause': music.pause, 'resume': music.resume, 'back': music.back, 'replay': music.replay,
                 'shuffle': music.shuffle, 'clear': music.clear, 'undo': music.undo}
        with_argument = {'skip': music.skip, 'seek': music.seek, 'repeat': music.repeat}
        try:
            # By voice it's always in a channel, with /ask it may still have to come
            if name in BRINGS_MUSIC and not interaction.guild.voice_client and not await music.join(interaction):
                return
            if name in plain:
                await plain[name].callback(music, interaction)
            elif name in with_argument:
                await with_argument[name].callback(music, interaction, argument)
            elif name == 'volume':
                await music.change_volume(interaction, argument)
            elif name in ('play', 'playnext', 'random', 'radio', 'myradio', 'playlist', 'makeplaylist', 'more'):
                async with self.adding.setdefault(interaction.guild.id, asyncio.Lock()):
                    if name == 'play':
                        # "play road trip" is their own playlist if they have one called that
                        saved = await self.library.find(interaction.guild.id, argument, 0.9) if self.library else None
                        if saved:
                            await self.library.play(interaction, saved)
                        else:
                            await music.play_first(interaction, argument)
                    elif name == 'myradio':
                        # "play my mix" is a saved playlist if there's one called that
                        # ("save this as my mix" keeps it as "mix")
                        names = [argument, argument[3:]] if argument.lower() not in ('', MY_RADIO) and self.library else []
                        saved = None
                        for name in names:
                            saved = saved or await self.library.find(interaction.guild.id, name, 0.9)
                        if saved:
                            await self.library.play(interaction, saved)
                        else:
                            await music.radio.callback(music, interaction, MY_RADIO)
                    elif name == 'more':
                        await music.more.callback(music, interaction, argument)
                    elif name == 'makeplaylist' and self.library:
                        await self.library.makeplaylist.callback(self.library, interaction, argument)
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
            elif name == 'less':
                await music.less.callback(music, interaction, argument)
            elif name == 'saveplaylist' and self.library:
                await self.library.save.callback(self.library, interaction, argument)
            elif name == 'addto' and self.library:
                await self.library.add_by_name(interaction, argument)
            elif name == 'playlists' and self.library:
                await self.library.playlists.callback(self.library, interaction)
            elif name in ('remove', 'jump'):
                await self.pick(interaction, argument, music.remove if name == 'remove' else music.jump)
            elif name == 'unlisten':
                user = interaction.user
                notice = self.leave_out(interaction.guild, user, True) if argument else self.turn_off(interaction.guild)
                await interaction.send(embed=notice)
            elif name == 'leave':
                await interaction.send("I don't leave when told by voice, so it can't happen by accident. "
                                       "`/leave` sends me away, and I go by myself after 30 minutes without music, or 5 without people.", ephemeral=True)
            elif name == 'taste':
                await interaction.send("Everyone would see it here. Type `/mytaste`, and only you do.", ephemeral=True)
            elif name == 'help':
                await interaction.send(embed=card('mic', "What you can say", BASICS), ephemeral=True, seconds=90)
            else:
                reply = "I don't know that one." if argument else "Yes?"
                await interaction.send(f"{reply} Say **\"Don'Ju, help\"** for what I can do.", ephemeral=True)
        except Exception as e:
            metrics.COMMAND_ERRORS.labels(f'voice_{name}').inc()
            log.error(f"Voice command {name} failed: {e!r}")
            with contextlib.suppress(discord.HTTPException):
                await interaction.send(err("Something went wrong with that."), ephemeral=True)

    async def radio_from_current(self, interaction):
        player = self.music.players.get(interaction.guild.id)
        if not player or not player.current:
            # The last one, then
            if radios := self.music.taste(interaction.guild.id).radios:
                return await self.music.queue_radio(interaction, radios[-1][1])
            return await interaction.send(err("Nothing is playing. Say **radio** and an artist, a song or a genre."), ephemeral=True)
        # It's playing already, so only the similar songs are added
        await self.music.queue_radio(interaction, player.current.webpage_url, include_song=False)

    async def pick(self, interaction, argument, command):
        """Run a command on what someone means: songs by number, or a song, playlist or radio by name."""
        player = self.music.players.get(interaction.guild.id)
        songs = list(player.queue._queue) if player else []
        if find_songs(songs, argument):
            return await command.callback(self.music, interaction, argument)
        choices = queue_choices(songs)
        index = None if song_numbers(argument) else pick_item([title for title, _ in choices], argument)
        if index is None:
            said = discord.utils.escape_markdown(shorten(argument, 100))
            return await interaction.send(err(f"I couldn't find \"{said}\" in the queue."), ephemeral=True)
        await command.callback(self.music, interaction, choices[index][1])


async def setup(bot):
    if os.getenv('VOICE_TRIAL') == '1':
        await bot.add_cog(Voice(bot))
