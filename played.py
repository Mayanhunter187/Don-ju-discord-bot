"""The log of played songs in the chat, above the player card, with a menu to hear more like one."""
import discord
from discord import ui

from pressed import Press, outside, run, tell
from style import COVER, LOOK, decorate, icon, meta

LOG_SONGS = 5  # on one message; then it starts another


def entry(song, name, lines, queued, ended=None):
    """What the log keeps of a song. lines: its title and artist as on the other cards. queued: who asked for it. ended: who cut it short."""
    group = song.get('group_name') or ''
    source = f"{icon('radio')} From the radio" if group.startswith('📻') else decorate(group) if group else queued
    text = '\n'.join(line for line in (*lines, meta(source, ended)) if line)  # not every song has an artist
    return {'id': song['id'], 'name': name, 'cover': song.get('thumbnail'), 'text': text}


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
        names = {song['id']: song['name'] for song in songs}  # Discord refuses a song that's there twice
        super().__init__(ui.Select(custom_id='don-ju:more-like', placeholder="Pick a song to hear more like it", options=[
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
    """The songs, the last one at the bottom. Each looks like the card that says a song is playing."""
    box = ui.Container(accent_colour=LOOK['music'][1])
    box.add_item(ui.TextDisplay(f"### {icon('music')} Played"))
    for item in entries:
        text = ui.TextDisplay(item['text'])
        box.add_item(ui.Section(text, accessory=ui.Thumbnail(item['cover'], description=COVER)) if item['cover'] else text)
    box.add_item(ui.ActionRow(MoreLike(entries)))
    view = ui.LayoutView(timeout=None)
    view.add_item(box)
    view.stop()  # MoreLike answers, as in style.panel
    return view
