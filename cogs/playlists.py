"""Playlists the bot makes and keeps for a server: saved from what's on, or made from a description.

They're in the song store both bots share, one object per server, so either bot can play them.
"""
import asyncio
import contextlib
import difflib
import logging
import random
import re
import time
from collections import Counter

import discord
from discord import app_commands
from discord.ext import commands

import playlistmenu
from cogs.music import PLAYLIST_MAX_SONGS, link, shorten, song_name, who
from radio import Radio, keep, plain
from playlistmenu import STORE_DOWN
from style import card, err, icon, meta, reply

log = logging.getLogger(__name__)

PREFIX = 'playlists-'
MADE_SONGS = 25
MADE_MIN = 5
SAVED_MAX = 50  # per server
NAME_MAX = 60
KEY_MAX = 100  # what Discord allows in a menu. Some letters become two in small ones.
SHOWN = 5
LISTED = 25  # a card has room for about 30 of the longest names
FRESH_SECONDS = 30  # how old a list may be when only looking a name up
# "what we play most", "our favorites", "the top songs", but not "my favorite Queen songs"
MOST_PLAYED = re.compile(
    r"(?:(?:what|that|the|our|my|this|server's|songs?|music|stuff|ones|we|we've|us|i|i've|everyone|all|time)\W+)*"
    r"(?:(?:play(?:ed)?|listen(?:ed)?\W+to|heard?)\W+(?:the\W+)?most|(?:most|top)\W+played|favou?rites?|top\W+(?:songs|tracks|hits))"
    r"(?:\W+(?:songs?|tracks|music|ones|here|of|all|time))*\W*", re.IGNORECASE)


NOTHING_ON = "There are no songs on to save. Live streams can't be kept."
GONE = "There's no playlist called that anymore. `/playlists` shows them."


def clean(name):
    """A playlist's name without markdown, as it's shown in many places. ValueError says what's wrong with it."""
    name = shorten(' '.join(re.sub(r"[\[\]()<>*_`~|\\]", '', name).split()), NAME_MAX)
    if not plain(name):
        raise ValueError("Give it a name with letters or numbers in it.")
    if len(plain(name)) > KEY_MAX:
        raise ValueError("That name is too long.")
    return name


class StoreDown(Exception):
    """The song store can't be reached, so nothing is known about the playlists."""


