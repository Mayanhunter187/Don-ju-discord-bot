"""The log of played songs in the chat, above the player card, with buttons to hear more like one."""
import time

import discord
from discord import ui

from pressed import Menu, Press, outside, run, tell
from style import LOOK, decorate, icon, meta

LOG_SONGS = 5  # on one message; then it starts another


def entry(song, queued, ended=None):
    """What the log keeps of a song. queued: who asked for it. ended: who cut it short, and where."""
    return {'song': song, 'ended': ended, 'at': int(time.time()),
            'from': decorate(song['group_name']) if song.get('group_name') else queued}


async def allowed(interaction):
    """Whether someone may press this. Unlike the player card it also works when the bot left: it joins them then."""
    # During a handover both replicas are connected and get every press
    if not interaction.client.active.is_set() or await outside(interaction):
        return False
    if not interaction.guild.voice_client and not interaction.user.voice:
        await tell(interaction, "Join a voice channel first!")
        return False
    return True


async def press(interaction, name, action):
    """Look the song up and do `action(music, press, song)`. The player card says who did it."""
    made, music = Press(interaction), interaction.client.get_cog('Music')

    async def work():
        if await music.join(interaction):
            await action(music, made)
    await run(interaction, made, name, work)


class MoreLike(ui.DynamicItem[ui.Button], template=r'don-ju:like:\d+:(?P<song>[\w-]+)'):
    """Steers the radio towards a song in the log, or starts one. The song is in the button's id, so it works after a restart."""

    def __init__(self, song_id, place=0):
        super().__init__(ui.Button(label="More like this", emoji=icon('radio'), custom_id=f'don-ju:like:{place}:{song_id}'))
        self.song_id = song_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match['song'])

    async def interaction_check(self, interaction):
        return await allowed(interaction)

    async def callback(self, interaction):
        await press(interaction, 'like', lambda music, made: music.more_like(made, self.song_id))


class Again(ui.Select):
    def __init__(self, entries=()):
        # A song can be in the log twice, but not in a list
        titles = {item['song']['id']: item['title'] for item in reversed(entries)}
        super().__init__(placeholder="Play one again", custom_id='don-ju:again', options=[
            discord.SelectOption(label=title[:100], value=song_id) for song_id, title in titles.items()] or [discord.SelectOption(label="-")])

    async def callback(self, interaction):
        await press(interaction, 'again', lambda music, made: music.queue_song(made, f"https://www.youtube.com/watch?v={self.values[0]}"))


class PlayedButtons(Menu):
    """Answers for the list on every log, also ones from before a restart."""

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(Again())

    async def interaction_check(self, interaction):
        return await allowed(interaction)


def log_panel(entries):
    """The songs, the last one at the bottom."""
    box = ui.Container(accent_colour=LOOK['music'][1])
    box.add_item(ui.TextDisplay(f"### {icon('music')} Played"))
    for place, item in enumerate(entries):
        about = meta(f"<t:{item['at']}:t>", item['from'], item['ended'])
        box.add_item(ui.Section(ui.TextDisplay(f"{item['line']}\n{about}"), accessory=MoreLike(item['song']['id'], place)))
    box.add_item(ui.ActionRow(Again(entries)))
    view = ui.LayoutView(timeout=None)
    view.add_item(box)
    view.stop()  # PlayedButtons and MoreLike answer, as in style.panel
    return view
