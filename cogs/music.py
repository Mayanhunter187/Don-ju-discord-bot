import discord
from discord import app_commands, ui
from discord.ext import commands
import asyncio
import functools
import itertools
import contextlib
import difflib
import logging
import yt_dlp
import os
import json
import re
import random
import sys
import time
import uuid
import weakref
from collections import Counter
from types import SimpleNamespace
from typing import Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import metrics
import songstore
import youtube
from genres import find_genre, without_genre
from people import ASKED, FINISHED, LESS, MORE, RADIO_MIN, REPLAYED, SKIPPED, People, unknown_to
from phrases import MY_RADIO, new_volume, seek_target, skip_count, song_numbers
from pressed import WENT_WRONG, Menu, outside, tell
from playercard import PlayerButtons, player_rows
import played
import radiomenu
import tastecard
from radiomenu import radio_name
from radio import BATCH, FAMILIAR, FEWER, LONGEST, LOW, POOL_MAX, RETRY_SECONDS, VIBES, Radio, Taste, about, artist_of, plain, vibe_named
from stats import Stats
from style import MENU_SECONDS, NO_MENTIONS, card, decorate, err, escape, icon, meta, panel, progress_bar, reply, tidy

log = logging.getLogger(__name__)

# Songs always play from a file in the cache
ffmpeg_options = {
    'options': '-vn'
}

# Only used to work out file paths; the calls to YouTube run in youtube.py
ytdl = yt_dlp.YoutubeDL(youtube.ytdl_format_options)

# Each extraction can start a Node.js process (~200MB) to solve YouTube's JS
# challenges. Cap how many run at once so overlapping /play requests can't
# push the pod past its memory limit.
ytdl_slots = asyncio.Semaphore(2)

# An artist radio starts from this many of their songs, and skips clips shorter than this
ARTIST_SEEDS = 3
ARTISTS_SEEDS = 2  # for each, when there are several
ARTISTS_MAX = 3
RADIO_MIN_SECONDS = 60
# A playlist asked for by name: how many search results to try, and the fewest songs one needs
PLAYLIST_TRIES = 3
PLAYLIST_FOUND_MIN = 3
# A genre radio starts from this many hour-long mixes of it: what YouTube puts next
# to those stays in the genre, next to a hit it drifts off to other hits
SETS_MIN = 4  # long videos with a name in their title before it's a kind of set, not one of them
GENRE_SEEDS = 4
GENRE_MIX_SECONDS = 20 * 60
GENRE_SONGS_PER_CHANNEL = 2

# A yt-dlp call is given up on after this many seconds
YTDL_TIMEOUT = 180

# How long a standby spends fetching songs before a handover. Shorter than
# HANDOVER_TIMEOUT in leader.py, which also covers connecting to Discord.
PRELOAD_TIMEOUT = 10

# Keep the song cache under this size; least recently played songs go first
CACHE_MAX_BYTES = int(os.getenv('CACHE_MAX_BYTES', 4 * 1024**3))
CACHE_TEMP_SUFFIXES = ('.part', '.ytdl', '.temp')

# Anything longer than this is refused. Long enough for a DJ set; a radio plays only songs (LONGEST in radio.py)
MAX_SONG_SECONDS = 90 * 60
MAX_LENGTH = f"{MAX_SONG_SECONDS / 3600:g} hours"
# Streams that are live play straight from these sites, as there's no end to wait for
LIVE_SITES = ('Youtube', 'TwitchStream')
LIVE_OPTIONS = '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -rw_timeout 15000000'
LIVE_URL_SECONDS = 1800  # a stream's address is looked up again after this; YouTube's work for hours
LIVE_REJOIN = 30  # a stream that lasted this many seconds is joined again if it breaks off
LIVE_ASKED = re.compile(r"\b(?:live ?streams?|24/?7|live radio|live broadcasts?|live now)\b", re.IGNORECASE)
LIVE_TRIES = 3  # to look a broken stream up again
LIVE_WAIT = 3  # seconds between those
live_urls = {}  # video id -> (address of the sound, when it was looked up)
# Searches by voice that may mean a long video. Others get a song if there is one
LONG_ONES = re.compile(r"\b(?:sets?|mix(?:es|tape)?|live|boiler rooms?|broadcasts?|concerts?|festivals?|sessions?|full|albums?|hours?|podcasts?|essential)\b",
                       re.IGNORECASE)

# A playlist adds at most this many songs
PLAYLIST_MAX_SONGS = 100

# Fields of a song's info dict kept in the saved queue. The full dict is
# hundreds of KB, too big for the ConfigMap the queue is saved to.
STATE_SONG_KEYS = ('id', 'ext', 'title', 'webpage_url', 'duration', 'thumbnail',
                   'uploader', 'requested_by', 'by_voice', '_resume_position', 'group', 'group_name', 'channel', 'is_live')

SKIPPED_SHOWN = 3
EARLY_SECONDS = 30  # a song skipped before this isn't liked
RADIO_TRIES = 3  # to find more songs for a radio
VIBE_LISTS = 3  # playlists a vibe's songs come from
RADIO_WAIT = 15  # seconds between those
RADIO_FAILURES = 5  # songs in a row that wouldn't play before a radio gives up
STATE_MAX = 800_000  # a ConfigMap holds 1 MB
THIS_ONE = re.compile(r"(?:this|that|it|them|him|her)(?:\W+(?:song|one|track|artist|band|singer|guy|music|stuff))?", re.IGNORECASE)
THIS_ARTIST = re.compile(r"them|him|her|(?:this|that)\W+(?:artist|band|singer|guy)", re.IGNORECASE)
LIKE_THIS = re.compile(r"^(?:(?:songs?|tracks?|music|stuff)\W+)?like\W+(?=(?:this|that|it)\b)", re.IGNORECASE)  # "less songs like this"
SINK_QUIET = 3  # seconds without new messages before the player card moves below them
SINK_LATEST = 10  # but it doesn't wait longer than this
ALONE_SECONDS = 300  # leave voice after this long with nobody there
QUIET_SECONDS = 1800  # and after this long with people there, but nothing playing
IDLE_CHECK_SECONDS = 15
TICK_TRIES = 5  # failures in a row before the progress bar stands still
HISTORY_SONGS = 20  # how far /back goes
CARD_SHOWN = 5  # waiting songs on the player card, so its buttons stay on a phone's screen
CARD_TITLE = 38  # letters of their names, one line on a phone
UP_NEXT_SHOWN = 15  # lines on the queue card
TITLE_SHOWN = 55  # letters of a song's name in a list
AFTER_STREAM = ", when you skip the stream or it ends"
GROUP_SHOWN = 10  # songs of one radio or playlist, when the player card shows the queue
QUEUE_TEXT = 3600  # a card holds 3900 characters, and a heading and footer go with this
NOTE_SECONDS = 60  # how long the player card says what someone just did
NORMAL_VOLUME = .5  # what people see as 100%
# Set by the bot when a song is queued, so a lookup must not overwrite them
QUEUE_KEYS = ('requested_by', 'by_voice', '_resume_position', 'group', 'group_name')

FLAVOR_TEXTS = {
    "download": [
        "**Intercepting transmission...** Downloading `{query}`",
        "**Acquiring signal...** Fetching `{query}`",
        "**Decoding matrix...** Downloading `{query}`",
        "**Charging capacitors...** Getting `{query}` ready",
    ],
    "cache": [
        "**Dusting off the vinyl...** Found `{query}` in the cache",
        "**Loading from memory banks...** `{query}` is ready",
        "**Rewinding tape...** `{query}` was already here",
        "**Unboxing archives...** `{query}` is cached",
    ],
}

def flavor(kind, title):
    return f"{icon('loading')} {random.choice(FLAVOR_TEXTS[kind]).format(query=title)}"

def trim_song(song):
    return {k: song[k] for k in STATE_SONG_KEYS if k in song}

def cached_first(results):
    """Search results with cached songs first, each group in YouTube's order (best match first)."""
    return sorted(results, key=lambda song: not song['is_cached'])

def fmt_duration(seconds):
    """m:ss or h:mm:ss, or ? when the length is unknown (live streams have none)."""
    if seconds is None:
        return "?"
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{seconds:02d}" if minutes >= 60 else f"{minutes}:{seconds:02d}"

def fmt_count(number):
    """950, 29.2K, 3.8M"""
    for unit in ('', 'K', 'M'):
        if number < (1000 if not unit else 999.95):
            return f"{number:.1f}".removesuffix('.0') + unit
        number /= 1000
    return f"{number:.1f}".removesuffix('.0') + 'B'

def fmt_size(size):
    return f"{size / 1024**3:.2f} GB" if size >= 1024**3 else f"{size / 1024**2:.1f} MB"

def shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 3] + "..."

# What yt-dlp says, and what to tell people
REASONS = (
    (r"confirm your age|age.restricted|inappropriate for some", "YouTube only plays that one to people who are signed in and old enough."),
    (r"members.only|join this channel", "That one is only for the channel's members."),
    (r"private video", "That video is private."),
    (r"not a bot|too many requests|\b429\b", "YouTube is turning me away right now. Try again in a while."),
    (r"in your country|geo.?restrict", "That one can't be played from where I am."),
    (r"unavailable|not available|removed|terminated", "That video isn't available anymore."),
    (r"took too long|timed out", "YouTube took too long to answer. Try again in a moment."),
)

def explain(error):
    """Why a song didn't work, in plain words. The log has the rest."""
    return next((reason for pattern, reason in REASONS if re.search(pattern, str(error), re.IGNORECASE)), "Try again, or pick another song.")

def link(title, url):
    return f"[{escape(title)}]({url})" if url else escape(title)

def song_name(song, limit=80):
    """A song in a list: its title, and who it's by if the title doesn't say."""
    title, artist = tidy(song.get('title')), artist_of(song)
    if artist and not re.search(r"\s[-–—|]\s|\bby\b", title) and plain(artist) not in plain(title):
        title = f"{title} - {artist}"
    return shorten(title, limit)

def song_heading(song, limit=100):
    """A song's title above a line that says who it's by, so without the artist in front."""
    title = tidy(song.get('title'))
    front, dash, rest = re.match(r"(.+?)(\s+[-–—]\s+)(.+)|(.*)", title, re.DOTALL).group(1, 2, 3)
    if dash and front and plain(front) in {plain(name) for name in artist_names_of(song)}:
        title = re.sub(r'^["“](.+)["”]$', r'\1', rest)
    return shorten(title, limit)

def check_length(song):
    """Refuse songs longer than MAX_SONG_SECONDS, and streams that haven't started or are from elsewhere."""
    if song.get('live_status') == 'is_upcoming':
        raise ValueError(err("**That hasn't started yet.** Try again when it's live."))
    if song.get('is_live'):
        if song.get('extractor_key', LIVE_SITES[0]) not in LIVE_SITES:
            raise ValueError(err("I can only play live streams from YouTube and Twitch."))
        return
    duration = song.get('duration')
    if duration and duration > MAX_SONG_SECONDS:
        raise ValueError(err(f"**That song is too long.** It's {fmt_duration(duration)}, and the limit is "
                             f"{MAX_LENGTH}."))

def length_of(song):
    return "LIVE" if song.get('is_live') else fmt_duration(song.get('duration'))

def live_sound(info):
    """The address of a stream's sound: on its own, or else with the smallest picture."""
    formats = [info, *(info.get('formats') or [])]
    sound = [f for f in formats if str(f.get('url')).startswith('https://') and f.get('acodec') != 'none']
    if not sound:
        raise ValueError(err("I couldn't get the sound of that stream."))
    return min(sound, key=lambda f: (f.get('vcodec') not in (None, 'none'), f.get('height') or 0))['url']

def keep_live_url(info):
    now = time.monotonic()
    for video_id in [video_id for video_id, (_, at) in live_urls.items() if now - at > LIVE_URL_SECONDS]:
        del live_urls[video_id]
    live_urls[info['id']] = live_sound(info), now

def is_playlist_url(url):
    """True for a link to a YouTube playlist itself, not to a song inside one."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
    except ValueError:
        return False
    return ((host == 'youtube.com' or host.endswith('.youtube.com'))
            and parts.path.rstrip('/') == '/playlist' and bool(parse_qs(parts.query).get('list')))

def youtube_video_id(url):
    """The video id in a YouTube link, or None."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
    except ValueError:
        return None
    path = parts.path.strip('/').split('/')
    video_id = None
    if host == 'youtu.be':
        video_id = path[0]
    elif host == 'youtube.com' or host.endswith('.youtube.com'):
        if path[0] == 'watch':
            video_id = parse_qs(parts.query).get('v', [None])[0]
        elif path[0] in ('shorts', 'embed', 'live') and len(path) > 1:
            video_id = path[1]
    return video_id if video_id and re.fullmatch(r'[0-9A-Za-z_-]{11}', video_id) else None

def playlist_songs(entries, limit=POOL_MAX, longest=LONGEST):
    """The playable songs of a playlist, up to the limit, and how many were passed over.

    Private and deleted videos and live streams have no length. The songs hold
    only what the playlist page shows; Music.resolve looks up the rest.
    """
    songs = []
    skipped = 0
    for entry in entries:
        if len(songs) == limit:
            break
        duration = entry.get('duration')
        if not entry.get('id') or not duration or duration > longest:
            skipped += 1
            continue
        songs.append({
            'id': entry['id'],
            'title': entry.get('title') or 'Unknown Title',
            'webpage_url': f"https://www.youtube.com/watch?v={entry['id']}",
            'duration': duration,
            'channel': entry.get('channel') or entry.get('uploader'),
        })
    return songs, skipped

def by_artist(entry, artist):
    return plain((entry.get('channel') or '').removesuffix(' - Topic')) == plain(artist)

def find_artist(search, entries):
    """The artist a search names, going by whose channel the results are on, or None if it names a song."""
    channels = Counter((entry.get('channel') or '').removesuffix(' - Topic') for entry in entries)
    channel, results = channels.most_common(1)[0] if channels else ('', 0)
    # Close is enough: voice control writes names as they sound
    alike = difflib.SequenceMatcher(None, plain(search), plain(channel)).ratio()
    return channel if results >= 2 and alike >= 0.85 else None

def radio_topic(search):
    """What a radio is asked for, without the words that only say it's a radio."""
    return re.sub(r"(?:\W+(?:radio|playlists?|songs|music|mix|station|please))+\W*$", '', search, flags=re.IGNORECASE) or search

def like_whom(search):
    """"chill reggae like Stick Figure" is about Stick Figure. "Smells Like Teen Spirit" is a song."""
    match = re.fullmatch(r"(.+?)\W+(?:like|similar to)\W+(.+)", search, re.IGNORECASE)
    if match and (without_genre(match[1]) != match[1] or find_genre(match[1]) or re.search(r"(?:songs|music|stuff|something)$", match[1], re.IGNORECASE)):
        return match[2]
    return search

def artist_names(search):
    """The artists in "Slightly Stoopid and Stick Figure reggae"."""
    if find_genre(search):  # Drum and bass
        return [search]
    names = re.split(r"\s*(?:,|&|\+|\band\b|\bwith\b|\bplus\b)\s*", without_genre(search), flags=re.IGNORECASE)
    return [name for name in dict.fromkeys(map(str.strip, names)) if name][:ARTISTS_MAX]

def playable(entry):
    """Long enough to be a song, and short enough for a radio."""
    return bool(entry.get('id')) and RADIO_MIN_SECONDS <= (entry.get('duration') or 0) <= LONGEST

def sets_named(search, entries):
    """The long videos that a search like "boiler room" is the name of, if there are several. Empty for one song or set."""
    sets = [entry for entry in entries if (entry.get('duration') or 0) > LONGEST and plain(search) and plain(search) in plain(entry.get('title'))]
    return sets if len(sets) >= SETS_MIN else []

def take_turns(rows):
    """The first of each row, then the second of each, and so on, without repeats."""
    entries = {}
    for entry in (entry for turn in itertools.zip_longest(*rows) for entry in turn if entry):
        entries.setdefault(entry.get('id'), entry)
    return list(entries.values())

