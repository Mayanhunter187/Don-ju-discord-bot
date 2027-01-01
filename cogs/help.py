import discord
from discord import app_commands, ui
from discord.ext import commands

from guide import GUIDE
from pressed import Menu
from style import MENU_SECONDS, card, err, icon, reply

# Topic: (icon, heading, its commands)
TOPICS = {
    'play': ('play', "Playing music", [
        ("play", "A song, a whole set or a live stream: a name, a link, or `random`"),
        ("playing", "Bring the player card down here"),
        ("pause", "Pause. `/resume` carries on"),
        ("skip", "This song, several, the playlist or everything"),
        ("back", "The song before this one. `/replay` starts this one over"),
        ("seek", "Go to another part of the song"),
        ("volume", "How loud it is, 0 to 200"),
        ("repeat", "Repeat the song or the queue"),
        ("stop", "Stop, and clear the queue"),
        ("leave", "Send me out of the voice channel")]),
    'radio': ('radio', "Radio", [
        ("radio", "Songs of a genre, artists, or like a song. It keeps going"),
        ("radio my radio", "Songs you like, with a few new ones"),
        ("more", "More of an artist, a genre or a mood like `chill`"),
        ("less", "Less of an artist, or of what's on"),
        ("mytaste", "What I learned you like. You can make me forget it")]),
    'queue': ('queue', "Queue", [
        ("queue", "What's waiting"),
        ("jump", "Play something from the queue now"),
        ("remove", "Take out a song, or a whole playlist or radio"),
        ("shuffle", "Mix it up"),
        ("clear", "Empty it, but let the song finish"),
        ("undo", "Bring back what was last skipped, stopped or removed")]),
    'playlists': ('playlist', "Playlists", [
        ("playlists", "Play, change, make or delete the saved ones"),
        ("playlist", "Play a saved one, or one from YouTube"),
        ("save", "Save what's on as a playlist"),
        ("makeplaylist", "Let me make one about something")]),
    'voice': ('mic', "Voice control", []),
    'other': ('help', "Everything else", [
        ("stats", "Listeners, songs played and songs kept, across every server"),
        ("help", "This. Add a command's name to read more about it"),
        ("sync", "Update the commands in this server (admins only)")]),
}


def start_card(voice):
    return card('music', "Don'Ju", "Join a voice channel, then try one of these:",
                f"{icon('play')} `/play` and a song name or a link",
                f"{icon('radio')} `/radio` and an artist, a song or a genre",
                voice and f"{icon('mic')} Say **\"Don'Ju, play\"** and a song name",
                "-# The player card has buttons for the rest. Pick a topic below to see every command.")


def topic_card(topic):
    picture, heading, listed = TOPICS[topic]
    if topic == 'voice':
        return card(picture, heading, "It's on whenever I'm in a voice channel. `/listen` turns it off or on. `/ask` does the same for what you type.", GUIDE)
    return card(picture, heading, *(f"`/{name}` {what}" for name, what in listed))


class HelpMenu(Menu):
    def __init__(self, voice):
        super().__init__(timeout=MENU_SECONDS)
        self.topics = [topic for topic in TOPICS if voice or topic != 'voice']
        self.fill()

    def fill(self, chosen=None):
        self.pick.options = [discord.SelectOption(label=TOPICS[topic][1], value=topic, emoji=icon(TOPICS[topic][0]), default=topic == chosen)
                             for topic in self.topics]

    @ui.select(placeholder="Pick a topic")
    async def pick(self, interaction, select):
        topic = select.values[0]
        self.fill(topic)
        await interaction.response.edit_message(embed=topic_card(topic), view=self)


class Help(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="help", description="Shows what I can do")
    @app_commands.describe(command="A command to read more about")
    async def help(self, interaction: discord.Interaction, command: str | None = None):
        if not command:
            voice = bool(self.bot.get_cog('Voice'))
            return await interaction.response.send_message(embed=start_card(voice), view=HelpMenu(voice), ephemeral=True)
        cmd = self.bot.tree.get_command(command.strip().lstrip('/'))
        if not cmd:
            return await interaction.response.send_message(err(f"There's no `/{command}` command."), ephemeral=True)
        await reply(interaction, card('help', f"/{cmd.name}", cmd.description, *(
            f"• **{param.name}**{'' if param.required else ' (optional)'}: {param.description}" for param in getattr(cmd, 'parameters', []))), ephemeral=True)

    @help.autocomplete('command')
    async def help_choices(self, interaction: discord.Interaction, current: str):
        names = sorted(cmd.name for cmd in self.bot.tree.get_commands())
        return [app_commands.Choice(name=name, value=name) for name in names if current.strip().lstrip('/').lower() in name][:25]


async def setup(bot):
    await bot.add_cog(Help(bot))
