"""The buttons on the player card. Each one runs a slash command's own code."""
from discord import ui

import queuemenu
import radiomenu
from pressed import Menu, Press, allowed, run
from style import LOOK, NO_MENTIONS, card, icon, panel

# (icon, row in PlayerButtons, only while a song plays, what it runs). Some are only on cards from before an update.
BUTTONS = {
    'back': ('back', 0, True, lambda music, press: music.back.callback(music, press)),
    'pause': ('pause', 0, True, lambda music, press: music.toggle_pause(press)),
    'skip': ('skip', 0, False, lambda music, press: music.skip.callback(music, press)),
    'stop': ('stop', 0, False, lambda music, press: music.stop.callback(music, press)),
    'options': ('options', 0, False, lambda music, press: show_options(music, press)),
    'queue': ('queue', 1, False, lambda music, press: show_queue(music, press, True)),
    'shuffle': ('shuffle', 1, True, lambda music, press: music.shuffle.callback(music, press)),
    'repeat': ('repeat', 1, True, lambda music, press: music.repeat.callback(music, press, 'next')),
    'listen': ('mic', 1, False, lambda music, press: music.bot.get_cog('Voice').toggle(press)),
    'radio': ('radio', 1, False, lambda music, press: radiomenu.show(music, press.interaction)),
    # These steer a radio. Without one, 'more' starts one like the song.
    'more': ('added', 2, True, lambda music, press: music.more.callback(music, press, 'this')),
    'less': ('remove', 2, True, lambda music, press: music.less.callback(music, press, 'this')),
    'endradio': ('stop', 2, False, lambda music, press: music.skip.callback(music, press, 'radio')),
    'mood': ('radio', 2, False, lambda music, press: radiomenu.show(music, press.interaction)),
    'nowplaying': ('play', 3, False, lambda music, press: show_queue(music, press, False)),
    'pick': ('queue', 3, False, lambda music, press: queuemenu.show(music, press.interaction)),
    'close': ('play', 3, False, lambda music, press: close(press.interaction)),
    'undo': ('undo', 2, False, lambda music, press: music.undo.callback(music, press)),
    'playlists': ('playlist', 3, False, lambda music, press: music.bot.get_cog('Playlists').playlists.callback(music.bot.get_cog('Playlists'), press.interaction)),
}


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
        elif name == 'repeat' and player:
            label = f'Repeat: {player.repeat}'
        elif name == 'listen':
            label = 'Stop listening' if listening else 'Start listening'
        else:
            on = player and player.radio
            idle = player and not (on or player.current or player.loading)
            label = {'undo': 'Bring back', 'more': 'More like this' if on else 'Keep playing songs like this', 'less': 'Less like this',
                     'radio': 'Edit radio' if on else 'Start a radio' if idle else 'Radio', 'nowplaying': 'Back to now playing', 'close': 'Back to the player', 'pick': 'Play or remove a song'}.get(name, label)
        # The same id on every card, so cards from before an update keep working
        super().__init__(emoji=icon(picture) if picture in LOOK else picture, label=label, row=row, custom_id=f'don-ju:{name}',
                         disabled=bool(player and needs_song and not player.current))
        self.name = name

    async def callback(self, interaction):
        music = interaction.client.get_cog('Music')
        press = Press(interaction)
        await run(interaction, press, self.name, lambda: self.action(music, press), private=options_panel)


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
    return panel(card('music', "Options", "What you press here changes it for everyone."),
                 [Control(name, player, music.prefs(guild_id).on) for name in names], [Control('close')])


async def close(interaction):
    """Take a private menu away, so the player card is the last thing in the chat again."""
    await interaction.response.defer()
    await interaction.delete_original_response()


async def show_options(music, press):
    await press.interaction.response.send_message(view=options_panel(music, press.guild.id), ephemeral=True, allowed_mentions=NO_MENTIONS)


def player_rows(player, *, voice, listening):
    """The buttons for the player card, the most used first. Without a song, only the ones that do something.

    Three short ones, or two long ones, are what a phone shows side by side.
    """
    if player.show_queue and (player.current or player.loading):
        rows = [('pause', 'skip', 'shuffle'), ('nowplaying', 'pick')]
    elif player.current or player.loading:
        # Offered when the music is about to run out; the radio menu always has it
        steer = ('more', 'less') if player.radio else ('more',) if player.current and player.queue.empty() else ()
        rows = [('back', 'pause', 'skip'), steer, ('queue', 'radio', 'playlists', 'options', 'stop')]
    else:
        rows = [['radio', 'playlists', *(['undo'] if player.dropped else []), *(['listen'] if voice else [])]]
    return [[Control(name, player, listening) for name in row] for row in rows if row]


class PlayerButtons(Menu):
    """Answers for the buttons on every player card, also ones from before a restart."""

    def __init__(self):
        super().__init__(timeout=None)
        for name in BUTTONS:
            self.add_item(Control(name))

    async def interaction_check(self, interaction):
        return await allowed(interaction)
