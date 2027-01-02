"""A radio that keeps going: which songs it plays next, and what it learned from skips.

It hands out a few songs at a time, so what people say about one batch shapes the next.
Nothing here talks to Discord or YouTube; the music cog finds the songs.
"""
import re
import uuid
from collections import Counter

BATCH = 5  # songs queued at a time
LOW = 1  # get more when this few of them are waiting
POOL_MAX = 60  # found, not played yet
FEWER = -0.5  # how much an artist counts that people want less of: one in each batch
PAST_MAX = 60  # played, to go back to when YouTube has nothing new
HEARD_MAX = 400
SAME_ARTIST = 2  # songs in a batch by an artist the radio isn't about
WEIGHT = 6  # places in the pool one like or dislike is worth
TASTE_MAX = 3
PLAYS_KEPT = 200
RADIOS_KEPT = 8
RETRY_SECONDS = 60  # after YouTube gave nothing
LONGEST = 600  # seconds; longer ones, like whole sets, only play when someone asks
ARTISTS_KEPT = 200
SONG_KEYS = ('id', 'title', 'webpage_url', 'duration', 'channel', 'via')  # via: what people added to the radio that it came with
ADDED_MAX = 3  # things people added to a radio that it keeps playing
FAMILIAR = 4  # songs they know to each new one, on someone's own radio
APART = 20  # songs before one they know may come again there

# What a radio can lean to: (name, what it is, emoji, what playlists to look for, how people say it)
VIBES = {
    'chill': ("Chill", "Slower and mellow", '🌊', "chill {}", r"chill(?:er|ed)?|mellow(?:er)?|relax(?:ed|ing)|calm(?:er)?|slower"),
    'upbeat': ("Upbeat", "More energy", '🔥', "upbeat {}", r"upbeat|energy|energetic|hyped?|party|faster"),
    'old': ("Throwbacks", "Older songs and classics", '📼', "old school {} classics", r"throwbacks?|old(?:er)? school|older|oldies|classics"),
    'deep': ("Deep cuts", "Songs fewer people know", '💎', "underground {}", r"deep cuts?|underground|hidden gems?|lesser known"),
}
NORMAL = r"normal|usual|regular"
VIBE_WORDS = '|'.join([*(said for *_, said in VIBES.values()), NORMAL])

def vibe_named(said):
    """The vibe someone means: its key, '' for back to normal, or None if it's no vibe."""
    said = re.sub(r"(?:\W+(?:vibes?|moods?|songs?|music|stuff|please))+\W*$", '', said.strip(), flags=re.IGNORECASE)
    if re.fullmatch(NORMAL, said, re.IGNORECASE):
        return ''
    return next((key for key, (*_, words) in VIBES.items() if re.fullmatch(words, said, re.IGNORECASE)), None)

def plain(text):
    """Letters and digits only, so "bass nectar" is "Bassnectar"."""
    return re.sub(r'[\W_]+', '', text or '').lower()

# What follows the dash in "Bombastic - Remastered", where the front is the song
VERSION = re.compile(r"(?:\d{4}\W+)?(?:\w+\W+)?(?:remaster(?:ed)?|version|edit|live|acoustic|remix|mix|instrumental|lyrics?|official|full|album)\b", re.IGNORECASE)

def channel_of(song):
    return (song.get('channel') or song.get('uploader') or '').removesuffix(' - Topic').removesuffix('VEVO')

def artist_of(song):
    """Who a song is by: its channel, or for "Busy Signal - Come Over" on a label's channel the name in front."""
    name = channel_of(song)
    title = re.sub(r'[(\[].*?[)\]]', '', song.get('title') or '')
    if name != (song.get('channel') or song.get('uploader') or '') or (plain(name) and plain(name) in plain(title)):
        return name
    sides = [re.split(r'\s+(?:feat|ft|featuring)\b', side, maxsplit=1, flags=re.IGNORECASE)[0].strip()
             for side in re.split(r'\s+[-–—]\s+', title, maxsplit=1)]
    if len(sides) < 2 or VERSION.match(sides[1]):
        return name
    # "Africa - Toto" on TotoOfficial
    own = next((side for side in sides if len(plain(side)) > 2 and plain(side) in plain(name)), sides[0])
    return own if plain(own) and len(own) <= 60 else name

def title_key(song):
    """The same for another upload of a song: without the artist in front and "(Official Video)"."""
    title = plain(re.sub(r'[(\[].*?[)\]]', '', song.get('title') or ''))
    return title.removeprefix(plain(channel_of(song))) or title or song.get('id')

def about(song, name):
    """Whether a song is by an artist, going by its channel or title."""
    name = plain(name)
    return bool(name) and (plain(artist_of(song)) == name or (len(name) > 3 and name in plain(song.get('title'))))

def keep(song):
    return {key: song[key] for key in SONG_KEYS if song.get(key) is not None}


