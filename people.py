"""What each person likes, learned from what they ask for, replay, let play and skip.

One small taste-<user id>.json per person in the song store both bots share. Points
fade over time, so it follows what someone is into now. Changes wait in memory and are
added to what's stored once a minute, so the bots don't overwrite each other.
"""
import asyncio
import logging
import random
import time

from radio import LONGEST, TASTE_MAX, about, artist_of, keep, plain, title_key

log = logging.getLogger(__name__)

PREFIX = 'taste-'
ASKED, REPLAYED, MORE, FINISHED, SKIPPED, LESS = 3, 2, 2, 1, -2, -3
HALF_LIFE = 60 * 24 * 3600  # seconds until a like or dislike counts half
MOST, LEAST = 20, -10  # points a song or artist can have
SONGS_KEPT, ARTISTS_KEPT = 300, 200
STRONG = 2  # an opinion this strong replaces the opposite one about a song
DISLIKED = -.5  # songs from here down stay off the radio
AVOIDED = -2.5  # artists from here down were skipped more than once lately
LIKED = .5
POINTS_PER_STEP = 3  # points that count as one step of a server's taste
FRESH_SECONDS = 300  # the other bot may have learned something since
RETRY_SECONDS = 60
LOAD_TIMEOUT = 4
RADIO_MIN = 3  # songs to know before someone gets a radio of their own


class PersonTaste:
    """Points per artist and song, as [points, when] with the name or song next to them."""

    def __init__(self, artists=None, songs=None):
        self.artists = {key: dict(entry) for key, entry in (artists or {}).items()}  # plain name -> name, points, at
        self.songs = {key: dict(entry) for key, entry in (songs or {}).items()}  # video id -> song, points, at

    def to_dict(self):
        return {'artists': self.artists, 'songs': self.songs}

    @classmethod
    def from_dict(cls, data):
        return cls(data.get('artists'), data.get('songs'))

    @staticmethod
    def points(entry, now=None):
        """What an entry is worth now."""
        return entry['points'] * .5 ** (max((now or time.time()) - entry['at'], 0) / HALF_LIFE) if entry else 0

    def _set(self, entries, key, points, now, limit, **about_it):
        entries[key] = {**about_it, 'points': round(min(max(points, LEAST), MOST), 2), 'at': round(now)}
        if len(entries) > limit:  # the one that says least
            del entries[min(entries, key=lambda other: abs(self.points(entries[other], now)))]

    def feel(self, song, points, now=None, undo=False):
        """Add points for a song and its artist. undo: they take back what was counted before."""
        if undo and song.get('id') not in self.songs:
            return  # forgotten since
        now = now or time.time()
        name = artist_of(song)
        if plain(name):
            before = self.points(self.artists.get(plain(name)), now)
            self._set(self.artists, plain(name), before + points, now, ARTISTS_KEPT, name=name)
        if song.get('id') and song.get('webpage_url'):  # one that can be played again
            before = self.points(self.songs.get(song['id']), now)
            replaced = {}
            if undo:
                before += self.songs[song['id']].get('replaced', 0)
            elif points <= -STRONG:
                if before > 0:
                    replaced = {'replaced': round(before, 2)}  # for undo
                before = min(before, 0)
            elif points >= STRONG:
                before = max(before, 0)
            self._set(self.songs, song['id'], before + points, now, SONGS_KEPT, song=keep(song), **replaced)

    def artist(self, name):
        return self.points(self.artists.get(plain(name)))

    def lean(self, song):
        """How much more or less this song should come, in the steps a server's taste uses."""
        points = self.artist(artist_of(song)) + self.points(self.songs.get(song.get('id')))
        return min(max(points / POINTS_PER_STEP, -TASTE_MAX), TASTE_MAX)

    def avoids(self, song):
        return self.artist(artist_of(song)) <= AVOIDED

    @property
    def disliked(self):
        return {video_id for video_id, entry in self.songs.items() if self.points(entry) <= DISLIKED}

    def _best(self, entries):
        scored = [(self.points(entry), key) for key, entry in entries.items()]
        return [key for points, key in sorted(scored, key=lambda one: -one[0]) if points >= LIKED]

    def top_artists(self):
        return [self.artists[key]['name'] for key in self._best(self.artists)]

    def top_songs(self):
        return [self.songs[key]['song'] for key in self._best(self.songs)]

    def avoided(self):
        found = [(self.points(entry), entry['name']) for entry in self.artists.values()]
        return [name for points, name in sorted(found) if points <= AVOIDED]

    def skipped(self):
        """Songs that stay off the radio, the last one first."""
        found = [entry for entry in self.songs.values() if self.points(entry) <= DISLIKED]
        return [entry['song'] for entry in sorted(found, key=lambda entry: -entry['at'])]

    def favourites(self, amount):
        """Songs they like in a different order each time, the most liked ones mostly first."""
        songs = [song for song in self.top_songs() if (song.get('duration') or 0) <= LONGEST]
        order = {song['id']: random.random() ** (1 / self.points(self.songs[song['id']])) for song in songs}
        return sorted(songs, key=lambda song: -order[song['id']])[:amount]

    def forget_artist(self, name):
        self.artists.pop(plain(name), None)
        self.songs = {key: entry for key, entry in self.songs.items() if plain(artist_of(entry['song'])) != plain(name)}

    def forget_song(self, video_id):
        """The song, and what it said about its artist."""
        entry = self.songs.pop(video_id, None)
        artist = self.artists.get(plain(artist_of(entry['song']))) if entry else None
        if artist:
            now = time.time()
            left = self.points(artist, now) - self.points(entry, now)
            if abs(left) < LIKED:
                del self.artists[plain(artist['name'])]
            else:
                artist.update(points=round(left, 2), at=round(now))


