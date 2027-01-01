"""What happens when someone presses a button: who may, and what the player card says about it."""
import contextlib
import logging
from types import SimpleNamespace

import discord

from style import err, icon

log = logging.getLogger(__name__)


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


async def act(interaction, name, action):
    """For a private menu that's done after one press: close it, then do `action(music, press)`. The player card says how it went."""
    if not await allowed(interaction):
        return
    press = Press(interaction)
    await interaction.response.defer()
    with contextlib.suppress(discord.HTTPException):
        await interaction.delete_original_response()
    await run(interaction, press, name, lambda: action(interaction.client.get_cog('Music'), press))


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