def with_new(songs):
    """Songs someone knows with a new one after every few."""
    known = [song for song in songs if not song.get('new')]
    new = [song for song in songs if song.get('new')]
    mixed = []
    while known and new:
        mixed += [*known[:FAMILIAR], new.pop(0)]
        known = known[FAMILIAR:]
    return mixed + known + new


class Taste:
    """What a server likes, from what people skip early and play again."""

    def __init__(self, artists=None, never=(), plays=None, radios=()):
        self.radios = [list(radio) for radio in radios]  # [name, search] of the last ones
        self.plays = dict(plays or {})  # song id -> times played here
        self.artists = dict(artists or {})  # plain name -> -3 to 3
        self.never = list(never)  # songs skipped early

    def _move(self, song, step):
        artist = plain(artist_of(song))
        if artist:
            score = min(max(self.artists.pop(artist, 0) + step, -TASTE_MAX), TASTE_MAX)
            if score:
                self.artists[artist] = score
            while len(self.artists) > ARTISTS_KEPT:
                del self.artists[next(iter(self.artists))]

    def like(self, song):
        if song.get('is_live'):
            return
        self._move(song, 1)
        if song.get('id') in self.never:
            self.never.remove(song['id'])

    def dislike(self, song):
        if song.get('is_live'):
            return
        self._move(song, -1)
        if song.get('id') and song['id'] not in self.never:
            self.never = [*self.never, song['id']][-HEARD_MAX:]

    def started(self, name, search):
        self.radios = [*(radio for radio in self.radios if radio[0] != name), [name, search]][-RADIOS_KEPT:]

    def count(self, song):
        if song.get('id') and not song.get('is_live'):
            self.plays[song['id']] = self.plays.pop(song['id'], 0) + 1
            if len(self.plays) > PLAYS_KEPT:  # the one played least, longest ago
                del self.plays[min(self.plays, key=self.plays.get)]

    def score(self, song):
        return self.artists.get(plain(artist_of(song)), 0)

    def to_dict(self):
        return {'artists': self.artists, 'never': self.never, 'plays': self.plays, 'radios': self.radios}

    @classmethod
    def from_dict(cls, data):
        return cls(data.get('artists'), data.get('never') or (), data.get('plays'), data.get('radios') or ())