def artist_mix(artist, found, mixes):
    """An artist's songs and similar ones, taking turns, without repeats."""
    own, similar, seen = [], [], set()
    # One from each mix in turn, so no single song decides the rest
    for entry in [*found, *(entry for row in itertools.zip_longest(*mixes) for entry in row if entry)]:
        title = plain(re.sub(r'[(\[].*?[)\]]', '', entry.get('title') or '')).replace(plain(artist), '') or entry.get('id')
        if not RADIO_MIN_SECONDS <= (entry.get('duration') or 0) <= LONGEST or title in seen or entry['id'] in seen:
            continue
        seen.update((title, entry['id']))
        (own if by_artist(entry, artist) else similar).append(entry)
    turns = [entry for pair in itertools.zip_longest(own, similar) for entry in pair if entry]
    return turns

def genre_mix(mixes):
    """What the mixes of a genre's songs share first, then the rest at random, few by the same artist."""
    # A mix with other artists than the rest isn't really of the genre; leave it out
    artists = [{entry.get('channel') for entry in mix} for mix in mixes]
    alike = [sum(len(mine & other) for other in artists if other is not mine) for mine in artists]
    mixes = [mix for mix, score in zip(mixes, alike, strict=True) if score * 2 >= max(alike)]
    entries = {entry['id']: entry for mix in mixes for entry in mix if entry.get('id')}
    shared = Counter(entry_id for mix in mixes for entry_id in {entry.get('id') for entry in mix})
    order = sorted(entries.values(), key=lambda entry: (-shared[entry['id']], random.random()))
    songs, channels = [], Counter()
    for entry in order:
        channel = (entry.get('channel') or entry['id']).removesuffix(' - Topic')
        if RADIO_MIN_SECONDS <= (entry.get('duration') or 0) <= LONGEST and channels[channel] < GENRE_SONGS_PER_CHANNEL:
            channels[channel] += 1
            songs.append(entry)
    # The best ones first, but not in the same order each time
    best = songs[:BATCH * 5]
    random.shuffle(best)
    return best + songs[BATCH * 5:]

def brief(interaction):
    """For small notices: the player card shows it too, so they go away. Voice control does that itself."""
    return {} if getattr(interaction, 'by_voice', False) or getattr(interaction, 'by_button', False) else {'delete_after': NOTE_SECONDS}

def who(interaction, button, did):
    """A heading that starts with who did it: "Kaiser skipped 2 songs". button: for a press, where the player card adds the name."""
    return button if getattr(interaction, 'by_button', False) else f"{escape(shorten(interaction.user.display_name, 32))} {did}"

def ended_by(interaction, did="Skipped"):
    return f"{did} by **{escape(shorten(interaction.user.display_name, 32))}**"

def left(player):
    size = player.queue.qsize()
    return f"{size} left in the queue" if size else "The queue is empty now"

def song_links(songs):
    """The first few of these songs as lines on a card."""
    lines = [f"**{link(song_name(song), song.get('webpage_url'))}**" for song in songs[:SKIPPED_SHOWN]]
    return lines + ([f"-# and {len(songs) - SKIPPED_SHOWN} more"] if len(songs) > SKIPPED_SHOWN else [])

async def announce(interaction, embed):
    """Tell the channel what was queued. Voice control adds it to the card with what was said."""
    if getattr(interaction, 'by_voice', False):
        await interaction.send(embed=embed)
    elif getattr(interaction, 'by_button', False):
        await interaction.response.send_message(embed=embed)
    else:
        await interaction.channel.send(view=panel(embed), allowed_mentions=NO_MENTIONS)

def radio_line(radio):
    """Which radio is on, and its mood."""
    vibe = VIBES.get(radio.recipe.get('vibe'))
    name = radio_name(radio)
    return (f"{icon('radio')} **Radio:** {'songs like ' if 'song' in radio.recipe else ''}{escape(name)}"
            + (f"  •  {vibe[2]} {vibe[0]}" if vibe else ''))

def queue_items(songs):
    """The queue as people see it: a list of lists of songs.

    Songs added together by a playlist or radio make one item, a single song
    is an item by itself.
    """
    items = []
    for song in songs:
        if items and song.get('group') and items[-1][0].get('group') == song['group']:
            items[-1].append(song)
        else:
            items.append([song])
    return items

def item_key(item):
    """Names a queue item, so it's still the right one if the queue has moved on."""
    song = item[0]
    return f"group:{song['group']}" if song.get('group') else f"song:{song.get('id')}"

def item_title(item):
    song = item[0]
    if not song.get('group'):
        return song_name(song, 100)
    return f"{song.get('group_name') or 'Playlist'} ({len(item)} song{'s' if len(item) != 1 else ''})"

def find_songs(songs, choice):
    """The waiting songs someone means: a key from the list /remove shows, or numbers as on the cards. Empty if there are none."""
    if choice.startswith('group:'):
        return next((item for item in queue_items(songs) if item_key(item) == choice), [])
    if choice.startswith('song:'):
        return next(([song] for song in songs if f"song:{song.get('id')}" == choice), [])
    wanted = {i for first, last in song_numbers(choice) or [] for i in range(max(first, 1), min(last, len(songs)) + 1)}
    return [song for i, song in enumerate(songs, 1) if i in wanted]

def queue_choices(songs):
    """(title, key) of everything someone can pick from the queue: whole playlists and radios, then each song with its number."""
    return [(item_title(item), item_key(item)) for item in queue_items(songs) if item[0].get('group')] + [
        (f"{i}. {song_name(song, 90)}", f"song:{song.get('id')}") for i, song in enumerate(songs, 1)]

def cache_stats():
    """Return (total bytes, number of songs) in the cache."""
    total = songs = 0
    if os.path.isdir('songs'):
        for entry in os.scandir('songs'):
            if entry.is_file():
                total += entry.stat().st_size
                if not entry.name.endswith(('.json',) + CACHE_TEMP_SUFFIXES):
                    songs += 1
    return total, songs

def cached_audio():
    """(video id, file name, size) of each song file in the cache."""
    if not os.path.isdir('songs'):
        return []
    return [(entry.name.rsplit('.', 1)[0], entry.name, entry.stat().st_size)
            for entry in os.scandir('songs')
            if entry.is_file() and not entry.name.endswith(('.json',) + CACHE_TEMP_SUFFIXES)]

def info_file(video_id):
    return os.path.join('songs', f'{video_id}.info.json')

def read_info(video_id):
    """A cached song's info.json, or None if it's missing or unreadable."""
    try:
        path = os.path.abspath(info_file(video_id))
        return _read_info(path, os.stat(path).st_mtime_ns)
    except (OSError, ValueError):
        return None

@functools.lru_cache(maxsize=4)  # the player card needs it every second
def _read_info(path, changed):
    with open(path) as f:
        return json.load(f)

def song_facts(song):
    """What YouTube says about a song. A queue restored after a restart doesn't keep it, the song's info.json does."""
    return song if song.get('view_count') is not None else read_info(song.get('id')) or song

def artist_names_of(song):
    facts = song_facts(song)
    names = (facts.get('artists') or [])[:3] or [facts.get('artist') or facts.get('channel') or facts.get('uploader')]
    return [name.removesuffix(' - Topic').removesuffix('VEVO') for name in names if name]

def artist_line(song):
    """Artist and album, or the channel it's on."""
    facts = song_facts(song)
    artist = ', '.join(artist_names_of(song))
    if not artist:
        return None
    line = discord.utils.escape_markdown(shorten(artist, 100))
    if facts.get('album'):
        line += f"  •  *{discord.utils.escape_markdown(shorten(facts['album'], 100))}*"
    return line

def queued_by(song):
    """Who asked for a song, and whether they said it or typed it."""
    if not song.get('requested_by'):
        return None
    name = discord.utils.escape_markdown(song['requested_by'])
    return f"{icon('mic')} Queued by **{name}** with their voice" if song.get('by_voice') is True else f"Queued by **{name}**"

def song_stats(song, plays):
    """Views, likes and so on as one small line. What YouTube doesn't say is left out."""
    facts = song_facts(song)
    parts = [f"{fmt_count(facts[key])} {name}" for name, key in (
        ('views', 'view_count'), ('likes', 'like_count'))
        if facts.get(key) is not None]
    year = str(facts.get('release_year') or facts.get('upload_date') or '')[:4]
    return meta(*parts, year, plays and f"played {plays} time{'s' if plays != 1 else ''}")

async def _run_youtube(call, *args):
    """Run one of youtube.py's calls in its own process.

    yt-dlp is CPU-heavy Python. In a thread it holds up the thread that sends
    the audio, which then sends frames late and the song stutters.
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable, youtube.__file__, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    try:
        async with asyncio.timeout(YTDL_TIMEOUT):
            out, _ = await proc.communicate(json.dumps([call, *args]).encode())
    except TimeoutError:
        raise RuntimeError("YouTube took too long to answer") from None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    try:
        reply = json.loads(out)
    except ValueError:
        raise RuntimeError(f"yt-dlp stopped unexpectedly (exit code {proc.returncode})") from None
    if 'error' in reply:
        raise RuntimeError(reply['error'])
    return reply['result']

async def _in_slot(kind, call, *args):
    """Run a yt-dlp call, at most ytdl_slots at a time."""
    async with ytdl_slots:
        start = time.monotonic()
        try:
            result = await _run_youtube(call, *args)
        except Exception:
            metrics.YTDL_CALLS.labels(kind, 'error').inc()
            raise
        finally:
            metrics.YTDL_SECONDS.labels(kind).observe(time.monotonic() - start)
        metrics.YTDL_CALLS.labels(kind, 'ok').inc()
        return result

async def extract_info(url, **kwargs):
    if kwargs.get('process') is False:
        kind = 'search'
    elif kwargs.get('download', True):
        kind = 'extract_download'
    else:
        kind = 'extract'
    return await _in_slot(kind, 'extract', url, kwargs)

async def playlist_info(url):
    """List a playlist's songs without looking each one up."""
    return await _in_slot('playlist', 'playlist', url)

async def find_playlists(search):
    """Links to the playlists YouTube finds for a name, best first."""
    # sp: YouTube's own filter for playlists
    data = await playlist_info('https://www.youtube.com/results?' + urlencode({'search_query': search, 'sp': 'EgIQAw=='}))
    return [entry['url'] for entry in data['entries'] if is_playlist_url(entry.get('url') or '')]

async def song_mix(video_id):
    """The Mix YouTube makes for a song."""
    # RD + a video id is the Mix that starts from that video
    url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
    try:
        return await playlist_info(url)
    except Exception as e:
        # Now and then YouTube sends nothing; it works the second time
        log.info(f"Trying a mix again: {e}")
        return await playlist_info(url)

async def song_info(url):
    """Look a song up without downloading it."""
    data = await extract_info(url, download=False)
    if 'entries' in data:
        # A playlist or search: take the first item
        data = data['entries'][0]
    if data.get('is_live'):
        data['title'] = re.sub(r"\s+\d{4}-\d\d-\d\d \d\d:\d\d$", '', data.get('title') or '')  # yt-dlp adds the time
    return data

async def download(info):
    """Download a song into the cache.

    Reuses the stream URLs resolved when the song was queued, which skips a
    second page fetch and JS challenge. They expire after a few hours, and a
    queue restored after a restart doesn't keep them, so fall back to a fresh
    extraction when they can't be used.
    """
    if info.get('formats'):
        try:
            await _in_slot('download', 'download', info)
            return
        except Exception as e:
            log.info("Download from queued info failed (%s), extracting again", e)
    await extract_info(info['webpage_url'], download=True)

class YTDLSource(discord.PCMVolumeTransformer):
    def __init__(self, source, *, data, volume=0.5, is_cached=False, origin=None):
        super().__init__(source, volume)
        self.data = data
        self.title = data.get('title')
        self.thumbnail = data.get('thumbnail')
        self.duration = data.get('duration')
        self.requested_by = data.get('requested_by')
        self.is_cached = is_cached
        # cache | store | download: where the audio file came from
        self.origin = origin or ('cache' if is_cached else 'download')
        self.webpage_url = data.get('webpage_url')

    @classmethod
    def create_from_data(cls, data, is_cached=False, seek_offset=0, origin=None):
        """An audio source for a song in the cache, starting seek_offset seconds in."""
        check_length(data)
        options = dict(ffmpeg_options)
        if data.get('is_live'):
            where, options['before_options'] = data['_sound'], LIVE_OPTIONS
            options['options'] += ' -loglevel fatal'  # it logs each reconnection, with the whole address
        else:
            where = ytdl.prepare_filename(data)
            if seek_offset > 0:
                options['before_options'] = f"-ss {seek_offset:.1f}"
        return cls(discord.FFmpegPCMAudio(where, **options),
                   data=data, is_cached=is_cached, origin=origin)

class Unwanted(Exception):
    """Someone skipped or stopped a song before it played."""

