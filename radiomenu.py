"""The private menu that starts a radio: anything typed, one's own, one from before or a genre."""
import logging

import discord
from discord import ui

from phrases import MY_RADIO
from radio import artist_of
from style import err, escape, icon

log = logging.getLogger(__name__)

GENRES = ('Reggae', 'Rock', 'Classic rock', 'Metal', 'Hip hop', 'R&B', 'Country', 'Pop', 'House', 'Dubstep', 'Lo-fi', 'Chillout')
MINE, RECENT, GENRE = "Songs you like, with a few new ones", "Played here before", "Genre"
MENU_SECONDS = 180
RECENT_SHOWN = 4

def suggestions(music, guild_id):
    """(label, what it is, search) of each radio worth offering while someone types. The menu has fewer."""
    player = music.players.get(guild_id)
    found = [("My radio", MINE, MY_RADIO)]
    if player and player.current:
        song = player.current.data
        found.append((music.name_of(song), "Like the song that's on", song.get('webpage_url')))
        if artist := artist_of(song):
            found.append((artist, "The artist that's on", artist))
    names = {label.lower() for label, *_ in found}
    recent = [(name, RECENT, search) for name, search in reversed(music.taste(guild_id).radios) if name.lower() not in names]
    names |= {label.lower() for label, *_ in recent}
    return found + recent + [(genre, GENRE, genre) for genre in GENRES if genre.lower() not in names]


def offered(music, guild_id):
    """What the menu lists: one's own, the last few played here, then genres."""
    found = suggestions(music, guild_id)
    lately = [radio for radio in found if radio[1] == RECENT][:RECENT_SHOWN]
    names = {label.lower() for label, *_ in lately}
    return [found[0], *lately, *((genre, GENRE, genre) for genre in GENRES if genre.lower() not in names)]


async def start(music, interaction, search):
    if not interaction.user.voice:
        return await interaction.response.send_message(err("Join a voice channel first!"), ephemeral=True)
    if await music.join(interaction):
        await music.queue_radio(interaction, search)


class Ask(ui.Modal, title="Start a radio"):
    what = ui.TextInput(label="Artist, song or genre", placeholder="Stick Figure and Slightly Stoopid", max_length=200)

    def __init__(self, music):
        super().__init__()
        self.music = music

    async def on_submit(self, interaction):
        await start(self.music, interaction, self.what.value)


class RadioMenu(ui.View):
    def __init__(self, music, guild_id):
        super().__init__(timeout=MENU_SECONDS)
        self.music = music
        self.offered = offered(music, guild_id)
        self.pick.options = [discord.SelectOption(label=label[:100], description=what, value=str(i))
                             for i, (label, what, _) in enumerate(self.offered)]

    @ui.button(label="Type an artist, song or genre", style=discord.ButtonStyle.blurple)
    async def ask(self, interaction, button):
        await interaction.response.send_modal(Ask(self.music))

    @ui.select(placeholder="Or pick one from the list")
    async def pick(self, interaction, select):
        await start(self.music, interaction, self.offered[int(select.values[0])][2])


async def show(music, interaction):
    player = music.players.get(interaction.guild.id)
    on = f"**{escape(player.radio.name.removeprefix('📻 '))}** is on now. What you pick takes its place." if player and player.radio else \
        "It keeps adding songs until you stop it."
    await interaction.response.send_message(f"{icon('radio')} **What should the radio play?**\n{on}", view=RadioMenu(music, interaction.guild.id), ephemeral=True)