class Together:
    """The taste of everyone in the call, which a radio uses like a server's.

    What they share comes more. A song one of them skipped stays off, and an artist
    one of them keeps skipping comes last. owner: whose own radio it is; it's made of
    what they like already, so only the others move its songs.
    """

    def __init__(self, server, people, owner=None):
        self.server = None if owner else server
        self.others = people
        self.size = len(people) or 1
        everyone = [*people, *([owner] if owner else [])]
        liked = {song['id'] for person in everyone for song in person.top_songs()}
        self.never = {video_id for person in everyone for video_id in person.disliked} | (set(server.never) - liked)

    def score(self, song):
        if any(person.avoids(song) for person in self.others):
            return -TASTE_MAX
        shared = sum(person.lean(song) for person in self.others) / self.size
        return min(max(shared + (self.server.score(song) if self.server else 0), -TASTE_MAX), TASTE_MAX)


class People:
    """Everyone's taste: what's stored, and what was learned since."""

    def __init__(self, store):
        self.store = store  # the song store, or None: then it's only remembered until a restart
        self.stored = {}  # user id -> PersonTaste as last read or written
        self.read_at = {}  # user id -> when that was
        self.tried_at = {}  # user id -> when reading it last failed
        self.waiting = {}  # user id -> [(song, points, when, undo)] not stored yet
        self.sending = set()  # ids of the ones being stored now
        self.lock = asyncio.Lock()

    def key(self, user_id):
        return f'{PREFIX}{user_id}.json'

    def feel(self, user_id, song, points, undo=False):
        """Someone showed what they think of a song. An artist alone is a song without an id."""
        if song.get('is_live'):
            return  # a stream says little about songs, and can't be played again later
        self.waiting.setdefault(user_id, []).append(({**keep(song), 'channel': song.get('channel') or song.get('uploader') or ''}, points, time.time(), undo))

    def take_back(self, user_id, song, points):
        """A song was skipped by mistake."""
        waiting = self.waiting.get(user_id, [])
        for i in range(len(waiting) - 1, -1, -1):
            if waiting[i][0].get('id') == song.get('id') and waiting[i][1] == points and id(waiting[i]) not in self.sending:
                del waiting[i]
                return
        self.feel(user_id, song, -points, undo=True)  # it's stored already

    def taste(self, user_id):
        """What's known about someone now, with what isn't stored yet."""
        return self.added(self.stored.get(user_id), self.waiting.get(user_id, ()))

    def added(self, taste, events):
        taste = PersonTaste.from_dict(taste.to_dict()) if taste else PersonTaste()
        for event in events:
            taste.feel(*event)
        return taste

    async def load(self, user_ids):
        """Read the taste of these people unless that was done just now. True if all of it is known."""
        now = time.monotonic()
        wanted = [user_id for user_id in user_ids if self.store
                  and now - self.read_at.get(user_id, -FRESH_SECONDS) >= FRESH_SECONDS
                  and now - self.tried_at.get(user_id, -RETRY_SECONDS) >= RETRY_SECONDS]

        async def one(user_id):
            before = self.stored.get(user_id)
            found, data = await self.store.read_json(self.key(user_id))
            if not found:
                self.tried_at[user_id] = now
            elif self.stored.get(user_id) is before:  # not saved meanwhile
                self.stored[user_id] = PersonTaste.from_dict(data or {})
                self.read_at[user_id] = now

        try:
            async with asyncio.timeout(LOAD_TIMEOUT):
                await asyncio.gather(*map(one, wanted))
        except TimeoutError:
            self.tried_at.update(dict.fromkeys((user_id for user_id in wanted if self.read_at.get(user_id) != now), now))
        return not self.store or all(user_id in self.stored for user_id in user_ids)

    async def save(self):
        """Add what was learned to what's stored. What can't be stored now waits for the next time."""
        async with self.lock:
            for user_id in [user_id for user_id, events in self.waiting.items() if events]:
                try:
                    if not await self._store(user_id):
                        return
                except Exception as e:
                    log.warning(f"Could not save what someone likes: {e!r}")

    async def _store(self, user_id, change=None):
        """Read, add what's waiting, change it if asked, and write. False if the store can't be reached."""
        events = list(self.waiting.get(user_id, ()))
        self.sending = {id(event) for event in events}
        try:
            return await self._send(user_id, events, change)
        finally:
            self.sending = set()

    async def _send(self, user_id, events, change):
        if self.store:
            found, data = await self.store.read_json(self.key(user_id))
            if not found:
                return False
            taste = PersonTaste.from_dict(data or {})
        else:
            taste = self.stored.get(user_id)
        taste = self.added(taste, events)
        if change:
            change(taste)
        if self.store and not await self.store.write_json(self.key(user_id), taste.to_dict()):
            return False
        self.stored[user_id] = taste
        self.read_at[user_id] = time.monotonic()
        # More may have been learned meanwhile
        done = {id(event) for event in events}
        self.waiting[user_id] = [event for event in self.waiting.get(user_id, ()) if id(event) not in done]
        return True

    async def forget(self, user_id, *, artist=None, song_id=None):
        """Forget an artist or a song, or without either everything. False if the store can't be reached."""
        def change(taste):
            if artist:
                taste.forget_artist(artist)
            elif song_id:
                taste.forget_song(song_id)
            else:
                taste.artists, taste.songs = {}, {}

        async with self.lock:
            return await self._store(user_id, change)

    def together(self, server, user_ids, owner=None):
        """The taste for a radio with these people in the call. owner: whose radio it is."""
        return Together(server, [self.taste(user_id) for user_id in user_ids if user_id != owner],
                        self.taste(owner) if owner else None)


def unknown_to(taste, songs):
    """The songs someone has no opinion about yet."""
    titles = {title_key(entry['song']) for entry in taste.songs.values()}
    return [song for song in songs if song['id'] not in taste.songs and title_key(song) not in titles
            and not any(about(song, name) for name in taste.avoided())]
