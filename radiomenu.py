"""The private menu for the radio: start one (anything typed, one's own, one from before or a genre), pick its mood or stop it."""
import logging

import discord
from discord import ui

from phrases import MY_RADIO
from pressed import Form, Menu, act
from radio import VIBES, artist_of
from style import MENU_SECONDS, card, err, escape, meta, tidy

log = logging.getLogger(__name__)

GENRES = ('Reggae', 'Rock', 'Classic rock', 'Metal', 'Hip hop', 'R&B', 'Country', 'Pop', 'House', 'Dubstep', 'Lo-fi', 'Chillout')
MINE, RECENT, GENRE = "Songs you like, with a few new ones", "Played here before", "Genre"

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


def search_of(radio):
    """What starts this radio again, as it's kept in Taste.radios."""
    if song := radio.recipe.get('song'):
        return f"https://www.youtube.com/watch?v={song}"
    return radio.recipe.get('genre') or ' and '.join(radio.recipe.get('artists') or []) or radio.recipe.get('topic', '')


def offered(music, guild_id):
    """(genres, radios from before) to switch to, each as (label, search). Not the one that's on."""
    player = music.players.get(guild_id)
    now = search_of(player.radio).lower() if player and player.radio else None
    genres = [(genre, genre) for genre in GENRES if genre.lower() != now]
    known = {genre.lower() for genre in GENRES}
    before = [(f"Songs like {tidy(name)}" if search.startswith('http') else name, search)
              for name, search in reversed(music.taste(guild_id).radios) if search.lower() not in known | {now}]
    return genres, before


async def start(music, interaction, search):
    if not interaction.user.voice:
        return await interaction.response.send_message(err("Join a voice channel first!"), ephemeral=True)
    if await music.join(interaction):
        await music.queue_radio(interaction, search)


class Ask(Form, title="What should the radio play?"):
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


class Radios(ui.Select):
    """Radios to pick from, each (label, search)."""
    def __init__(self, music, placeholder, radios, row):
        super().__init__(placeholder=placeholder, row=row,
                         options=[discord.SelectOption(label=label[:100], value=str(i)) for i, (label, _) in enumerate(radios)])
        self.music = music
        self.radios = radios

    async def callback(self, interaction):
        await start(self.music, interaction, self.radios[int(self.values[0])][1])


class RadioMenu(Menu):
    """From top to bottom: the mood, a genre, one from before, then everything else."""
    def __init__(self, music, guild_id):
        super().__init__(timeout=MENU_SECONDS)
        self.music = music
        player = music.players.get(guild_id)
        radio = player.radio if player else None
        genres, before = offered(music, guild_id)
        self.add_item(Radios(music, "Switch to a genre" if radio else "Pick a genre", genres, 1))
        if before:
            self.add_item(Radios(music, "Go back to an earlier radio" if radio else "Play an earlier radio again", before, 2))
        # With a radio on, More like this on the player card does that
        if radio or not (player and player.current) or player.current.data.get('is_live'):
            self.remove_item(self.like)
        if not radio:
            self.remove_item(self.end)
            return
        if 'person' in radio.recipe:
            self.remove_item(self.mine)
        now = radio.recipe.get('vibe') or ''
        self.add_item(MoodButton('', "Normal", '📻', not now))
        for key, (name, _, emoji, *_) in VIBES.items():
            self.add_item(MoodButton(key, name, emoji, key == now))

    @ui.button(label="Songs I like", row=3)
    async def mine(self, interaction, button):
        await start(self.music, interaction, MY_RADIO)

    @ui.button(label="Type an artist or song", row=3)
    async def ask(self, interaction, button):
        await interaction.response.send_modal(Ask(self.music))

    @ui.button(label="Songs like this one", row=3)
    async def like(self, interaction, button):
        await act(interaction, 'more', lambda music, press: music.more.callback(music, press, 'this'))

    @ui.button(label="Stop the radio", style=discord.ButtonStyle.red, row=3)
    async def end(self, interaction, button):
        await act(interaction, 'endradio', lambda music, press: music.skip.callback(music, press, 'radio'))


def radio_name(radio):
    """What the radio is about, and what people added to it."""
    return ' + '.join([tidy(radio.name.removeprefix('📻 ')), *(more['name'] for more in radio.recipe.get('added', []))])


def menu_card(music, guild_id):
    player = music.players.get(guild_id)
    if not (player and player.radio):
        return card('radio', "Start a radio", "It keeps adding songs until you stop it.")
    radio = player.radio
    name = escape(radio_name(radio))
    return card('radio', "Edit radio", f"Playing now: **{'songs like ' if 'song' in radio.recipe else ''}{name}**",
                "Pick a mood for it, or switch to something else. It changes for everyone listening.",
                meta(*(f"{'More' if way > 0 else 'No' if way <= -1 else 'Less'} {escape(artist)}" for artist, way in radio.bias.items())))


async def show(music, interaction):
    await interaction.response.send_message(embed=menu_card(music, interaction.guild.id), view=RadioMenu(music, interaction.guild.id), ephemeral=True)
