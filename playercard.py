"""The buttons on the player card. Each one runs a slash command's own code."""
import contextlib
import logging
from types import SimpleNamespace

import discord
from discord import ui

import radiomenu
from radio import VIBES
from style import LOOK, NO_MENTIONS, card, err, icon, panel

log = logging.getLogger(__name__)

# (icon, row in PlayerButtons, only while a song plays, what it runs). Some are only on cards from before an update.
BUTTONS = {
    'back': ('back', 0, True, lambda music, press: music.back.callback(music, press)),
    'pause': ('pause', 0, True, lambda music, press: music.toggle_pause(press)),
    'skip': ('skip', 0, True, lambda music, press: music.skip.callback(music, press)),
    'stop': ('stop', 0, True, lambda music, press: music.stop.callback(music, press)),
    'options': ('⚙️', 0, False, lambda music, press: show_options(music, press)),
    'queue': ('queue', 1, False, lambda music, press: show_queue(music, press, True)),
    'shuffle': ('shuffle', 1, True, lambda music, press: music.shuffle.callback(music, press)),
    'repeat': ('repeat', 1, True, lambda music, press: music.repeat.callback(music, press, 'next')),
    'listen': ('mic', 1, False, lambda music, press: music.bot.get_cog('Voice').toggle(press)),
    'radio': ('radio', 1, False, lambda music, press: radiomenu.show(music, press.interaction)),
    # These steer a radio. Without one, 'more' starts one like the song.
    'more': ('added', 2, True, lambda music, press: music.more.callback(music, press, 'this')),
    'less': ('remove', 2, True, lambda music, press: music.less.callback(music, press, 'this')),
    'endradio': ('stop', 2, False, lambda music, press: music.skip.callback(music, press, 'radio')),
    'mood': ('🎚️', 2, False, lambda music, press: show_moods(music, press)),
    'nowplaying': ('play', 3, False, lambda music, press: show_queue(music, press, False)),
    'undo': ('undo', 2, False, lambda music, press: music.undo.callback(music, press)),
    'playlists': ('playlist', 3, False, lambda music, press: music.bot.get_cog('Playlists').playlists.callback(music.bot.get_cog('Playlists'), press.interaction)),
}
MENU_SECONDS = 180


class Press:
    """Stands in for a slash command's interaction when a button was pressed.

    What it did goes on the player card instead of a message of its own.
    """
    by_button = True

    def __init__(self, interaction):
        self.interaction = interaction
        self.client = interaction.client
        self.guild = interaction.guild
        self.channel = interaction.channel
        self.user = interaction.user
        self.did = None
        self.detail = None  # what changed, after who did it
        self.response = SimpleNamespace(send_message=self.reply, defer=self.defer)

    async def defer(self, **kwargs):
        if not self.interaction.response.is_done():
            await self.interaction.response.defer()

    async def edit_original_response(self, *, content=None, **kwargs):
        """Where a command says how it's going: on the player card, or to only them when it didn't work."""
        player = self.client.get_cog('Music').players.get(self.guild.id)
        if content and content.startswith(icon('error')):
            await self.interaction.followup.send(content, ephemeral=True)
        elif content and player:
            player.say(content.replace('**', ''))

    async def delete_original_response(self):
        pass

    async def reply(self, content=None, *, embed=None, ephemeral=False, **kwargs):
        if ephemeral:
            shown = {'embed': embed} if embed else {'content': content}
            done = self.interaction.response.is_done()
            await (self.interaction.followup.send if done else self.interaction.response.send_message)(ephemeral=True, **shown)
        else:
            self.did = embed.description.split('\n')[0].removeprefix('### ')


class Control(ui.Button):
    def __init__(self, name, player=None, listening=True):
        picture, row, needs_song, self.action = BUTTONS[name]
        if name == 'pause' and player and player.paused:
            picture = 'play'
        if name == 'listen' and not listening:
            picture = 'mic_off'
        label = name.capitalize()
        if name == 'pause' and player and player.paused:
            label = 'Resume'
        elif name == 'repeat' and player and player.repeat != 'off':
            label = f'Repeating {player.repeat}'
        elif name == 'listen':
            label = 'Stop listening' if listening else 'Start listening'
        else:
            on = player and player.radio
            label = {'undo': 'Bring back', 'more': 'More like this' if on else 'Keep playing songs like this', 'less': 'Less like this',
                     'radio': 'Change radio' if on else 'Pick a radio', 'mood': 'Change mood', 'endradio': 'Stop radio', 'nowplaying': 'Back to now playing'}.get(name, label)
        # The same id on every card, so cards from before an update keep working
        super().__init__(emoji=icon(picture) if picture in LOOK else picture, label=label, row=row, custom_id=f'don-ju:{name}',
                         disabled=bool(player and needs_song and not player.current))
        self.name = name

    async def callback(self, interaction):
        music = interaction.client.get_cog('Music')
        press = Press(interaction)
        await run(interaction, press, self.name, lambda: self.action(music, press), private=options_panel)


