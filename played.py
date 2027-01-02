"""The log of played songs in the chat, above the player card, with a menu to hear more like one."""
import time
from itertools import groupby

import discord
from discord import ui

from pressed import Press, outside, run, tell
from style import LOOK, decorate, icon, meta

LOG_SONGS = 10  # on one message; then it starts another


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


class MoreLike(ui.DynamicItem[ui.Select], template=r'don-ju:more-like'):
    """Steers the radio towards a song in the log, or starts one. The songs are in the menu itself, so it works after a restart."""

    def __init__(self, songs=()):
        names = {song['id']: name for song, name in songs}  # Discord refuses a song that's there twice
        super().__init__(ui.Select(custom_id='don-ju:more-like', placeholder="More like...", options=[
            discord.SelectOption(label=name, value=song_id, emoji=icon('radio')) for song_id, name in reversed(names.items())]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls()

    async def interaction_check(self, interaction):
        return await allowed(interaction)

    async def callback(self, interaction):
        [song_id] = interaction.data['values']
        await press(interaction, 'like', lambda music, made: music.more_like(made, song_id))


def log_panel(entries):
    """The songs, the last one at the bottom. Where they came from is said once, above the ones it goes for."""
    box = ui.Container(accent_colour=LOOK['music'][1])
    box.add_item(ui.TextDisplay(f"### {icon('music')} Played"))
    for source, songs in groupby(entries, key=lambda item: item['from']):
        lines = [meta(source)]
        for item in songs:
            lines += [f"<t:{item['at']}:t> {item['line']}", meta(item['ended'] and f"↳ {item['ended']}")]
        box.add_item(ui.TextDisplay('\n'.join(line for line in lines if line)))
    box.add_item(ui.ActionRow(MoreLike([(item['song'], item['name']) for item in entries])))
    view = ui.LayoutView(timeout=None)
    view.add_item(box)
    view.stop()  # MoreLike answers, as in style.panel
    return view
