"""The private menu to play or remove songs that are waiting, from the queue on the player card."""
import discord
from discord import ui

from pressed import Menu, Press, allowed, run
from style import MENU_SECONDS, card

OPTIONS_MAX = 25  # Discord's limit


class Songs(ui.Select):
    """A list of what's waiting. `act` gets the ones that were picked."""
    def __init__(self, placeholder, offered, act, most=1):
        offered = offered[:OPTIONS_MAX]
        super().__init__(placeholder=placeholder, max_values=min(most, len(offered)) or 1, disabled=not offered,
                         options=[discord.SelectOption(label=title[:100], value=str(i)) for i, (title, _) in enumerate(offered)]
                         or [discord.SelectOption(label="Nothing is waiting")])
        self.offered = offered
        self.act = act

    async def callback(self, interaction):
        music = interaction.client.get_cog('Music')
        press = Press(interaction)
        picked = [self.offered[int(value)][1] for value in self.values]
        # Shows the queue as it is now, for the next pick
        await run(interaction, press, 'pick', lambda: self.act(music, press, picked), private=QueueMenu)


class QueueMenu(Menu):
    def __init__(self, music, guild_id):
        super().__init__(timeout=MENU_SECONDS)
        items, songs = music.waiting(guild_id)
        first = f" (the first {OPTIONS_MAX})" if len(songs) > OPTIONS_MAX else ''
        self.add_item(Songs(f"Play one now{first}", items, lambda music, press, picked: music.jump.callback(music, press, picked[0])))
        self.add_item(Songs(f"Remove songs{first}", songs, lambda music, press, picked: music.remove_songs(press, picked), most=OPTIONS_MAX))

    async def interaction_check(self, interaction):
        return await allowed(interaction)


async def show(music, interaction):
    await interaction.response.send_message(
        embed=card('queue', "Play or remove a song", "The one you play goes first, and the rest stays. What you pick here changes it for everyone."),
        view=QueueMenu(music, interaction.guild.id), ephemeral=True)
