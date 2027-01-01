import discord
from discord.ext import commands
from discord import app_commands
import asyncio
import importlib
import logging
import math
import os
import signal
import socket
import subprocess
import sys
import time
from dotenv import load_dotenv
from prometheus_client import start_http_server

import metrics
from kube import KubeClient
from leader import LeaderElector
from pressed import WENT_WRONG, tell
from state import StateStore
import style
import youtube

# Load environment variables
load_dotenv()
TOKEN = os.getenv('DISCORD_TOKEN')
LEASE_NAME = os.getenv('LEASE_NAME', 'don-ju-leader')
STATE_CONFIGMAP = os.getenv('STATE_CONFIGMAP', 'don-ju-state')
METRICS_PORT = int(os.getenv('METRICS_PORT', 8000))
# Touched every few seconds; the pod's probes restart it if this goes stale
HEARTBEAT_FILE = '/tmp/heartbeat'

logging.basicConfig(
    level=os.getenv('LOG_LEVEL', 'INFO').upper(),
    format='%(asctime)s %(levelname)s %(name)s: %(message)s',
)
log = logging.getLogger('don-ju')

class CommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction):
        # During a handover both replicas are connected and get every command;
        # only the active one answers
        if not self.client.active.is_set():
            return False
        # Discord hides them in direct messages; a copy it hasn't updated yet may still send one
        if not interaction.guild:
            if interaction.type is discord.InteractionType.application_command:
                await tell(interaction, "I only work in a server. Use this in one of its channels.")
            return False
        return True

class MusicBot(commands.Bot):
    def __init__(self, state_store):
        # Slash commands only, so no message content intent and no text prefix
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default(),
                         tree_cls=CommandTree, allowed_contexts=app_commands.AppCommandContext(guild=True))
        self.state_store = state_store
        self.sync_task = None
        self.icons_task = None
        self.start_task = None
        self.active = asyncio.Event()  # set while this replica is the one in charge
        self.warmed_up = False  # connected before taking over, so playback barely stops

    def connect_to_discord(self):
        """Log in, in the background, unless that was already started."""
        if self.start_task is None:
            self.start_task = asyncio.create_task(self.start(TOKEN))
        return self.start_task

    async def warm_up(self):
        """Get ready to take over while the leader still plays: log in and fetch the songs."""
        started = time.monotonic()
        self.warmed_up = True
        start_task = self.connect_to_discord()
        ready = asyncio.create_task(self.wait_until_ready())
        await asyncio.wait({start_task, ready}, return_when=asyncio.FIRST_COMPLETED)
        if start_task.done():
            ready.cancel()
            await start_task  # raises what went wrong
            raise RuntimeError("Disconnected while getting ready")
        await self.get_cog('Music').preload()
        log.info(f"Ready to take over after {time.monotonic() - started:.1f}s")

    async def setup_hook(self):
        # Load extensions
        if os.path.exists('./cogs'):
            for filename in os.listdir('./cogs'):
                if filename.endswith('.py'):
                    try:
                        await self.load_extension(f'cogs.{filename[:-3]}')
                        log.info(f'Loaded extension: cogs.{filename[:-3]}')
                    except Exception as e:
                        log.error(f'Failed to load extension cogs.{filename[:-3]}: {e}')
        else:
            log.error("Error: ./cogs directory not found!")
        # setup_hook runs before the gateway connects, and the sync has taken
        # ~45s, so run it in the background instead of holding up a takeover
        self.sync_task = asyncio.create_task(self.sync_commands())
        self.icons_task = asyncio.create_task(style.load_icons(self))

    async def sync_commands(self):
        """Register the slash commands globally. Commands registered by an
        earlier run keep working meanwhile; only new or changed ones wait."""
        start = time.monotonic()
        try:
            synced = await self.tree.sync()
            log.info(f"Synced {len(synced)} command(s) globally in {time.monotonic() - start:.0f}s")
        except Exception as e:
            log.error(f"Failed to sync commands: {e}")

    async def close(self):
        for task in (self.sync_task, self.icons_task):
            if task:
                task.cancel()
        await super().close()

    async def on_ready(self):
        log.info(f'Logged in as {self.user} (ID: {self.user.id})')

    # discord.py reconnects by itself, so these track whether it's connected now
    async def on_connect(self):
        metrics.DISCORD_CONNECTED.set(1)

    async def on_resumed(self):
        metrics.DISCORD_CONNECTED.set(1)

    async def on_disconnect(self):
        metrics.DISCORD_CONNECTED.set(0)

    async def on_app_command_completion(self, interaction, command):
        metrics.COMMANDS.labels(command.qualified_name).inc()