class Radio:
    """One radio. The recipe says how to find more: a genre, or seed songs and maybe artists."""

    SAVED = ('recipe', 'name', 'requested_by', 'by_voice', 'group', 'pool', 'past', 'heard', 'good', 'bias')

    def __init__(self, recipe, name, *, requested_by=None, by_voice=False, group=None, pool=(), past=(), heard=(), good=(), bias=None):
        self.recipe = recipe
        self.name = name
        self.requested_by = requested_by
        self.by_voice = by_voice
        self.group = group or uuid.uuid4().hex[:8]  # marks its songs in the queue
        self.pool = list(pool)
        self.past = list(past)
        self.heard = list(heard)  # ids and titles, so nothing comes twice
        self.good = list(good)  # songs played to the end; more is found from these
        self.bias = dict(bias or {})  # artist -> 1 for more, FEWER, or -1 for none
        self.filling = False
        self.retry_at = 0
        self.turning = None  # the last vibe someone picked, while it's looked up

    def mix_in(self, name, recipe):
        """From now on it also looks for these. Not if that's what it's about already."""
        mine = self.recipe
        if (recipe.get('genre') and recipe['genre'] == mine.get('genre')) or (
                recipe.get('artists') and {plain(artist) for artist in recipe['artists']} <= {plain(artist) for artist in mine.get('artists', [])}):
            return
        others = [other for other in mine.get('added', []) if plain(other['name']) != plain(name)]
        self.recipe = mine | {'added': [*others, {'name': name, 'recipe': recipe}][-ADDED_MAX:]}

    def leave_out(self, name):
        """Takes something people added off again, and its songs that wait."""
        self.recipe = self.recipe | {'added': [other for other in self.recipe.get('added', []) if other['name'] != name]}
        self.pool = [song for song in self.pool if song.get('via') != name]

    def to_dict(self):
        return {key: getattr(self, key) for key in self.SAVED}

    @classmethod
    def from_dict(cls, data):
        return cls(**{key: data[key] for key in cls.SAVED if key in data})  # another version may have saved it

    def add(self, songs, front=False):
        """Put songs in the pool that weren't played or found yet. Returns how many. front: also ones already in it."""
        if front:
            moved = {key for song in songs for key in (song['id'], title_key(song))}
            self.pool = [song for song in self.pool if not {song['id'], title_key(song)} & moved]
        known = {*self.heard, *(key for song in self.pool for key in (song['id'], title_key(song)))}
        new = []
        for song in songs:
            keys = {song['id'], title_key(song)}
            if not keys & known:
                known |= keys
                # new: the person whose radio it is doesn't know it
                new.append(keep(song) | ({'new': True} if song.get('new') else {}))
        self.pool = ([*new, *self.pool] if front else [*self.pool, *new])[:POOL_MAX]
        return len(new)

    def hear(self, songs):
        """These don't come (again)."""
        keys = [key for song in songs for key in (song.get('id'), title_key(song)) if key]
        self.heard = [*(key for key in self.heard if key not in keys), *keys][-HEARD_MAX:]
        self.pool = [song for song in self.pool if song['id'] not in keys and title_key(song) not in keys]

    def unwanted(self, song):
        return any(way <= -1 and about(song, name) for name, way in self.bias.items())

    def fewer(self, song):
        """Whether people want less of whoever this is by, but not none."""
        return any(way == FEWER and about(song, name) for name, way in self.bias.items())

    def take(self, taste, amount=BATCH, first=False, ahead=()):
        """The next songs: in the order they were found, shifted by what people like.

        first: start with the first one. ahead: ids of songs that go before the others.
        """
        asked = {plain(name) for name in self.recipe.get('artists', [])}  # what the radio is about
        favourites = asked | {plain(name) for name, way in self.bias.items() if way > 0}

        def place(entry):
            index, song = entry
            wanted = sum(way for name, way in self.bias.items() if about(song, name))
            liked = taste.score(song)
            if plain(artist_of(song)) in favourites and not self.fewer(song):
                liked = max(liked, 0)  # someone asked for this artist
            # The ones ahead were put in order on purpose
            return (False, index) if song['id'] in ahead else (True, index - WEIGHT * (liked + wanted))

        chosen = self.pool[:1] if first else []
        fits = [song for _, song in sorted(enumerate(self.pool), key=place)
                if song not in chosen and song['id'] not in taste.never and not self.unwanted(song)]
        if 'person' in self.recipe and not ahead:
            fits = with_new(fits)
        counts = Counter(plain(artist_of(song)) for song in chosen)
        later = []
        for song in fits:
            artist = plain(artist_of(song))
            if len(chosen) == amount:
                break
            most = 1 if self.fewer(song) else len(fits) if artist in asked else SAME_ARTIST
            if artist and counts[artist] >= most:
                later.append(song)
                continue
            counts[artist] += 1
            chosen.append(song)
        chosen += later[:amount - len(chosen)]
        ids = {song['id'] for song in chosen}
        self.pool = [song for song in self.pool if song['id'] not in ids and song['id'] not in taste.never and not self.unwanted(song)]
        self.hear(chosen)
        self.past = [*self.past, *chosen][-PAST_MAX:]
        chosen = [keep(song) for song in chosen]
        return [dict(song, requested_by=self.requested_by, by_voice=self.by_voice, group=self.group, group_name=self.name) for song in chosen]

    def start_over(self):
        """YouTube has nothing new: the songs from longest ago may come again."""
        old = self.past[:max(len(self.past) // 2, BATCH)]
        self.past = self.past[len(old):]
        again = {key for song in old for key in (song['id'], title_key(song))}
        self.heard = [key for key in self.heard if key not in again]
        self.add(old)

    def start_fresh(self, songs):
        """For another vibe: what was played for the old one doesn't come back, and these may have been heard if few are new."""
        self.past = []
        heard = set(self.heard)
        if sum(not {song['id'], title_key(song)} & heard for song in songs) < BATCH:
            lately = set(self.heard[-2 * BATCH:])  # an id and a title each
            again = {key for song in songs for key in (song['id'], title_key(song))} - lately
            self.heard = [key for key in self.heard if key not in again]

    def add_favourites(self, songs):
        """More for someone's own radio. Songs they know come again after a while, or only new ones would be left."""
        lately = set(self.heard[-2 * APART:])  # an id and a title each
        again = {key for song in songs if not song.get('new') for key in (song['id'], title_key(song))} - lately
        self.heard = [key for key in self.heard if key not in again]
        return self.add([song for song in songs if not song.get('new')], front=True) + self.add([song for song in songs if song.get('new')])

    def runs_low(self, songs):
        """Whether to look for more. Someone's own radio always needs a new song too."""
        return len(self.pool) < songs or ('person' in self.recipe and not any(song.get('new') for song in self.pool))

    def put_last(self, ids):
        """These songs come after the others."""
        self.pool = [*(song for song in self.pool if song['id'] not in ids), *(song for song in self.pool if song['id'] in ids)]

    def played(self, song):
        """A song that was played to the end is a good one to find more from."""
        if song.get('id'):
            self.good = [*(video_id for video_id in self.good if video_id != song['id']), song['id']][-10:]

    def give_back(self, songs):
        """Songs that were queued but not played go back in the pool."""
        ids = {song['id'] for song in songs}
        keys = ids | {title_key(song) for song in songs}
        self.heard = [key for key in self.heard if key not in keys]
        self.past = [song for song in self.past if song['id'] not in ids]
        self.add(songs, front=True)