class MusicPlayer:
    """Plays a guild's queue, and keeps its player card: one message that always shows what's on."""

    def __init__(self, bot, guild, channel):
        self.bot = bot
        self.guild = guild
        self.channel = channel
        self.queue = asyncio.Queue()  # info dicts of the songs waiting
        self.next = asyncio.Event()

        self.volume = NORMAL_VOLUME
        self.repeat = 'off'  # off | song | queue
        self.current = None
        self.loading = None  # the song being fetched, before it plays
        self.fetching = None  # the task that does it
        self.playback_start_time = None  # Track when playback started
        self.paused_at = None
        self.start_paused = False  # it was paused before a restart
        self.seek_position = 0  # Where the next song starts, in seconds
        self.cut = False  # the song was ended on purpose, so it isn't repeated
        self.remember = True  # put the song in the history when it ends
        self.history = []  # songs that were played, for /back
        self.note_timer = None
        self.card_about = None  # what the card shows; something else gets a new card
        self.radio = None  # keeps the queue going (radio.py)
        self.failures = 0  # songs in a row that wouldn't play
        self.dropped_radio = None  # the one that ended with what's in dropped
        self.dropped = []  # what the last skip, stop, clear or remove took out, for /undo
        self.active_at = time.monotonic()  # when it was last playing to someone
        self.tick_task = None  # Moves the card's progress bar every second
        self.save_task = None  # Saves state every 10s while a song plays

        self.card = None  # the player card's message
        self.log = None  # the message with the songs that were played
        self.logged = []  # the songs on it
        self.to_log = []  # goes on it with the next player card
        self.ended_by = None  # who cut the song short
        self.card_lock = asyncio.Lock()
        self.newest = 0  # id of the last message in the card's channel
        self.sink_task = None
        self.refresh_task = None
        self.note = None  # (what someone just did, when)
        self.show_queue = False  # the card shows the whole queue, until the next song

        self.task = self.bot.loop.create_task(self.player_loop())

    @property
    def paused(self):
        return self.paused_at is not None

    @property
    def music(self):
        return self.bot.get_cog("Music")

    disliked = None  # (user id, song, points) of the last song someone didn't like, for /undo
    there = ()  # who was there when the song started
    rejoining = False  # looking up a stream that broke off

    def position(self):
        """How far into the song it is, in seconds."""
        if not self.playback_start_time:
            return 0
        return max((self.paused_at or time.time()) - self.playback_start_time, 0)

    def pause(self):
        self.guild.voice_client.pause()
        self.paused_at = time.time()

    def resume(self):
        self.playback_start_time += time.time() - self.paused_at
        self.paused_at = None
        self.guild.voice_client.resume()

    def set_volume(self, percent):
        self.volume = percent / 100 * NORMAL_VOLUME
        if self.current:
            self.current.volume = self.volume

    def put_front(self, songs):
        """Queue songs before the ones waiting."""
        if self.rejoining:
            self.stop_loading()  # they'd rather have these than the stream
        waiting = list(self.queue._queue)
        self.queue._queue.clear()
        for song in [*songs, *waiting]:
            self.queue.put_nowait(song)

    def add(self, songs):
        """Queue songs people asked for: after the others, before what the radio picked."""
        waiting = list(self.queue._queue)
        at = len(waiting)
        while at and self.radio and waiting[at - 1].get('group') == self.radio.group:
            at -= 1
        self.queue._queue.clear()
        for song in [*waiting[:at], *songs, *waiting[at:]]:
            self.queue.put_nowait(song)
        return at + len(songs)

    def from_radio(self):
        """The radio's songs that are waiting."""
        return [song for song in self.queue._queue if self.radio and song.get('group') == self.radio.group]

    async def failed(self):
        """A song wouldn't play. A radio would find more to fail with forever."""
        self.failures += 1
        if self.radio and self.failures >= RADIO_FAILURES:
            self.drop_radio_songs()
            self.end_radio()
            with contextlib.suppress(discord.HTTPException):
                await self.channel.send(err("I stopped the radio: its songs won't play right now. Try again later."))

    def drop_radio_songs(self):
        self.music.drop(self, self.from_radio())

    def end_radio(self, group=None):
        """No more songs from the radio. group: only if it's this one."""
        self.dropped_radio = None
        if self.radio and group in (None, self.radio.group):
            self.radio, self.dropped_radio = None, self.radio

    def end_song(self, *, remember=True, by=None):
        """End the playing song for good, so the next one starts. by: who wanted that, for the log."""
        self.cut = True
        self.ended_by = by
        self.remember = remember
        self.guild.voice_client.stop()

    def stop_loading(self):
        """Give up on the song that's being fetched, so the next one gets its turn at once."""
        self.loading = None
        if self.fetching:
            self.fetching.cancel()

    def make_way(self):
        """For a song that should play now: end the one that's on. Returns the one that was still loading, to play after it."""
        if self.current:
            self.end_song()
        elif self.loading and not self.rejoining:
            song = self.loading
            self.stop_loading()
            return [song]
        return []

    async def unless_stopped(self, work):
        """Wait for a download or lookup, or raise Unwanted as soon as stop_loading is called."""
        self.fetching = task = asyncio.ensure_future(work)
        try:
            return await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # the player itself is ending
            raise Unwanted from None
        finally:
            self.fetching = None

    async def player_loop(self):
        await self.bot.wait_until_ready()

        while not self.bot.is_closed():
            self.next.clear()
            # The music cog ends this when it leaves (leave_when_idle)
            song = await self.queue.get()
            self.loading = song
            self.show_queue = False

            # Only a song picked up after a restart, or moved through, starts partway in
            start_at, self.seek_position = self.seek_position, 0
            try:
                # Local cache, then the shared song store, then YouTube
                was_live = song.get('is_live')
                origin = await self.unless_stopped(self.music.fetch_song(song))
                if was_live and not song.get('is_live'):
                    start_at = 0  # that was how long people listened, not a place in the recording
                while not self.guild.voice_client:
                    await asyncio.sleep(1)  # disconnected; the music cog gives up after a while
                if self.loading is not song:
                    continue  # stopped meanwhile
                source = YTDLSource.create_from_data(song, is_cached=origin != 'download',
                                                     seek_offset=start_at, origin=origin)
            except Exception as e:
                if self.loading is not song:
                    continue  # nobody wants it anymore
                self.loading = None
                if isinstance(e, ValueError):
                    message = f"{e}"
                else:
                    log.warning(f"Error converting data: {e}")
                    message = err(f"Couldn't play **{escape(song_name(song))}**. {explain(e)}")
                with contextlib.suppress(discord.HTTPException):
                    await self.channel.send(message)
                await self.failed()
                self.refresh()
                self.music.keep_radio_going(self)
                continue

            self.current = source
            self.loading = None
            source.volume = self.volume
            self.cut, self.remember, self.ended_by = False, True, None

            try:
                def after_callback(error):
                    if error:
                        log.debug(f"Player error: {error}")
                    self.bot.loop.call_soon_threadsafe(self.next.set)

                self.playback_start_time = time.time() - start_at
                self.paused_at = None
                self.guild.voice_client.play(source, after=after_callback)
                if self.start_paused:
                    self.pause()
                self.start_paused = False
                metrics.SONGS_PLAYED.labels(source.origin).inc()
                if not song.pop('_again', False) and not start_at:  # not one picked up partway
                    self.music.stats.song_started(song.get('id'))
                    self.music.taste(self.guild.id).count(song)
                self.failures = 0
                self.there = self.music.here(self.guild)
                if self.radio:
                    self.radio.hear([song])

                # Partway in, it's still the song the card shows
                await self.show_card(repost=not start_at)

                # Save the queue and position every 10 seconds
                async def periodic_save(source=source):
                    while True:
                        await asyncio.sleep(10)
                        if self.current is not source:
                            break
                        self.music.save_state()

                # A skip within 10s would otherwise leave the old loop running too
                if self.save_task:
                    self.save_task.cancel()
                self.save_task = self.bot.loop.create_task(periodic_save())
                if self.tick_task:
                    self.tick_task.cancel()
                self.tick_task = self.bot.loop.create_task(self.tick(source))

                # Get the next song ready while this one plays
                self.music.prefetch_next(self)
                self.music.keep_radio_going(self)
            except Exception as e:
                log.warning(f"Error starting playback: {e}")
                with contextlib.suppress(discord.HTTPException):
                    await self.channel.send(err(f"Couldn't start **{escape(song_name(song))}**. {explain(e)}"))
                await self.failed()
                if not (self.guild.voice_client and self.guild.voice_client.is_playing()):
                    self.cut = True  # or repeating it would go on forever
                    self.next.set()  # Ensure we don't get stuck

            await self.next.wait()
            try:
                self.music.heard(self, song, self.position())
            except Exception as e:
                log.warning(f"Could not learn from a song: {e!r}")
            lasted = self.position()
            # Make sure the FFmpeg process is cleaned up
            try:
                source.cleanup()
            except Exception as e:
                log.debug(f"Error cleaning up source: {e}")
            self.current = None
            self.paused_at = None
            broke_off = song.get('is_live') and not self.cut
            if broke_off and await self.join_again(song, lasted):
                continue
            if self.radio and not self.cut and song.get('group') == self.radio.group:
                self.radio.played(song)
            # A stream that's over isn't repeated: that would be the recording, or nothing at all
            if self.repeat == 'song' and not self.cut and not broke_off:
                self.put_front([song])
            else:
                if self.repeat == 'queue' and not self.cut and not broke_off:
                    self.queue.put_nowait(song)
                if self.remember:
                    self.history = [*self.history, song][-HISTORY_SONGS:]
                    self.add_to_log(song, lasted)
            self.music.save_state()
            if self.queue.empty():
                self.refresh()  # shows that nothing is playing

    async def join_again(self, song, lasted):
        """A stream broke off. Queue it again if it's still live, and say whether it was."""
        live_urls.pop(song['id'], None)  # its address may be why
        if lasted < LIVE_REJOIN:
            self.say(f"{icon('error')} The stream broke off")
            return False
        self.loading, self.rejoining = song, True
        data = {}
        for attempt in range(LIVE_TRIES):
            if attempt:
                await asyncio.sleep(LIVE_WAIT)
            if self.loading is not song:
                break
            try:
                data = await self.unless_stopped(song_info(song['webpage_url']))
                break
            except Unwanted:
                break
            except Exception as e:
                log.info(f"Could not look a stream up again: {e!r}")
        wanted = self.loading is song  # else someone skipped or stopped it meanwhile
        self.loading, self.rejoining = None, False
        if not wanted:
            return False
        if not data.get('is_live'):
            self.say(f"{icon('stop')} The stream ended")
            return False
        keep_live_url(data)
        song['_again'] = True
        self.put_front([song])
        return True

    def say(self, note):
        """Show what someone just did on the player card."""
        self.note = (note, time.monotonic())
        self.refresh()
        if self.note_timer:
            self.note_timer.cancel()
        self.note_timer = asyncio.get_running_loop().call_later(NOTE_SECONDS + 1, self.refresh)  # takes it off again

    def refresh(self):
        """Update the player card shortly, once for several changes in a row."""
        async def update():
            await asyncio.sleep(0.5)
            self.refresh_task = None
            await self.show_card()

        if self.refresh_task is None:
            self.refresh_task = self.bot.loop.create_task(update())

    def message_below(self, message_id):
        """Something was posted in the card's channel. Move the card below it once it's quiet."""
        async def sink():
            started = time.monotonic()
            seen = None
            while seen != self.newest and time.monotonic() - started < SINK_LATEST:
                seen = self.newest
                await asyncio.sleep(SINK_QUIET)
            self.sink_task = None
            # A new song may have brought a new card meanwhile
            if self.card and self.newest > self.card.id and (self.current or self.loading):
                await self.show_card(repost=True)

        self.newest = max(self.newest, message_id)
        if self.sink_task is None and (self.current or self.loading):
            self.sink_task = self.bot.loop.create_task(sink())

    async def show_card(self, repost=False):
        """Show how things are now. A new song, or none, gets a new card in place of the old one.

        repost: a new card even for the same song.
        """
        async with self.card_lock:
            embed, rows = self.music.player_card(self)
            view = panel(embed, *rows)
            old = self.card
            song = self.current.data if self.current else self.loading
            about = (bool(self.current), song.get('id') if song else None)
            # Not known yet for a card from before a restart, which shows the same song
            same = self.card_about in (None, about)
            self.card_about = about
            try:
                if old and same and not repost:
                    try:
                        await old.edit(view=view, allowed_mentions=NO_MENTIONS)
                        return
                    except discord.HTTPException as e:
                        # Gone, or from before the cards were panels: those can't be changed into one
                        if e.status not in (400, 404):
                            raise
                await self.write_log()
                self.card = await self.channel.send(view=view, allowed_mentions=NO_MENTIONS)
            except discord.HTTPException as e:
                log.warning(f"Could not show the player card: {e}")
                return
            if old:
                with contextlib.suppress(discord.HTTPException):
                    await old.delete()
        self.music.save_state()

    def add_to_log(self, song, lasted):
        lines = f"**{link(song_heading(song, 60), song.get('webpage_url'))}**", artist_line(song)
        item = played.entry(song, song_name(song), lines, queued_by({**song, 'by_voice': False}),
                            self.cut and f"{self.ended_by or 'Stopped'} at {fmt_duration(lasted)}")
        self.to_log = [*self.to_log, item][-played.LOG_SONGS:]

    async def write_log(self):
        """Put the songs that ended in the chat. The player card goes below it."""
        if not self.to_log:
            return
        # On the same message as the ones before, unless it's full or people have chatted since
        last = {message.id for message in (self.log, self.card) if message}
        old = self.log if len(self.logged) + len(self.to_log) <= played.LOG_SONGS and self.channel.last_message_id in last else None
        songs = [*(self.logged if old else []), *self.to_log]
        try:
            # A new one instead of an edit, which would say "(edited)"
            self.log = await self.channel.send(view=played.log_panel(songs), allowed_mentions=NO_MENTIONS)
        except discord.HTTPException as e:
            log.warning(f"Could not write the log: {e}")
            return
        self.logged, self.to_log = songs, []
        if old:
            with contextlib.suppress(discord.HTTPException):
                await old.delete()

    async def tick(self, source):
        """Move the player card's progress bar every second while this song plays.

        Discord allows about 5 edits in 5 seconds; discord.py waits when it's too many, and the bar catches up.
        """
        failed = 0
        while failed < TICK_TRIES and self.current is source and source.duration:
            # On the second, so the time doesn't skip
            await asyncio.sleep(1.02 - self.position() % 1)
            if self.current is not source or self.paused or not self.card or self.card_lock.locked():
                continue
            try:
                async with self.card_lock:
                    embed, rows = self.music.player_card(self)
                    await self.card.edit(view=panel(embed, *rows), allowed_mentions=NO_MENTIONS)
                failed = 0
            except discord.NotFound:
                break  # someone removed it; the next change brings it back
            except Exception as e:
                failed += 1
                log.warning(f"Could not move the progress bar: {e!r}")

    async def close(self, why):
        """Stop for good. The player card ends up saying why."""
        for task in (self.task, self.save_task, self.tick_task, self.refresh_task, self.sink_task):
            if task:
                task.cancel()
        if self.note_timer:
            self.note_timer.cancel()
        self.current = self.loading = None
        if self.card:
            with contextlib.suppress(discord.HTTPException):
                await self.card.edit(view=panel(card('stop', "Not playing", why, meta("`/play` brings me back"))))

def search_card(search, results):
    """What a search found. The numbers are on the buttons under it."""
    return card('search', "Pick a song", meta(f"Results for {escape(shorten(search, 200))}"), *(
        f"`{i}.` **{link(shorten(tidy(song['title']), 80), song['url'])}**\n"
        + meta(escape(shorten(song['channel'], 40)), song['length'], song['is_cached'] and "Starts at once")
        for i, song in enumerate(results, 1)))

class SearchButton(ui.Button):
    def __init__(self, number, song, cog, interaction_user):
        super().__init__(style=discord.ButtonStyle.blurple, label=str(number), row=0)
        self.video_url = song['url']
        self.cog = cog
        self.interaction_user = interaction_user

    async def callback(self, interaction: discord.Interaction):
        # Only the requester can click
        if interaction.user != self.interaction_user:
            return await interaction.response.send_message(err("This search menu is not for you!"), ephemeral=True)
        self.view.stop()
        await interaction.response.defer()
        await self.cog.queue_song(interaction, self.video_url)

class SearchView(Menu):
    def __init__(self, cog, interaction_user, results, message):
        super().__init__(timeout=MENU_SECONDS)
        self.interaction_user = interaction_user
        self.message = message
        for number, song in enumerate(results, 1):
            self.add_item(SearchButton(number, song, cog, interaction_user))

    async def on_timeout(self):
        with contextlib.suppress(discord.HTTPException):
            await self.message.edit(embed=card('search', "This search has closed", "Use `/play` to search again."), view=None)

    @ui.button(label="Cancel", style=discord.ButtonStyle.gray, row=1)
    async def cancel_button(self, interaction: discord.Interaction, button: ui.Button):
        # Only the requester can cancel
        if interaction.user != self.interaction_user:
            return await interaction.response.send_message(err("This search menu is not for you!"), ephemeral=True)
        self.stop()
        # Remove the search menu; it may be gone already
        with contextlib.suppress(discord.NotFound):
            await interaction.response.defer()
            await interaction.delete_original_response()

def cannot_join(channel, me):
    """Why the bot can't play in a voice channel, or None."""
    may = channel.permissions_for(me)
    name = f"**{escape(channel.name)}**"
    if not (may.view_channel and may.connect):
        return f"I'm not allowed to join {name}. Someone who manages the server can let me: I need View Channel and Connect there."
    if not may.speak:
        return f"I'm not allowed to play sound in {name}. Someone who manages the server can let me: I need Speak there."
    if channel.user_limit and len(channel.members) >= channel.user_limit and not may.move_members:
        return f"{name} is full, so I can't get in."

# These only show something, so they work from anywhere. /leave has its own rule.
OPEN_TO_ALL = {'queue', 'stats', 'cache', 'playing', 'mytaste', 'leave'}

# "no more Sublime" leaves them off, "less Sublime" doesn't
NONE_OF = re.compile(r"(?:no more|none of|no)\W+(?:(?:of|songs by|music by|from)\W+)?", re.IGNORECASE)

