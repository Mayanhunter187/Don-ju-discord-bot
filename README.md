# Don'Ju

A Discord music bot that plays audio from YouTube in voice channels. Songs are
downloaded once and cached on disk, and the queue survives restarts.

## Commands

| Command | What it does |
|---|---|
| `/play <url or search>` | Play a URL, or pick from the top five search results. A playlist URL adds its first 100 songs. `random` plays a cached song. |
| `/radio [genre, artist, song or url]` | `my radio` plays songs you like with a few new ones. On its own, a menu with the song that's on, recent radios and genres. Songs of a genre (`genres.py`), of an artist or several mixed with similar ones, or like a song. All come from the Mixes YouTube makes. It queues 5 at a time and keeps going until `/skip playlist` or `/stop`. |
| `/more <artist, genre, mood or this>`, `/less <artist or this>` | Steer the radio that's on. `this` goes by the song that's playing: more brings similar songs, less skips it, leaves its artist off and puts similar songs off. |
| `/mytaste` | Show only you what the bot learned you like, take things off it, or start over |
| `/playing` | Show the current song and its progress |
| `/playlist <name or url>` | Play a saved playlist, or one from YouTube, up to 100 songs |
| `/save <name>` | Save what's on as a playlist: for a radio also what it played |
| `/makeplaylist <about> [name]` | Make and save a playlist of about 25 songs about a genre, artists or a song, or "what we play most" |
| `/playlists`, `/deleteplaylist <name>` | A menu to play, change and make saved playlists (also Playlists on the player card), or delete one you made. Anyone can add songs; the rest is for who made it and who manages the server. By voice: "add this to road trip" |
| `/skip [count]` | Skip to the next song. A number skips several, `song 3` or `5-10` skips those numbers on the card, `playlist` the rest of the playlist or radio, `all` everything. |
| `/pause`, `/resume` | Pause the song, and carry on |
| `/back`, `/replay` | Go back to the previous song, or start this one over |
| `/seek <time>` | Move to a time (`1:30`), or by seconds (`+30`, `-30`) |
| `/volume <0-200>` | Set how loud it is. 100 is normal. |
| `/repeat [song, queue or off]` | Repeat the song or the whole queue |
| `/stop` | Stop playback and clear the queue |
| `/leave` | Send the bot out of the voice channel. `/undo` brings the queue back next time. Not by voice, so it can't happen by accident. |
| `/undo` | Bring back what was last skipped, stopped, cleared or removed, or the queue from when the bot left |
| `/queue` | Show the queue |
| `/jump <item>` | Play something from the queue now, and keep the rest |
| `/shuffle`, `/clear` | Mix up the queue, or empty it but let the song finish |
| `/remove <item>` | Remove songs from the queue, by number (`3`, `5-10`) or picked from the list, or a whole playlist or radio; if one of its songs is playing, that is skipped too. |
| `/ask <what>` | The same as saying it to the bot, in your own words if there's an AI server (needs `VOICE_TRIAL=1`) |
| `/cache` | Show cache size and the largest cached songs |
| `/sync` | Clear guild-specific commands (admin only) |
| `/help` | The basics, and every command by topic |

Anything up to 1.5 hours plays, so whole DJ sets do too; radios keep to songs of up to 10 minutes.
Streams that are live on YouTube or Twitch play straight from there, sound only, until they end or someone
skips them; one that breaks off is joined again. Playlists have to be public or unlisted;
a link to a song inside a playlist (`watch?v=...&list=...`) plays just that song.

What's playing is one message, the player card, with buttons for most of the above; Options has the rest.
It names the next 5 songs; Queue shows them all, and there you can play one now or remove some (`queuemenu.py`).
Radio starts, changes or stops a radio, and sets its mood: chill, upbeat, throwbacks or deep cuts, from playlists
people made for that (`VIBES` in `radio.py`). With nothing else waiting, one button keeps playing songs like this one.
A new song gets a new one, and the old one is removed.

Songs that were played stay in the chat, in a **Played** message above the player card
(`played.py`): who queued each one, who skipped it, **More like this** to steer the radio
towards it (or start one), and a list to play one again.

