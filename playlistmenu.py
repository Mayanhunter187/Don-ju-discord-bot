"""The private menu for a server's saved playlists: play, add to, change and make them.

Every press edits the same message. The work itself is in cogs/playlists.py.
"""
import contextlib
import logging

import discord
from discord import ui

import pressed
from cogs.music import TITLE_SHOWN, link, shorten, song_name
from radio import plain
from style import MENU_SECONDS, card, err, escape, icon

log = logging.getLogger(__name__)

LISTED = 10  # playlists named on the card
PAGE = 15  # songs; a card has room for about 20 of the longest titles
OPTIONS_MAX = 25  # Discord's limit
STORE_DOWN = "I can't reach the place where playlists are kept. Try again in a moment."


def count(songs):
    return f"{len(songs)} song{'' if len(songs) == 1 else 's'}"


class Form(pressed.Form):
    """Asks for a few things, then hands them to `then`."""
    def __init__(self, title, then, *fields):
        super().__init__(title=title)
        self.then = then
        self.fields = [ui.TextInput(**field) for field in fields]
        for field in self.fields:
            self.add_item(field)

    async def on_submit(self, interaction):
        await self.then(interaction, *(field.value.strip() for field in self.fields))


class Press(ui.Button):
    def __init__(self, label, action, emoji=None, row=None, style=discord.ButtonStyle.grey, disabled=False):
        super().__init__(label=label, emoji=emoji, row=row, style=style, disabled=disabled)
        self.action = action

    async def callback(self, interaction):
        await self.action(interaction)


class Pick(ui.Select):
    def __init__(self, action, options, placeholder, most=1):
        super().__init__(options=options, placeholder=placeholder, max_values=most)
        self.action = action

    async def callback(self, interaction):
        await self.action(interaction, self.values)


class Page(pressed.Menu):
    """What the menu shows at one moment. `embed` is its text."""
    def __init__(self, library, embed):
        super().__init__(timeout=MENU_SECONDS)
        self.library = library
        self.embed = embed

    async def turn(self, interaction, work, waiting=None):
        """Show the page that `work` makes. If it can't, say why and stay here."""
        await interaction.response.defer()
        if waiting:
            await interaction.edit_original_response(embed=card('tuning', waiting), view=None)
        try:
            page = await work()
        except Exception as e:
            if waiting:
                await interaction.edit_original_response(embed=self.embed, view=self)
            await interaction.followup.send(err(self.library.why(e)), ephemeral=True)
        else:
            await interaction.edit_original_response(embed=page.embed, view=page)

    async def go(self, interaction, page):
        """Show a page that's ready."""
        await interaction.response.edit_message(embed=page.embed, view=page)


class Lists(Page):
    """All the playlists, and ways to make one."""
    def __init__(self, library, lists, note=None):
        text = "Pick one to play it or change it." if lists else "None yet. Save what's on now, or let me make one."
        names = sorted(lists.items())
        super().__init__(library, card('playlist', "Your server's playlists", note, text, *(
            f"• **{escape(saved['name'])}**  •  {count(saved['songs'])}" for _, saved in names[:LISTED]),
            len(names) > LISTED and f"-# and {len(names) - LISTED} more in the list"))
        options = [discord.SelectOption(label=saved['name'], value=key, description=f"{count(saved['songs'])}, by {shorten(saved['by_name'], 32)}")
                   for key, saved in names]
        for at in range(0, len(options), OPTIONS_MAX):
            self.add_item(Pick(self.open, options[at:at + OPTIONS_MAX], "More playlists" if at else "Pick a playlist"))
        self.add_item(Press("Save what's on", self.ask_save, icon('added'), row=4))
        self.add_item(Press("Make a new one", self.ask_make, icon('playlist'), row=4))

    async def open(self, interaction, values):
        await self.turn(interaction, lambda: one(self.library, interaction, values[0]))

    async def ask_save(self, interaction):
        await interaction.response.send_modal(Form("Save what's on now", self.save, {'label': "What to call it", 'max_length': 60}))

    async def save(self, interaction, name):
        async def work():
            songs = self.library.on_now(interaction.guild.id)
            if not songs:
                raise ValueError("There are no songs on to save. Live streams can't be kept.")
            saved = await self.library.save_as(interaction, name, songs, replace=False)
            return await one(self.library, interaction, plain(saved), note=f"{icon('done')} Saved what's on now.")
        await self.turn(interaction, work)

    async def ask_make(self, interaction):
        await interaction.response.send_modal(Form(
            "Make a new playlist", self.make,
            {'label': "What should be in it?", 'placeholder': "A genre, artists, a song, or: what we play most", 'max_length': 200},
            {'label': "What to call it", 'placeholder': "I'll pick a name if you leave this empty", 'max_length': 60, 'required': False}))

    async def make(self, interaction, about, name):
        async def work():
            title, songs = await self.library.make_enough(interaction.guild.id, about)
            saved = await self.library.save_as(interaction, name or await self.library.free_name(interaction.guild.id, title), songs, replace=False)
            return await one(self.library, interaction, plain(saved), note=f"{icon('done')} Made it.")
        await self.turn(interaction, work, waiting="Making the playlist...")