class Music(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.players = {}
        self.state_loaded = False
        self.store = bot.state_store
        self.store_task = None
        self.frozen = False  # set on shutdown so the final saved state isn't overwritten
        self.song_store = songstore.SongStore.from_env()  # None when off
        self.fetch_locks = weakref.WeakValueDictionary()  # video id -> lock, while in use
        self.prefetch_tasks = set()  # keeps the tasks from being garbage collected
        self.stats = Stats(bot, self.song_store)
        self.people = People(self.song_store)
        self.stats_task = None
        self.voice_rooms = {}  # guild id -> where voice control is on (cogs/voice.py)
        self.voice_prefs = {}  # guild id -> whether it should be on, who opted out, who was told
        self.status = None  # the line under the bot's name
        self.tastes = {}  # guild id -> what people there like (radio.py)
        self.left_queues = {}  # guild id -> the queue when the bot left, for /undo
        self.idle_task = None
        self.cleanup_partial_files()
        metrics.QUEUE_LENGTH.set_function(lambda: sum(p.queue.qsize() for p in list(self.players.values())))
        metrics.VOICE_CONNECTIONS.set_function(lambda: len(self.bot.voice_clients))
        metrics.LISTENERS.set_function(self.stats.listeners)
        metrics.CACHE_BYTES.set_function(lambda: cache_stats()[0])
        metrics.CACHE_SONGS.set_function(lambda: cache_stats()[1])

    async def interaction_check(self, interaction):
        """What's typed follows the same rule as the buttons: only who is listening changes the music."""
        return interaction.command.name in OPEN_TO_ALL or not await outside(interaction)

    async def cog_load(self):
        if self.store.kube:
            self.store_task = asyncio.create_task(self.store.run())
        self.idle_task = asyncio.create_task(self.leave_when_idle())
        # Answers the buttons of every player card, also from before a restart
        self.bot.add_view(PlayerButtons())
        self.bot.add_dynamic_items(played.MoreLike)
    async def cog_unload(self):
        for task in (self.store_task, self.stats_task, self.idle_task):
            if task:
                task.cancel()

    async def shutdown(self):
        """Save the queue for whichever replica takes over, then leave voice.

        Leaving comes before the lease is released: Discord allows a bot one
        voice connection per server, and two replicas would fight over it.
        """
        self.save_state()
        self.frozen = True
        for player in self.players.values():
            player.task.cancel()
        await asyncio.gather(self.store.flush(), self.save_people(), *(self.leave_voice(vc) for vc in list(self.bot.voice_clients)))

    async def save_people(self):
        """What was learned in the last minute. The next replica doesn't wait long for it."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(3):
                await self.people.save()

    async def leave_voice(self, vc):
        try:
            async with asyncio.timeout(3):
                await vc.disconnect(force=True)
        except Exception as e:
            log.warning(f"Error leaving voice: {e!r}")

    async def preload(self):
        """Before taking over: put the playing song and the next one in this replica's cache."""
        try:
            async with asyncio.timeout(PRELOAD_TIMEOUT):
                for data in (await self.store.load()).values():
                    for song in data['queue'][:2]:
                        await self.prefetch(song)
        except Exception as e:
            log.warning(f"Could not get the songs ready before taking over: {e!r}")

    async def fetch_song(self, info):
        """Make sure a song's audio is in the local cache, and say where it came from.

        'cache' if it was already here, 'store' if it was copied from the shared
        song store, 'download' if it came from YouTube (it's then shared to the store).
        """
        # The player may want a song that is still being prefetched; wait for it
        # instead of downloading the same file twice
        lock = self.fetch_locks.setdefault(info['id'], asyncio.Lock())
        async with lock:
            await self.resolve(info)
            if info.get('is_live') and await self.tune_in(info):
                return 'live'
            return await self._fetch_song(info)

    async def tune_in(self, song):
        """Look up where a stream's sound is. False if it's over; the song is then the recording."""
        if song['id'] in live_urls and time.monotonic() - live_urls[song['id']][1] < LIVE_URL_SECONDS:
            song['_sound'] = live_urls[song['id']][0]
            return True
        data = await song_info(song['webpage_url'])
        check_length(data)
        song.update({key: value for key, value in data.items() if key not in QUEUE_KEYS}, is_live=bool(data.get('is_live')))
        if song['is_live']:
            keep_live_url(data)
            song['_sound'] = live_urls[song['id']][0]
        return song['is_live']

    async def cached_info(self, video_id):
        """A song's info.json from here or the song store, or None."""
        # Another replica or the other bot may have stored it already
        if not os.path.exists(info_file(video_id)) and self.song_store:
            await self.song_store.fetch(info_file(video_id), with_info=False)
        if not os.path.exists(info_file(video_id)):
            return None
        data = read_info(video_id)
        if not data:
            log.warning(f"Failed to load cache for {video_id}")
        return data

    async def resolve(self, song):
        """Fill in a song queued from a playlist, which has no file type or formats yet."""
        if song.get('ext'):
            return
        data = await self.cached_info(song['id'])
        if not data or not data.get('ext'):
            data = await song_info(song['webpage_url'])
        check_length(data)
        if data.get('is_live'):
            keep_live_url(data)
        song.update({k: v for k, v in data.items() if k not in QUEUE_KEYS})

    async def _fetch_song(self, info):
        filename = ytdl.prepare_filename(info)
        if os.path.exists(filename):
            # Mark as recently played so cache eviction keeps it, here and in the store
            os.utime(filename)
            if self.song_store:
                self.song_store.touch_later(filename)
            return 'cache'

        self.cleanup_cache()
        if self.song_store and await self.song_store.fetch(filename):
            return 'store'
        await download(info)
        if info.get('vcodec') not in (None, 'none'):
            log.warning(f"No audio-only format for {info.get('id')}; got video format {info.get('format_id')}, "
                        "so the sound is lower quality")
        if self.song_store:
            self.song_store.upload_later(filename)
        return 'download'

    def prefetch_next(self, player):
        """Start getting the next song in the queue ready, in the background."""
        if player.queue.empty():
            return
        task = asyncio.create_task(self.prefetch(player.queue._queue[0]))
        self.prefetch_tasks.add(task)
        task.add_done_callback(self.prefetch_tasks.discard)

    async def prefetch(self, song):
        """Download a queued song before its turn comes."""
        try:
            await self.fetch_song(song)
        except Exception as e:
            log.warning(f"Background download of {song.get('id')} failed, retrying when it plays: {e}")

    def cleanup_cache(self):
        """Evict least recently played songs until the cache fits CACHE_MAX_BYTES."""
        if not os.path.exists('songs'):
            return

        # Never evict a song that is playing or queued
        in_use = set()
        for player in self.players.values():
            if player.current:
                in_use.add(player.current.data.get('id'))
            in_use.update(song.get('id') for song in list(player.queue._queue))

        total = 0
        audio = []  # (mtime, video_id, path)
        for filename in os.listdir('songs'):
            path = os.path.join('songs', filename)
            if not os.path.isfile(path):
                continue
            total += os.path.getsize(path)
            if filename.endswith(('.json',) + CACHE_TEMP_SUFFIXES):
                continue
            audio.append((os.path.getmtime(path), filename.rsplit('.', 1)[0], path))

        for _, video_id, path in sorted(audio):
            if total <= CACHE_MAX_BYTES:
                break
            if video_id in in_use:
                continue
            for victim in (path, info_file(video_id)):
                try:
                    total -= os.path.getsize(victim)
                    os.remove(victim)
                except FileNotFoundError:
                    pass
            log.info(f"Evicted {video_id} from cache")
            metrics.CACHE_EVICTIONS.inc()

    def cleanup_partial_files(self):
        """Clean up .part, .ytdl, and .temp files on startup."""
        if not os.path.exists('songs'):
            return

        for filename in os.listdir('songs'):
            if filename.endswith(CACHE_TEMP_SUFFIXES):
                try:
                    os.remove(os.path.join('songs', filename))
                except Exception as e:
                    log.warning(f"Failed to delete {filename}: {e}")

    def prefs(self, guild_id):
        """What a server chose for voice control. It's on unless someone turned it off."""
        return self.voice_prefs.setdefault(guild_id, SimpleNamespace(on=True, off=set(), told=set()))

    def taste(self, guild_id):
        return self.tastes.setdefault(guild_id, Taste())

    def here(self, guild):
        """The ids of the people who can hear the bot."""
        vc = guild.voice_client
        return [member.id for member in vc.channel.members if not member.bot
                and not (getattr(member, 'voice', None) and getattr(member.voice, 'self_deaf', False))] if vc else []

    def together(self, guild, radio=None):
        """What the people in the call like, for picking a radio's songs."""
        return self.people.together(self.taste(guild.id), self.here(guild), radio.recipe.get('person') if radio else None)

    def heard(self, player, song, seconds):
        """A song is over. If it wasn't cut off, whoever stayed for all of it liked it a little."""
        # One that breaks off at once also ends without being cut
        if song.get('is_live') or player.cut or player.repeat == 'song' or seconds < (song.get('duration') or 0) / 2 or seconds < EARLY_SECONDS:
            return
        for user_id in set(self.here(player.guild)) & set(player.there):
            self.people.feel(user_id, song, FINISHED)

    def learn_dislike(self, interaction, player, song, points):
        self.taste(interaction.guild.id).dislike(song)
        self.people.feel(interaction.user.id, song, points)
        player.disliked = interaction.user.id, song, points

    async def every_minute(self):
        await self.people.save()
        await self.show_status()

    def save_state(self):
        """Save each guild's queue, the playing song first with how far into it we are."""
        if self.frozen:
            return
        state = {}
        for guild_id, player in self.players.items():
            queue_list = []
            if player.current:
                current = trim_song(player.current.data)
                current['_resume_position'] = round(player.position(), 1)
                queue_list.append(current)
            elif player.loading:
                queue_list.append(trim_song(player.loading))
            queue_list.extend(trim_song(song) for song in player.queue._queue)
            vc = player.guild.voice_client
            state[guild_id] = {
                'voice_channel': vc.channel.id if vc else None,
                'text_channel': player.channel.id,
                'queue': queue_list,
                'paused': player.paused,
                'volume': player.volume,
                'repeat': player.repeat,
                'card': player.card.id if player.card else None,
                'radio': player.radio.to_dict() if player.radio else None,
            }
        # Kept while the bot isn't in a channel too: who opted out stays opted out
        for guild_id, prefs in self.voice_prefs.items():
            state.setdefault(guild_id, {'voice_channel': None, 'text_channel': None, 'queue': []})['voice_control'] = {
                'on': prefs.on, 'off': sorted(prefs.off), 'told': sorted(prefs.told)}
        for guild_id, taste in self.tastes.items():
            state.setdefault(guild_id, {'voice_channel': None, 'text_channel': None, 'queue': []})['taste'] = taste.to_dict()
        if len(json.dumps(state)) > STATE_MAX:  # a radio can find its songs again
            for data in state.values():
                if data.get('radio'):
                    data['radio'].update(pool=[], past=[])
        self.store.save(state)

    async def load_state(self):
        """Pick up where the bot was before a restart or an update."""
        await self.bot.wait_until_ready()
        try:
            state = await self.store.load()
        except Exception as e:
            log.warning(f"Error loading state: {e}")
            return
        # Before anything can save the state again
        for guild_id, data in state.items():
            if voice := data.get('voice_control'):
                self.voice_prefs[int(guild_id)] = SimpleNamespace(
                    on=voice.get('on', True), off=set(voice['off']), told=set(voice['told']))
            if taste := data.get('taste'):
                self.tastes[int(guild_id)] = Taste.from_dict(taste)
        for guild_id, data in state.items():
            try:
                await self.restore(int(guild_id), data)
            except Exception as e:
                log.warning(f"Error restoring a queue: {e!r}")

    async def restore(self, guild_id, data):
        guild = self.bot.get_guild(guild_id)
        queue = data['queue']
        if not guild or not data['voice_channel']:
            return
        voice_channel = guild.get_channel(data['voice_channel'])
        text_channel = guild.get_channel(data['text_channel'])
        if not (voice_channel and text_channel):
            return
        if not guild.voice_client or not guild.voice_client.is_connected():
            try:
                await voice_channel.connect()
            except Exception as e:
                log.warning(f"Failed to reconnect voice: {e}")
                return

        player = self.players.get(guild.id)
        if player is None:
            player = self.players[guild.id] = MusicPlayer(self.bot, guild, text_channel)
        player.volume = data.get('volume', NORMAL_VOLUME)
        player.repeat = data.get('repeat', 'off')
        player.start_paused = data.get('paused', False)
        if data.get('card') and not player.card:
            player.card = text_channel.get_partial_message(data['card'])
        if data.get('radio'):
            player.radio = Radio.from_dict(data['radio'])
        if queue:
            # The first song was playing; pick it up where it was
            player.seek_position = queue[0].get('_resume_position', 0)
            if not self.bot.warmed_up:
                # A live handover is a short gap in the song, which nobody needs to hear about
                player.note = (f"{icon('resume')} Picked up where we left off", time.monotonic())
            for song in queue:
                player.queue.put_nowait(song)
        self.keep_radio_going(player)
        self.bot.dispatch('voice_joined', guild, text_channel, True)
        log.info(f"{'Took over' if self.bot.warmed_up else 'Restored'} {len(queue)} song(s) in {guild.name}")

    async def leave_when_idle(self):
        """Leave a voice channel after a while with nothing playing, or with nobody there."""
        while True:
            await asyncio.sleep(IDLE_CHECK_SECONDS)
            for player in list(self.players.values()):
                try:
                    await self.check_idle(player)
                except Exception as e:
                    log.warning(f"Could not leave: {e!r}")

    async def check_idle(self, player):
        vc = player.guild.voice_client
        now = time.monotonic()
        if not vc:
            # Someone disconnected the bot, or it never got in. Joining takes a moment.
            if now - player.active_at > IDLE_CHECK_SECONDS * 2:
                await self.cleanup(player.guild, "I was disconnected.")
            return
        self.keep_radio_going(player)  # if YouTube gave nothing before
        alone = all(member.bot for member in vc.channel.members)
        playing = player.loading or not player.queue.empty() or (player.current and not player.paused)
        if playing and not alone:
            player.active_at = now
        elif now - player.active_at > (wait := ALONE_SECONDS if alone else QUIET_SECONDS):
            minutes = wait // 60
            await self.cleanup(player.guild, f"I left: nobody was here for {minutes} minutes." if alone
                               else f"I left after {minutes} minutes without music.")

    async def cleanup(self, guild, why):
        """Leave voice in a guild and drop its player."""
        player = self.players.pop(guild.id, None)
        if player:
            songs = [player.current.data] if player.current else [player.loading] if player.loading else []
            self.left_queues[guild.id] = [trim_song(song) for song in [*songs, *player.queue._queue]], player.radio
            player.radio = None
            log.info(f"Leaving {guild.name}")
            if player.task:
                player.task.cancel()  # or it tries the next song while the bot leaves
        if guild.voice_client:
            await guild.voice_client.disconnect(force=True)
        if player:
            await player.close(why)
        self.save_state()

    async def show_status(self, again=False):
        """The line under the bot's name: totals over every server and both bots. again: Discord forgot it."""
        status = "The Don'ju | /help"
        if self.stats.loaded:  # else the song store is down
            totals = await self.stats.totals()
            status = f"🎧 {totals['listeners']} listening • {totals['played']:,} played"
        if again or status != self.status:
            await self.bot.change_presence(activity=discord.CustomActivity(name=status))
            self.status = status

    @commands.Cog.listener()
    async def on_message(self, message):
        """Keep the player card at the bottom of its channel."""
        player = self.players.get(message.guild.id) if message.guild else None
        if player and player.card and message.channel.id == player.card.channel.id and message.id > player.card.id:
            player.message_below(message.id)

    @commands.Cog.listener()
    async def on_ready(self):
        """Pick up where the bot left off, the first time it's connected."""
        # on_ready fires again on every gateway reconnect; only restore once
        if not self.state_loaded:
            self.state_loaded = True
            # During a handover this replica connects before it's in charge
            await self.bot.active.wait()
            self.stats_task = asyncio.create_task(self.stats.run(self.every_minute))
            await self.load_state()
        elif self.bot.active.is_set():
            await self.show_status(again=True)

    def get_player(self, interaction):
        """The guild's player, created (bound to this text channel) if there isn't one."""
        guild = interaction.guild
        player = self.players.get(guild.id)
        if player is None:
            player = self.players[guild.id] = MusicPlayer(interaction.client, guild, interaction.channel)
            player.dropped, player.dropped_radio = self.left_queues.pop(guild.id, ([], None))
        return player

    async def playing(self, interaction):
        """The player if a song is on, else None and the person is told."""
        player = self.players.get(interaction.guild.id)
        if player and player.current and interaction.guild.voice_client:
            player.active_at = time.monotonic()
            return player
        await interaction.response.send_message(err('Nothing is playing right now!'), ephemeral=True)
        return None

    def changed(self, player):
        """After a change to the queue or how it plays: save it, show it and get the next song ready."""
        player.active_at = time.monotonic()
        self.save_state()
        player.refresh()
        if player.current:
            self.prefetch_next(player)
        self.keep_radio_going(player)

    def player_card(self, player):
        """The player card and its buttons."""
        voice = self.bot.get_cog('Voice')
        listening = bool(voice) and self.prefs(player.guild.id).on
        rows = player_rows(player, voice=bool(voice), listening=listening)
        note = player.note[0] if player.note and time.monotonic() - player.note[1] < NOTE_SECONDS else None
        note = note and f"-# {note}"
        # Only what's different from usual
        volume = round(player.volume / NORMAL_VOLUME * 100)
        status = meta(volume != 100 and f"Volume {volume}%", player.repeat != 'off' and f"{icon('repeat')} Repeating {'this song' if player.repeat == 'song' else 'the queue'}",
                      voice and not listening and f"{icon('mic_off')} Voice control is off")
        source = player.current
        if not source:
            if player.loading and player.show_queue:
                return self.queue_card(player, [status, note]), rows
            if player.loading:
                song = player.loading
                return card('loading', link(song_heading(song), song.get('webpage_url')), artist_line(song), note, status,
                            label="Getting it ready", thumbnail=song.get('thumbnail')), rows
            return card('music', "Nothing is playing",
                        "Say **\"Don'Ju, play\"** and a song name, or use `/play`." if listening else "Add something with `/play`, or pick a radio below.",
                        note), rows

        bar = None
        if source.duration:
            bar = (f"{progress_bar(player.position(), source.duration)}  "
                   f"`{fmt_duration(min(player.position(), source.duration))} / {fmt_duration(source.duration)}`")
        live = source.data.get('is_live')
        if live:
            bar = f"🔴 **LIVE**  •  on here since <t:{int(time.time() - player.position())}:R>"
        if player.show_queue:
            return self.queue_card(player, [bar, status, note]), rows
        waiting = player.queue._queue
        def asked(song):
            """Who asked for a song that goes before the radio's."""
            if player.radio and song.get('group') != player.radio.group and song.get('requested_by'):
                return f" • **{escape(shorten(song['requested_by'], 20))}**"
            return ''

        coming = [f"`{i}.` {escape(song_name(song, CARD_TITLE))}{' • `LIVE`' if song.get('is_live') else ''}{asked(song)}"
                  for i, song in enumerate(itertools.islice(waiting, CARD_SHOWN), 1)]
        if coming:
            more = len(waiting) - len(coming)
            coming = ["**Up next**" + (AFTER_STREAM if live else ''), *coming,
                      meta(f"and {more} more in Queue" if more > 0 else "and more from the radio" if player.radio else None,
                           listening and len(waiting) > 2 and "Say \"skip song 2\"")]
        below = [line for line in (bar, status, note, *(['---', *coming] if coming else []),
                             *(['---', radio_line(player.radio)] if player.radio else [])) if line]
        queued = queued_by(source.data)
        return card('pause' if player.paused else 'play', link(song_heading(source.data), source.webpage_url), artist_line(source.data),
                    song_stats(source.data, self.stats.plays(source.data.get('id'))), queued and f"-# {queued}",
                    below and '---', *below, label="Paused" if player.paused else "Now playing", image=source.thumbnail), rows

    async def queue_song(self, interaction: discord.Interaction, query: str, front=False, wanted=True):
        """Look a song up by URL and add it to the guild's queue. wanted: they chose this song."""
        # A song cached here or in the song store needs no YouTube lookup
        data = None
        match = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11}).*', query)
        if match:
            data = await self.cached_info(match.group(1))
        is_cache_hit = bool(data)

        if is_cache_hit:
            initial_msg = flavor('cache', data.get('title', query))
        else:
            initial_msg = f"{icon('searching')} **Looking that up...**"

        # Works for both deferred commands and button clicks
        try:
            await interaction.edit_original_response(content=initial_msg, view=None, embed=None)
        except discord.NotFound:
            await interaction.followup.send(initial_msg)

        if not is_cache_hit:
            try:
                data = await song_info(query)
            except Exception as e:
                await interaction.edit_original_response(content=err(f"Couldn't get that song. {explain(e)}"))
                log.warning(f"Could not look up a song: {e}")
                return

            # The lookup names the song's file, which may be cached after all
            if data.get('is_live'):
                await interaction.edit_original_response(content=f"{icon('tuning')} **Tuning in to** `{data['title']}`")
            else:
                filename = ytdl.prepare_filename(data)
                is_cache_hit = os.path.exists(filename) or bool(self.song_store and await self.song_store.exists(filename))
                kind = 'cache' if is_cache_hit else 'download'
                await interaction.edit_original_response(content=flavor(kind, data.get('title', query)))

        try:
            check_length(data)
            if data.get('is_live'):
                keep_live_url(data)
            player = self.get_player(interaction)
            data['requested_by'] = interaction.user.display_name
            data['by_voice'] = getattr(interaction, 'by_voice', False)

            # Check if this will play immediately or be queued
            will_play_immediately = player.queue.empty() and not player.current and not player.loading
            if front:
                player.put_front([data])
            else:
                place = player.add([data])
            by_voice = data['by_voice']
            if not will_play_immediately or by_voice:
                # Download it while it waits its turn
                if not is_cache_hit and not will_play_immediately:
                    self.bot.loop.create_task(self.prefetch(data))

                now = will_play_immediately
                queued = None if by_voice else queued_by(data)
                # The player card right below has the rest of a song that starts now
                embed = card('play' if now else 'added', link(song_heading(data), data['webpage_url']), artist_line(data),
                             None if now else song_stats(data, self.stats.plays(data.get('id'))),
                             meta(length_of(data) if data.get('duration') or data.get('is_live') else None,
                                  "Playing now" if now else "Up next" if front else f"#{place} in the queue",
                                  not now and player.current and player.current.data.get('is_live') and "Plays when you skip the stream", queued),
                             thumbnail=None if now else data.get('thumbnail'))
                await announce(interaction, embed)

            # The status message was only for the requester; remove it
            try:
                await interaction.delete_original_response()
            except Exception:
                # Fallback if delete fails (e.g. too old), just edit to empty
                await interaction.edit_original_response(content=f"{icon('done')} Queued", embed=None, view=None)

            self.changed(player)
            if wanted:
                self.people.feel(interaction.user.id, data, ASKED)
        except ValueError as e:
            await interaction.edit_original_response(content=f"{e}")
        except Exception as e:
            log.error("Could not queue a song", exc_info=e)
            await interaction.edit_original_response(content=err(WENT_WRONG))

    async def queue_playlist(self, interaction: discord.Interaction, search: str):
        """Add a playlist's songs to the guild's queue, from a link or the best match for a name."""
        named = not is_playlist_url(search)
        await interaction.edit_original_response(
            content=f"{icon('searching')} **Looking for the playlist...**" if named else f"{icon('loading')} **Reading the playlist...**",
            view=None, embed=None)
        songs, failed = [], False
        try:
            urls = (await find_playlists(search))[:PLAYLIST_TRIES] if named else [search]
        except Exception as e:
            log.info(f"Playlist search failed: {e}")
            await interaction.edit_original_response(content=err("The search failed. Try again in a moment."))
            return
        for url in urls:
            try:
                data = await playlist_info(url)
            except Exception as e:
                log.info(f"Could not read a playlist: {e}")
                failed = True
                continue
            songs, skipped = playlist_songs(data['entries'], PLAYLIST_MAX_SONGS, MAX_SONG_SECONDS)
            # Some that a search finds hold one long mix, or nothing that can be played
            if len(songs) >= (PLAYLIST_FOUND_MIN if named else 1):
                break
            songs = []
        if not songs:
            if named:
                message = f"Couldn't find a playlist for: **{shorten(search, 200)}**"
            elif failed:
                message = "Couldn't read that playlist. It has to be public or unlisted, not private."
            else:
                message = f"No playable songs in that playlist (the limit is {MAX_LENGTH} per song)."
            await interaction.edit_original_response(content=err(message))
            return

        await self.queue_songs(interaction, songs, kind='playlist', title="Playlist added",
                               name=f"📃 {data.get('title') or 'Playlist'}",
                               description=f"**{link(shorten(data.get('title') or 'Playlist', 200), data.get('webpage_url'))}**",
                               skipped=skipped, total=data.get('playlist_count'))

    async def queue_radio(self, interaction: discord.Interaction, search: str, include_song=True):
        """Start a radio. It takes the place of the one that's on."""
        await interaction.edit_original_response(content=f"{icon('tuning')} **Tuning the radio...**", view=None, embed=None)
        try:
            found = await (self.my_radio(interaction.user) if search.strip().lower() == MY_RADIO else self.find_radio(search))
        except ValueError as e:
            await interaction.edit_original_response(content=err(str(e)))
            return
        except Exception as e:
            log.info(f"Could not make a radio: {e!r}")
            await interaction.edit_original_response(content=err("Couldn't get similar songs from YouTube. Try again or pick another song."))
            return

        player = self.get_player(interaction)
        song = found.recipe.get('song')
        radio = Radio(found.recipe, shorten(f"📻 {found.name}", 80), requested_by=interaction.user.display_name,
                      by_voice=getattr(interaction, 'by_voice', False))
        # Not what was just on, nor the song itself when it's playing already
        playing = [player.current.data] if player.current else []
        radio.hear([*(old for old in player.history if not (include_song and old.get('id') == song)), *playing])
        if not include_song:
            found.songs = [entry for entry in found.songs if entry['id'] != song]
        if (radio.add_favourites if 'person' in found.recipe else radio.add)(found.songs) < BATCH:
            radio.heard.clear()
            radio.hear(playing)
            radio.add(found.songs)
        await self.people.load(self.here(interaction.guild))
        songs = radio.take(self.together(interaction.guild, radio), first=bool(radio.pool) and radio.pool[0]['id'] == song)
        if not songs:
            await interaction.edit_original_response(content=err("I couldn't find songs you'd like for that. Try something else."))
            return
        self.drop(player, player.from_radio())
        player.radio = radio
        if 'person' not in found.recipe:
            self.taste(interaction.guild.id).started(found.name, f"https://www.youtube.com/watch?v={song}" if song else
                                                     found.recipe.get('genre') or ' and '.join(found.recipe.get('artists') or [found.name]))
        for liked in [found.seed] if song else [{'channel': artist} for artist in found.recipe.get('artists', [])]:
            self.people.feel(interaction.user.id, liked, MORE)
        await self.queue_songs(interaction, songs, kind='radio', title=found.title, name=radio.name,
                               description=found.description, group=radio.group)

    async def find_radio(self, search):
        """Songs for a radio or playlist about a genre, artists or a song, and how to find more. ValueError says what's wrong."""
        if search.startswith(('http://', 'https://')):
            video_id = youtube_video_id(search)
            if not video_id:
                raise ValueError("That isn't a link to a YouTube song.")
        else:
            search = radio_topic(search)
            if genre := find_genre(search):
                songs = await self.genre_songs(genre)
                if len(songs) >= BATCH:
                    return SimpleNamespace(recipe={'genre': genre}, name=genre, title=f"{genre} radio", songs=songs,
                                           description=f"**{genre}** songs, different ones each time")
            # "chill reggae like Stick Figure" is about Stick Figure
            search = like_whom(search)
            entries = list((await extract_info(f"ytsearch10:{search}", download=False, process=False)).get('entries') or [])
            if not entries:
                raise ValueError(f"Couldn't find anything for: **{shorten(search, 200)}**")
            artist = find_artist(search, entries)
            artists = {artist: [entry for entry in entries if by_artist(entry, artist)]} if artist else await self.find_artists(search)
            if artists and (songs := await self.artists_songs(artists)):
                name = ' + '.join(artists)
                seeds = [entry['id'] for own in artists.values() for entry in own if playable(entry)]
                return SimpleNamespace(recipe={'artists': list(artists), 'seeds': seeds}, name=name, title="Artist radio", songs=songs,
                                       description=f"**{discord.utils.escape_markdown(name)}** and similar artists")
            if sets := sets_named(search, entries):
                # "boiler room" is many sets by different people, so not just what goes with the first one
                name = re.search(re.escape(search), sets[0]['title'], re.IGNORECASE)
                name, seeds = name[0] if name else search, [entry['id'] for entry in sets]
                recipe = {'topic': name, 'seeds': seeds}
                if len(songs := await self.topic_songs(seeds)) >= BATCH:
                    return SimpleNamespace(recipe=recipe, name=name, title=f"{name} radio", songs=songs,
                                           description=f"Songs like the ones in **{discord.utils.escape_markdown(name)}** sets")
            video_id = entries[0]['id']

        data = await song_mix(video_id)
        songs, _ = playlist_songs(data['entries'])
        # Without a Mix, YouTube gives nothing or just the song itself
        if not any(song['id'] != video_id for song in songs):
            raise ValueError("YouTube has no similar songs for that one. Try another song.")
        seed = next((entry for entry in data['entries'] if entry.get('id') == video_id), {})
        songs.sort(key=lambda song: song['id'] != video_id)
        name = shorten(seed.get('title') or data.get('title') or 'that song', 200)
        own = next((song for song in songs if song['id'] == video_id), {'id': video_id, 'title': name})
        return SimpleNamespace(recipe={'song': video_id, 'seeds': [video_id], 'topic': artist_of(own) or name}, name=name, title="More songs like this", songs=songs, seed=own,
                               description=f"Songs like **{link(name, f'https://www.youtube.com/watch?v={video_id}')}**")

    async def my_radio(self, user):
        """Songs someone likes, with a few new ones. ValueError says why there's no such radio."""
        if not await self.people.load([user.id]):
            raise ValueError(tastecard.STORE_DOWN)
        if len(self.people.taste(user.id).favourites(RADIO_MIN)) < RADIO_MIN:
            raise ValueError("I don't know what you like yet. Ask for a few songs first, and let the ones you like play to the end.")
        name = discord.utils.escape_markdown(user.display_name)
        return SimpleNamespace(recipe={'person': user.id, 'seeds': []}, name=f"{user.display_name}'s radio", title="Your own radio",
                               songs=await self.songs_for(user.id), description=f"What **{name}** likes, with a few new songs")

    async def songs_for(self, user_id, good=()):
        """Someone's favourites in a new order, and new songs like them. good: ids of songs that went down well."""
        taste = self.people.taste(user_id)
        known = taste.favourites(POOL_MAX * FAMILIAR // (FAMILIAR + 1))
        seeds = {song['id'] for song in known[:2]} | {*random.sample(good, min(1, len(good)))}
        new = playlist_songs(entry for entry in take_turns(await self.mixes(seeds)) if playable(entry))[0]
        return known + [dict(song, new=True) for song in unknown_to(taste, new)]

    async def mixes(self, video_ids):
        """What YouTube plays after each of these songs. Ones it has nothing for are left out."""
        mixes = await asyncio.gather(*(song_mix(video_id) for video_id in video_ids), return_exceptions=True)
        return [mix['entries'] for mix in mixes if not isinstance(mix, BaseException)]

    async def genre_songs(self, genre):
        """Songs of a genre, different ones each time."""
        data = await extract_info(f"ytsearch20:best {genre} songs mix", download=False, process=False)
        seeds = [entry['id'] for entry in data.get('entries') or []
                 if (entry.get('duration') or 0) >= GENRE_MIX_SECONDS]
        return playlist_songs(genre_mix(await self.mixes(random.sample(seeds, min(GENRE_SEEDS, len(seeds))))))[0]

    async def topic_songs(self, seeds):
        """Songs that go with several sets, different ones each time."""
        mixes = await self.mixes(random.sample(seeds, min(GENRE_SEEDS, len(seeds))))
        return playlist_songs(entry for entry in take_turns(mixes) if playable(entry))[0]

    async def find_artists(self, search):
        """The artists and their songs in "Slightly Stoopid and Stick Figure". Empty if it doesn't name several."""
        names = artist_names(search)
        if len(names) < 2:
            return {}
        searches = await asyncio.gather(*(extract_info(f"ytsearch10:{name}", download=False, process=False) for name in names),
                                        return_exceptions=True)
        artists = {}
        for name, data in zip(names, searches, strict=True):
            found = [] if isinstance(data, BaseException) else list(data.get('entries') or [])
            if artist := find_artist(name, found):
                artists[artist] = [entry for entry in found if by_artist(entry, artist)]
        return artists if len(artists) > 1 else {}

    async def artists_songs(self, artists):
        """The artists' songs mixed with similar ones, taking turns. Empty if YouTube has too little of them."""
        async def one(artist, own):
            seeds = [entry['id'] for entry in own if playable(entry)][:ARTIST_SEEDS if len(artists) == 1 else ARTISTS_SEEDS]
            mixes = await self.mixes(seeds)
            return artist_mix(artist, own, mixes) if mixes else []

        rows = await asyncio.gather(*(one(artist, own) for artist, own in artists.items()))
        songs = playlist_songs(take_turns(rows))[0]
        return songs if len(songs) > 1 else []

    def topics(self, radio):
        """What to look for when a radio gets a vibe: its genre or artists."""
        recipe = radio.recipe
        if 'person' in recipe:
            artists = [artist_of(song) for song in self.people.taste(recipe['person']).favourites(VIBE_LISTS * 4)]
            return [name for name in dict.fromkeys(artists) if name][:VIBE_LISTS]
        return [recipe['genre']] if 'genre' in recipe else recipe.get('artists') or [recipe.get('topic') or radio.name.removeprefix('📻 ')]

    async def vibe_songs(self, radio, vibe):
        """Songs for a radio from playlists people made for that vibe, like "chill reggae"."""
        topics = self.topics(radio)
        found = await asyncio.gather(*(find_playlists(VIBES[vibe][3].format(topic)) for topic in topics), return_exceptions=True)
        each = max(VIBE_LISTS // max(len(topics), 1), 1)
        # Not always the same ones, so there's more to find later
        urls = [url for row in found if not isinstance(row, BaseException) for url in random.sample(row[:VIBE_LISTS * 2], min(each, len(row)))]
        lists = await asyncio.gather(*(playlist_info(url) for url in dict.fromkeys(urls)), return_exceptions=True)
        rows = [data['entries'] for data in lists if not isinstance(data, BaseException)]
        for row in rows:
            random.shuffle(row)
        songs = genre_mix(rows) if 'genre' in radio.recipe and rows else [entry for entry in take_turns(rows) if playable(entry)]
        # On someone's own radio, ones they know would come first
        return [dict(song, new=True) if 'person' in radio.recipe else song for song in playlist_songs(songs)[0]]

    async def set_vibe(self, interaction, vibe):
        """Make the radio that's on chill, upbeat and so on. '' is back to normal."""
        player = self.players.get(interaction.guild.id)
        radio = player.radio if player else None
        if not radio:
            return await interaction.response.send_message(err("There's no radio on. Start one first, then pick its mood."), ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        await interaction.edit_original_response(content=f"{icon('tuning')} **Tuning the radio...**")
        recipe = {key: value for key, value in radio.recipe.items() if key != 'vibe'} | ({'vibe': vibe} if vibe else {})
        name = VIBES[vibe][0] if vibe else "Normal"
        radio.turning = this_turn = object()
        try:
            songs = await self.more_songs(SimpleNamespace(recipe=recipe, good=radio.good, name=radio.name))
        except Exception as e:
            log.info(f"Could not change the vibe: {e!r}")
            songs = []
        if player.radio is not radio:
            return await interaction.edit_original_response(content=err("That radio has ended."))
        if radio.turning is not this_turn:
            return  # someone picked another one meanwhile
        if len(songs) < BATCH:
            return await interaction.edit_original_response(content=err(f"I couldn't find enough songs for **{name}**, so the radio stays as it was."))
        radio.recipe = recipe
        radio.start_fresh(songs)
        await self.steered(interaction, f"Mood: {name.lower()}", None, self.retune(player, songs, fresh=True), f"set the mood to {name.lower()}")

    async def more_songs(self, radio):
        """New songs for a radio: what it's about, taking turns with what people added to it."""
        added = [] if radio.recipe.get('vibe') else radio.recipe.get('added', [])
        own, *others = await asyncio.gather(self.recipe_songs(radio), *(
            self.recipe_songs(SimpleNamespace(recipe=more['recipe'], good=[], name=more['name'])) for more in added), return_exceptions=True)
        rows = [[dict(song, via=more['name'], new=True) for song in songs]
                for more, songs in zip(added, others, strict=True) if not isinstance(songs, BaseException)]
        if isinstance(own, BaseException):
            if not any(rows):
                raise own
            own = []
        return take_turns([own, *rows])

    async def recipe_songs(self, radio):
        """New songs from the ones people listened to and what the radio is about."""
        recipe = radio.recipe
        if recipe.get('vibe'):
            if 'person' in recipe:
                await self.people.load([recipe['person']])
            return await self.vibe_songs(radio, recipe['vibe'])
        if 'genre' in recipe:
            return await self.genre_songs(recipe['genre'])
        if 'person' in recipe:
            await self.people.load([recipe['person']])
            return await self.songs_for(recipe['person'], radio.good)
        if 'topic' in recipe and 'song' not in recipe:
            return await self.topic_songs(recipe['seeds'])
        # One of the first songs too, so it doesn't drift off
        seeds = {*random.sample(radio.good, min(2, len(radio.good))), *random.sample(recipe['seeds'], min(1, len(recipe['seeds'])))}
        searches = asyncio.gather(*(extract_info(f"ytsearch25:{artist} songs", download=False, process=False)
                                    for artist in recipe.get('artists', [])), return_exceptions=True)
        rows = await self.mixes(seeds)
        for artist, data in zip(recipe.get('artists', []), await searches, strict=True):
            if not isinstance(data, BaseException):
                rows.insert(0, [entry for entry in data.get('entries') or [] if by_artist(entry, artist)])
        return playlist_songs(entry for entry in take_turns(rows) if playable(entry))[0]

    def keep_radio_going(self, player, now=False):
        """Queue the radio's next songs when few are left, or now. Does nothing if that's not needed."""
        radio = player.radio
        if not radio or radio.filling or time.monotonic() < radio.retry_at:
            return
        if not now and (player.repeat == 'queue' or len(player.from_radio()) > LOW):
            return
        radio.filling = True
        task = asyncio.create_task(self.fill_radio(player, radio))
        self.prefetch_tasks.add(task)
        task.add_done_callback(self.prefetch_tasks.discard)

    async def fill_radio(self, player, radio):
        filled = False
        try:
            for attempt in range(RADIO_TRIES + 1):
                await self.people.load(self.here(player.guild))
                self.bring_back(radio)
                if radio.runs_low(BATCH):
                    if attempt:
                        await asyncio.sleep(RADIO_WAIT)
                    await self.find_more(radio)
                if attempt == RADIO_TRIES:
                    radio.start_over()
                if player.radio is not radio:
                    return
                if songs := radio.take(self.together(player.guild, radio)):
                    for song in songs:
                        player.queue.put_nowait(song)
                    filled = True
                    self.save_state()
                    player.refresh()
                    self.prefetch_next(player)
                    break
            if radio.runs_low(BATCH * 2):  # ready before they're needed
                await self.find_more(radio)
        except Exception as e:
            log.warning(f"The radio could not go on: {e!r}")
        finally:
            radio.filling = False
            if not filled:
                radio.retry_at = time.monotonic() + RETRY_SECONDS
        if filled:  # they may have been skipped meanwhile
            self.keep_radio_going(player)

    def bring_back(self, radio):
        """What someone likes comes again on their own radio."""
        if (person := radio.recipe.get('person')) and not radio.recipe.get('vibe'):
            radio.add_favourites(self.people.taste(person).favourites(FAMILIAR * 2))

    async def find_more(self, radio):
        try:
            recipe = radio.recipe
            songs = await self.more_songs(radio)
            if radio.recipe is recipe:  # else its vibe changed meanwhile
                log.info(f"Found {(radio.add_favourites if 'person' in recipe else radio.add)(songs)} new songs for a radio")
        except Exception as e:
            log.info(f"Could not find more for a radio: {e!r}")

    @app_commands.command(name="more", description="Steers the radio towards an artist, a genre or this song")
    @app_commands.describe(what="An artist, a genre, a vibe like chill, or \"this\" for songs like the one that's on")
    async def more(self, interaction: discord.Interaction, what: str):
        """More of an artist or genre, or like the song that's on. A new radio if there's none."""
        await self.steer(interaction, what)

    async def more_like(self, interaction, song_id):
        """More like a song that was played before, from the log."""
        player = self.players.get(interaction.guild.id)
        song = next((old for old in reversed(player.history if player else []) if old.get('id') == song_id), None)
        try:
            song = song or await self.cached_info(song_id) or await song_info(f"https://www.youtube.com/watch?v={song_id}")
        except Exception as e:
            log.info(f"Could not look up a song from the log: {e!r}")
            return await interaction.response.send_message(err(f"Couldn't get that song. {explain(e)}"), ephemeral=True)
        await self.steer(interaction, 'this', song)

    async def steer(self, interaction, what, song=None):
        """song: what "this" is, if not the song that's on."""
        what = LIKE_THIS.sub('', what.strip())
        this = THIS_ONE.fullmatch(what)
        player = self.players.get(interaction.guild.id)
        if this and not song and player and player.current:
            song = player.current.data
        if this and not song:
            return await interaction.response.send_message(err("Nothing is playing right now!"), ephemeral=True)
        if player and player.radio and (vibe := vibe_named(what)) is not None:
            return await self.set_vibe(interaction, vibe)
        if not player or not player.radio:
            if not this:
                return await self.radio.callback(self, interaction, what)
            if await self.join(interaction):
                await self.queue_radio(interaction, song['webpage_url'], include_song=False)
            return
        radio = player.radio
        await interaction.response.defer(ephemeral=True)
        await interaction.edit_original_response(content=f"{icon('tuning')} **Tuning the radio...**")
        songs = await self.songs_like(song) if song and not THIS_ARTIST.fullmatch(what) else []
        if songs:
            name, artists = f"like {song_name(song, 60)}", []
        else:
            try:
                found = await self.find_radio(artist_of(song) or song.get('title') if song else what)
            except Exception as e:
                log.info(f"Could not steer a radio: {e!r}")
                await interaction.edit_original_response(content=err(f"Couldn't find anything for: **{shorten(what, 200)}**"))
                return
            name, artists, songs = found.name, found.recipe.get('artists', []), found.songs
        if player.radio is not radio:
            return await interaction.edit_original_response(content=err("That radio has ended."))
        if song:
            self.taste(interaction.guild.id).like(song)
            self.people.feel(interaction.user.id, song, MORE)
            radio.played(song)  # the ones after these are found from it too
            radio.bias = {other: way for other, way in radio.bias.items() if way > 0 or not about(song, other)}
        for artist in artists:
            if not song:
                self.people.feel(interaction.user.id, {'channel': artist}, MORE)
            radio.bias = {other: way for other, way in radio.bias.items() if plain(other) != plain(artist)} | {artist: 1}
        if song:
            return await self.steered(interaction, f"More {name}", None, self.retune(player, songs[:BATCH * 4]))
        name = shorten(tidy(name), 60)
        about_it = radio_name(radio)
        radio.mix_in(name, found.recipe)
        songs = [dict(other, via=name) for other in songs]
        # Mixed in with what the radio already had, not in place of it: two of these for each of those
        new = {other['id'] for other in songs}
        old = [other for other in [*player.from_radio(), *radio.pool] if other['id'] not in new]
        swapped = self.retune(player, take_turns([songs[::2], songs[1::2], old])[:BATCH * 6])
        coming = [song_name(other, 50) for other in player.from_radio() if other['id'] in new][:3]
        await self.steered(interaction, f"More {name}", '\n'.join(escape(title) for title in coming), swapped,
                           f"added {escape(name)} to the radio", f"Mixed in with {escape(about_it)} from now on")

    @app_commands.command(name="less", description="Skips this song and what's like it, or plays less of an artist")
    @app_commands.describe(what="An artist, \"no more\" and an artist for none at all, or \"this\" for the one that's playing")
    async def less(self, interaction: discord.Interaction, what: str):
        what = LIKE_THIS.sub('', what.strip())
        player = self.players.get(interaction.guild.id)
        if not player or not player.radio:
            return await interaction.response.send_message(err("There's no radio on. Start one with `/radio`."), ephemeral=True)
        radio = player.radio
        if THIS_ONE.fullmatch(what):
            if not player.current:
                return await interaction.response.send_message(err("Nothing is playing right now!"), ephemeral=True)
            return await self.less_like_this(interaction, player, THIS_ARTIST.fullmatch(what))
        none = NONE_OF.match(what)
        what = NONE_OF.sub('', what, count=1) if none else what
        # Something people added comes off again
        added = {plain(more['name']): more for more in radio.recipe.get('added', [])}
        if mine := difflib.get_close_matches(plain(what), added, 1, 0.8):
            more = added[mine[0]]
            radio.leave_out(more['name'])
            if not more['recipe'].get('artists'):  # an artist is also wanted less, below
                await interaction.response.defer(ephemeral=True)
                waiting = [song for song in player.from_radio() if song.get('via') == more['name']]
                self.drop(player, waiting)
                self.changed(player)
                self.keep_radio_going(player)
                name = escape(more['name'])
                return await self.steered(interaction, f"No more {more['name']}", None, 0, f"took {name} off the radio", f"Back to {escape(radio_name(radio))}")
        # Voice control writes names as they sound
        known = {plain(artist_of(song)): artist_of(song) for song in [
            *radio.past, *radio.pool, *([player.current.data] if player.current else [])]}
        close = difflib.get_close_matches(plain(what), known, 1, 0.8)
        if not close and find_genre(what):
            return await interaction.response.send_message(
                err("I can only leave out artists, not a whole genre. Skip what you don't like and I'll learn."), ephemeral=True)
        name = known[close[0]] if close else what
        if not plain(name):
            return await interaction.response.send_message(err("I don't know whose song this is."), ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        self.lean(radio, name, -1 if none else FEWER)
        if close and none:  # not whatever voice control made of it
            self.people.feel(interaction.user.id, {'channel': name}, LESS)
        # One of the waiting ones may stay when they only want less
        waiting = [song['id'] for song in player.from_radio() if about(song, name)]
        await self.steered(interaction, f"{'No more' if none else 'Less'} {shorten(name, 100)}",
                           "I'll leave them off this radio." if none else "They'll still come by now and then.",
                           self.retune(player, later=set(waiting[1:])))

    async def less_like_this(self, interaction, player, whole_artist):
        """Skip the song that's on, leave its artist off the radio, and play songs like it later."""
        radio, song = player.radio, player.current.data
        await interaction.response.defer(ephemeral=True)
        self.learn_dislike(interaction, player, song, LESS)
        artist = artist_of(song)
        # One bad song doesn't end a radio about its artist
        own = not whole_artist and any(about(song, name) for name in radio.recipe.get('artists', []))
        if plain(artist) and not own:
            self.lean(radio, artist, -1)
        swapped = self.retune(player)
        # Before the search below, which can take a few seconds
        if interaction.guild.voice_client:
            player.dropped, player.dropped_radio = [song], None
            player.end_song(by=ended_by(interaction))
            self.changed(player)
        if not whole_artist:
            similar = await self.songs_like(song)
            if player.radio is radio:
                swapped += self.retune(player, later={other['id'] for other in similar
                                                      if not any(about(other, name) for name in radio.recipe.get('artists', []))})
        name = artist if whole_artist and artist else f"like {song_name(song, 60)}"
        await self.steered(interaction, f"Less {name}", "Skipped it. " + (
            f"I'll leave {escape(artist)} off this radio." if plain(artist) and not own else "Songs like it come later."), swapped)

    def lean(self, radio, name, way):
        radio.bias = {other: old for other, old in radio.bias.items() if plain(other) != plain(name)} | {name: way}

    async def songs_like(self, song):
        """What YouTube plays after a song, without the song itself. Empty if it has nothing."""
        try:
            return [other for other in playlist_songs((await song_mix(song['id']))['entries'])[0] if other['id'] != song['id']]
        except Exception as e:
            log.info(f"Could not find songs like one: {e!r}")
            return []

    async def steered(self, interaction, title, text, swapped, did=None, note=None):
        """Say what changed on the radio. A button's goes on the player card."""
        news = f"{swapped} new song{'s' if swapped != 1 else ''} up next" if swapped else None
        if getattr(interaction, 'by_button', False):
            interaction.detail = news
        await announce(interaction, card('radio', who(interaction, escape(title), did or f"asked for {escape(title[0].lower() + title[1:])}"), text, meta(news, note)))
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()

    def retune(self, player, songs=(), later=(), fresh=False):
        """Swap the radio's waiting songs after someone said what they want. Returns how many are new.

        songs: these come first, in place of all that wait. later: ids of songs to put off.
        fresh: nothing that was found before stays.
        Without songs only the unwanted ones are swapped, so the next song is still ready to play.
        """
        radio = player.radio
        everything = songs and (fresh or player.repeat != 'queue')  # on repeat the queue stays
        old = [song for song in player.from_radio() if everything or radio.unwanted(song) or song['id'] in later]
        self.drop(player, old)
        radio.give_back(old)
        if fresh:
            radio.pool = []
        radio.add(songs, front=True)
        radio.put_last(later)
        radio.retry_at = 0
        amount = BATCH if songs else 0
        if fresh or player.repeat != 'queue':
            amount = max(len(old), amount)
        new = radio.take(self.together(player.guild, radio), amount, ahead=() if fresh else {song['id'] for song in songs}) if amount else []
        for song in new:
            player.queue.put_nowait(song)
        self.changed(player)
        return len({song['id'] for song in new} - {song['id'] for song in old})

    async def queue_songs(self, interaction, songs, *, kind, title, name, description, skipped=0, total=None, group=None):
        """Queue several songs as one group and announce them in one message."""
        player = self.get_player(interaction)
        radio = group is not None
        group = group or uuid.uuid4().hex[:8]
        for song in songs:
            song.update(requested_by=interaction.user.display_name, by_voice=getattr(interaction, 'by_voice', False), group=group, group_name=shorten(name, 80))
        player.add(songs)
        added = f"{len(songs)} of {total}" if total and total > len(songs) else str(len(songs))
        embed = card(kind, title, description, None if songs[0]['by_voice'] else meta(queued_by(songs[0])),
                     meta("It keeps going. Change or stop it with Edit radio on the player") if radio else
                     meta(f"{added} song{'' if added == '1' else 's'} added", kind == 'playlist' and len(songs) == PLAYLIST_MAX_SONGS and f"Up to {PLAYLIST_MAX_SONGS} songs at a time",
                          skipped and f"Skipped {skipped} unavailable or over {MAX_LENGTH}"))
        await announce(interaction, embed)

        # The status message was only for the requester; remove it
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        self.changed(player)

    @app_commands.command(name="play", description="Plays a song or playlist from YouTube")
    @app_commands.describe(search="A YouTube song or playlist URL, or a search (use 'random' for a random cached song)")
    async def play(self, interaction: discord.Interaction, search: str):
        """Plays a song."""
        if not interaction.user.voice:
            return await interaction.response.send_message(err('You need to be in a voice channel to play music!'), ephemeral=True)

        # "random": a song from this replica's cache
        chosen = search.lower() != 'random'
        if not chosen:
            cached = [video_id for video_id, _, _ in cached_audio() if os.path.exists(info_file(video_id))]
            random.shuffle(cached)
            info = next((info for info in map(read_info, cached) if info and info.get('webpage_url')
                         and (info.get('duration') or 0) <= LONGEST), None)
            if not info:
                return await interaction.response.send_message(err('No cached songs available!'), ephemeral=True)
            search = info['webpage_url']

        if not await self.join(interaction):
            return

        if is_playlist_url(search):
            await self.queue_playlist(interaction, search)
            return

        # A URL is queued directly; anything else is a search
        if search.startswith(('http://', 'https://')):
            await self.queue_song(interaction, search, **({} if chosen else {'wanted': False}))
            return

        embed = card('searching', "Searching YouTube", f"**{escape(shorten(search, 200))}**")
        scan_msg = await interaction.followup.send(embed=embed)

        try:
            data = await extract_info(f"ytsearch5:{search}", download=False, process=False)
            entries = data.get('entries') or []
            if not entries:
                error_embed = card('error', "Nothing found", f"No results for **{escape(shorten(search, 200))}**. Try another search.")
                await scan_msg.edit(embed=error_embed)
                return

            results = cached_first([{
                'title': entry.get('title', 'Unknown Title'),
                'url': entry.get('url', ''),
                'channel': entry.get('channel') or entry.get('uploader') or '',
                'length': "LIVE" if entry.get('live_status') == 'is_live' else fmt_duration(entry['duration']) if entry.get('duration') else '',
                'is_cached': bool(entry.get('id')) and os.path.exists(info_file(entry['id'])),
            } for entry in entries[:5]])

            view = SearchView(self, interaction.user, results, scan_msg)
            await scan_msg.edit(embed=search_card(search, results), view=view)

        except Exception as e:
            log.warning(f"Search failed: {e}")
            error_embed = card('error', "Search failed", explain(e))
            await scan_msg.edit(embed=error_embed)

    async def play_first(self, interaction, search, front=False):
        """Queue the best match for a search, without asking which one (voice control)."""
        await interaction.edit_original_response(content=f"{icon('searching')} **Looking for** {shorten(search, 200)}")
        try:
            data = await extract_info(f"ytsearch5:{search}", download=False, process=False)
        except Exception as e:
            log.info(f"Search failed: {e}")
            await interaction.edit_original_response(content=err("The search failed. Try again in a moment."))
            return
        songs, _ = playlist_songs(data.get('entries') or [], longest=MAX_SONG_SECONDS)
        if not LONG_ONES.search(search):
            songs.sort(key=lambda song: song['duration'] > LONGEST)
        live = [{'webpage_url': f"https://www.youtube.com/watch?v={entry['id']}"} for entry in data.get('entries') or []
                if entry.get('id') and entry.get('live_status') == 'is_live']
        songs = live + songs if LIVE_ASKED.search(search) else songs + live
        if not songs:
            await interaction.edit_original_response(content=err(f"Couldn't find anything for: **{shorten(search, 200)}**"))
            return
        await self.queue_song(interaction, songs[0]['webpage_url'], **({'front': True} if front else {}))
    async def join(self, interaction):
        """Acknowledge a command and join the user's voice channel. False if that can't be, and then they know why."""
        if await outside(interaction):
            return False
        # Always reply privately; the public messages come later
        try:
            await interaction.response.defer(ephemeral=True)
        except discord.HTTPException as e:
            # 40060: already acknowledged, which is fine
            if e.code != 40060:
                raise

        # Creates the guild's player. Its cards go where it was last used.
        player = self.get_player(interaction)
        player.channel = interaction.channel
        player.active_at = time.monotonic()
        if interaction.guild.voice_client is None:
            # Checked again: the user may have left since the command started
            if not interaction.user.voice:
                await interaction.followup.send(err("You need to be in a voice channel to play music!"))
                return False
            if problem := cannot_join(interaction.user.voice.channel, interaction.guild.me):
                await interaction.followup.send(err(problem), ephemeral=True)
                return False
            connecting_embed = card('loading', f"Joining {interaction.user.voice.channel.name}")
            await interaction.followup.send(embed=connecting_embed, ephemeral=True)
            try:
                await interaction.user.voice.channel.connect()
            except TimeoutError:
                # Discord picks the voice server, and its port may be blocked on the way out
                log.error("Could not reach Discord's voice server (its address is in the 'Voice handshake' line above)")
                await interaction.followup.send(err("I couldn't connect to Discord's voice server. Try again in a moment."),
                                                ephemeral=True)
                return False
            except (discord.ClientException, discord.HTTPException) as e:
                log.error(f"Could not join a voice channel: {e!r}")
                await tell(interaction, "I couldn't join your voice channel. Try again in a moment.")
                return False
            self.bot.dispatch('voice_joined', interaction.guild, interaction.channel, False)

        return True
    @app_commands.command(name="radio", description="Plays songs of a genre, an artist, or like a song")
    @app_commands.describe(song="A genre, artists, a song name or a YouTube link. Leave it out to pick from a list")
    async def radio(self, interaction: discord.Interaction, song: str = ''):
        """Queue a song and similar ones. Without a song, show what to pick from."""
        if not song.strip():
            return await radiomenu.show(self, interaction)
        if not interaction.user.voice:
            return await interaction.response.send_message(err('You need to be in a voice channel to play music!'), ephemeral=True)
        if await self.join(interaction):
            await self.queue_radio(interaction, song)

    @radio.autocomplete('song')
    async def radio_choices(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=label[:100], value=search) for label, _, search in radiomenu.suggestions(self, interaction.guild.id)
                if search and len(search) <= 100 and current.lower() in label.lower()][:25]

    @app_commands.command(name="mytaste", description="Shows only you what I learned you like, and forgets what you want")
    async def mytaste(self, interaction: discord.Interaction):
        await tastecard.show(self, interaction)

    def name_of(self, song):
        return song_name(song, 100)

    @app_commands.command(name="playlist", description="Plays a playlist, by its name or link")
    @app_commands.describe(name="A saved playlist, what to search for on YouTube, or a link to a YouTube playlist")
    async def playlist(self, interaction: discord.Interaction, name: str):
        """Queue a playlist's songs."""
        if not interaction.user.voice:
            return await interaction.response.send_message(err('You need to be in a voice channel to play music!'), ephemeral=True)
        if await self.join(interaction):
            await self.play_playlist(interaction, name)

    async def play_playlist(self, interaction, name):
        """A saved playlist of that name, else one from YouTube."""
        library = self.bot.get_cog('Playlists')
        saved = await library.find(interaction.guild.id, name) if library and not is_playlist_url(name) else None
        if saved:
            await library.play(interaction, saved)
        else:
            await self.queue_playlist(interaction, name)

    @playlist.autocomplete('name')
    async def playlist_choices(self, interaction: discord.Interaction, current: str):
        library = self.bot.get_cog('Playlists')
        return await library.names(interaction, current) if library else []

    @app_commands.command(name="skip", description="Skips the song, or several at once")
    @app_commands.describe(count="How many, or \"song 3\" or \"5-10\" for numbers on the card, \"playlist\" or \"all\"")
    async def skip(self, interaction: discord.Interaction, count: str = '1'):
        """Skip the song, and the ones after it if asked."""
        what = skip_count(count)
        vc = interaction.guild.voice_client
        if not vc or not vc.is_connected():
            return await interaction.response.send_message(err('I\'m not currently playing anything!'), ephemeral=True)
        player = self.get_player(interaction)
        if isinstance(what, list):
            return await self.take_out(interaction, player, find_songs(list(player.queue._queue), count), 'skip', "Skipped")
        several = what in ('playlist', 'radio', 'all')
        if not vc.is_playing() and not vc.is_paused() and not player.loading and not (several and player.radio):
            return await interaction.response.send_message(err('Nothing is playing right now!'), ephemeral=True)

        current = player.current
        skipped = [current.data] if current else [player.loading] if player.loading else []
        songs = list(player.queue._queue)
        group = None
        learn = current and what == 1 and player.position() < EARLY_SECONDS
        if what in ('playlist', 'radio'):
            group = skipped[0].get('group') if skipped else None
            if player.radio and (what == 'radio' or not group):
                group = player.radio.group
            if not group:
                return await interaction.response.send_message(
                    err("This song isn't from a playlist or radio. `/skip all` skips everything."), ephemeral=True)
            dropped = [song for song in songs if song.get('group') == group]
            if skipped and skipped[0].get('group') != group:  # a song someone asked for in between
                skipped = []
        else:
            dropped = songs if what == 'all' else songs[:what - len(skipped)]
        # Before the song stops, or the player would already take the next one
        self.drop(player, dropped)
        ends = bool(skipped)
        skipped += dropped
        player.dropped, player.dropped_radio = skipped, None
        if several:
            player.end_radio(group)
        if learn:
            self.learn_dislike(interaction, player, current.data, SKIPPED)
        if ends:
            if not current:
                player.stop_loading()
            player.end_song(by=ended_by(interaction))
        self.changed(player)

        did = f"skipped {len(skipped)} songs" if len(skipped) > 1 else "skipped a song" if skipped else "stopped the radio"
        embed = card('skip', who(interaction, did.capitalize() if len(skipped) != 1 else "Skipped", did), *song_links(skipped),
                     meta(left(player), len(skipped) > 1 and "`/undo` brings them back"),
                     thumbnail=current.thumbnail if current else None)
        await reply(interaction, embed)

    @skip.autocomplete('count')
    async def skip_choices(self, interaction: discord.Interaction, current: str):
        choices = [('Just this song', '1'), ('The rest of this playlist or radio', 'playlist'), ('Everything in the queue', 'all')]
        if current.strip().isdecimal():
            number = current.strip()
            choices = [(f"{number} songs from here", number), (f"Only song {number}", f"song {number}")]
        elif song_numbers(current):
            choices = [(current.strip()[:100], current.strip()[:100])]
        return [app_commands.Choice(name=name, value=value) for name, value in choices if current.lower() in (name + value).lower()]

    async def take_out(self, interaction, player, songs, kind, did):
        """Take single songs out of the queue and say so. What's playing goes on."""
        if not songs:
            waiting = player.queue.qsize()
            return await interaction.response.send_message(
                err(f"There's no such song: only {waiting} waiting." if waiting else "Nothing is waiting in the queue."), ephemeral=True)
        self.drop(player, songs)
        player.dropped, player.dropped_radio = songs, None
        self.changed(player)
        heading = f"{did} {len(songs)} songs" if len(songs) > 1 else f"{did} a song from the queue"
        await reply(interaction, card(kind, who(interaction, heading, heading[0].lower() + heading[1:]), *song_links(songs),
                                      meta(left(player), "`/undo` brings them back" if len(songs) > 1 else None)))

    def waiting(self, guild_id):
        """What the queue menu offers: (title, key) of everything /jump takes, and (title, song) of each song."""
        player = self.players.get(guild_id)
        songs = list(player.queue._queue) if player else []
        return queue_choices(songs), [(f"{i}. {song_name(song, 90)}", song) for i, song in enumerate(songs, 1)]

    async def remove_songs(self, interaction, songs):
        """Take out exactly these songs, if they still wait."""
        player = self.players.get(interaction.guild.id)
        picked = {id(song) for song in songs}
        songs = [song for song in player.queue._queue if id(song) in picked] if player else []
        if not songs:
            return await interaction.response.send_message(err("That isn't in the queue anymore."), ephemeral=True)
        await self.take_out(interaction, player, songs, 'remove', "Removed")

    def drop(self, player, songs):
        """Take songs out of the queue."""
        gone = {id(song) for song in songs}
        kept = [song for song in player.queue._queue if id(song) not in gone]
        player.queue._queue.clear()
        player.queue._queue.extend(kept)

    @app_commands.command(name="remove", description="Removes a song, or a whole playlist or radio, from the queue")
    @app_commands.describe(item="What to remove: pick from the list, or type numbers like 3 or 5-10")
    async def remove(self, interaction: discord.Interaction, item: str):
        """Remove one item from the queue."""
        player = self.players.get(interaction.guild.id)
        songs = find_songs(list(player.queue._queue), item) if player else None
        if not songs:
            return await interaction.response.send_message(err("That isn't in the queue. Use `/queue` to see what is."), ephemeral=True)
        if not item.startswith('group:'):
            return await self.take_out(interaction, player, songs, 'remove', "Removed")

        title = item_title(songs)
        self.drop(player, songs)
        player.dropped = list(songs)
        # A playlist or radio whose song is playing goes with that song
        group = songs[0].get('group')
        player.dropped_radio = None
        if group:
            player.end_radio(group)
        skip = bool(group and player.current and player.current.data.get('group') == group and interaction.guild.voice_client)
        if skip:
            player.dropped.insert(0, player.current.data)
            player.end_song(by=ended_by(interaction))
        self.changed(player)

        embed = card('remove', who(interaction, "Removed from the queue", "took this out of the queue"), f"**{decorate(title)}**",
                     meta(left(player), skip and "Its current song was skipped too"))
        await reply(interaction, embed)

    @remove.autocomplete('item')
    async def remove_choices(self, interaction: discord.Interaction, current: str):
        player = self.players.get(interaction.guild.id)
        choices = [app_commands.Choice(name=shorten(title, 100), value=key)
                   for title, key in queue_choices(list(player.queue._queue) if player else []) if current.lower() in title.lower()]
        return choices[:25]  # Discord's limit

    @app_commands.command(name="stop", description="Stops the song and clears the queue")
    async def stop(self, interaction: discord.Interaction):
        """Stops playing song and clears the queue."""
        vc = interaction.guild.voice_client

        if not vc or not vc.is_connected():
            return await interaction.response.send_message(err('I\'m not currently connected to a voice channel!'), ephemeral=True)

        player = self.get_player(interaction)
        songs = ([player.current.data] if player.current else [player.loading] if player.loading else []) + list(player.queue._queue)
        if songs:
            player.dropped = songs
            player.end_radio()
        player.radio = None
        player.stop_loading()
        self.drop(player, songs)
        player.end_song(by=ended_by(interaction, "Stopped"))
        self.changed(player)

        embed = card('stop', who(interaction, "Stopped", "stopped the music"), "The queue is cleared. `/undo` brings it back.")
        await reply(interaction, embed)

    @app_commands.command(name="leave", description="Sends me out of the voice channel")
    @app_commands.guild_only()
    async def leave(self, interaction: discord.Interaction):
        """Leave voice. Typed only: voice control could mishear it."""
        guild = interaction.guild
        vc = guild.voice_client
        if not vc:
            return await interaction.response.send_message(err("I'm not in a voice channel."), ephemeral=True)
        here = [member.id for member in vc.channel.members if not member.bot]
        if here and interaction.user.id not in here:
            return await interaction.response.send_message(err("People are listening. Join my voice channel first!"), ephemeral=True)
        player = self.players.get(guild.id)
        waiting = player and (player.current or player.loading or not player.queue.empty())
        # First, as leaving can take longer than Discord waits for an answer
        await reply(interaction, card('stop', who(interaction, "Left", f"sent me out of {escape(vc.channel.name)}"),
                                      waiting and "Next time I'm here, `/undo` brings the queue back."))
        await self.cleanup(guild, "I left the voice channel.")

    @app_commands.command(name="pause", description="Pauses the song")
    async def pause(self, interaction: discord.Interaction):
        player = await self.playing(interaction)
        if not player:
            return
        if player.paused:
            return await interaction.response.send_message(err("It's paused already. `/resume` carries on."), ephemeral=True)
        player.pause()
        self.changed(player)
        await reply(interaction, card(
            'pause', who(interaction, "Paused", "paused the music"), meta(f"At {fmt_duration(player.position())}")), **brief(interaction))

    @app_commands.command(name="resume", description="Carries on with a paused song")
    async def resume(self, interaction: discord.Interaction):
        player = await self.playing(interaction)
        if not player:
            return
        if not player.paused:
            return await interaction.response.send_message(err("It isn't paused."), ephemeral=True)
        if player.current.data.get('is_live'):
            player.current.data['_again'] = True
            await self.move_to(player, 0)  # back to what's on now, not to where it was
        else:
            player.resume()
            self.changed(player)
        await reply(interaction, card('play', who(interaction, "Playing again", "resumed the music")), **brief(interaction))

    async def toggle_pause(self, interaction):
        player = self.players.get(interaction.guild.id)
        command = self.resume if player and player.paused else self.pause
        await command.callback(self, interaction)

    @app_commands.command(name="back", description="Goes back to the song before this one")
    async def back(self, interaction: discord.Interaction):
        player = self.players.get(interaction.guild.id)
        if not player or not player.history or not interaction.guild.voice_client:
            return await interaction.response.send_message(err("There's no song to go back to."), ephemeral=True)
        song = player.history.pop()
        self.taste(interaction.guild.id).like(song)
        self.people.feel(interaction.user.id, song, REPLAYED)
        if player.current:
            player.put_front([song, player.current.data])
            player.end_song(remember=False)
        else:
            player.put_front([song, *player.make_way()])
        self.changed(player)
        await reply(interaction, card(
            'back', who(interaction, "Going back", "went back a song"), *song_links([song]), thumbnail=song.get('thumbnail')))

    async def move_to(self, player, seconds):
        """Start the playing song again from somewhere else."""
        player.put_front([player.current.data])
        player.seek_position = seconds
        player.end_song(remember=False)
        self.changed(player)

    @app_commands.command(name="replay", description="Starts the song over")
    async def replay(self, interaction: discord.Interaction):
        player = await self.playing(interaction)
        if not player:
            return
        title = player.current.data
        self.taste(interaction.guild.id).like(title)
        self.people.feel(interaction.user.id, title, REPLAYED)
        await self.move_to(player, 0)
        await reply(interaction, card(
            'resume', who(interaction, "From the start", "started the song over"), *song_links([title])))

    @app_commands.command(name="seek", description="Moves to another part of the song")
    @app_commands.describe(to="A time like 1:30, or +30 or -30 to move that many seconds")
    async def seek(self, interaction: discord.Interaction, to: str):
        player = await self.playing(interaction)
        if not player:
            return
        if player.current.data.get('is_live'):
            return await interaction.response.send_message(err("This is live, so there's nowhere to jump to."), ephemeral=True)
        seconds = seek_target(to, player.position())
        if seconds is None:
            return await interaction.response.send_message(err("Give a time like `1:30`, `+30` or `-30`."), ephemeral=True)
        if player.current.duration and seconds >= player.current.duration:
            return await interaction.response.send_message(
                err(f"The song is only {fmt_duration(player.current.duration)} long."), ephemeral=True)
        await self.move_to(player, seconds)
        await reply(interaction, card(
            'play', who(interaction, f"Moved to {fmt_duration(seconds)}", f"went to {fmt_duration(seconds)}")), **brief(interaction))

    @app_commands.command(name="jump", description="Plays something from the queue now, and keeps the rest")
    @app_commands.describe(item="What to play: pick from the list, or type its number on the card")
    async def jump(self, interaction: discord.Interaction, item: str):
        player = self.players.get(interaction.guild.id)
        songs = find_songs(list(player.queue._queue), item) if player else None
        if not songs or not interaction.guild.voice_client:
            return await interaction.response.send_message(err("That isn't in the queue. Use `/queue` to see what is."), ephemeral=True)
        title = [f"**{decorate(item_title(songs))}**"] if item.startswith('group:') else song_links(songs)
        self.drop(player, songs)
        player.put_front([*songs, *player.make_way()])
        self.changed(player)
        await reply(interaction, card(
            'skip', who(interaction, "Jumped ahead", "jumped ahead"), *title, meta(left(player))))

    @jump.autocomplete('item')
    async def jump_choices(self, interaction: discord.Interaction, current: str):
        return await self.remove_choices(interaction, current)

    @app_commands.command(name="shuffle", description="Mixes up the queue")
    async def shuffle(self, interaction: discord.Interaction):
        """A playlist or radio stays together, with its songs in a new order."""
        player = self.players.get(interaction.guild.id)
        items = queue_items(player.queue._queue) if player else []
        if sum(map(len, items)) < 2:
            return await interaction.response.send_message(err("There's nothing to shuffle."), ephemeral=True)
        random.shuffle(items)
        for item in items:
            random.shuffle(item)
        player.queue._queue.clear()
        player.queue._queue.extend(song for item in items for song in item)
        self.changed(player)
        await reply(interaction, card(
            'shuffle', who(interaction, "Shuffled the queue", "shuffled the queue"), meta(f"{player.queue.qsize()} songs")), **brief(interaction))

    @app_commands.command(name="repeat", description="Repeats the song or the whole queue")
    async def repeat(self, interaction: discord.Interaction, what: Literal['song', 'queue', 'off'] = 'song'):
        player = await self.playing(interaction)
        if not player:
            return
        if what == 'next':  # the button goes round
            what = {'off': 'song', 'song': 'queue', 'queue': 'off'}[player.repeat]
        player.repeat = what
        self.changed(player)
        heading, did = {'song': ("Repeating this song", "put this song on repeat"), 'queue': ("Repeating the queue", "put the queue on repeat"),
                        'off': ("Repeat is off", "turned repeat off")}[what]
        await reply(interaction, card('repeat', who(interaction, heading, did)), **brief(interaction))

    @app_commands.command(name="volume", description="Sets how loud the music is")
    @app_commands.describe(level="0 to 200. 100 is normal.")
    async def volume(self, interaction: discord.Interaction, level: app_commands.Range[int, 0, 200]):
        await self.change_volume(interaction, level)

    async def change_volume(self, interaction, wanted):
        """wanted: a number, or a word like up, louder or half."""
        player = await self.playing(interaction)
        if not player:
            return
        before = round(player.volume / NORMAL_VOLUME * 100)
        level = new_volume(wanted, before)
        player.set_volume(level)
        self.changed(player)
        await reply(interaction, card(
            'louder' if level >= before else 'quieter', who(interaction, f"Volume {level}%", f"set the volume to {level}%")), **brief(interaction))

    @app_commands.command(name="clear", description="Empties the queue, but lets the song finish")
    async def clear(self, interaction: discord.Interaction):
        player = self.players.get(interaction.guild.id)
        songs = list(player.queue._queue) if player else []
        if not songs and not (player and player.radio):
            return await interaction.response.send_message(err("The queue is empty already."), ephemeral=True)
        self.drop(player, songs)
        player.dropped = songs
        player.end_radio()
        self.changed(player)
        await reply(interaction, card(
            'remove', who(interaction, "Cleared the queue", "cleared the queue"), f"{len(songs)} song{'s' if len(songs) != 1 else ''} removed. `/undo` brings them back." if songs else "The radio is off. `/undo` brings it back."))

    @app_commands.command(name="undo", description="Brings back what was last skipped, stopped, cleared or removed")
    async def undo(self, interaction: discord.Interaction):
        player = self.players.get(interaction.guild.id)
        songs = player.dropped if player and interaction.guild.voice_client else []
        if not songs and not (player and player.dropped_radio):
            return await interaction.response.send_message(err("There's nothing to bring back."), ephemeral=True)
        # Skipped by mistake, so not disliked
        taste = self.taste(interaction.guild.id)
        if songs and songs[0].get('id') in taste.never:
            taste.like(songs[0])
            if player.disliked and player.disliked[1].get('id') == songs[0]['id']:
                self.people.take_back(*player.disliked)
                player.disliked = None
        if player.dropped_radio and not player.radio:
            player.radio = player.dropped_radio
        player.dropped, player.dropped_radio = [], None
        player.put_front(songs)
        self.changed(player)
        await reply(interaction, card(
            'undo', who(interaction, f"Brought back {len(songs)} songs" if len(songs) > 1 else "Brought back" if songs else "The radio is back",
                        f"brought back {f'{len(songs)} songs' if len(songs) > 1 else 'a song' if songs else 'the radio'}"), *song_links(songs),
            meta("Next in the queue" if player.current else None)))

    def queue_card(self, player, lines=None):
        """The playing song and the ones after it. The player card adds lines under the playing song, and lists what's in a radio or playlist."""
        current = player.current
        upcoming = list(player.queue._queue)
        fmt = ""
        total_duration = 0
        if current:
            total_duration += max((current.duration or 0) - player.position(), 0)
            title = link(song_name(current.data, TITLE_SHOWN), current.webpage_url)
            fmt += f"{icon('pause' if player.paused else 'play')} **{title}** • `{length_of(current.data)}`\n"
            if current.data.get('group'):
                fmt += f"-# From {decorate(current.data.get('group_name') or 'a playlist')}\n"
            fmt += ''.join(f"{line}\n" for line in lines or () if line)

        elif player.loading:
            fmt += f"{icon('loading')} **{link(song_name(player.loading, TITLE_SHOWN), player.loading.get('webpage_url'))}** • getting it ready\n"
            fmt += ''.join(f"{line}\n" for line in lines or () if line)

        if upcoming:
            fmt += '---\n' if fmt else ''
            fmt += f"**Up next**{AFTER_STREAM if current and current.data.get('is_live') else ''}\n"
        total_duration += sum(song.get('duration') or 0 for song in upcoming)
        # The numbers count songs, as on the player card, so a playlist or radio has several
        items = queue_items(upcoming)
        shown = 0
        for i, item in enumerate(items):
            title = escape(song_name(item[0], TITLE_SHOWN))
            number = f"{shown + 1}-{shown + len(item)}" if len(item) > 1 else f"{shown + 1}."
            if item[0].get('group'):
                length = fmt_duration(sum(song.get('duration') or 0 for song in item))
                line = f"**{decorate(item_title(item))}** • `{length}`\n"
                if lines is None or len(item) == 1:
                    line = f"`{number}` {line}"
                if lines is not None and len(item) > 1:  # its songs have the numbers
                    line += ''.join(f"`{n}.` {escape(song_name(song, TITLE_SHOWN))} • `{length_of(song)}`\n" for n, song in enumerate(item[:GROUP_SHOWN], shown + 1))
                    line += f"-# and {len(item) - GROUP_SHOWN} more in it\n" if len(item) > GROUP_SHOWN else ''
                else:
                    line += f"-# Next: {title}\n"
            else:
                line = f"`{number}` {title} • `{length_of(item[0])}`\n"
            if i == UP_NEXT_SHOWN or len(fmt) + len(line) > QUEUE_TEXT:  # Leave room for footer
                more = len(upcoming) - shown
                fmt += f"-# and {more} more song{'s' if more != 1 else ''}\n"
                break
            fmt += line
            shown += len(item)

        total_tracks = len(upcoming) + (1 if current or player.loading else 0)
        streams = any(song.get('is_live') for song in [*([current.data] if current else []), *upcoming])
        time_str = None
        if total_duration > 0:
            mins, secs = divmod(int(total_duration), 60)
            time_str = f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m {secs}s"
        return card('queue', "Queue", fmt + '---',
                    meta(f"{total_tracks} song{'s' if total_tracks != 1 else ''}", time_str and f"{time_str} {'without the live streams' if streams else 'left'}",
                         player.radio and "The radio keeps adding more"))

    @app_commands.command(name="queue", description="Shows the queue")
    async def queue_info(self, interaction: discord.Interaction):
        """Show the playing song and the ones waiting after it."""
        vc = interaction.guild.voice_client
        if not vc or not vc.is_connected():
            return await interaction.response.send_message(err('I\'m not currently connected to a voice channel!'), ephemeral=True)

        player = self.players.get(interaction.guild.id)
        current = player.current if player else None
        upcoming = list(player.queue._queue) if player else []
        if not current and not upcoming and not (player and player.loading):
            empty_embed = card('queue', "The queue is empty", "Add something with `/play` or `/radio`.")
            return await reply(interaction, empty_embed)

        await reply(interaction, self.queue_card(player))

    @app_commands.command(name="stats", description="Shows listeners, songs played and cached, across every server")
    async def stats_info(self, interaction: discord.Interaction):
        await self.send_stats(interaction)

    @app_commands.command(name="cache", description="Shows cache statistics (the same as /stats)")
    async def cache_info(self, interaction: discord.Interaction):
        await self.send_stats(interaction)

    async def send_stats(self, interaction):
        """Totals over every server and both bots, then this replica's own cache."""
        await interaction.response.defer()
        usage, totals = await asyncio.gather(self.song_store.usage() if self.song_store else asyncio.sleep(0),
                                             self.stats.totals())
        cache_size, cached = cache_stats()
        songs, size = usage or (cached, cache_size)
        lines = [
            f"{icon('mic')} **{totals['listeners']}** listening now, **{totals['most']}** at most",
            f"{icon('music')} **{totals['played']:,}** song{'s' if totals['played'] != 1 else ''} played since <t:{int(totals['since'])}:D>",
            f"{icon('cache')} **{songs:,}** songs cached, {fmt_size(size)}",
            f"{icon('done')} **{totals['servers']}** server{'s' if totals['servers'] != 1 else ''}",
        ]
        largest = sorted(cached_audio(), key=lambda song: song[2], reverse=True)[:5]
        if largest:
            lines.append("\n**Largest songs**")
            for i, (video_id, filename, song_size) in enumerate(largest, 1):
                info = read_info(video_id) or {}
                title = shorten(info.get('title', filename), 43)
                lines.append(f"`{i}.` {title} • `{fmt_duration(info.get('duration'))}` • {fmt_size(song_size)}")
        await reply(interaction, card(
            'queue', "Don'Ju stats", *lines,
            meta(f"This copy of the bot has {cached} of those songs at hand", fmt_size(cache_size))))

    @app_commands.command(name="playing", description="Shows the currently playing song")
    async def now_playing(self, interaction: discord.Interaction):
        """Shows the currently playing song."""
        if not interaction.user.voice:
            return await interaction.response.send_message(err('You need to be in a voice channel to see what\'s playing!'), ephemeral=True)

        player = self.players.get(interaction.guild.id)
        if not player or not player.current:
            return await interaction.response.send_message(err('Nothing is currently playing!'), ephemeral=True)

        # The player card has everything; bring it down here
        await player.show_card(repost=True)
        source = player.current
        if source:
            await interaction.response.send_message(
                f"{icon('play')} Now playing **{link(source.title, source.webpage_url)}**", ephemeral=True, suppress_embeds=True)
        else:
            await interaction.response.send_message(err('Nothing is currently playing!'), ephemeral=True)

async def setup(bot):
    os.makedirs('songs', exist_ok=True)
    await bot.add_cog(Music(bot))