"More Sublime" mixes them into the radio, "less Sublime" means one now and then, and "no more
Sublime" leaves them off.

A radio learns (`radio.py`): a song skipped in its first 30 seconds isn't played by a radio
again and counts against its artist, one that's replayed counts for them. This is kept per
server.

It also learns what each person likes (`people.py`): asking for a song counts most, then
replaying one, then being there when it plays to the end; skipping it early counts against it. Points fade
by half in 60 days. A radio leans to what the people in the call share, and leaves out what
one of them skipped. This is kept as one `taste-<user id>.json` per person in the song store,
for both bots; `/mytaste` shows and clears it.

Songs people ask for go before the radio's. Saved playlists are kept per server in the
song store, which both bots share, so they need the store.

Only people in the bot's voice channel can change the music, with a button or a command. Anyone can use
the ones that only show something: `/queue`, `/playing`, `/stats`, `/cache`, `/mytaste`. Commands work in servers, not in
direct messages.

The bot leaves the voice channel after 30 minutes with nothing playing, or after 5 with
nobody there, even if something is.

### An AI server (optional)

The bot works without one. With one, people can ask in their own words, by voice or with `/ask`: "something for a rainy
evening", "less Sublime and more Rebelution". Any server with OpenAI's chat API will do:

| Variable | What |
| --- | --- |
| `AI_URL` | Its address up to `/v1`, like `http://localhost:11434/v1` |
| `AI_MODEL` | The model's name there |
| `AI_KEY` | Its key, if it needs one |

In Kubernetes these come from a Secret named `ai-server`. The server is only asked when no phrase of the bot's own fits. It
gets that one sentence, never audio or who said it, and answers with phrases the bot knows. A guess can skip or remove
up to 5 songs or turn off the radio, but not use stop, clear the queue or send the bot away (`ai.py`). If it's down, those requests get "I don't know that one" and the rest works.

### Voice control

With `VOICE_TRIAL=1`, saying "Don'Ju" and a command does the same as typing it; "Don'Ju,
help" lists what it knows (`phrases.py`). It listens to everyone in its voice channel
whenever it's in one, and tells people before it does. "Don'Ju, stop listening" or
`/listen` turns that off until someone turns it on again, and "stop listening to me" or
`/listen just me` leaves one person out for good. Speech is recognized in the pod
(`speech.py`), and audio is never saved. Leaving the channel is not something it does by voice.

## How it runs

Two copies of the bot run on the homelab k3s cluster, each a separate Discord
application with its own token. Each one follows its own branch:

| Bot | Branch | Namespace | Manifests |
|---|---|---|---|
| main | `main` | `don-ju` | `deploy/k8s/overlays/prod` |
| test | `test` | `don-ju-test` | `deploy/k8s/overlays/test` |

Both overlays build on the shared manifests in `deploy/k8s/base`.

1. A push to `test` or `main` that touches code runs ruff and the tests,
   builds an image, smoke-tests it, and pushes it to
   `ghcr.io/mayanhunter187/don-ju-discord-bot` with the tag `<date>-<short sha>`.
2. The workflow commits that tag to the branch's own overlay, on the same
   branch.
3. Argo CD keeps each bot's overlay on its branch applied to the cluster and
   rolls out the new image.

To try a change, commit it to `test` and check it with the test bot. When it
works, merge `test` into `main` with a pull request ("Create a merge commit",
not squash, since `test` is never deleted) and the main bot gets it. Changes to
the manifests follow the same path, so a change to `base` reaches the test bot
first too.

Pull requests run the lint and tests only. Dependabot opens PRs against `test`
every week for Python packages (yt-dlp separately, since it has to keep up with
YouTube) and for the images in the Dockerfile (Python, ffmpeg and Node.js), so
updates reach the test bot first.

