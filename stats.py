"""Totals across every server, and across both bots.

Each bot keeps a small stats-<bot id>.json in the song store they share: songs
played since it started counting, the most listeners at once, and who's
listening now (numbers only). The /stats card adds them up.
"""
import asyncio
import logging
import time

log = logging.getLogger(__name__)

SAVE_EVERY = 60
LIVE_SECONDS = 180  # another bot's current numbers count if they're this fresh
PREFIX = 'stats-'

class Stats:
    def __init__(self, bot, store):
        self.bot = bot
        self.store = store  # the song store, or None
        self.loaded = store is None
        self.saved = {'played': 0, 'most': 0, 'since': time.time()}
        self.played = 0  # since the last save
        self.most = 0

    def song_started(self):
        self.played += 1

    def channels(self):
        """Voice channels the bot is in, and how many people are in each."""
        return {str(vc.channel.id): sum(not member.bot for member in vc.channel.members)
                for vc in self.bot.voice_clients}

    def listeners(self):
        return sum(self.channels().values())

    def current(self):
        self.most = max(self.most, self.listeners())
        return {
            'played': self.saved['played'] + self.played,
            'most': max(self.saved['most'], self.most),
            'since': self.saved['since'],
            'channels': self.channels(),
            'servers': [str(guild.id) for guild in self.bot.guilds],
            'at': time.time(),
        }

    @property
    def key(self):
        return f'{PREFIX}{self.bot.user.id}.json'

    async def save(self):
        """Write the totals. Never before the old ones were read, or they'd be lost."""
        if self.store is None:
            return
        if not self.loaded:
            found, saved = await self.store.read_json(self.key)
            if not found:
                return  # the store is down; try again later
            self.saved.update(saved or {})
            self.loaded = True
        counted = self.played
        data = self.current()
        if await self.store.write_json(self.key, data):
            self.saved.update(played=data['played'], most=data['most'])
            self.played -= counted

    async def run(self):
        while True:
            try:
                await self.save()
            except Exception as e:
                log.warning(f"Could not save the stats: {e!r}")
            await asyncio.sleep(SAVE_EVERY)

    async def totals(self):
        """Everything added up over the bots."""
        bots = [self.current()]
        if self.store:
            bots += [data for key, data in (await self.store.read_all_json(PREFIX)).items() if key != self.key]
        live = [data for data in bots if time.time() - data.get('at', 0) < LIVE_SECONDS]
        channels = {}
        for data in live:  # both bots may be in the same channel
            channels.update(data.get('channels', {}))
        return {
            'listeners': sum(channels.values()),
            'servers': len({server for data in bots for server in data.get('servers', [])}),
            'played': sum(data.get('played', 0) for data in bots),
            'most': max(data.get('most', 0) for data in bots),
            'since': min(data.get('since', time.time()) for data in bots),
        }
