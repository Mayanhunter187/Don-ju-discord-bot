import discord
from discord import app_commands, ui
from discord.ext import commands
import asyncio
import contextlib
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
from urllib.parse import parse_qs, urlsplit

import metrics
import songstore
import youtube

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
PLAYLIST_MAX_SONGS = 25

# Fields of a song's info dict kept in the saved queue. The full dict is
# hundreds of KB, too big for the ConfigMap the queue is saved to.
STATE_SONG_KEYS = ('id', 'ext', 'title', 'webpage_url', 'duration', 'thumbnail',
                   'uploader', 'requested_by', '_resume_position', 'group', 'group_name')

# Set by the bot when a song is queued, so a lookup must not overwrite them
QUEUE_KEYS = ('requested_by', '_resume_position', 'group', 'group_name')

FLAVOR_TEXTS = {
    "download": [
        "⬇️ **Intercepting transmission...** Downloading `{query}`...",
        "📡 **Acquiring signal...** Fetching `{query}`...",
        "👾 **Decoding matrix...** Downloading `{query}`...",
        "⚡ **Charging capacitors...** Getting `{query}` ready...",
    ],
    "cache": [
        "💿 **Dusting off the vinyl...** Found `{query}` in cache!",
        "💾 **Loading from memory banks...** `{query}` is ready!",
        "📼 **Rewinding tape...** `{query}` found locally!",
        "📦 **Unboxing archives...** `{query}` is cached!",
    ],
}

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

def shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 3] + "..."

def link(title, url):
    return f"[{title}]({url})" if url else title

def check_length(song):
    """Refuse songs longer than MAX_SONG_SECONDS."""
    duration = song.get('duration')
    if duration and duration > MAX_SONG_SECONDS:
        raise ValueError(f"❌ **Song Too Long**: This video is {int(duration // 60)}m {int(duration % 60):02d}s, "
                         f"but the limit is {MAX_SONG_SECONDS // 60} minutes. Please choose a shorter song.")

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

