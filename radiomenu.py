"""The private menu for the radio: start one (anything typed, one's own, one from before or a genre), pick its mood or stop it."""
import logging

import discord
from discord import ui

from phrases import MY_RADIO
from pressed import Form, Menu, act
from radio import VIBES, artist_of
from style import MENU_SECONDS, card, err, escape

log = logging.getLogger(__name__)

GENRES = ('Reggae', 'Rock', 'Classic rock', 'Metal', 'Hip hop', 'R&B', 'Country', 'Pop', 'House', 'Dubstep', 'Lo-fi', 'Chillout')
MINE, RECENT, GENRE = "Songs you like, with a few new ones", "Played here before", "Genre"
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


class Ask(Form, title="Start a radio"):
    what = ui.TextInput(label="Artist, song or genre", placeholder="Stick Figure and Slightly Stoopid", max_length=200)

    def __init__(self, music):
        super().__init__()
        self.music = music

    async def on_submit(self, interaction):
        await start(self.music, interaction, self.what.value)


class MoodButton(ui.Button):
    def __init__(self, vibe, label, emoji, on):
        super().__init__(label=label, emoji=emoji, style=discord.ButtonStyle.green if on else discord.ButtonStyle.grey, row=0)
        self.vibe = vibe

    async def callback(self, interaction):
        await act(interaction, 'mood', lambda music, press: music.set_vibe(press, self.vibe))


class RadioMenu(Menu):
    def __init__(self, music, guild_id):
        super().__init__(timeout=MENU_SECONDS)
        self.music = music
        player = music.players.get(guild_id)
        radio = player.radio if player else None
        self.offered = offered(music, guild_id)
        self.pick.options = [discord.SelectOption(label=label[:100], description=what, value=str(i))
                             for i, (label, what, _) in enumerate(self.offered)]
        # With a radio on, More like this on the player card does that
        if radio or not (player and player.current) or player.current.data.get('is_live'):
            self.remove_item(self.like)
        if not radio:
            self.remove_item(self.end)
            return
        now = radio.recipe.get('vibe') or ''
        self.add_item(MoodButton('', "Normal", '📻', not now))
        for key, (name, _, emoji, *_) in VIBES.items():
            self.add_item(MoodButton(key, name, emoji, key == now))

    @ui.button(label="Type an artist, song or genre", style=discord.ButtonStyle.blurple, row=1)
    async def ask(self, interaction, button):
        await interaction.response.send_modal(Ask(self.music))

    @ui.button(label="Songs like this one", row=1)
    async def like(self, interaction, button):
        await act(interaction, 'more', lambda music, press: music.more.callback(music, press, 'this'))

    @ui.button(label="Stop the radio", style=discord.ButtonStyle.red, row=1)
    async def end(self, interaction, button):
        await act(interaction, 'endradio', lambda music, press: music.skip.callback(music, press, 'radio'))

    @ui.select(placeholder="Or pick one from the list", row=2)
    async def pick(self, interaction, select):
        await start(self.music, interaction, self.offered[int(select.values[0])][2])


async def show(music, interaction):
    player = music.players.get(interaction.guild.id)
    if player and player.radio:
        embed = card('radio', escape(player.radio.name.removeprefix('📻 ')), "This radio is on. Set its mood, or pick another one to take its place.",
                     *(f"-# {emoji} **{name}**: {what.lower()}" for name, what, emoji, *_ in VIBES.values()))
    else:
        embed = card('radio', "Start a radio", "It keeps adding songs until you stop it.")
    await interaction.response.send_message(embed=embed, view=RadioMenu(music, interaction.guild.id), ephemeral=True)