The Argo CD Applications and the Secrets are created by the
[homelab](https://github.com/Mayanhunter187/homelab) Ansible roles. External
Secrets keeps the Secrets in sync with AWS SSM Parameter Store every hour, and
the bot reads the cookie file fresh for every yt-dlp call, so updated cookies
take effect without a restart:

| Secret | Key | Parameter (main bot) | Parameter (test bot) |
|---|---|---|---|
| `discord-bot-secret` | `token` | `/homelab/don-ju/discord-token` | `/homelab/don-ju-test/discord-token` |
| `youtube-cookies` | `cookies.txt` | `/homelab/don-ju/youtube-cookies` | the same as the main bot |

### High availability

Two replicas run on different nodes. Only the one holding the `don-ju-leader`
Lease plays; the other waits as a hot standby.

- A new version checks itself (its code loads, and ffmpeg, Node.js and Opus work)
  before its pod becomes ready. If that fails the rollout stops, and the old
  version keeps playing.
- On a rollout or node drain, the leader keeps playing while the standby connects
  to Discord and fetches the current song. Then they swap, with a short gap in the
  song. If no standby is ready within 20 seconds, the leader saves the queue and
  stops anyway, and the standby resumes a few seconds later.
- If the leader's node dies, the standby takes over once the lease expires
  (30 seconds).

The queue is saved to the `don-ju-state` ConfigMap, so either replica can
resume it. Each replica keeps its own song cache on a `local-path` volume. The
least recently played songs are evicted once a cache passes `CACHE_MAX_BYTES`
(default 4 GiB).

Behind that cache sits a song store both bots share: an S3 bucket
(`SONG_STORE_BUCKET`) on the cluster's Garage, at `SONG_STORE_ENDPOINT`, with
the key from the `song-store` Secret. A song missing locally is copied from the
store; a fresh download is uploaded to it, so each song comes from YouTube once.
The store drops its least recently played songs past `SONG_STORE_MAX_BYTES`
(default 20 GiB). Without the endpoint or key the store is off, and store errors
count as misses, so playback never depends on it.

The bot is in too few servers to need sharding; Discord requires it only from
2,500 guilds, and a guild is always served by a single shard either way.

### Metrics

Each replica serves Prometheus metrics on port 8000 at `/metrics` (leader
status, songs played, yt-dlp calls and timings, queue length, cache size,
command counts). The cluster's Prometheus scrapes them through the PodMonitor in
`deploy/k8s/base`. The "Don'Ju" Grafana dashboard ships with the prod overlay
and covers both bots; pick one in its "Bot" dropdown. Only the main bot has
alerts, so a broken test build never pages anyone.

To see which replica is leading:

```bash
kubectl -n don-ju get lease don-ju-leader -o jsonpath='{.spec.holderIdentity}'
kubectl -n don-ju-test get lease don-ju-leader -o jsonpath='{.spec.holderIdentity}'
```

## Running locally

Requires Python 3.11+, ffmpeg, and Node.js 22 (yt-dlp uses it to solve
YouTube's JS challenges).

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
echo "DISCORD_TOKEN=..." > .env
COOKIES_FILE_PATH=./cookies.txt python main.py
```

Outside Kubernetes the bot skips leader election and saves the queue to
`songs/state.json`. `LOG_LEVEL=DEBUG` turns on verbose logging.

To run the lint and tests:

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

`cookies.txt` is a Netscape-format cookie export from a logged-in YouTube
session.

## Voice control

`/listen` turns voice control on for everyone in the bot's voice channel: they say "Don'Ju, skip",
"Don'Ju, play" and a song, "Don'Ju, help" and so on, and it does what the slash
command does. On for the test bot only (`VOICE_TRIAL=1`). People who join later are told
first, and anyone can opt out ("Don'Ju, stop listening" or `/listen just me`); their
audio isn't decrypted (`hearing.py`). Speech becomes text in the pod
(`speech.py`, faster-whisper `tiny.en`) and `phrases.py` works out the command. What
they say to the bot is posted in the channel; audio is never saved, and what was said
is never logged.

## Icons

`assets/icons` holds the bot's own icons. `style.py` uploads them to the bot's
Discord application as emojis on startup, and falls back to plain emojis.
The `.gif` ones are animated, for while people wait.

## Song details

A song's card shows its artist, album, views, likes, year and plays from yt-dlp's
`info.json`, so the numbers are from when the song was downloaded. How often it was
played is counted by `stats.py`, over both bots.
