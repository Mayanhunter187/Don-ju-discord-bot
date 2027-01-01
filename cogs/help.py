import discord
from discord import app_commands
from discord.ext import commands

from style import card, err, icon, reply

class Help(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="help", description="Shows help for commands")
    @app_commands.describe(command="Optional: Get help for a specific command")
    async def help(self, interaction: discord.Interaction, command: str | None = None):
        """Shows help information."""

        if command:
            # Show specific command help
            cmd = self.bot.tree.get_command(command)
            if cmd:
                embed = card('help', f"/{cmd.name}", cmd.description)

                if hasattr(cmd, 'parameters') and cmd.parameters:
                    params_text = ""
                    for param in cmd.parameters:
                        params_text += f"**{param.name}**: {param.description or 'No description'}\n"
                    embed.add_field(name="Parameters", value=params_text, inline=False)

                await reply(interaction, embed, ephemeral=True)
            else:
                await interaction.response.send_message(err(f"There's no `/{command}` command."), ephemeral=True)
        else:
            # Show all commands organized by category
            embed = card('music', "Don'Ju")

            # Playback Controls
            playback_cmds = [
                ("play", "Play a song, a set or a live stream (a link, a search, or `random` for a cached song)"),
                ("radio", "Songs of a genre, artists or like a song. It keeps going. `my radio` plays what you like"),
                ("more", "Steer the radio towards an artist or a vibe like `chill`, or away with `/less`"),
                ("mytaste", "Show what I learned you like, or make me forget it"),
                ("playing", "Show the current song and its progress"),
                ("playlist", "Play a saved playlist, or one from YouTube"),
                ("skip", "Skip a song, several, the playlist or all"),
                ("pause", "Pause, and `/resume` to carry on"),
                ("back", "Go back a song, or `/replay` this one"),
                ("seek", "Move to another part of the song"),
                ("volume", "Set how loud it is"),
                ("repeat", "Repeat the song or the queue"),
                ("stop", "Stop playback and clear the queue"),
                ("leave", "Send me out of the voice channel")
            ]
            playback_text = "\n".join([f"`/{cmd}` - {desc}" for cmd, desc in playback_cmds])
            embed.add_field(name=f"{icon('play')} Playing music", value=playback_text, inline=False)

            # Queue Management
            queue_cmds = [
                ("queue", "View the current song queue"),
                ("jump", "Play something from the queue now"),
                ("shuffle", "Mix up the queue"),
                ("clear", "Empty the queue, but let the song finish"),
                ("undo", "Bring back what was last skipped, stopped, cleared or removed"),
                ("save", "Save what's on as a playlist, or `/makeplaylist` about something"),
                ("playlists", "Show the saved playlists, or `/deleteplaylist` one you made"),
                ("remove", "Remove a song, or a whole playlist or radio, from the queue"),
                ("stats", "View listeners, songs played and songs cached, across every server")
            ]
            queue_text = "\n".join([f"`/{cmd}` - {desc}" for cmd, desc in queue_cmds])
            embed.add_field(name=f"{icon('queue')} Queue", value=queue_text, inline=False)

            if self.bot.get_cog('Voice'):
                embed.add_field(name=f"{icon('mic')} Voice control", inline=False,
                                value="On whenever I'm in a voice channel: say \"Don'Ju, help\". `/listen` turns it off or on.")

            # Utility
            utility_cmds = [
                ("sync", "Sync commands to the server (Admin only)"),
                ("help", "Show this help message")
            ]
            utility_text = "\n".join([f"`/{cmd}` - {desc}" for cmd, desc in utility_cmds])
            embed.add_field(name=f"{icon('help')} Other", value=utility_text, inline=False)

            embed.set_footer(text="/help <command> says more about one command")

            await reply(interaction, embed, ephemeral=True)

async def setup(bot):
    await bot.add_cog(Help(bot))