class One(Page):
    """One playlist, its songs and what can be done with it."""
    def __init__(self, library, key, saved, mine, at=0, note=None):
        songs = saved['songs']
        pages = max(1, -(-len(songs) // PAGE))
        at = min(at, pages - 1)  # the last page may have gone with its songs
        start = at * PAGE
        super().__init__(library, card(
            'playlist', escape(saved['name']), note, f"-# {count(songs)}  •  by {escape(shorten(saved['by_name'], 32))}",
            *[f"`{i}.` {link(song_name(song, TITLE_SHOWN), song.get('webpage_url'))}" for i, song in enumerate(songs[start:start + PAGE], start + 1)],
            pages > 1 and f"-# Page {at + 1} of {pages}"))
        self.key, self.saved, self.mine, self.at = key, saved, mine, at
        self.add_item(Press("Play", self.play, icon('play'), row=0, style=discord.ButtonStyle.green))
        self.add_item(Press("Shuffle play", self.shuffle, icon('shuffle'), row=0))
        self.add_item(Press("Add this song", self.add, icon('added'), row=0))
        if mine:
            self.add_item(Press("Remove songs", self.pick_songs, icon('remove'), row=1))
            self.add_item(Press("Rename", self.ask_name, '✏️', row=1))
            self.add_item(Press("Delete", self.ask_delete, '🗑️', row=1, style=discord.ButtonStyle.red))
        self.add_item(Press("All playlists", self.leave, icon('playlist'), row=2))
        if pages > 1:
            self.add_item(Press("Previous songs", self.before, '◀️', row=2, disabled=at == 0))
            self.add_item(Press("Next songs", self.after, '▶️', row=2, disabled=at == pages - 1))

    def again(self, interaction, at=None, note=None):
        return one(self.library, interaction, self.key, self.at if at is None else at, note)

    async def play(self, interaction, shuffled=False):
        music = self.library.music
        if not interaction.user.voice:
            return await interaction.response.send_message(err("Join a voice channel first!"), ephemeral=True)
        try:
            if await music.join(interaction):  # answers Discord
                await self.library.play(interaction, await self.library.get(interaction.guild.id, self.key), shuffled)
        except Exception as e:
            await interaction.followup.send(err(self.library.why(e)), ephemeral=True)

    async def shuffle(self, interaction):
        await self.play(interaction, shuffled=True)

    async def add(self, interaction):
        async def work():
            song, _ = await self.library.add_current(interaction, self.key)
            return await self.again(interaction, at=len(self.saved['songs']) // PAGE, note=f"{icon('done')} Added **{escape(song_name(song))}**.")
        await self.turn(interaction, work)

    async def pick_songs(self, interaction):
        await self.go(interaction, Remove(self))

    async def ask_name(self, interaction):
        await interaction.response.send_modal(Form("Rename the playlist", self.rename, {'label': "New name", 'default': self.saved['name'], 'max_length': 60}))

    async def rename(self, interaction, name):
        async def work():
            self.key = plain(await self.library.rename(interaction, self.key, name))
            return await self.again(interaction, note=f"{icon('done')} Renamed.")
        await self.turn(interaction, work)

    async def ask_delete(self, interaction):
        async def work():
            return Delete(await self.again(interaction))  # as it is now
        await self.turn(interaction, work)

    async def leave(self, interaction):
        await self.turn(interaction, lambda: everything(self.library, interaction))

    async def before(self, interaction):
        await self.turn(interaction, lambda: self.again(interaction, self.at - 1))

    async def after(self, interaction):
        await self.turn(interaction, lambda: self.again(interaction, self.at + 1))


class Remove(Page):
    """Pick the songs to take out, from the page that was open."""
    def __init__(self, page):
        super().__init__(page.library, page.embed)
        self.page = page
        start = page.at * PAGE
        self.songs = page.saved['songs'][start:start + PAGE]
        options = [discord.SelectOption(label=shorten(f"{start + i + 1}. {song_name(song)}", 100), value=str(i)) for i, song in enumerate(self.songs)]
        self.add_item(Pick(self.remove, options, "Pick the songs to take out", most=len(options)))
        self.add_item(Press("Never mind", self.back, icon('undo')))

    async def remove(self, interaction, values):
        async def work():
            gone = await self.library.take_out(interaction, self.page.key, [self.songs[int(value)]['id'] for value in values])
            return await self.page.again(interaction, note=f"{icon('done')} Took out {gone} song{'' if gone == 1 else 's'}.")
        await self.turn(interaction, work)

    async def back(self, interaction):
        await self.go(interaction, self.page)


class Delete(Page):
    def __init__(self, page):
        saved = page.saved
        super().__init__(page.library, card('remove', f"Delete {escape(saved['name'])}?", f"It has {count(saved['songs'])}. You can't undo this."))
        self.page = page
        self.add_item(Press("Delete it", self.delete, '🗑️', style=discord.ButtonStyle.red))
        self.add_item(Press("Keep it", self.back, icon('undo')))

    async def delete(self, interaction):
        async def work():
            name = await self.library.delete(interaction, self.page.key, self.page.saved)
            return await everything(self.library, interaction, f"{icon('done')} Deleted **{escape(name)}**.")
        await self.turn(interaction, work)

    async def back(self, interaction):
        await self.go(interaction, self.page)


async def one(library, interaction, key, at=0, note=None):
    saved = await library.get(interaction.guild.id, key)
    return One(library, key, saved, library.may_change(interaction, saved), at, note)


async def everything(library, interaction, note=None):
    return Lists(library, await library.load(interaction.guild.id), note)


async def show(library, interaction):
    """Open the menu, for only the one who asked."""
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        page = await everything(library, interaction)
    except Exception as e:
        await interaction.edit_original_response(content=err(library.why(e)))
    else:
        with contextlib.suppress(discord.NotFound):  # they closed it already
            await interaction.edit_original_response(embed=page.embed, view=page)
