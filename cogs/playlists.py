"""Playlists the bot makes and keeps for a server: saved from what's on, or made from a description.

They're in the song store both bots share, one object per server, so either bot can play them.
"""
import asyncio
import contextlib
import difflib
import logging
import re
import time
from collections import Counter

import discord
from discord import app_commands
from discord.ext import commands

from cogs.music import PLAYLIST_MAX_SONGS, by, link, shorten
from radio import Radio, keep, plain
from style import card, err, icon, meta

log = logging.getLogger(__name__)

PREFIX = 'playlists-'
MADE_SONGS = 25
MADE_MIN = 5
SAVED_MAX = 50  # per server
NAME_MAX = 60
SHOWN = 5
LISTED = 25  # a card has room for about 30 of the longest names
FRESH_SECONDS = 30  # how old a list may be when only looking a name up
# "what we play most", "our favorites", "the top songs", but not "my favorite Queen songs"
MOST_PLAYED = re.compile(
    r"(?:(?:what|that|the|our|my|this|server's|songs?|music|stuff|ones|we|we've|us|i|i've|everyone|all|time)\W+)*"
    r"(?:(?:play(?:ed)?|listen(?:ed)?\W+to|heard?)\W+(?:the\W+)?most|(?:most|top)\W+played|favou?rites?|top\W+(?:songs|tracks|hits))"
    r"(?:\W+(?:songs?|tracks|music|ones|here|of|all|time))*\W*", re.IGNORECASE)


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

    async def save_as(self, interaction, name, songs):
        """Keep a playlist. Returns its name; ValueError says why it can't."""
        # It's shown in many places, so no markdown
        name = shorten(' '.join(re.sub(r"[\[\]()<>*_`~|\\]", '', name).split()), NAME_MAX)
        if not plain(name):
            raise ValueError("Give it a name with letters or numbers in it.")
        user = interaction.user
        async with self.locks.setdefault(interaction.guild.id, asyncio.Lock()):
            lists = dict(await self.load(interaction.guild.id))
            old = lists.get(plain(name))
            if old and old['by'] != user.id:
                raise ValueError(f"**{discord.utils.escape_markdown(old['by_name'])}** already has a playlist called that. Pick another name.")
            if not old and len(lists) >= SAVED_MAX:
                raise ValueError(f"There are {SAVED_MAX} playlists already. Delete one first with `/deleteplaylist`.")
            lists[plain(name)] = {'name': name, 'by': user.id, 'by_name': user.display_name, 'songs': [keep(song) for song in songs]}
            await self.write(interaction.guild.id, lists)
        return name

    async def play(self, interaction, saved):
        """Queue a saved playlist."""
        name = saved['name']
        await self.music.queue_songs(interaction, [dict(song) for song in saved['songs']], kind='playlist', title="Playlist added", name=f"📃 {name}",
                                     description=f"**{discord.utils.escape_markdown(name)}** by {discord.utils.escape_markdown(saved['by_name'])}")

    def on_now(self, guild_id):
        """What /save keeps: the song that's on and the ones waiting, and for a radio also what it played."""
        player = self.music.players.get(guild_id)
        if not player:
            return []
        group = player.radio.group if player.radio else None
        songs = [*(song for song in player.history if group and song.get('group') == group),
                 *([player.current.data] if player.current else []), *player.queue._queue]
        return list({song['id']: song for song in songs if song.get('id')}.values())[:PLAYLIST_MAX_SONGS]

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

    async def answer(self, interaction, message):
        """For after a wait: a slash command was deferred for everyone."""
        await interaction.followup.send(err(message), ephemeral=True)

    @app_commands.command(name="save", description="Saves what's on now as a playlist")
    @app_commands.describe(name="What to call it")
    @app_commands.guild_only()
    async def save(self, interaction: discord.Interaction, name: str):
        songs = self.on_now(interaction.guild.id)
        if not songs:
            return await interaction.response.send_message(err("Nothing is on, so there's nothing to save."), ephemeral=True)
        await interaction.response.defer()
        await self.keep_and_tell(interaction, name, songs)

    async def keep_and_tell(self, interaction, name, songs, made=False):
        try:
            name = await self.save_as(interaction, name, songs)
        except ValueError as e:
            return await self.answer(interaction, str(e))
        except StoreDown:
            return await self.answer(interaction, "I can't reach the place where playlists are kept. Try again in a moment.")
        shown = discord.utils.escape_markdown(name)
        more = len(songs) - SHOWN
        await interaction.followup.send(embed=card(
            'playlist', f"{'Made' if made else 'Saved'} {shown}",
            *[f"• {link(shorten(song.get('title') or 'Unknown Title', 80), song.get('webpage_url'))}" for song in songs[:SHOWN]],
            more > 0 and f"-# and {more} more",
            f"Say **\"Don'Ju, play the playlist {shown}\"** or use `/playlist`.", meta(by(interaction, "Made" if made else "Saved"))))

    @app_commands.command(name="makeplaylist", description="Makes a new playlist about something and saves it")
    @app_commands.describe(about="A genre, artists or a song, or \"what we play most\"", name="What to call it")
    @app_commands.guild_only()
    async def makeplaylist(self, interaction: discord.Interaction, about: str, name: str = ''):
        await interaction.response.defer()
        if getattr(interaction, 'by_voice', False):
            await interaction.edit_original_response(content=f"{icon('tuning')} **Making the playlist...**")
        try:
            title, songs = await self.make(interaction.guild.id, about)
        except ValueError as e:
            return await self.answer(interaction, str(e))
        except Exception as e:
            log.info(f"Could not make a playlist: {e!r}")
            return await self.answer(interaction, "I couldn't get songs for that from YouTube. Try again in a moment.")
        if len(songs) < MADE_MIN:
            return await self.answer(interaction, "I didn't find enough songs for that.")
        await self.keep_and_tell(interaction, name or title, songs, made=True)

    @app_commands.command(name="playlists", description="Shows this server's saved playlists")
    @app_commands.guild_only()
    async def playlists(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            lists = await self.load(interaction.guild.id)
        except StoreDown:
            return await self.answer(interaction, "I can't reach the place where playlists are kept. Try again in a moment.")
        escape = discord.utils.escape_markdown
        lines = [f"**{escape(saved['name'])}**  •  {len(saved['songs'])} songs  •  {escape(shorten(saved['by_name'], 32))}"
                 for _, saved in sorted(lists.items())]
        shown = lines[:LISTED]
        await interaction.followup.send(embed=card(
            'playlist', "Saved playlists", *shown, len(lines) > LISTED and f"-# and {len(lines) - LISTED} more",
            "`/playlist` plays one." if lists else "None yet. `/save` keeps what's on, `/makeplaylist` makes a new one."))

    @app_commands.command(name="deleteplaylist", description="Deletes a saved playlist you made")
    @app_commands.describe(name="Which one")
    @app_commands.guild_only()
    async def deleteplaylist(self, interaction: discord.Interaction, name: str):
        """Only the person who made it can, or someone who manages the server."""
        await interaction.response.defer(ephemeral=True)
        try:
            async with self.locks.setdefault(interaction.guild.id, asyncio.Lock()):
                lists = dict(await self.load(interaction.guild.id))
                saved = lists.get(plain(name))  # exactly this one
                if not saved:
                    return await self.answer(interaction, "There's no playlist called that. `/playlists` shows them.")
                if saved['by'] != interaction.user.id and not interaction.permissions.manage_guild:
                    return await self.answer(interaction, f"Only **{discord.utils.escape_markdown(saved['by_name'])}** can delete that one.")
                del lists[plain(name)]
                await self.write(interaction.guild.id, lists)
        except StoreDown:
            return await self.answer(interaction, "I can't reach the place where playlists are kept. Try again in a moment.")
        await interaction.followup.send(f"{icon('remove')} Deleted **{discord.utils.escape_markdown(saved['name'])}**.", ephemeral=True)

    @deleteplaylist.autocomplete('name')
    async def names(self, interaction: discord.Interaction, current: str):
        with contextlib.suppress(StoreDown):
            lists = await self.load(interaction.guild.id, fresh=False)
            return [app_commands.Choice(name=saved['name'], value=saved['name']) for _, saved in sorted(lists.items())
                    if current.lower() in saved['name'].lower()][:25]  # Discord's limit
        return []


async def setup(bot):
    await bot.add_cog(Playlists(bot))
