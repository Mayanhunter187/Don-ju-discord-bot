"""What happens when someone presses a button: who may, and what the player card says about it."""
import contextlib
import logging
from types import SimpleNamespace

import discord
from discord import ui

from style import err, icon

log = logging.getLogger(__name__)
WENT_WRONG = "Something went wrong with that."


async def tell(interaction, text):
    """Say what's wrong to only the one who asked, whether or not they got an answer already."""
    with contextlib.suppress(discord.HTTPException):
        if interaction.response.is_done():
            await interaction.followup.send(err(text), ephemeral=True)
        else:
            await interaction.response.send_message(err(text), ephemeral=True)


class Menu(ui.View):
    """A view that says so when a press on it fails."""
    async def on_error(self, interaction, error, item):
        log.error(f"A press on {type(self).__name__} failed", exc_info=error)
        await tell(interaction, WENT_WRONG)


class Form(ui.Modal):
    """The same for a form."""
    async def on_error(self, interaction, error):
        log.error(f"{type(self).__name__} failed", exc_info=error)
        await tell(interaction, WENT_WRONG)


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
        await tell(interaction, WENT_WRONG)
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
        player.say(f"**{interaction.user.mention}**: {press.did}{f' • {press.detail}' if press.detail else ''}")


async def act(interaction, name, action):
    """For a private menu that's done after one press: close it, then do `action(music, press)`. The player card says how it went."""
    if not await allowed(interaction):
        return
    press = Press(interaction)
    await interaction.response.defer()
    with contextlib.suppress(discord.HTTPException):
        await interaction.delete_original_response()
    await run(interaction, press, name, lambda: action(interaction.client.get_cog('Music'), press))


async def outside(interaction):
    """Whether the bot is in a voice channel that this person isn't in. They are told if so."""
    vc = interaction.guild.voice_client
    if not vc or (interaction.user.voice and interaction.user.voice.channel == vc.channel):
        return False
    await tell(interaction, f"Join my voice channel first! I'm in **{discord.utils.escape_markdown(vc.channel.name)}**.")
    return True


async def allowed(interaction):
    """Whether someone may use the player card. They are told if not."""
    # During a handover both replicas are connected and get every press
    if not interaction.client.active.is_set():
        return False
    if not interaction.guild.voice_client:
        await interaction.response.send_message(err("I'm not in a voice channel. Start with `/play`."), ephemeral=True)
        return False
    return not await outside(interaction)
