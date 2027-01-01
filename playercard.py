"""The buttons on the player card. Each one runs a slash command's own code."""
import contextlib
import logging
from types import SimpleNamespace

import discord
from discord import ui

import radiomenu
from style import LOOK, NO_MENTIONS, card, err, icon, panel

log = logging.getLogger(__name__)

# (icon, row in PlayerButtons, only while a song plays, what it runs). Some are only on cards from before an update.
BUTTONS = {
    'back': ('back', 0, True, lambda music, press: music.back.callback(music, press)),
    'pause': ('pause', 0, True, lambda music, press: music.toggle_pause(press)),
    'skip': ('skip', 0, True, lambda music, press: music.skip.callback(music, press)),
    'stop': ('stop', 0, True, lambda music, press: music.stop.callback(music, press)),
    'options': ('⚙️', 0, False, lambda music, press: show_options(music, press)),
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


STEER = ('more', 'less')
DIALS = ('station', 'vibe')
DIAL_IDS = 4  # see Dial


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
            label = {'undo': 'Bring back', 'more': 'More like this', 'less': 'Less like this', 'endradio': 'Stop radio',
                     'stop': 'Stop everything' if player and player.radio else label}.get(name, label)
        # The same id on every card, so cards from before an update keep working
        super().__init__(emoji=icon(picture) if picture in LOOK else picture, label=label, row=row, custom_id=f'don-ju:{name}',
                         disabled=bool(player and needs_song and not player.current))
        self.name = name

    async def callback(self, interaction):
        music = interaction.client.get_cog('Music')
        press = Press(interaction, private=self.name == 'queue')
        await run(interaction, press, self.name, lambda: self.action(music, press), private=options_panel)


async def run(interaction, press, name, action, private=None):
    """Do what a button or dial is for, and say on the player card who did what. private: makes the options again, if it was pressed there."""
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


class Dial(ui.Select):
    """A list on the player card that shows what's picked: the station, or its vibe.

    Discord keeps showing what someone picked, also when it didn't work or when the radio
    was changed by voice since. A list with another id starts fresh, so it gets the next
    of a few ids each time it's used or the radio changes.
    """
    def __init__(self, kind, turn=0, options=None):
        super().__init__(custom_id=f'don-ju:{kind}:{turn % DIAL_IDS}', options=options or [discord.SelectOption(label='-')],
                         placeholder="Start a radio: pick a station")
        self.kind = kind

    async def callback(self, interaction):
        await self.turn_to(interaction, self.values[0])

    async def turn_to(self, interaction, choice):
        music = interaction.client.get_cog('Music')
        if choice == 'type':
            await interaction.response.send_modal(radiomenu.Ask(music, self.typed))
        elif choice == 'on':
            await interaction.response.defer()
        else:
            press = Press(interaction)
            if self.kind == 'vibe':
                def action():
                    return music.set_vibe(press, '' if choice == 'normal' else choice)
            else:
                how, _, search = choice.partition(':')

                def action():
                    return radiomenu.start(music, press, search, include_song=how != 'like')
            await run(interaction, press, self.kind, action)
        if player := music.players.get(interaction.guild.id):
            player.dialled = None
            player.refresh()

    async def typed(self, interaction, search):
        if await allowed(interaction):  # they may have left meanwhile
            await self.turn_to(interaction, f'play:{search}')


def options_panel(music, guild_id):
    """What's used less often, for only the one who asked."""
    player = music.players.get(guild_id)
    voice = bool(music.bot.get_cog('Voice'))
    names = ['shuffle', 'repeat', *(['undo'] if player and player.dropped else []), *(['listen'] if voice else [])]
    return panel(card('music', "Options", "These change it for everyone."),
                 [Control(name, player, music.prefs(guild_id).on) for name in names])


async def show_options(music, press):
    await press.interaction.response.send_message(view=options_panel(music, press.guild.id), ephemeral=True, allowed_mentions=NO_MENTIONS)


def player_rows(music, player, *, voice, listening):
    """The buttons and dials for the player card. Without a song, only the ones that do something."""
    def buttons(*names):
        return [Control(name, player, listening) for name in names]

    now = (player.radio.group, player.radio.recipe.get('vibe')) if player.radio else ()
    if player.dialled != now:
        player.dialled = now
        player.turns += 1
    station = [Dial('station', player.turns, radiomenu.stations(music, player.guild.id))]
    if not (player.current or player.loading):
        names = [*(['undo'] if player.dropped else []), *(['endradio'] if player.radio else []), *(['listen'] if voice else [])]
        return [station, *([buttons(*names)] if names else [])]
    if not player.radio:
        return [buttons('back', 'pause', 'skip', 'stop'), station, buttons('queue', 'options')]
    return [buttons('back', 'pause', 'skip', *STEER), station, [Dial('vibe', player.turns, radiomenu.vibes(player.radio))],
            buttons('queue', 'options', 'endradio', 'stop')]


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


class PlayerDials(ui.View):
    """Answers for one of the dials on every player card."""

    def __init__(self, kind):
        super().__init__(timeout=None)
        for turn in range(DIAL_IDS):
            self.add_item(Dial(kind, turn))

    async def interaction_check(self, interaction):
        return await allowed(interaction)
