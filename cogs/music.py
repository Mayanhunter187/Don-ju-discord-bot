import discord
from discord import app_commands, ui
from discord.ext import commands
import asyncio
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
from urllib.parse import parse_qs, urlencode, urlsplit

import metrics
import songstore
import youtube
from genres import find_genre
from phrases import skip_count
from stats import Stats
from style import card, decorate, err, icon, meta, progress_bar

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
RADIO_MIN_SECONDS = 60
# A playlist asked for by name: how many search results to try, and the fewest songs one needs
PLAYLIST_TRIES = 3
PLAYLIST_FOUND_MIN = 3
# A genre radio starts from this many hour-long mixes of it: what YouTube puts next
# to those stays in the genre, next to a hit it drifts off to other hits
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

# Songs longer than this are refused
MAX_SONG_SECONDS = 600

# A playlist or radio adds at most this many songs
RADIO_MAX_SONGS = 25
PLAYLIST_MAX_SONGS = 100

# Fields of a song's info dict kept in the saved queue. The full dict is
# hundreds of KB, too big for the ConfigMap the queue is saved to.
STATE_SONG_KEYS = ('id', 'ext', 'title', 'webpage_url', 'duration', 'thumbnail',
                   'uploader', 'requested_by', 'by_voice', '_resume_position', 'group', 'group_name')

SKIPPED_SHOWN = 5  # how many titles /skip lists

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
    """m:ss, or ? when the length is unknown (live streams have none)."""
    if seconds is None:
        return "?"
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"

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

def link(title, url):
    return f"[{title}]({url})" if url else title

def check_length(song):
    """Refuse songs longer than MAX_SONG_SECONDS."""
    duration = song.get('duration')
    if duration and duration > MAX_SONG_SECONDS:
        raise ValueError(err(f"**That song is too long.** It's {fmt_duration(duration)}, and the limit is "
                             f"{MAX_SONG_SECONDS // 60} minutes."))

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

def playlist_songs(entries, limit=RADIO_MAX_SONGS):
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
        if not entry.get('id') or not duration or duration > MAX_SONG_SECONDS:
            skipped += 1
            continue
        songs.append({
            'id': entry['id'],
            'title': entry.get('title') or 'Unknown Title',
            'webpage_url': f"https://www.youtube.com/watch?v={entry['id']}",
            'duration': duration,
        })
    return songs, skipped

def plain(text):
    """Letters and digits only, so "bass nectar" is "Bassnectar"."""
    return re.sub(r'[\W_]+', '', text or '').lower()

def by_artist(entry, artist):
    return plain((entry.get('channel') or '').removesuffix(' - Topic')) == plain(artist)

def find_artist(search, entries):
    """The artist a search names, going by whose channel the results are on, or None if it names a song."""
    channels = Counter((entry.get('channel') or '').removesuffix(' - Topic') for entry in entries)
    channel, results = channels.most_common(1)[0] if channels else ('', 0)
    # Close is enough: voice control writes names as they sound
    alike = difflib.SequenceMatcher(None, plain(search), plain(channel)).ratio()
    return channel if results >= 2 and alike >= 0.85 else None

def artist_mix(artist, found, mixes):
    """An artist's songs and similar ones, taking turns, without repeats."""
    own, similar, seen = [], [], set()
    # One from each mix in turn, so no single song decides the rest
    for entry in [*found, *(entry for row in itertools.zip_longest(*mixes) for entry in row if entry)]:
        title = plain(re.sub(r'[(\[].*?[)\]]', '', entry.get('title') or '')).replace(plain(artist), '') or entry.get('id')
        if not RADIO_MIN_SECONDS <= (entry.get('duration') or 0) <= MAX_SONG_SECONDS or title in seen or entry['id'] in seen:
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
        if RADIO_MIN_SECONDS <= (entry.get('duration') or 0) <= MAX_SONG_SECONDS and channels[channel] < GENRE_SONGS_PER_CHANNEL:
            channels[channel] += 1
            songs.append(entry)
    songs = songs[:RADIO_MAX_SONGS]
    random.shuffle(songs)
    return songs

async def announce(interaction, embed, what):
    """Tell the channel what was queued. Voice control adds it to the card with what was said."""
    if getattr(interaction, 'by_voice', False):
        await interaction.announce(embed, what)
    else:
        await interaction.channel.send(embed=embed)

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
        return song.get('title') or 'Unknown Title'
    return f"{song.get('group_name') or 'Playlist'} ({len(item)} song{'s' if len(item) != 1 else ''})"

