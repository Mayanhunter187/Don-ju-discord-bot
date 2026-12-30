"""Genres a radio can be made for, and recognizing one in what people ask for."""
import re

# How it's shown, then other ways it's said or heard
GENRES = """
Acoustic, Afrobeats/afrobeat, Alternative/alternative rock/alt rock, Ambient, Bachata, Bluegrass, Blues, Bossa nova,
Celtic, Chillout/chill/chill out, Chillstep, City pop, Classical, Classic rock, Country, Cumbia, Dancehall, Death metal, Deep house,
Disco, Drill, Drum and bass/dnb/d and b/drum n bass/drum bass, Dub, Dubstep, EDM/electronic dance, Electro swing,
Electronic/electronica, Emo, Eurodance, Folk, Funk, Gangsta rap, Garage/uk garage, Gospel, Grime, Grunge, Hardcore,
Hard rock, Hardstyle, Heavy metal, Hip hop, House, Hyperpop, Indie, Indie folk, Indie pop, Indie rock, Industrial, J-pop, Jazz,
Jungle, K-pop, Latin, Lo-fi/low fi/lofi hip hop, Melodic dubstep, Merengue, Metal, Metalcore, Motown, New wave, Nu metal/new metal,
Opera, Phonk/funk phonk, Pop, Pop punk, Post-rock, Progressive house, Progressive rock/prog rock, Psychedelic rock, Psytrance, Punk/punk rock,
R&B/r and b/rhythm and blues, Rap, Reggae/reggie/rege/regge/reggay/regay/rekay/reggaeh, Reggaeton, Riddim, Rock, Rock and roll/rock n roll, Rockabilly, Salsa, Samba, Shoegaze,
Ska, Soul, Southern rock, Surf rock, Swing, Synthwave, Synth-pop, Techno, Thrash metal, Trance, Trap, Trip hop, Vaporwave
"""

def plain(text):
    """Letters and digits only, so "Lo-fi" is "lo fi" is "lofi"."""
    return re.sub(r'[\W_]+', '', text.replace('&', 'n')).lower()

BY_NAME = {plain(name): names.split('/')[0].strip()
           for names in GENRES.replace('\n', ' ').split(',') for name in names.split('/')}

AROUND = re.compile(r"(?:(?:some|more|good|a|the|me|us|genre)\W+)*(.+?)(?:\W+(?:radio|music|songs|tunes|station|genre|please))*\W*",
                    re.IGNORECASE)

def without_genre(text):
    """"stick figure reggae" is about Stick Figure. A genre alone stays as it is."""
    words = text.split()
    for length in (3, 2, 1):
        if len(words) > length and plain(' '.join(words[-length:])) in BY_NAME:
            return ' '.join(words[:-length])
    return text

def find_genre(text):
    """The genre in "reggae", "some reggae music" or "the genre reggae"; None if it's anything else."""
    return BY_NAME.get(plain(AROUND.fullmatch(text.strip())[1])) if text.strip() else None
