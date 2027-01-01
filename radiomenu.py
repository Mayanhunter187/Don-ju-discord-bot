"""What radios people can pick from: like the song that's on, one from before, a genre, or anything typed.

The player card has them as a dial; /radio shows them as a private menu.
"""
import logging

import discord
from discord import ui

from phrases import MY_RADIO
from radio import VIBES, artist_of
from style import err, escape, icon

log = logging.getLogger(__name__)

GENRES = ('Reggae', 'Rock', 'Classic rock', 'Metal', 'Hip hop', 'R&B', 'Country', 'Pop', 'House', 'Dubstep', 'Lo-fi', 'Chillout')
MENU_SECONDS = 180
OPTIONS_MAX = 25  # Discord's limit, also for the length of a value: 100

def suggestions(music, guild_id):
    """(label, what it is, search, whether the song itself plays too) of each radio worth offering."""
    player = music.players.get(guild_id)
    found = [("My radio", "Songs you like, with a few new ones", MY_RADIO, True)]
    if player and player.current:
        song = player.current.data
        found.append((music.name_of(song), "Like the song that's on", song.get('webpage_url'), False))
        if artist := artist_of(song):
            found.append((artist, "The artist that's on", artist, True))
    names = {label.lower() for label, *_ in found}
    recent = [(name, "Played here before", search, True) for name, search in reversed(music.taste(guild_id).radios) if name.lower() not in names]
    names |= {label.lower() for label, *_ in recent}
    return found + recent + [(genre, "Genre", genre, True) for genre in GENRES if genre.lower() not in names]


def stations(music, guild_id):
    """The station dial: what's on, then what else there is. The value says what to do."""
    player = music.players.get(guild_id)
    radio = player.radio if player else None
    options = []
    if radio:
        on = radio.name.removeprefix('📻 ')
        options.append(discord.SelectOption(label=on[:100], description="On now", value='on', emoji=icon('radio'), default=True))
    options.append(discord.SelectOption(label="Type anything...", description="An artist, a song or a genre", value='type', emoji=icon('search')))
    seen = {option.label.lower() for option in options} | {'on', 'type'}
    for label, what, search, include_song in suggestions(music, guild_id):
        value = f"{'play' if include_song else 'like'}:{search}"
        if search and len(value) <= 100 and not {label.lower(), value.lower()} & seen:
            seen |= {label.lower(), value.lower()}
            options.append(discord.SelectOption(label=label[:100], description=what, value=value))
    return options[:OPTIONS_MAX]


def vibes(radio):
    now = radio.recipe.get('vibe') or ''
    return [discord.SelectOption(label="Vibe: normal", description="The station's own mix", value='normal', emoji='📻', default=not now)] + [
        discord.SelectOption(label=f"Vibe: {name.lower()}", description=what, value=key, emoji=emoji, default=key == now)
        for key, (name, what, emoji, *_) in VIBES.items()]


async def start(music, interaction, search, include_song=True):
    if not interaction.user.voice:
        return await interaction.response.send_message(err("Join a voice channel first!"), ephemeral=True)
    if await music.join(interaction):
        await music.queue_radio(interaction, search, include_song=include_song)


class Ask(ui.Modal, title="Start a radio"):
    what = ui.TextInput(label="Artist, song or genre", placeholder="Stick Figure and Slightly Stoopid", max_length=200)

    def __init__(self, music, submitted=None):
        super().__init__()
        self.music = music
        self.submitted = submitted  # what to do with it, if not just start

    async def on_submit(self, interaction):
        if self.submitted:
            return await self.submitted(interaction, self.what.value)
        await start(self.music, interaction, self.what.value)


class RadioMenu(ui.View):
    def __init__(self, music, guild_id):
        super().__init__(timeout=MENU_SECONDS)
        self.music = music
        self.offered = suggestions(music, guild_id)[:OPTIONS_MAX]
        self.pick.options = [discord.SelectOption(label=label[:100], description=what, value=str(i))
                             for i, (label, what, *_) in enumerate(self.offered)]

    @ui.select(placeholder="Pick a radio")
    async def pick(self, interaction, select):
        _, _, search, include_song = self.offered[int(select.values[0])]
        await start(self.music, interaction, search, include_song)

    @ui.button(label="Type an artist or song", style=discord.ButtonStyle.blurple)
    async def ask(self, interaction, button):
        await interaction.response.send_modal(Ask(self.music))


async def show(music, interaction):
    player = music.players.get(interaction.guild.id)
    on = f"**{escape(player.radio.name.removeprefix('📻 '))}** is on. A new radio takes its place." if player and player.radio else \
        "It keeps going until you stop it."
    await interaction.response.send_message(f"{icon('radio')} **Start a radio**\n{on}", view=RadioMenu(music, interaction.guild.id), ephemeral=True)
