"""The log of played songs in the chat, above the player card, with buttons to hear more like one."""
import time

from discord import ui

from pressed import Press, outside, run, tell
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


def log_panel(entries):
    """The songs, the last one at the bottom."""
    box = ui.Container(accent_colour=LOOK['music'][1])
    box.add_item(ui.TextDisplay(f"### {icon('music')} Played"))
    for place, item in enumerate(entries):
        about = meta(f"<t:{item['at']}:t>", item['from'], item['ended'])
        box.add_item(ui.Section(ui.TextDisplay(f"{item['line']}\n{about}"), accessory=MoreLike(item['song']['id'], place)))
    view = ui.LayoutView(timeout=None)
    view.add_item(box)
    view.stop()  # MoreLike answers, as in style.panel
    return view