async def run(interaction, press, name, action, private=None):
    """Do what a button is for, and say on the player card who did what. private: makes the options again, if it was pressed there."""
    try:
        await action()
    except Exception as e:
        log.error(f"Button {name} failed: {e!r}")
        if not interaction.response.is_done():
            await interaction.response.send_message(err("Something went wrong with that."), ephemeral=True)
    music = interaction.client.get_cog('Music')
    if not interaction.response.is_done():
        message = getattr(interaction, 'message', None)
        with contextlib.suppress(discord.HTTPException):
            if private and message and message.flags.ephemeral:
                await interaction.response.edit_message(view=private(music, interaction.guild.id))
            else:
                await interaction.response.defer()
    player = music.players.get(interaction.guild.id)
    if press.did and player:
        player.say(f"{press.did} by {interaction.user.mention}{f' • {press.detail}' if press.detail else ''}")


class MoodButton(ui.Button):
    def __init__(self, vibe, label, emoji, on):
        super().__init__(label=label, emoji=emoji, style=discord.ButtonStyle.green if on else discord.ButtonStyle.grey)
        self.vibe = vibe

    async def callback(self, interaction):
        music = interaction.client.get_cog('Music')
        press = Press(interaction)
        # The player card says how it's going, so this menu can go
        await interaction.response.defer()
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        await run(interaction, press, 'mood', lambda: music.set_vibe(press, self.vibe))


class MoodMenu(ui.View):
    def __init__(self, radio):
        super().__init__(timeout=MENU_SECONDS)
        now = radio.recipe.get('vibe') or ''
        self.add_item(MoodButton('', "Normal", '📻', not now))
        for key, (name, _, emoji, *_) in VIBES.items():
            self.add_item(MoodButton(key, name, emoji, key == now))

    async def interaction_check(self, interaction):
        return await allowed(interaction)


async def show_moods(music, press):
    player = music.players.get(press.guild.id)
    if not player or not player.radio:
        return await press.reply(err("There's no radio on."), ephemeral=True)
    text = '\n'.join([f"{icon('radio')} **What mood should the radio be in?**", *(f"{emoji} **{name}**: {what.lower()}" for name, what, emoji, *_ in VIBES.values())])
    await press.interaction.response.send_message(text, view=MoodMenu(player.radio), ephemeral=True)


async def show_queue(music, press, on):
    """Switch the player card between what's playing and the whole queue, for everyone."""
    await press.defer()
    if player := music.players.get(press.guild.id):
        player.show_queue = on
        await player.show_card()


def options_panel(music, guild_id):
    """What's used less often, for only the one who asked."""
    player = music.players.get(guild_id)
    voice = bool(music.bot.get_cog('Voice'))
    names = ['shuffle', 'repeat', *(['undo'] if player and player.dropped else []), *(['listen'] if voice else [])]
    return panel(card('music', "Options", "These change it for everyone."),
                 [Control(name, player, music.prefs(guild_id).on) for name in names])


async def show_options(music, press):
    await press.interaction.response.send_message(view=options_panel(music, press.guild.id), ephemeral=True, allowed_mentions=NO_MENTIONS)


def player_rows(player, *, voice, listening):
    """The buttons for the player card. Without a song, only the ones that do something."""
    if player.show_queue and player.current:
        rows = [('nowplaying', 'pause', 'skip', 'shuffle')]
    elif player.current or player.loading:
        rows = [('back', 'pause', 'skip', 'stop'),
                ('more', 'less', 'mood', 'radio') if player.radio else ('more', 'radio'),
                ('queue', 'playlists', 'options', *(['endradio'] if player.radio else []))]
    else:
        rows = [['radio', 'playlists', *(['endradio'] if player.radio else []), *(['undo'] if player.dropped else []), *(['listen'] if voice else [])]]
    return [[Control(name, player, listening) for name in row] for row in rows]


async def allowed(interaction):
    """Whether someone may use the player card. They are told if not."""
    # During a handover both replicas are connected and get every press
    if not interaction.client.active.is_set():
        return False
    vc = interaction.guild.voice_client
    if not vc:
        await interaction.response.send_message(err("I'm not in a voice channel. Start with `/play`."), ephemeral=True)
        return False
    if not interaction.user.voice or interaction.user.voice.channel != vc.channel:
        await interaction.response.send_message(err("Join my voice channel first!"), ephemeral=True)
        return False
    return True


class PlayerButtons(ui.View):
    """Answers for the buttons on every player card, also ones from before a restart."""

    def __init__(self):
        super().__init__(timeout=None)
        for name in BUTTONS:
            self.add_item(Control(name))

    async def interaction_check(self, interaction):
        return await allowed(interaction)
