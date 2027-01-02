"""How the bot's messages look: its own icons, one card layout, one colour per kind.

The icons in assets/icons are uploaded to the bot's Discord application as
emojis the first time they're needed. Until then, or if that fails, plain
emojis are used.
"""
import hashlib
import logging
import re
from pathlib import Path

import discord
from discord import ui

log = logging.getLogger(__name__)

ICONS = Path(__file__).parent / 'assets' / 'icons'

VIOLET, TEAL, BLUE, AMBER, RED, GREY = 0x8A5CF6, 0x1FBFA5, 0x4B87F0, 0xF5943A, 0xE84A5F, 0x6B7285

# Icon: (plain emoji to fall back on, the card's colour)
LOOK = {
    'play': ('▶️', VIOLET), 'music': ('🎵', VIOLET), 'resume': ('🔄', VIOLET), 'mic': ('🎙️', VIOLET),
    'added': ('➕', TEAL), 'done': ('✅', TEAL), 'radio': ('📻', TEAL), 'playlist': ('📃', TEAL),
    'queue': ('📜', BLUE), 'search': ('🔍', BLUE), 'cache': ('💾', BLUE), 'help': ('❔', BLUE),
    'pause': ('⏸️', GREY), 'back': ('⏮️', AMBER), 'shuffle': ('🔀', BLUE), 'repeat': ('🔁', BLUE),
    'options': ('⚙️', GREY), 'louder': ('🔊', BLUE), 'quieter': ('🔉', BLUE), 'undo': ('↩️', TEAL),
    'skip': ('⏭️', AMBER), 'remove': ('🗑️', AMBER), 'stop': ('⏹️', RED), 'error': ('❌', RED), 'mic_off': ('🔇', GREY),
    # Animated, for while people wait
    'searching': ('🔍', BLUE), 'tuning': ('📻', TEAL), 'loading': ('🎶', VIOLET),
    'bar_start': ('▬', None), 'bar_full': ('▬', None), 'bar_knob': ('🔘', None),
    'bar_empty': ('▬', None), 'bar_end': ('▬', None),
}
BAR_LENGTH = 9  # with the time after it, this fits on one line on a phone
MENU_SECONDS = 14 * 60  # Discord lets a private menu change for 15 minutes
PANEL_TEXT = 3900  # Discord allows 4000 characters of text on a panel
COVER = "The song's cover"  # for screen readers
# Unlike a card, a panel notifies the people it mentions
NO_MENTIONS = discord.AllowedMentions.none()

uploaded = {}  # icon -> the emoji as text, <:name:id>

def picture(name):
    animated = ICONS / f'{name}.gif'
    return animated if animated.exists() else ICONS / f'{name}.png'

def icon(name):
    return uploaded.get(name) or LOOK[name][0]

def err(text):
    return f"{icon('error')} {text}"

def escape(text):
    """Show a title as it is: no bold, links or anything else from the stars and brackets in it."""
    # Discord shows the backslash before a single | in a link; only || means something
    return re.sub(r'([\\*_~`\[\]]|\|(?=\|))', r'\\\1', text)

NOISE = re.compile(r"\s*[(\[](?:(?:the|official|music|lyrics?|audio|video|visuali[sz]er|hd|hq|4k|uhd|full|m/?v|remastered|version|explicit|clip|\d{4})\W*)+[)\]]",
                   re.IGNORECASE)

def tidy(title):
    """A YouTube title without "(Official Music Video)" and the like."""
    return NOISE.sub('', title or '').strip() or title or 'Unknown Title'

def decorate(title):
    """Queue groups are stored with a plain 📻 or 📃 in front; show the bot's icon instead."""
    for name in ('radio', 'playlist'):
        plain = LOOK[name][0]
        if title.startswith(plain):
            return icon(name) + escape(title.removeprefix(plain))
    return escape(title)

def meta(*parts):
    """The small grey line under a card's text. Empty parts are left out."""
    shown = [str(part) for part in parts if part]
    return f"-# {'  •  '.join(shown)}" if shown else ''

def card(name, heading, *lines, label=None, thumbnail=None, image=None):
    """A message card: icon and heading, then the lines that aren't empty.

    label: a small line above the heading, with the icon, for when the heading is a song.
    """
    top = [f"-# {icon(name)} {label}", f"### {heading}"] if label else [f"### {icon(name)} {heading}"]
    text = '\n'.join([*top, *(line for line in lines if line)])
    embed = discord.Embed(description=text, color=LOOK[name][1])
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    if image:
        embed.set_image(url=image)
    return embed

def panel(embed, *rows):
    """A card as one of Discord's panels, which can hold buttons. A line of --- becomes a divider, a picture goes above the first."""
    text = '\n'.join([embed.description or '', *(f"\n**{field.name}**\n{field.value}" for field in embed.fields)])
    if len(text) > PANEL_TEXT:
        text = text[:PANEL_TEXT].rsplit('\n', 1)[0] + '\n...'
    first, *others = text.split('\n---\n')
    first = ui.TextDisplay(first)
    box = ui.Container(accent_colour=embed.colour)
    box.add_item(ui.Section(first, accessory=ui.Thumbnail(embed.thumbnail.url, description=COVER)) if embed.thumbnail.url else first)
    if embed.image.url:
        box.add_item(ui.MediaGallery(discord.MediaGalleryItem(embed.image.url, description=COVER)))
    for other in others:
        box.add_item(ui.Separator())
        box.add_item(ui.TextDisplay(other))
    for row in rows:
        box.add_item(ui.ActionRow(*row))
    view = ui.LayoutView(timeout=None)
    view.add_item(box)
    # Kept out of discord.py's memory: PlayerButtons answers for the buttons on every panel
    view.stop()
    return view

async def reply(interaction, embed, **kwargs):
    """Answer a command with a card. Voice control and the player card's buttons put it on their own card."""
    if getattr(interaction, 'by_voice', False) or getattr(interaction, 'by_button', False):
        await interaction.response.send_message(embed=embed, **kwargs)
    elif interaction.response.is_done():
        await interaction.followup.send(view=panel(embed), allowed_mentions=NO_MENTIONS, **kwargs)
    else:
        await interaction.response.send_message(view=panel(embed), allowed_mentions=NO_MENTIONS, **kwargs)

def progress_bar(position, duration):
    knob = min(int(position / duration * BAR_LENGTH), BAR_LENGTH - 1) if duration else 0
    names = ['bar_full' if i < knob else 'bar_empty' for i in range(BAR_LENGTH)]
    names[0], names[-1] = 'bar_start', 'bar_end'
    names[knob] = 'bar_knob'
    return ''.join(icon(name) for name in names)

async def load_icons(client):
    """Find the bot's icons on Discord, uploading the ones that aren't there yet."""
    try:
        existing = {emoji.name: emoji for emoji in await client.fetch_application_emojis()}
        added = 0
        for name in LOOK:
            image = picture(name).read_bytes()
            # Named after its content, so a redrawn icon is uploaded as a new one
            emoji_name = f'dj_{name}_{hashlib.sha256(image).hexdigest()[:6]}'
            emoji = existing.get(emoji_name)
            if emoji is None:
                emoji = await client.create_application_emoji(name=emoji_name, image=image)
                added += 1
            uploaded[name] = str(emoji)
        log.info(f"Icons ready, {added} uploaded")
    except Exception as e:
        log.warning(f"Could not load the icons, using plain emojis for the rest: {e!r}")