class Playlists(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = {}  # guild id -> lock, so two changes don't overwrite each other
        self.seen = {}  # guild id -> (when, playlists)

    @property
    def music(self):
        return self.bot.get_cog('Music')

    async def load(self, guild_id, fresh=True):
        """The server's playlists: plain name -> name, by, by_name, songs."""
        when, lists = self.seen.get(guild_id, (0, None))
        if lists is not None and not fresh and time.monotonic() - when < FRESH_SECONDS:
            return lists
        store = self.music.song_store
        found, lists = await store.read_json(f'{PREFIX}{guild_id}.json') if store else (False, None)
        if not found:
            raise StoreDown
        lists = lists or {}
        self.seen[guild_id] = (time.monotonic(), lists)
        return lists

    async def write(self, guild_id, lists):
        self.seen.pop(guild_id, None)
        if not await self.music.song_store.write_json(f'{PREFIX}{guild_id}.json', lists):
            raise StoreDown

    async def find(self, guild_id, name, close=0.8):
        """The saved playlist of about this name (voice control writes names as they sound), or None."""
        try:
            lists = await self.load(guild_id, fresh=False)
        except StoreDown:
            return None
        # "90s rock" is close to "80s rock", but isn't it
        same = [key for key in lists if re.findall(r"\d+", key) == re.findall(r"\d+", plain(name))]
        match = difflib.get_close_matches(plain(name), same, 1, close)
        return lists[match[0]] if match and plain(name) else None

    async def save_as(self, interaction, name, songs, replace=True):
        """Keep a playlist. Returns its name; ValueError says why it can't. replace: their own of that name may go."""
        name = clean(name)
        user = interaction.user
        async with self.locks.setdefault(interaction.guild.id, asyncio.Lock()):
            lists = dict(await self.load(interaction.guild.id))
            old = lists.get(plain(name))
            if old and old['by'] != user.id:
                raise ValueError(f"**{discord.utils.escape_markdown(old['by_name'])}** already has a playlist called that. Pick another name.")
            if old and not replace:
                raise ValueError(f"You already have a playlist called **{old['name']}**. Pick another name.")
            if not old and len(lists) >= SAVED_MAX:
                raise ValueError(f"There are {SAVED_MAX} playlists already. Delete one first with `/deleteplaylist`.")
            lists[plain(name)] = {'name': name, 'by': user.id, 'by_name': user.display_name, 'songs': [keep(song) for song in songs]}
            await self.write(interaction.guild.id, lists)
        return name

    def why(self, error):
        """What to tell someone when something didn't work."""
        if isinstance(error, ValueError):
            return str(error)
        if isinstance(error, StoreDown):
            return STORE_DOWN
        log.error(f"Playlists failed: {error!r}")
        return "Something went wrong with that."

    async def get(self, guild_id, key):
        saved = (await self.load(guild_id)).get(key)
        if not saved:
            raise ValueError(GONE)
        return saved

    def may_change(self, interaction, saved):
        """Anyone may add songs; the rest is for who made it and who manages the server."""
        return saved['by'] == interaction.user.id or interaction.permissions.manage_guild

    async def change(self, interaction, key, edit, anyone=False):
        """Change one playlist with edit(all of them, this one). Returns what edit does."""
        async with self.locks.setdefault(interaction.guild.id, asyncio.Lock()):
            lists = dict(await self.load(interaction.guild.id))
            if not (saved := lists.get(key)):
                raise ValueError(GONE)
            if not anyone and not self.may_change(interaction, saved):
                raise ValueError(f"Only **{discord.utils.escape_markdown(saved['by_name'])}** can change or delete that one.")
            result = edit(lists, saved)
            await self.write(interaction.guild.id, lists)
        return result

    async def delete(self, interaction, key, shown=None):
        """shown: the playlist they saw when they said yes. Another one by that name, or with other songs, stays."""
        def edit(lists, saved):
            if shown and saved != shown:
                raise ValueError("It was changed just now, so I kept it. Open it again to see what's in it.")
            return lists.pop(key)['name']
        return await self.change(interaction, key, edit)

    async def free_name(self, guild_id, name):
        """This name, with a number if there's one called that already."""
        lists = await self.load(guild_id)
        name = clean(name)
        return next(new for new in (name, *(f"{name[:NAME_MAX - 4]} {n}" for n in range(2, SAVED_MAX + 3))) if plain(new) not in lists)

    async def rename(self, interaction, key, name):
        name = clean(name)

        def edit(lists, saved):
            if plain(name) != key and plain(name) in lists:
                raise ValueError("There's already a playlist called that. Pick another name.")
            del lists[key]
            lists[plain(name)] = saved | {'name': name}
            return name
        return await self.change(interaction, key, edit)

    async def take_out(self, interaction, key, gone):
        """Take songs out by id. Returns how many went."""
        def edit(lists, saved):
            left = [song for song in saved['songs'] if song['id'] not in gone]
            if not left:
                raise ValueError("That's every song in it. Delete the playlist instead.")
            lists[key] = saved | {'songs': left}
            return len(saved['songs']) - len(left)
        return await self.change(interaction, key, edit)

    async def add_current(self, interaction, key):
        """Put the song that's on in a playlist. Returns that song and how many there are now."""
        player = self.music.players.get(interaction.guild.id)
        if not player or not player.current or not player.current.data.get('id'):
            raise ValueError("Nothing is playing, so there's no song to add.")
        if player.current.data.get('is_live'):
            raise ValueError("That's a live stream, so it can't be kept.")
        song = keep(player.current.data)

        def edit(lists, saved):
            if any(other['id'] == song['id'] for other in saved['songs']):
                raise ValueError(f"**{discord.utils.escape_markdown(song_name(song))}** is in it already.")
            if len(saved['songs']) >= PLAYLIST_MAX_SONGS:
                raise ValueError(f"It's full: a playlist holds {PLAYLIST_MAX_SONGS} songs.")
            lists[key] = saved | {'songs': [*saved['songs'], song]}
            return song, len(lists[key]['songs'])
        return await self.change(interaction, key, edit, anyone=True)

    async def add_by_name(self, interaction, name):
        """"Add this to road trip", by voice."""
        await interaction.response.defer()
        try:
            await self.load(interaction.guild.id, fresh=False)
        except StoreDown as e:
            return await self.answer(interaction, self.why(e))
        bare = re.sub(r"^(?:the|my|our|a)\b\W*", '', name, flags=re.IGNORECASE)
        if not bare:
            return await self.answer(interaction, "Say which playlist, like **add this to road trip**.")
        saved = None
        for way in (name, bare, f"{bare} playlist"):
            saved = saved or await self.find(interaction.guild.id, way)
        if not saved:
            return await self.answer(interaction, f"I don't know a playlist called **{discord.utils.escape_markdown(shorten(bare, 60))}**. `/playlists` shows them.")
        try:
            song, size = await self.add_current(interaction, plain(saved['name']))
        except (ValueError, StoreDown) as e:
            return await self.answer(interaction, self.why(e))
        await reply(interaction, card('added', f"Added to {discord.utils.escape_markdown(saved['name'])}",
                                      link(song_name(song), song.get('webpage_url')), meta(f"{size} songs in it now")))

    async def play(self, interaction, saved, shuffled=False):
        """Queue a saved playlist."""
        name = saved['name']
        songs = [dict(song) for song in saved['songs']]
        if shuffled:
            random.shuffle(songs)
        await self.music.queue_songs(interaction, songs, kind='playlist', title="Playlist added", name=f"📃 {name}",
                                     description=f"**{discord.utils.escape_markdown(name)}** by {discord.utils.escape_markdown(saved['by_name'])}")

    def on_now(self, guild_id):
        """What /save keeps: the song that's on and the ones waiting, and for a radio also what it played. No live streams: they end."""
        player = self.music.players.get(guild_id)
        if not player:
            return []
        group = player.radio.group if player.radio else None
        songs = [*(song for song in player.history if group and song.get('group') == group),
                 *([player.current.data] if player.current else []), *player.queue._queue]
        return list({song['id']: song for song in songs if song.get('id') and not song.get('is_live')}.values())[:PLAYLIST_MAX_SONGS]

    async def most_played(self, guild_id):
        """The songs played most on this server, or on all of them while this one has too few."""
        stats = self.music.stats
        plays = Counter(self.music.taste(guild_id).plays)
        if len(plays) < MADE_MIN:
            plays = Counter(stats.saved.get('songs', {})) + stats.songs + stats.other_songs
        infos = await asyncio.gather(*(self.music.cached_info(video_id) for video_id, _ in plays.most_common(MADE_SONGS)))
        return [info for info in infos if info and info.get('webpage_url')]

    async def make(self, guild_id, what):
        """(name, songs) for a playlist about something. ValueError says what's wrong."""
        if MOST_PLAYED.fullmatch(what.strip()):
            return "Most played", await self.most_played(guild_id)
        found = await self.music.find_radio(what)
        radio = Radio(found.recipe, found.name)
        radio.add(found.songs)
        if len(radio.pool) < MADE_SONGS:
            await self.music.find_more(radio)
        songs = radio.take(self.music.taste(guild_id), MADE_SONGS, first='song' in found.recipe)
        return found.name, songs

    async def make_enough(self, guild_id, what):
        """Like make, and ValueError also when YouTube didn't help."""
        try:
            title, songs = await self.make(guild_id, what)
        except ValueError:
            raise
        except Exception as e:
            log.info(f"Could not make a playlist: {e!r}")
            raise ValueError("I couldn't get songs for that from YouTube. Try again in a moment.") from e
        if len(songs) < MADE_MIN:
            raise ValueError("I didn't find enough songs for that.")
        return title, songs

    async def answer(self, interaction, message):
        """For after a wait: a slash command was deferred for everyone."""
        await interaction.followup.send(err(message), ephemeral=True)

    @app_commands.command(name="save", description="Saves what's on now as a playlist")
    @app_commands.describe(name="What to call it")
    @app_commands.guild_only()
    async def save(self, interaction: discord.Interaction, name: str):
        songs = self.on_now(interaction.guild.id)
        if not songs:
            return await interaction.response.send_message(err(NOTHING_ON), ephemeral=True)
        await interaction.response.defer()
        await self.keep_and_tell(interaction, name, songs)

    async def keep_and_tell(self, interaction, name, songs, made=False):
        try:
            name = await self.save_as(interaction, name, songs)
        except (ValueError, StoreDown) as e:
            return await self.answer(interaction, self.why(e))
        shown = discord.utils.escape_markdown(name)
        more = len(songs) - SHOWN
        await reply(interaction, card(
            'playlist', who(interaction, f"{'Made' if made else 'Saved'} {shown}", f"{'made' if made else 'saved'} the playlist {shown}"),
            *[f"• {link(song_name(song), song.get('webpage_url'))}" for song in songs[:SHOWN]],
            more > 0 and f"-# and {more} more",
            f"Say **\"Don'Ju, play the playlist {shown}\"** or use `/playlist`."))

    @app_commands.command(name="makeplaylist", description="Makes a new playlist about something and saves it")
    @app_commands.describe(about="A genre, artists or a song, or \"what we play most\"", name="What to call it")
    @app_commands.guild_only()
    async def makeplaylist(self, interaction: discord.Interaction, about: str, name: str = ''):
        await interaction.response.defer()
        if getattr(interaction, 'by_voice', False):
            await interaction.edit_original_response(content=f"{icon('tuning')} **Making the playlist...**")
        try:
            title, songs = await self.make_enough(interaction.guild.id, about)
        except ValueError as e:
            return await self.answer(interaction, str(e))
        await self.keep_and_tell(interaction, name or title, songs, made=True)

    @app_commands.command(name="playlists", description="Play, change and make this server's playlists")
    @app_commands.guild_only()
    async def playlists(self, interaction: discord.Interaction):
        # Nobody can press a menu made for only them by voice, so that gets a list
        if not getattr(interaction, 'by_voice', False):
            return await playlistmenu.show(self, interaction)
        await interaction.response.defer()
        try:
            lists = await self.load(interaction.guild.id)
        except StoreDown as e:
            return await self.answer(interaction, self.why(e))
        escape = discord.utils.escape_markdown
        lines = [f"**{escape(saved['name'])}**  •  {len(saved['songs'])} songs  •  {escape(shorten(saved['by_name'], 32))}"
                 for _, saved in sorted(lists.items())]
        shown = lines[:LISTED]
        await reply(interaction, card(
            'playlist', "Saved playlists", *shown, len(lines) > LISTED and f"-# and {len(lines) - LISTED} more",
            "Say **play the playlist** and a name. Playlists on the player card changes them." if lists else "None yet. `/save` keeps what's on, `/makeplaylist` makes a new one."))

    @app_commands.command(name="deleteplaylist", description="Deletes a saved playlist you made")
    @app_commands.describe(name="Which one")
    @app_commands.guild_only()
    async def deleteplaylist(self, interaction: discord.Interaction, name: str):
        """Only the person who made it can, or someone who manages the server."""
        await interaction.response.defer(ephemeral=True)
        try:
            name = await self.delete(interaction, plain(name))  # exactly this one
        except (ValueError, StoreDown) as e:
            return await self.answer(interaction, self.why(e))
        await interaction.followup.send(f"{icon('remove')} Deleted **{discord.utils.escape_markdown(name)}**.", ephemeral=True)

    @deleteplaylist.autocomplete('name')
    async def names(self, interaction: discord.Interaction, current: str):
        with contextlib.suppress(StoreDown):
            lists = await self.load(interaction.guild.id, fresh=False)
            return [app_commands.Choice(name=saved['name'], value=saved['name']) for _, saved in sorted(lists.items())
                    if current.lower() in saved['name'].lower()][:25]  # Discord's limit
        return []


async def setup(bot):
    await bot.add_cog(Playlists(bot))