def playlist_songs(entries):
    """The playable songs of a playlist, up to PLAYLIST_MAX_SONGS, and how many were passed over.

    Private and deleted videos and live streams have no length. The songs hold
    only what the playlist page shows; Music.resolve looks up the rest.
    """
    songs = []
    skipped = 0
    for entry in entries:
        if len(songs) == PLAYLIST_MAX_SONGS:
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
                await self.channel.send(f'Error creating audio source: {e}')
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

                # Set bot status to "Listening to [Song Name]"
                await self.bot.change_presence(activity=discord.Activity(type=discord.ActivityType.listening, name=source.title))

                embed = discord.Embed(title="Now Playing", description=f"[{source.title}]({source.webpage_url})", color=discord.Color.purple())
                if source.thumbnail:
                    embed.set_image(url=source.thumbnail)
                if source.duration:
                    embed.add_field(name="Duration", value=fmt_duration(source.duration), inline=True)
                embed.add_field(name="Source", value="💾 Cached" if source.is_cached else "☁️ New", inline=True)
                if source.requested_by:
                    embed.add_field(name="Requested By", value=source.requested_by, inline=True)

                # The first song after a restart says where it picked up, if not from the start
                resume_position = song.get('_resume_position', 0)
                if self.resumed_from_state and resume_position > 0:
                    embed.set_footer(text=f"🔄 Resumed after bot restart at {fmt_duration(resume_position)}")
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
                await self.channel.send(f"Error starting playback: {e}")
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
        emoji = "💾" if is_cached else "☁️"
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

    @ui.button(label="Cancel", style=discord.ButtonStyle.red, emoji="❌")
    async def cancel_button(self, interaction: discord.Interaction, button: ui.Button):
        # Only the requester can cancel
        if interaction.user != self.interaction_user:
            return await interaction.response.send_message("❌ This search menu is not for you!", ephemeral=True)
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
        self.cleanup_partial_files()
        metrics.QUEUE_LENGTH.set_function(lambda: sum(p.queue.qsize() for p in list(self.players.values())))
        metrics.VOICE_CONNECTIONS.set_function(lambda: len(self.bot.voice_clients))
        metrics.CACHE_BYTES.set_function(lambda: cache_stats()[0])
        metrics.CACHE_SONGS.set_function(lambda: cache_stats()[1])

    async def cog_load(self):
        if self.store.kube:
            self.store_task = asyncio.create_task(self.store.run())

    async def cog_unload(self):
        if self.store_task:
            self.store_task.cancel()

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
                state[guild_id] = {
                    'voice_channel': player.guild.voice_client.channel.id if player.guild.voice_client else None,
                    'text_channel': player.channel.id,
                    'queue': queue_list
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

                resume_embed = discord.Embed(
                    title="🔄 Bot Resumed",
                    description="I'm back! Resuming playback from where we left off...",
                    color=discord.Color.blue()
                )
                resume_embed.add_field(name="📋 Queue Status", value=f"**{len(queue)}** song(s) queued", inline=False)
                resume_embed.add_field(name="🎵 Up Next", value="\n".join(lines), inline=False)
                resume_embed.set_footer(text="▶️ Starting playback now")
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
            initial_msg = random.choice(FLAVOR_TEXTS["cache"]).format(query=data.get('title', query))
        else:
            initial_msg = f"🔗 **Establishing Connection...**\n\nAccessing: `{query}`"

        # Works for both deferred commands and button clicks
        try:
            await interaction.edit_original_response(content=initial_msg, view=None, embed=None)
        except discord.NotFound:
            await interaction.followup.send(initial_msg)

        if not is_cache_hit:
            try:
                data = await song_info(query)
            except Exception as e:
                await interaction.edit_original_response(content=f"Error finding song: {e}")
                return

            # The lookup names the song's file, which may be cached after all
            filename = ytdl.prepare_filename(data)
            is_cache_hit = os.path.exists(filename) or bool(self.song_store and await self.song_store.exists(filename))
            texts = FLAVOR_TEXTS["cache" if is_cache_hit else "download"]
            await interaction.edit_original_response(content=random.choice(texts).format(query=data.get('title', query)))

        try:
            check_length(data)
            player = self.get_player(interaction)
            data['requested_by'] = interaction.user.name

            # Check if this will play immediately or be queued
            vc = interaction.guild.voice_client
            will_play_immediately = player.queue.empty() and (not vc or not vc.is_playing())

            await player.queue.put(data)

            if not will_play_immediately:
                # Download it while it waits its turn
                if not is_cache_hit:
                    self.bot.loop.create_task(self.prefetch(data))

                embed = discord.Embed(title="Queued", description=f"[{data['title']}]({data['webpage_url']})", color=discord.Color.green())
                if data.get('thumbnail'):
                    embed.set_image(url=data['thumbnail'])
                if data.get('duration'):
                    embed.add_field(name="Duration", value=fmt_duration(data['duration']))
                embed.add_field(name="Position in Queue", value=f"#{player.queue.qsize()}", inline=True)
                embed.add_field(name="Requested By", value=interaction.user.mention, inline=True)
                embed.set_footer(text="💾 Instant Load (Cached)" if is_cache_hit else "☁️ New Download")
                await interaction.channel.send(embed=embed)

            # The status message was only for the requester; remove it
            try:
                await interaction.delete_original_response()
            except Exception:
                # Fallback if delete fails (e.g. too old), just edit to empty
                await interaction.edit_original_response(content="✅ Queued", embed=None, view=None)

            self.save_state()

        except ValueError as e:
            await interaction.edit_original_response(content=f"{e}")
        except Exception as e:
            await interaction.edit_original_response(content=f"An error occurred: {e}")

    async def queue_playlist(self, interaction: discord.Interaction, url: str):
        """Add a playlist's songs to the guild's queue."""
        await interaction.edit_original_response(content="📃 **Reading the playlist...**", view=None, embed=None)
        try:
            data = await playlist_info(url)
        except Exception as e:
            log.info(f"Could not read a playlist: {e}")
            await interaction.edit_original_response(
                content="❌ Couldn't read that playlist. It has to be public or unlisted, not private.")
            return

        songs, skipped = playlist_songs(data['entries'])
        if not songs:
            await interaction.edit_original_response(
                content=f"❌ No playable songs in that playlist (the limit is {MAX_SONG_SECONDS // 60} minutes per song).")
            return

        await self.queue_songs(interaction, songs, title="📃 Playlist Queued",
                               name=f"📃 {data.get('title') or 'Playlist'}",
                               description=f"**{link(shorten(data.get('title') or 'Playlist', 200), data.get('webpage_url'))}**",
                               skipped=skipped, total=data.get('playlist_count'))

    async def queue_radio(self, interaction: discord.Interaction, search: str):
        """Queue a song and similar ones, from the Mix YouTube makes for it."""
        await interaction.edit_original_response(content="📻 **Tuning the radio...**", view=None, embed=None)
        try:
            if search.startswith(('http://', 'https://')):
                video_id = youtube_video_id(search)
                if not video_id:
                    await interaction.edit_original_response(content="❌ That isn't a link to a YouTube song.")
                    return
            else:
                found = (await extract_info(f"ytsearch1:{search}", download=False, process=False)).get('entries')
                if not found:
                    await interaction.edit_original_response(content=f"❌ Couldn't find anything for: **{shorten(search, 200)}**")
                    return
                video_id = found[0]['id']
            url = f"https://www.youtube.com/watch?v={video_id}"
            # RD + a video id is the Mix that starts from that video
            data = await playlist_info(f"{url}&list=RD{video_id}")
        except Exception as e:
            log.info(f"Could not make a radio: {e}")
            await interaction.edit_original_response(content="❌ Couldn't get similar songs from YouTube. Try again or pick another song.")
            return

        songs, skipped = playlist_songs(data['entries'])
        # Without a Mix, YouTube gives nothing or just the song itself
        if not any(song['id'] != video_id for song in songs):
            await interaction.edit_original_response(content="❌ YouTube has no similar songs for that one. Try another song.")
            return
        seed = next((entry for entry in data['entries'] if entry.get('id') == video_id), {})
        name = shorten(seed.get('title') or data.get('title') or 'that song', 200)
        await self.queue_songs(interaction, songs, title="📻 Radio Queued", name=f"📻 {name}",
                               description=f"Songs like **{link(name, url)}**", skipped=skipped)

    async def queue_songs(self, interaction, songs, *, title, name, description, skipped, total=None):
        """Queue several songs as one group and announce them in one message."""
        player = self.get_player(interaction)
        was_empty = player.queue.empty()
        group = uuid.uuid4().hex[:8]
        for song in songs:
            song.update(requested_by=interaction.user.name, group=group, group_name=shorten(name, 80))
            player.queue.put_nowait(song)
        # A song already playing has nothing after it to prefetch until now
        if player.current and was_empty:
            self.prefetch_next(player)

        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.green()
        )
        added = f"{len(songs)} of {total}" if total and total > len(songs) else str(len(songs))
        embed.add_field(name="Songs Added", value=added, inline=True)
        embed.add_field(name="Requested By", value=interaction.user.mention, inline=True)
        notes = []
        if len(songs) == PLAYLIST_MAX_SONGS:
            notes.append(f"Up to {PLAYLIST_MAX_SONGS} songs at a time")
        if skipped:
            notes.append(f"Skipped {skipped} unavailable or over {MAX_SONG_SECONDS // 60} minutes")
        if notes:
            embed.set_footer(text=" • ".join(notes))
        await interaction.channel.send(embed=embed)

        # The status message was only for the requester; remove it
        with contextlib.suppress(discord.HTTPException):
            await interaction.delete_original_response()
        self.save_state()

    @app_commands.command(name="play", description="Plays a song or playlist from YouTube")
    @app_commands.describe(search="A YouTube song or playlist URL, or a search (use 'random' for a random cached song)")
    async def play(self, interaction: discord.Interaction, search: str):
        """Plays a song."""
        if not interaction.user.voice:
            return await interaction.response.send_message('❌ You need to be in a voice channel to play music!', ephemeral=True)

        # "random": a song from this replica's cache
        if search.lower() == 'random':
            cached = [video_id for video_id, _, _ in cached_audio() if os.path.exists(info_file(video_id))]
            random.shuffle(cached)
            info = next((info for info in map(read_info, cached) if info and info.get('webpage_url')), None)
            if not info:
                return await interaction.response.send_message('❌ No cached songs available!', ephemeral=True)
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

        embed = discord.Embed(
            title="🔍 Searching YouTube",
            description=f"**Query:** {search}\n\n🔄 Scanning YouTube's library...",
            color=discord.Color.blue()
        )
        embed.set_footer(text="⚡ This usually takes just a few seconds")
        scan_msg = await interaction.followup.send(embed=embed)

        try:
            data = await extract_info(f"ytsearch5:{search}", download=False, process=False)
            entries = data.get('entries') or []
            if not entries:
                error_embed = discord.Embed(
                    title="❌ No Results Found",
                    description=f"Couldn't find anything for: **{search}**\n\n💡 Try a different search term!",
                    color=discord.Color.red()
                )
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

            results_embed = discord.Embed(
                title="🎵 Select a Song",
                description="Cached songs are shown first:",
                color=discord.Color.blue()
            )
            if entries[0].get('thumbnail'):
                results_embed.set_thumbnail(url=entries[0]['thumbnail'])
            results_embed.set_footer(text="🟢 Cached (Instant) | 🔵 New Download")
            await scan_msg.edit(embed=results_embed, view=view)

        except Exception as e:
            error_embed = discord.Embed(
                title="⚠️ Search Error",
                description="Something went wrong while searching.\n\n💡 Try again in a moment!",
                color=discord.Color.orange()
            )
            error_embed.add_field(name="🔍 Error Details", value=f"```{str(e)[:200]}```", inline=False)
            await scan_msg.edit(embed=error_embed)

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
                await interaction.followup.send("❌ You need to be in a voice channel to play music!")
                return False
            connecting_embed = discord.Embed(
                title="🔗 Establishing Connection",
                description=f"**Joining:** {interaction.user.voice.channel.name}\n\n🎵 Getting ready to play music...",
                color=discord.Color.green()
            )
            connecting_embed.set_footer(text="✅ Connected! Ready to play")
            await interaction.followup.send(embed=connecting_embed, ephemeral=True)
            await interaction.user.voice.channel.connect()

        return True

    @app_commands.command(name="radio", description="Plays a song and similar ones after it")
    @app_commands.describe(song="A YouTube song URL, or a song name to search for")
    async def radio(self, interaction: discord.Interaction, song: str):
        """Queue a song and similar ones."""
        if not interaction.user.voice:
            return await interaction.response.send_message('❌ You need to be in a voice channel to play music!', ephemeral=True)
        if await self.join(interaction):
            await self.queue_radio(interaction, song)

    @app_commands.command(name="skip", description="Skips the song")
    async def skip(self, interaction: discord.Interaction):
        """Skip the song."""
        vc = interaction.guild.voice_client
        if not vc or not vc.is_connected():
            return await interaction.response.send_message('❌ I\'m not currently playing anything!', ephemeral=True)
        if not vc.is_playing() and not vc.is_paused():
            return await interaction.response.send_message('❌ Nothing is playing right now!', ephemeral=True)

        player = self.get_player(interaction)
        current = player.current
        queue_size = player.queue.qsize()

        vc.stop()
        self.save_state()

        embed = discord.Embed(
            title="⏭️ Song Skipped",
            description=f"**{link(current.title, current.webpage_url)}**" if current else "**Unknown**",
            color=discord.Color.orange()
        )
        if current and current.thumbnail:
            embed.set_thumbnail(url=current.thumbnail)
        if current and current.duration:
            embed.add_field(name="⏱️ Duration", value=fmt_duration(current.duration), inline=True)
        embed.add_field(name="👤 Skipped By", value=interaction.user.mention, inline=True)
        embed.add_field(name="📋 Songs in Queue", value=f"{queue_size} remaining", inline=True)
        embed.set_footer(text="▶️ Playing next song now" if queue_size > 0 else "Queue is now empty")
        await interaction.response.send_message(embed=embed)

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
            return await interaction.response.send_message("❌ That isn't in the queue. Use `/queue` to see what is.", ephemeral=True)

        vc = interaction.guild.voice_client
        title = item_title(songs)
        skip = self.remove_item(player, songs)
        if skip and vc:
            vc.stop()
        self.save_state()

        embed = discord.Embed(title="🗑️ Removed from Queue", description=f"**{title}**", color=discord.Color.orange())
        embed.add_field(name="👤 Removed By", value=interaction.user.mention, inline=True)
        embed.add_field(name="📋 Songs in Queue", value=f"{player.queue.qsize()} remaining", inline=True)
        if skip:
            embed.set_footer(text="⏭️ Its current song was skipped too")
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
            return await interaction.response.send_message('❌ I\'m not currently connected to a voice channel!', ephemeral=True)

        player = self.get_player(interaction)
        while not player.queue.empty():
            player.queue.get_nowait()
        vc.stop()

        embed = discord.Embed(
            title="⏹️ Playback Stopped",
            description=f"Stopped by {interaction.user.mention}\nQueue cleared.",
            color=discord.Color.red()
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="queue", description="Shows the queue")
    async def queue_info(self, interaction: discord.Interaction):
        """Show the playing song and the ones waiting after it."""
        vc = interaction.guild.voice_client
        if not vc or not vc.is_connected():
            return await interaction.response.send_message('❌ I\'m not currently connected to a voice channel!', ephemeral=True)

        player = self.players.get(interaction.guild.id)
        current = player.current if player else None
        upcoming = list(player.queue._queue) if player else []
        if not current and not upcoming:
            empty_embed = discord.Embed(
                title="📭 Queue is Empty",
                description="No songs are currently queued.\n\n💡 Use `/play` to add some tracks!",
                color=discord.Color.light_gray()
            )
            return await interaction.response.send_message(embed=empty_embed)

        fmt = ""
        total_duration = 0
        if current:
            total_duration += current.duration or 0
            title = link(shorten(current.title, 48), current.webpage_url)
            fmt += f"▶️ **Now Playing:** {title} • `{fmt_duration(current.duration)}`\n\n"

        if upcoming:
            fmt += "**Up Next:**\n"
        total_duration += sum(song.get('duration') or 0 for song in upcoming)
        items = queue_items(upcoming)
        for i, item in enumerate(items):
            song = item[0]
            title = link(shorten(song.get('title') or 'Unknown Title', 48), song.get('webpage_url'))
            if song.get('group'):
                length = fmt_duration(sum(s.get('duration') or 0 for s in item))
                line = f"`{i + 1}.` **{item_title(item)}** • `{length}`\n-# Next: {title}\n"
            else:
                line = f"`{i + 1}.` {title} • `{fmt_duration(song.get('duration'))}`\n"
            if len(fmt) + len(line) > 3800:  # Leave room for footer
                fmt += f"\n*...and {len(items) - i} more*"
                break
            fmt += line

        total_tracks = len(upcoming) + (1 if current else 0)
        embed = discord.Embed(
            title=f'📜 Queue — {total_tracks} Track{"s" if total_tracks != 1 else ""}',
            description=fmt,
            color=discord.Color.blue()
        )
        if total_duration > 0:
            mins, secs = divmod(int(total_duration), 60)
            time_str = f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m {secs}s"
            embed.set_footer(text=f"⏱️ Total Duration: {time_str}")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="cache", description="Shows cache statistics")
    async def cache_info(self, interaction: discord.Interaction):
        """Show how many songs this replica has cached, and the largest ones."""
        if not os.path.exists('songs'):
            return await interaction.response.send_message('❌ Cache directory not found!', ephemeral=True)

        total_size, total_songs = cache_stats()
        if total_size >= 1024**3:
            size_str = f"{total_size / 1024**3:.2f} GB"
        elif total_size >= 1024**2:
            size_str = f"{total_size / 1024**2:.2f} MB"
        else:
            size_str = f"{total_size / 1024:.2f} KB"

        embed = discord.Embed(
            title="💾 Cache Statistics",
            description=f"**{total_songs}** songs cached\n**{size_str}** total size",
            color=discord.Color.green()
        )

        largest = sorted(cached_audio(), key=lambda song: song[2], reverse=True)[:5]
        if largest:
            lines = []
            for i, (video_id, filename, size) in enumerate(largest, 1):
                info = read_info(video_id) or {}
                title = shorten(info.get('title', filename), 43)
                lines.append(f"`{i}.` {title} • `{fmt_duration(info.get('duration'))}` • {size / 1024**2:.1f} MB")
            embed.add_field(name="📊 Largest Files", value="\n".join(lines), inline=False)

        embed.set_footer(text="💡 Use /play to cache more songs automatically")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="playing", description="Shows the currently playing song")
    async def now_playing(self, interaction: discord.Interaction):
        """Shows the currently playing song."""
        if not interaction.user.voice:
            return await interaction.response.send_message('❌ You need to be in a voice channel to see what\'s playing!', ephemeral=True)

        player = self.players.get(interaction.guild.id)
        if not player or not player.current:
            return await interaction.response.send_message('❌ Nothing is currently playing!', ephemeral=True)

        source = player.current
        embed = discord.Embed(title="Now Playing", description=f"[{source.title}]({source.webpage_url})", color=discord.Color.purple())
        if source.thumbnail:
            embed.set_image(url=source.thumbnail)
        if source.duration:
            position = int(time.time() - player.playback_start_time) if player.playback_start_time else 0
            embed.add_field(name="Duration", value=f"{fmt_duration(position)} / {fmt_duration(source.duration)}", inline=True)
        if source.requested_by:
            embed.add_field(name="Requested By", value=source.requested_by, inline=True)
        embed.set_footer(text="💾 Playing from Cache" if source.is_cached else "☁️ New Download")
        await interaction.response.send_message(embed=embed)

async def setup(bot):
    os.makedirs('songs', exist_ok=True)
    await bot.add_cog(Music(bot))
