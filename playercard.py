"""The buttons on the player card. Each one runs a slash command's own code."""
import contextlib
import logging
from types import SimpleNamespace

import discord
from discord import ui

import radiomenu
from style import err, icon

log = logging.getLogger(__name__)

# (icon, row, only while a song plays, what it runs)
BUTTONS = {
    'back': ('back', 0, True, lambda music, press: music.back.callback(music, press)),
    'pause': ('pause', 0, True, lambda music, press: music.toggle_pause(press)),
    'skip': ('skip', 0, True, lambda music, press: music.skip.callback(music, press)),
    'stop': ('stop', 0, True, lambda music, press: music.stop.callback(music, press)),
    'queue': ('queue', 1, False, lambda music, press: music.queue_info.callback(music, press)),
    'shuffle': ('shuffle', 1, True, lambda music, press: music.shuffle.callback(music, press)),
    'repeat': ('repeat', 1, True, lambda music, press: music.repeat.callback(music, press, 'next')),
    'listen': ('mic', 1, False, lambda music, press: music.bot.get_cog('Voice').toggle(press)),
    'radio': ('radio', 1, False, lambda music, press: radiomenu.show(music, press.interaction)),
    # While a radio is on
    'more': ('added', 2, True, lambda music, press: music.more.callback(music, press, 'this')),
    'less': ('remove', 2, True, lambda music, press: music.less.callback(music, press, 'this')),
    'endradio': ('stop', 2, False, lambda music, press: music.skip.callback(music, press, 'radio')),
    'undo': ('undo', 2, False, lambda music, press: music.undo.callback(music, press)),
}


class Press:
    """Stands in for a slash command's interaction when a button was pressed.

    What it did goes on the player card instead of a message of its own.
    """
    by_button = True

    def __init__(self, interaction, private=False):
        self.interaction = interaction
        self.private = private  # show the answer to only the person who pressed
        self.client = interaction.client
        self.guild = interaction.guild
        self.channel = interaction.channel
        self.user = interaction.user
        self.did = None
        self.detail = None  # what changed, after who did it
        self.response = SimpleNamespace(send_message=self.reply, defer=self.defer)

    async def defer(self, **kwargs):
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
        if ephemeral or self.private:
            shown = {'embed': embed} if embed else {'content': content}
            await self.interaction.response.send_message(ephemeral=True, **shown)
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
            label = {'undo': 'Bring back', 'more': 'More like this', 'less': 'Less like this', 'endradio': 'Stop radio'}.get(name, label)
        # The same id on every card, so cards from before an update keep working
        super().__init__(emoji=icon(picture), label=label, row=row, custom_id=f'don-ju:{name}',
                         disabled=bool(player and needs_song and not player.current))
        self.name = name

    async def callback(self, interaction):
        music = interaction.client.get_cog('Music')
        press = Press(interaction, private=self.name == 'queue')
        try:
            await self.action(music, press)
        except Exception as e:
            log.error(f"Button {self.name} failed: {e!r}")
            if not interaction.response.is_done():
                await interaction.response.send_message(err("Something went wrong with that."), ephemeral=True)
        if not interaction.response.is_done():
            with contextlib.suppress(discord.HTTPException):
                await interaction.response.defer()
        player = music.players.get(interaction.guild.id)
        if press.did and player:
            player.say(f"{press.did} by {interaction.user.mention}{f' • {press.detail}' if press.detail else ''}")


def player_rows(player, *, voice, listening):
    """The buttons for the player card. Without a song, only the ones that do something."""
    if player.current or player.loading:
        steer = ('more', 'less', 'endradio')
        names = [name for name in BUTTONS if name != 'undo' and (player.radio or name not in steer)]
    else:
        names = ['undo'] if player.dropped else []
        names += ['radio', 'listen']
    rows = {}
    for name in names:
        if name != 'listen' or voice:
            row = BUTTONS[name][1] if player.current or player.loading else 0
            rows.setdefault(row, []).append(Control(name, player, listening))
    return list(rows.values())


class PlayerButtons(ui.View):
    """Answers for the buttons on every player card, also ones from before a restart."""

    def __init__(self):
        super().__init__(timeout=None)
        for name in BUTTONS:
            self.add_item(Control(name))

    async def interaction_check(self, interaction):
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