def find_item(items, choice):
    """The queue item a /remove argument means: a key, or the number shown by /queue."""
    for item in items:
        if item_key(item) == choice:
            return item
    if choice.strip().isdecimal() and 1 <= int(choice) <= len(items):
        return items[int(choice) - 1]
    return None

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
        with open(info_file(video_id)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None

def song_facts(song):
    """What YouTube says about a song. A queue restored after a restart doesn't keep it, the song's info.json does."""
    return song if song.get('view_count') is not None else read_info(song.get('id')) or song

def artist_line(song):
    """Artist and album, or the channel it's on."""
    facts = song_facts(song)
    artist = ', '.join((facts.get('artists') or [])[:3]) or facts.get('artist') or facts.get('channel') or facts.get('uploader')
    if not artist:
        return None
    line = discord.utils.escape_markdown(shorten(artist.removesuffix(' - Topic'), 100))
    if facts.get('album'):
        line += f"  •  *{discord.utils.escape_markdown(shorten(facts['album'], 100))}*"
    return line

def queued_by(song):
    """Who asked for a song, and whether they said it or typed it."""
    if not song.get('requested_by'):
        return None
    name = discord.utils.escape_markdown(song['requested_by'])
    return f"{icon('mic')} Queued by **{name}** with their voice" if song.get('by_voice') else f"Queued by **{name}**"

def add_song_stats(embed, song, plays):
    """Views, likes and so on, three to a row. What YouTube doesn't say is left out."""
    facts = song_facts(song)
    for name, key in (('Views', 'view_count'), ('Likes', 'like_count'), ('Comments', 'comment_count'),
                      ('Subscribers', 'channel_follower_count')):
        if facts.get(key) is not None:
            embed.add_field(name=name, value=fmt_count(facts[key]))
    uploaded = str(facts.get('upload_date') or '')
    if facts.get('release_year'):
        embed.add_field(name='Released', value=str(facts['release_year']))
    elif re.fullmatch(r'\d{8}', uploaded):
        embed.add_field(name='Uploaded', value=f"{uploaded[:4]}-{uploaded[4:6]}-{uploaded[6:]}")
    if plays:
        embed.add_field(name="Played by Don'Ju", value=f"{plays} time{'s' if plays != 1 else ''}")
    return embed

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
        if seek_offset > 0:
            options['before_options'] = f"-ss {seek_offset:.1f}"
        return cls(discord.FFmpegPCMAudio(ytdl.prepare_filename(data), **options),
                   data=data, is_cached=is_cached, origin=origin)

class MusicPlayer:
    def __init__(self, bot, guild, channel):
        self.bot = bot
        self.guild = guild
        self.channel = channel
        self.queue = asyncio.Queue()  # info dicts of the songs waiting
        self.next = asyncio.Event()

        self.volume = .5
        self.current = None
        self.playback_start_time = None  # Track when playback started
        self.seek_position = 0  # Position to seek to when resuming (in seconds)
        self.resumed_from_state = False  # set when the queue was restored after a restart
        self.quiet_start = False  # set after a live handover: nobody needs to hear about it
        self.save_task = None  # Saves state every 10s while a song plays

        self.task = self.bot.loop.create_task(self.player_loop())

    async def player_loop(self):
        await self.bot.wait_until_ready()

        while not self.bot.is_closed():
            self.next.clear()

            try:
                # Wait for the next song; after 5 minutes with nothing queued, leave
                async with asyncio.timeout(300):
                    song = await self.queue.get()
            except TimeoutError:
                return self.destroy(self.guild)

            # Only the first song after a restart starts partway in
            start_at, self.seek_position = self.seek_position, 0
            try:
                # Local cache, then the shared song store, then YouTube
                origin = await self.bot.get_cog("Music").fetch_song(song)
                source = YTDLSource.create_from_data(song, is_cached=origin != 'download',
                                                     seek_offset=start_at, origin=origin)
            except ValueError as e:
                await self.channel.send(f"{e}")
                continue
            except Exception as e:
                log.warning(f"Error converting data: {e}")
                await self.channel.send(err(f"Couldn't play that song: {e}"))
                continue

            self.current = source
            source.volume = self.volume

            try:
                def after_callback(error):
                    if error:
                        log.debug(f"Player error: {error}")
                    self.bot.loop.call_soon_threadsafe(self.next.set)

                self.playback_start_time = time.time() - start_at
                self.guild.voice_client.play(source, after=after_callback)
                metrics.SONGS_PLAYED.labels(source.origin).inc()
                if not start_at:  # not one picked up after a restart
                    self.bot.get_cog("Music").stats.song_started(song.get('id'))

                # Set bot status to "Listening to [Song Name]"
                await self.bot.change_presence(activity=discord.Activity(type=discord.ActivityType.listening, name=source.title))

                # The first song after a restart says where it picked up, if not from the start
                resume_position = song.get('_resume_position', 0)
                resumed = self.resumed_from_state and resume_position > 0
                embed = card('play', "Now playing", f"**{link(source.title, source.webpage_url)}**",
                             artist_line(song), queued_by(song),
                             meta(fmt_duration(source.duration) if source.duration else None,
                                  "From the cache" if source.is_cached else "New download",
                                  resumed and f"Picked up at {fmt_duration(resume_position)}"),
                             image=source.thumbnail)
                add_song_stats(embed, song, self.bot.get_cog("Music").stats.plays(song.get('id')))
                self.resumed_from_state = False

                if not self.quiet_start:
                    await self.channel.send(embed=embed)
                self.quiet_start = False

                # Save the queue and position every 10 seconds while the song plays
                async def periodic_save():
                    await asyncio.sleep(10)
                    while self.guild.voice_client and self.guild.voice_client.is_playing():
                        self.bot.get_cog("Music").save_state()
                        await asyncio.sleep(10)

                # A skip within 10s would otherwise leave the old loop running too
                if self.save_task:
                    self.save_task.cancel()
                self.save_task = self.bot.loop.create_task(periodic_save())

                # Get the next song ready while this one plays
                self.bot.get_cog("Music").prefetch_next(self)
            except Exception as e:
                log.warning(f"Error starting playback: {e}")
                await self.channel.send(err(f"Couldn't start that song: {e}"))
                self.next.set()  # Ensure we don't get stuck

            await self.next.wait()
            # Make sure the FFmpeg process is cleaned up
            try:
                source.cleanup()
            except Exception as e:
                log.debug(f"Error cleaning up source: {e}")
            self.current = None
            await self.bot.get_cog("Music").set_default_status()
            self.bot.get_cog("Music").save_state()

    def destroy(self, guild):
        # Cleanup via the Cog
        cog = self.bot.get_cog("Music")
        if cog:
            return self.bot.loop.create_task(cog.cleanup(guild))

class SearchButton(ui.Button):
    def __init__(self, title, url, is_cached, cog, interaction_user):
        # Cached songs are green, new downloads blue; labels hold 80 characters
        style = discord.ButtonStyle.green if is_cached else discord.ButtonStyle.blurple
        emoji = icon('cache' if is_cached else 'music')
        super().__init__(style=style, label=shorten(title, 80), emoji=emoji)
        self.video_url = url
        self.cog = cog
        self.interaction_user = interaction_user

    async def callback(self, interaction: discord.Interaction):
        # Only the requester can click
        if interaction.user != self.interaction_user:
            return await interaction.response.send_message("This search menu is not for you!", ephemeral=True)
        await interaction.response.defer()
        await self.cog.queue_song(interaction, self.video_url)

class SearchView(ui.View):
    def __init__(self, cog, interaction_user):
        super().__init__(timeout=60)
        self.cog = cog
        self.interaction_user = interaction_user

    @ui.button(label="Cancel", style=discord.ButtonStyle.gray)
    async def cancel_button(self, interaction: discord.Interaction, button: ui.Button):
        # Only the requester can cancel
        if interaction.user != self.interaction_user:
            return await interaction.response.send_message(err("This search menu is not for you!"), ephemeral=True)
        # Remove the search menu; it may be gone already
        with contextlib.suppress(discord.NotFound):
            await interaction.response.defer()
            await interaction.delete_original_response()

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
        self.stats_task = None
        self.voice_rooms = {}  # guild id -> where voice control is on (cogs/voice.py)
        self.cleanup_partial_files()
        metrics.QUEUE_LENGTH.set_function(lambda: sum(p.queue.qsize() for p in list(self.players.values())))
        metrics.VOICE_CONNECTIONS.set_function(lambda: len(self.bot.voice_clients))
        metrics.LISTENERS.set_function(self.stats.listeners)
        metrics.CACHE_BYTES.set_function(lambda: cache_stats()[0])
        metrics.CACHE_SONGS.set_function(lambda: cache_stats()[1])

    async def cog_load(self):
        if self.store.kube:
            self.store_task = asyncio.create_task(self.store.run())

    async def cog_unload(self):
        for task in (self.store_task, self.stats_task):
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
        await asyncio.gather(self.store.flush(), *(self.leave_voice(vc) for vc in list(self.bot.voice_clients)))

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
            return await self._fetch_song(info)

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

    def save_state(self):
        """Save each guild's queue, the playing song first with how far into it we are."""
        if self.frozen:
            return
        state = {}
        for guild_id, player in self.players.items():
            queue_list = []
            if player.current:
                current = trim_song(player.current.data)
                elapsed = time.time() - player.playback_start_time if player.playback_start_time else 0
                current['_resume_position'] = round(elapsed, 1)
                queue_list.append(current)
            queue_list.extend(trim_song(song) for song in player.queue._queue)

            # Only save if there's something in the queue
            if queue_list:
                room = self.voice_rooms.get(guild_id)
                state[guild_id] = {
                    'voice_channel': player.guild.voice_client.channel.id if player.guild.voice_client else None,
                    'text_channel': player.channel.id,
                    'queue': queue_list,
                    'voice_control': {'off': sorted(room.off), 'told': sorted(room.told)} if room else None,
                }

        self.store.save(state)

    async def load_state(self):
        """Restore the saved queues after a restart, and say so in each guild's channel."""
        await self.bot.wait_until_ready()
        try:
            state = await self.store.load()

            for guild_id, data in state.items():
                guild = self.bot.get_guild(int(guild_id))
                queue = data['queue']
                if not guild or not queue:
                    continue
                voice_channel = guild.get_channel(data['voice_channel'])
                text_channel = guild.get_channel(data['text_channel'])
                if not (voice_channel and text_channel):
                    continue

                if not guild.voice_client or not guild.voice_client.is_connected():
                    try:
                        await voice_channel.connect()
                    except Exception as e:
                        log.warning(f"Failed to reconnect voice: {e}")
                        continue

                player = self.players.get(guild.id)
                if player is None:
                    player = self.players[guild.id] = MusicPlayer(self.bot, guild, text_channel)
                for song in queue:
                    await player.queue.put(song)
                # The first song was playing; pick it up where it was
                player.seek_position = queue[0].get('_resume_position', 0)
                self.bot.dispatch('playback_restored', guild, text_channel, data.get('voice_control'))
                if self.bot.warmed_up:
                    # A live handover is a short gap in the song; don't announce it
                    player.quiet_start = True
                    log.info(f"Took over {len(queue)} song(s) in {guild.name}")
                    continue
                player.resumed_from_state = True

                # Up to 10 songs, the first with where it resumes
                lines = []
                for i, song in enumerate(queue[:10], 1):
                    title = shorten(song.get('title', 'Unknown'), 50)
                    if i == 1 and '_resume_position' in song:
                        lines.append(f"`{i}.` {title} `(resuming at {fmt_duration(song['_resume_position'])})`")
                    else:
                        lines.append(f"`{i}.` {title}")
                if len(queue) > 10:
                    lines.append(f"\n*...and {len(queue) - 10} more songs*")

                resume_embed = card('resume', "I'm back", "Picking up where we left off.\n", '\n'.join(lines),
                                    meta(f"{len(queue)} song{'s' if len(queue) != 1 else ''} in the queue"))
                await text_channel.send(embed=resume_embed)

                log.info(f"Restored {len(queue)} queued song(s) in {guild.name}")
        except Exception as e:
            log.warning(f"Error loading state: {e}")

    async def cleanup(self, guild):
        """Leave voice in a guild and drop its player."""
        if guild.voice_client:
            await guild.voice_client.disconnect()
        self.players.pop(guild.id, None)

        # Reset status if no other guilds are playing
        if not any(p.guild.voice_client and p.guild.voice_client.is_playing() for p in self.players.values()):
            await self.set_default_status()

    async def set_default_status(self):
        """Sets the bot's status to the default 'The Don'ju'."""
        await self.bot.change_presence(activity=discord.Game(name="The Don'ju | /help"))

    @commands.Cog.listener()
    async def on_ready(self):
        """Sets default status when cog is ready."""
        await self.set_default_status()
        # on_ready fires again on every gateway reconnect; only restore once
        if not self.state_loaded:
            self.state_loaded = True
            # During a handover this replica connects before it's in charge
            await self.bot.active.wait()
            self.stats_task = asyncio.create_task(self.stats.run())
            await self.load_state()

    def get_player(self, interaction):
        """The guild's player, created (bound to this text channel) if there isn't one."""
        try:
            player = self.players[interaction.guild.id]
        except KeyError:
            player = MusicPlayer(interaction.client, interaction.guild, interaction.channel)
            self.players[interaction.guild.id] = player
        return player

    async def queue_song(self, interaction: discord.Interaction, query: str):
        """Look a song up by URL and add it to the guild's queue."""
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
                await interaction.edit_original_response(content=err(f"Couldn't find that song: {e}"))
                return

            # The lookup names the song's file, which may be cached after all
            filename = ytdl.prepare_filename(data)
            is_cache_hit = os.path.exists(filename) or bool(self.song_store and await self.song_store.exists(filename))
            kind = 'cache' if is_cache_hit else 'download'
            await interaction.edit_original_response(content=flavor(kind, data.get('title', query)))

        try:
            check_length(data)
            player = self.get_player(interaction)
            data['requested_by'] = interaction.user.display_name
            data['by_voice'] = getattr(interaction, 'by_voice', False)

            # Check if this will play immediately or be queued
            vc = interaction.guild.voice_client
            will_play_immediately = player.queue.empty() and (not vc or not vc.is_playing())

            await player.queue.put(data)

            by_voice = data['by_voice']
            if not will_play_immediately or by_voice:
                # Download it while it waits its turn
                if not is_cache_hit and not will_play_immediately:
                    self.bot.loop.create_task(self.prefetch(data))

                embed = card('added', "Added to the queue", f"**{link(data['title'], data['webpage_url'])}**",
                             artist_line(data), None if by_voice else queued_by(data),
                             meta(not by_voice and data.get('view_count') is not None and f"{fmt_count(data['view_count'])} views",
                                  not by_voice and data.get('like_count') is not None and f"{fmt_count(data['like_count'])} likes"),
                             meta(fmt_duration(data['duration']) if data.get('duration') else None,
                                  "Playing now" if will_play_immediately else f"#{player.queue.qsize()} in the queue",
                                  "Cached" if is_cache_hit else "Downloading"),
                             thumbnail=data.get('thumbnail'))
                if by_voice:
                    add_song_stats(embed, data, self.stats.plays(data.get('id')))
                await announce(interaction, embed, "play a song" if will_play_immediately else "queue up a song")

            # The status message was only for the requester; remove it
            try:
                await interaction.delete_original_response()
            except Exception:
                # Fallback if delete fails (e.g. too old), just edit to empty
                await interaction.edit_original_response(content=f"{icon('done')} Queued", embed=None, view=None)

            self.save_state()

        except ValueError as e:
            await interaction.edit_original_response(content=f"{e}")
        except Exception as e:
            await interaction.edit_original_response(content=err(f"Something went wrong: {e}"))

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
            songs, skipped = playlist_songs(data['entries'], PLAYLIST_MAX_SONGS)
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
                message = f"No playable songs in that playlist (the limit is {MAX_SONG_SECONDS // 60} minutes per song)."
            await interaction.edit_original_response(content=err(message))
            return

        await self.queue_songs(interaction, songs, kind='playlist', title="Playlist added",
                               name=f"📃 {data.get('title') or 'Playlist'}",
                               description=f"**{link(shorten(data.get('title') or 'Playlist', 200), data.get('webpage_url'))}**",
                               skipped=skipped, total=data.get('playlist_count'))

    async def queue_radio(self, interaction: discord.Interaction, search: str, include_song=True):
        """Queue a song and similar ones, from the Mix YouTube makes for it."""
        await interaction.edit_original_response(content=f"{icon('tuning')} **Tuning the radio...**", view=None, embed=None)
        try:
            if search.startswith(('http://', 'https://')):
                video_id = youtube_video_id(search)
                if not video_id:
                    await interaction.edit_original_response(content=err("That isn't a link to a YouTube song."))
                    return
            else:
                genre = find_genre(search)
                if genre and await self.queue_genre_radio(interaction, genre):
                    return
                found = (await extract_info(f"ytsearch10:{search}", download=False, process=False)).get('entries')
                if not found:
                    await interaction.edit_original_response(content=err(f"Couldn't find anything for: **{shorten(search, 200)}**"))
                    return
                artist = find_artist(search, found)
                if artist and await self.queue_artist_radio(interaction, artist, found):
                    return
                video_id = found[0]['id']
            url = f"https://www.youtube.com/watch?v={video_id}"
            data = await song_mix(video_id)
        except Exception as e:
            log.info(f"Could not make a radio: {e}")
            await interaction.edit_original_response(content=err("Couldn't get similar songs from YouTube. Try again or pick another song."))
            return

        songs, skipped = playlist_songs(data['entries'])
        # Without a Mix, YouTube gives nothing or just the song itself
        if not any(song['id'] != video_id for song in songs):
            await interaction.edit_original_response(content=err("YouTube has no similar songs for that one. Try another song."))
            return
        if not include_song:
            songs = [song for song in songs if song['id'] != video_id]
        seed = next((entry for entry in data['entries'] if entry.get('id') == video_id), {})
        name = shorten(seed.get('title') or data.get('title') or 'that song', 200)
        await self.queue_songs(interaction, songs, kind='radio', title="Radio added", name=f"📻 {name}",
                               description=f"Songs like **{link(name, url)}**", skipped=skipped)

    async def queue_genre_radio(self, interaction, genre):
        """Queue songs of a genre, different ones each time. False if YouTube has too few."""
        data = await extract_info(f"ytsearch20:best {genre} songs mix", download=False, process=False)
        seeds = [entry['id'] for entry in data.get('entries') or []
                 if (entry.get('duration') or 0) >= GENRE_MIX_SECONDS]
        seeds = random.sample(seeds, min(GENRE_SEEDS, len(seeds)))
        mixes = await asyncio.gather(*(song_mix(video_id) for video_id in seeds), return_exceptions=True)
        songs, _ = playlist_songs(genre_mix([mix['entries'] for mix in mixes if not isinstance(mix, BaseException)]))
        if len(songs) < 5:
            return False
        await self.queue_songs(interaction, songs, kind='radio', title=f"{genre} radio added", name=f"📻 {genre}",
                               description=f"**{genre}** songs, different ones each time", skipped=0)
        return True

    async def queue_artist_radio(self, interaction, artist, found):
        """Queue an artist's songs mixed with similar ones. False if YouTube has too little of them."""
        own = [entry for entry in found if by_artist(entry, artist)]
        seeds = [entry['id'] for entry in own if RADIO_MIN_SECONDS <= (entry.get('duration') or 0) <= MAX_SONG_SECONDS]
        mixes = await asyncio.gather(*(song_mix(video_id) for video_id in seeds[:ARTIST_SEEDS]), return_exceptions=True)
        mixes = [mix['entries'] for mix in mixes if not isinstance(mix, BaseException)]
        songs, _ = playlist_songs(artist_mix(artist, own, mixes))
        if not mixes or len(songs) < 2:
            return False
        name = discord.utils.escape_markdown(artist)
        await self.queue_songs(interaction, songs, kind='radio', title="Artist radio added", name=f"📻 {artist}",
                               description=f"**{name}** and similar artists", skipped=0)
        return True

    async def queue_songs(self, interaction, songs, *, kind, title, name, description, skipped, total=None):
        """Queue several songs as one group and announce them in one message."""
        player = self.get_player(interaction)
        was_empty = player.queue.empty()
        group = uuid.uuid4().hex[:8]
        for song in songs:
            song.update(requested_by=interaction.user.display_name, by_voice=getattr(interaction, 'by_voice', False), group=group, group_name=shorten(name, 80))
            player.queue.put_nowait(song)
        # A song already playing has nothing after it to prefetch until now
        if player.current and was_empty:
            self.prefetch_next(player)

        added = f"{len(songs)} of {total}" if total and total > len(songs) else str(len(songs))
        embed = card(kind, title, description, None if songs[0]['by_voice'] else queued_by(songs[0]),
                     meta(f"{added} song{'' if added == '1' else 's'} added"),
                     meta(kind == 'playlist' and len(songs) == PLAYLIST_MAX_SONGS and f"Up to {PLAYLIST_MAX_SONGS} songs at a time",
                          skipped and f"Skipped {skipped} unavailable or over {MAX_SONG_SECONDS // 60} minutes"))
        await announce(interaction, embed, f"queue up a {kind}")

        # The status message was only for the requester; remove it
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        self.save_state()

    @app_commands.command(name="play", description="Plays a song or playlist from YouTube")
    @app_commands.describe(search="A YouTube song or playlist URL, or a search (use 'random' for a random cached song)")
    async def play(self, interaction: discord.Interaction, search: str):
        """Plays a song."""
        if not interaction.user.voice:
            return await interaction.response.send_message(err('You need to be in a voice channel to play music!'), ephemeral=True)

        # "random": a song from this replica's cache
        if search.lower() == 'random':
            cached = [video_id for video_id, _, _ in cached_audio() if os.path.exists(info_file(video_id))]
            random.shuffle(cached)
            info = next((info for info in map(read_info, cached) if info and info.get('webpage_url')), None)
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
            await self.queue_song(interaction, search)
            return

        embed = card('searching', "Searching YouTube", f"**{search}**")
        scan_msg = await interaction.followup.send(embed=embed)

        try:
            data = await extract_info(f"ytsearch5:{search}", download=False, process=False)
            entries = data.get('entries') or []
            if not entries:
                error_embed = card('error', "Nothing found", f"No results for **{search}**. Try another search.")
                await scan_msg.edit(embed=error_embed)
                return

            results = cached_first([{
                'title': entry.get('title', 'Unknown Title'),
                'url': entry.get('url', ''),
                'is_cached': bool(entry.get('id')) and os.path.exists(info_file(entry['id'])),
            } for entry in entries[:5]])

            # One button per row, so the results read top to bottom
            view = SearchView(self, interaction.user)
            for row, song in enumerate(results):
                button = SearchButton(song['title'], song['url'], song['is_cached'], self, interaction.user)
                button.row = row
                view.add_item(button)

            results_embed = card('search', "Pick a song", f"Results for **{search}**",
                                 meta("Green ones are cached and start at once"),
                                 thumbnail=entries[0].get('thumbnail'))
            await scan_msg.edit(embed=results_embed, view=view)

        except Exception as e:
            error_embed = card('error', "Search failed", "Something went wrong. Try again in a moment.",
                               meta(shorten(str(e), 200)))
            await scan_msg.edit(embed=error_embed)

    async def play_first(self, interaction, search):
        """Queue the best match for a search, without asking which one (voice control)."""
        await interaction.edit_original_response(content=f"{icon('searching')} **Looking for** {shorten(search, 200)}")
        try:
            data = await extract_info(f"ytsearch5:{search}", download=False, process=False)
        except Exception as e:
            log.info(f"Search failed: {e}")
            await interaction.edit_original_response(content=err("The search failed. Try again in a moment."))
            return
        songs, _ = playlist_songs(data.get('entries') or [])
        if not songs:
            await interaction.edit_original_response(content=err(f"Couldn't find anything for: **{shorten(search, 200)}**"))
            return
        await self.queue_song(interaction, songs[0]['webpage_url'])

    async def join(self, interaction):
        """Acknowledge a command and join the user's voice channel. False if they left it."""
        # Always reply privately; the public messages come later
        try:
            await interaction.response.defer(ephemeral=True)
        except discord.HTTPException as e:
            # 40060: already acknowledged, which is fine
            if e.code != 40060:
                raise

        # Creates the guild's player, bound to this text channel
        self.get_player(interaction)

        if interaction.guild.voice_client is None:
            # Checked again: the user may have left since the command started
            if not interaction.user.voice:
                await interaction.followup.send(err("You need to be in a voice channel to play music!"))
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

        return True

    @app_commands.command(name="radio", description="Plays songs of a genre, an artist, or like a song")
    @app_commands.describe(song="A genre, an artist, a song name, or a YouTube song URL")
    async def radio(self, interaction: discord.Interaction, song: str):
        """Queue a song and similar ones."""
        if not interaction.user.voice:
            return await interaction.response.send_message(err('You need to be in a voice channel to play music!'), ephemeral=True)
        if await self.join(interaction):
            await self.queue_radio(interaction, song)

    @app_commands.command(name="playlist", description="Plays a playlist, by its name or link")
    @app_commands.describe(name="What to search for on YouTube, or a link to a YouTube playlist")
    async def playlist(self, interaction: discord.Interaction, name: str):
        """Queue a playlist's songs."""
        if not interaction.user.voice:
            return await interaction.response.send_message(err('You need to be in a voice channel to play music!'), ephemeral=True)
        if await self.join(interaction):
            await self.queue_playlist(interaction, name)

    @app_commands.command(name="skip", description="Skips the song, or several at once")
    @app_commands.describe(count="A number counting the song that's playing, \"playlist\" (or radio) for the rest of it, or \"all\"")
    async def skip(self, interaction: discord.Interaction, count: str = '1'):
        """Skip the song, and the ones after it if asked."""
        what = skip_count(count)
        vc = interaction.guild.voice_client
        if not vc or not vc.is_connected():
            return await interaction.response.send_message(err('I\'m not currently playing anything!'), ephemeral=True)
        if not vc.is_playing() and not vc.is_paused():
            return await interaction.response.send_message(err('Nothing is playing right now!'), ephemeral=True)

        player = self.get_player(interaction)
        current = player.current
        skipped = [(current.title, current.webpage_url)] if current else []
        songs = list(player.queue._queue)
        if what == 'playlist':
            group = current.data.get('group') if current else None
            if not group:
                return await interaction.response.send_message(
                    err("This song isn't from a playlist or radio. `/skip all` skips everything."), ephemeral=True)
            dropped = [song for song in songs if song.get('group') == group]
        else:
            dropped = songs if what == 'all' else songs[:what - len(skipped)]
        # Before the song stops, or the player would already take the next one
        gone = {id(song) for song in dropped}
        player.queue._queue.clear()
        player.queue._queue.extend(song for song in songs if id(song) not in gone)
        skipped += [(song.get('title') or 'Unknown Title', song.get('webpage_url')) for song in dropped]
        queue_size = player.queue.qsize()

        vc.stop()
        self.save_state()

        titles = [f"**{link(shorten(title, 100), url)}**" for title, url in skipped[:SKIPPED_SHOWN]]
        if len(skipped) > SKIPPED_SHOWN:
            titles.append(f"and {len(skipped) - SKIPPED_SHOWN} more")
        embed = card('skip', f"Skipped {len(skipped)} songs" if len(skipped) > 1 else "Skipped", *titles,
                     meta(f"Skipped by {interaction.user.mention}",
                          f"{queue_size} left in the queue" if queue_size else "The queue is empty now"),
                     thumbnail=current.thumbnail if current else None)
        await interaction.response.send_message(embed=embed)

    @skip.autocomplete('count')
    async def skip_choices(self, interaction: discord.Interaction, current: str):
        choices = [('Just this song', '1'), ('The rest of this playlist or radio', 'playlist'), ('Everything in the queue', 'all')]
        if current.strip().isdecimal():
            choices = [(f"{current.strip()} songs", current.strip())]
        return [app_commands.Choice(name=name, value=value) for name, value in choices if current.lower() in (name + value).lower()]

    def remove_item(self, player, item):
        """Take an item's songs out of the queue. True if it's a group whose song is
        playing, which should then be skipped too."""
        removed = {id(song) for song in item}
        kept = [song for song in player.queue._queue if id(song) not in removed]
        player.queue._queue.clear()
        player.queue._queue.extend(kept)
        # What was going to play next may have changed
        if player.current:
            self.prefetch_next(player)
        group = item[0].get('group')
        return bool(group and player.current and player.current.data.get('group') == group)

    @app_commands.command(name="remove", description="Removes a song, or a whole playlist or radio, from the queue")
    @app_commands.describe(item="What to remove: pick from the list, or type its number from /queue")
    async def remove(self, interaction: discord.Interaction, item: str):
        """Remove one item from the queue."""
        player = self.players.get(interaction.guild.id)
        songs = find_item(queue_items(player.queue._queue), item) if player else None
        if not songs:
            return await interaction.response.send_message(err("That isn't in the queue. Use `/queue` to see what is."), ephemeral=True)

        vc = interaction.guild.voice_client
        title = item_title(songs)
        skip = self.remove_item(player, songs)
        if skip and vc:
            vc.stop()
        self.save_state()

        embed = card('remove', "Removed from the queue", f"**{decorate(title)}**",
                     meta(f"Removed by {interaction.user.mention}", f"{player.queue.qsize()} left in the queue",
                          skip and "Its current song was skipped too"))
        await interaction.response.send_message(embed=embed)

    @remove.autocomplete('item')
    async def remove_choices(self, interaction: discord.Interaction, current: str):
        player = self.players.get(interaction.guild.id)
        choices = []
        for i, item in enumerate(queue_items(player.queue._queue) if player else [], 1):
            label = shorten(f"{i}. {item_title(item)}", 100)
            if current.lower() in label.lower():
                choices.append(app_commands.Choice(name=label, value=item_key(item)))
        return choices[:25]  # Discord's limit

    @app_commands.command(name="stop", description="Stops the song and clears the queue")
    async def stop(self, interaction: discord.Interaction):
        """Stops playing song and clears the queue."""
        vc = interaction.guild.voice_client

        if not vc or not vc.is_connected():
            return await interaction.response.send_message(err('I\'m not currently connected to a voice channel!'), ephemeral=True)

        player = self.get_player(interaction)
        while not player.queue.empty():
            player.queue.get_nowait()
        vc.stop()

        embed = card('stop', "Stopped", "The queue is cleared.", meta(f"Stopped by {interaction.user.mention}"))
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="queue", description="Shows the queue")
    async def queue_info(self, interaction: discord.Interaction):
        """Show the playing song and the ones waiting after it."""
        vc = interaction.guild.voice_client
        if not vc or not vc.is_connected():
            return await interaction.response.send_message(err('I\'m not currently connected to a voice channel!'), ephemeral=True)

        player = self.players.get(interaction.guild.id)
        current = player.current if player else None
        upcoming = list(player.queue._queue) if player else []
        if not current and not upcoming:
            empty_embed = card('queue', "The queue is empty", "Add something with `/play` or `/radio`.")
            return await interaction.response.send_message(embed=empty_embed)

        fmt = ""
        total_duration = 0
        if current:
            total_duration += current.duration or 0
            title = link(shorten(current.title, 48), current.webpage_url)
            fmt += f"{icon('play')} **{title}** • `{fmt_duration(current.duration)}`\n\n"

        if upcoming:
            fmt += "**Up next**\n"
        total_duration += sum(song.get('duration') or 0 for song in upcoming)
        items = queue_items(upcoming)
        for i, item in enumerate(items):
            song = item[0]
            title = link(shorten(song.get('title') or 'Unknown Title', 48), song.get('webpage_url'))
            if song.get('group'):
                length = fmt_duration(sum(s.get('duration') or 0 for s in item))
                line = f"`{i + 1}.` **{decorate(item_title(item))}** • `{length}`\n-# Next: {title}\n"
            else:
                line = f"`{i + 1}.` {title} • `{fmt_duration(song.get('duration'))}`\n"
            if len(fmt) + len(line) > 3800:  # Leave room for footer
                fmt += f"\n*...and {len(items) - i} more*"
                break
            fmt += line

        total_tracks = len(upcoming) + (1 if current else 0)
        time_str = None
        if total_duration > 0:
            mins, secs = divmod(int(total_duration), 60)
            time_str = f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m {secs}s"
        embed = card('queue', "Queue", fmt,
                     meta(f"{total_tracks} song{'s' if total_tracks != 1 else ''}", time_str))
        await interaction.response.send_message(embed=embed)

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
        await interaction.followup.send(embed=card(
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

        source = player.current
        bar = None
        if source.duration:
            position = int(time.time() - player.playback_start_time) if player.playback_start_time else 0
            bar = (f"{progress_bar(position, source.duration)}\n"
                   f"`{fmt_duration(position)} / {fmt_duration(source.duration)}`")
        embed = card('play', "Now playing", f"**{link(source.title, source.webpage_url)}**",
                     artist_line(source.data), queued_by(source.data), bar,
                     meta("From the cache" if source.is_cached else "New download"),
                     image=source.thumbnail)
        add_song_stats(embed, source.data, self.stats.plays(source.data.get('id')))
        await interaction.response.send_message(embed=embed)

async def setup(bot):
    os.makedirs('songs', exist_ok=True)
    await bot.add_cog(Music(bot))