kube = KubeClient.from_cluster()
bot = MusicBot(StateStore(kube, STATE_CONFIGMAP))

@bot.tree.error
async def on_app_command_error(interaction, error):
    if isinstance(error, app_commands.CheckFailure):
        return  # the check told them why
    name = interaction.command.qualified_name if interaction.command else 'unknown'
    metrics.COMMAND_ERRORS.labels(name).inc()
    log.error(f"/{name} failed", exc_info=error)
    await tell(interaction, WENT_WRONG)

@bot.tree.command(name="sync", description="Clear and resync commands (Admin only)")
@app_commands.default_permissions(administrator=True)
async def sync_command(interaction: discord.Interaction):
    """Clear guild commands and wait for global commands to propagate."""
    await interaction.response.defer(ephemeral=True)

    # Clear guild-specific commands to remove duplicates
    interaction.client.tree.clear_commands(guild=interaction.guild)
    await interaction.client.tree.sync(guild=interaction.guild)

    await interaction.followup.send(
        "✅ Cleared guild commands. Global commands will appear in ~1 hour.\n"
        "**Tip:** Restart Discord to see them immediately.",
        ephemeral=True
    )

async def heartbeat():
    while True:
        with open(HEARTBEAT_FILE, 'w'):
            pass
        await asyncio.sleep(5)

def self_check():
    """Fail now if this version can't work. A pod that fails never becomes ready,
    so the rollout stops there and the old version keeps playing."""
    for name in ('cogs.music', 'cogs.playlists', 'cogs.help'):
        importlib.import_module(name)
    discord.opus.Encoder()
    for command in (['ffmpeg', '-version'], ['node', '--version'], [sys.executable, youtube.__file__]):
        subprocess.run(command, input=b'["version"]', check=True, capture_output=True, timeout=20)
    log.info("Self-check passed")

async def main():
    """Run the bot. In the cluster, only the replica holding the lease connects
    to Discord; the others wait as hot standbys."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    if kube:
        self_check()  # before the heartbeat, which makes the pod ready
    heartbeat_task = asyncio.create_task(heartbeat())
    start_http_server(METRICS_PORT)
    metrics.DISCORD_LATENCY.set_function(lambda: bot.latency if math.isfinite(bot.latency) else 0)

    elector = None
    try:
        async with bot:
            if kube:
                elector = LeaderElector(kube, LEASE_NAME, socket.gethostname(), on_handover=bot.warm_up)
                log.info(f"Standby: waiting for lease {LEASE_NAME}")
                acquire = asyncio.create_task(elector.acquire())
                stopped = asyncio.create_task(stop.wait())
                await asyncio.wait({acquire, stopped}, return_when=asyncio.FIRST_COMPLETED)
                if stop.is_set():
                    acquire.cancel()
                    return
                stopped.cancel()
                log.info("Became leader" if bot.warmed_up else "Became leader, connecting to Discord")
            metrics.LEADER.set(1)
            bot.active.set()
            running = {bot.connect_to_discord(), asyncio.create_task(stop.wait())}
            if elector:
                running.add(asyncio.create_task(elector.hold()))
            done, pending = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)

            # Shutting down, lost the lease, or the bot stopped: hand over cleanly
            music = bot.get_cog('Music')
            if elector and music and stop.is_set() and bot.start_task in pending:
                # Keep playing until a standby has connected and has the song
                music.save_state()
                await asyncio.gather(music.store.flush(), music.stats.save(), music.people.save())
                ready = await elector.offer_handover()
                log.info("Handing over" if ready else "No standby got ready in time, stopping anyway")
            bot.active.clear()
            if music:
                await music.shutdown()
            if elector:
                await elector.release()
            for task in pending:
                task.cancel()
            await bot.close()
            for task in done:
                if not task.cancelled() and task.exception():
                    raise task.exception()
    finally:
        metrics.LEADER.set(0)
        metrics.DISCORD_CONNECTED.set(0)
        if elector:
            await elector.release()
        if kube:
            await kube.close()
        heartbeat_task.cancel()

if __name__ == "__main__":
    if not TOKEN:
        # In the cluster it comes from the discord-bot-secret Secret
        sys.exit("DISCORD_TOKEN is not set (put it in .env to run locally)")
    asyncio.run(main())
