"""What people say to the bot, and which command they mean."""
import difflib
import re

from genres import find_genre
from radio import VIBE_WORDS

# How the speech model writes "Don'Ju" ("Don'Ju's", "Don't'Ju", "Don'Juice").
# "Don't you" is left out: people say that all the time.
WAKE = re.compile(
    r"\W*(?:(?:hey|ok|okay|yo)\W+)?don\W*t?\W*(?:ju|jew|joo|juice)(?:\W?s)?\b\W*(.*)", re.IGNORECASE | re.DOTALL)

# Only these may follow "skip" and "stop", so "Don'Ju, stop being weird" doesn't clear the queue
FILLER = r"(?:\W+(?:this|that|the|it|one|song|track|music|playing|now|please))*"

# "songs like", "play some more music like", "more like"
SIMILAR = (r"(?:(?:play|start|put on)\W+)?(?:(?:(?:some|more)\W+)*(?:songs|music|something|stuff)|(?:some\W+)?more)"
           r"\W+(?:like|similar to)")
THIS = r"(?:\W+(?:this|that|it|the current)(?:\W+(?:song|one|track))?(?:\W+please)?)"
# "two" and "to" sound the same
COUNTS = {word: n for n, words in enumerate((
    'one', 'two to too couple', 'three', 'four for', 'five', 'six', 'seven', 'eight ate', 'nine', 'ten', 'eleven', 'twelve',
    'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen', 'twenty'), 1) for word in words.split()}

TENS = {'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90, 'hundred': 100}
AMOUNT = r"(?:\d+|a|an|" + '|'.join([*COUNTS, *TENS]) + ")"
SPAN = AMOUNT + r"\W+(?:hours?|hrs?|minutes?|mins?|seconds?|secs?)"
TIME = r"(?:\d+(?::\d\d){1,2}|" + SPAN + r"(?:\W+(?:and\W+)?" + SPAN + r")*)"
ONE_NUMBER = r"(?:(?:songs?|tracks?|numbers?)\W+)*(?:\d+|" + '|'.join(COUNTS) + r")\b"
MORE_NUMBERS = r"(?:(?:\W+(?:to|through|thru|until|till|and)\W+|\s*[-–,&]\s*(?:and\W+)?)" + ONE_NUMBER + ")"
# What may follow "shuffle", "clear" and "undo"
QUEUE_WORDS = r"(?:\W+(?:the|this|that|it|them|my|whole|entire|queue|cue|list|songs?|playlist|radio|music|everything|all|please))*"

# What the radio command takes for the radio of whoever asks
MY_RADIO = "my radio"
MINE = r"(my\W+(?:own\W+)?(?:radio|music|mix|songs|favou?rites|favou?rite\W+(?:songs|music)))(?:\W+(?:station|please|now))*"

# "I want to add more Sublime to this radio"
WANT = r"(?:(?:i(?:\W?d|\W+would)?\W+(?:want|like|love)(?:\W+to)?|(?:can|could|would) (?:you|we)|let\W?s|please)\W+)?"
ADD = r"(?:(?:add|put|mix|throw|play|hear)\W+(?:in\W+)?)"
SOME_MORE = r"(?:(?:some|a bit|a little|a lot)\W+)*more\W+(?:(?:of|songs by|music by|from|by)\W+)?"
TO_RADIO = r"\W+(?:to|in|into|on|for)\W+(?:this|the|my|our)\W+(?:radio|station|mix)(?:\W+station)?(?:\W+please)?"
# "add more Sublime and less Rebelution" is two things
ONE_WISH = r"(?!.*\b(?:and|but|then)\W+(?:\w+\W+)?(?:more|less|fewer)\b)"
# First match wins; a group is the command's argument
RULES = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in (
    ('radio', r"(?:play|make|do|turn)\W+(?:it|this|that)\W+(?:like|into|as)\W+(?:(?:a|the)\W+)?radio(?:\W+please)?"),
    # "play stick figure and slightly stoopid but make it like a radio"
    ('radio', r"(?:play|start|put on|make|create)\W+(?:(?:me|us)\W+)?(.+?)\W+(?:(?:but|and)\W+)?(?:(?:make|do|play|turn)\W+(?:it|that)\W+)?"
              r"(?:like|into|as)\W+(?:(?:a|the)\W+)?radio(?:\W+(?:station|please))*"),
    ('myradio', r"(?:(?:play|start|put on|turn on|make)\W+)?(?:(?:me|us)\W+)?" + MINE + r"|"
                r"(?:change|switch)\W+(?:(?:(?:the|this)\W+)?(?:radio|station|music|it)\W+)?to\W+" + MINE + r"|"
                r"(?:play|put on)\W+(?:(?:me|some|something|songs?|music|stuff|the|what|anything)\W+)+(?:that\W+)?i(?:'d)?\W+(?:like|love|enjoy)(?:\W+please)?"),
    ('taste', r"what(?:'s|\W+is)\W+my\W+(?:music\W+)?taste(?:\W+in\W+music)?|what(?:\W+(?:kind of\W+)?(?:music|songs|artists))?\W+do\W+i\W+like|"
              r"(?:(?:show|open)\W+(?:me\W+)?)?my\W+(?:music\W+)?taste(?:\W+in\W+music)?"),
    ('stats', r"(?:(?:show|open)\W+(?:me\W+)?(?:the\W+)?)?(?:stats|statistics)"),
    ('unlisten', r"(?:(?:stop|quit)\W+listening|don't\W+listen)(?:\W+to\W+(me)\b)?.*"),
    # There's no leaving by voice; this only says so
    ('leave', r"(?:leave|disconnect|go away|get out|get lost|go home|goodbye|bye)\b.*"),
    ('repeat', r"(?:(?:stop|quit|no|don't|turn off|cancel)\W+(?:the\W+)?(?:repeat|repeating|loop|looping)|unloop|(?:repeat|loop)\W+off)"
               + QUEUE_WORDS),
    ('replay', r"(?:replay|restart|start over|again|run it back)" + FILLER + r"|"
               r"(?:play|start)\W+(?:it|this|that)(?:\W+(?:song|one))?\W+(?:again|over)(?:\W+please)?|"
               r"(?:play|start)\b.*\bfrom the (?:beginning|start|top)|repeat that"),
    ('repeat', r"(?:repeat|loop)(?:\W+(?:the|this|my|whole|entire))*\W+(queue|cue|playlist|radio|everything|all)(?:\W+please)?|"
               r"(?:repeat|loop)" + FILLER),
    ('seek', r"((?:(?:skip|go|jump|seek|fast)\W+)?(?:(?:forwards?|ahead|back|backwards?|rewind|to|by)\W+)*" + TIME
             + r"(?:\W+(?:forwards?|ahead|back|in|please))*)"),
    ('volume', r"(?:turn|crank)\W+(?:(?:it|that|this|the music|the volume|the song)\W+)?(?:up|down)\W+to\W+(" + AMOUNT + r")(?:\W*(?:percent|please))*\W*"),
    ('volume', r"(?:(?:set|turn|put|change)\W+)?(?:(?:the|your)\W+)?volume\W+(?:(?:up|down)\W+to\W+|to\W+|at\W+)?("
               + AMOUNT + r"|up|down|max|full|half)(?:\W*(?:percent|a bit|a little|please))*\W*"),
    ('volume', r"(?:turn|crank)\W+(?:(?:it|that|this|the music|the volume|the song)\W+)?(up|down)(?:\W+(?:the music|the volume|the song|a bit|a little|please))*"),
    ('volume', r"(?:make it\W+)?(?:(?:a bit|a little)\W+)?(louder|quieter|softer|mute|unmute)" + FILLER),
    # "make it more chill", "upbeat vibes", "change the vibe to throwbacks"
    ('more', r"(?:make|keep|play)\W+(?:(?:it|this|the (?:radio|music|vibe|mood)|something)\W+)(?:(?:a bit|a little|more)\W+)*(" + VIBE_WORDS + r")(?:\W+(?:(?:vibes?|moods?)|again|please))*|"
             r"(?:(?:change|switch|set|turn)\W+(?:the\W+)?(?:vibes?|moods?)\W+(?:back\W+)?to|(?:go\W+)?back\W+to)\W+(?:the\W+)?(" + VIBE_WORDS + r")(?:\W+(?:(?:vibes?|moods?)|please))*|"
             r"(?:some\W+|more\W+)*(" + VIBE_WORDS + r")\W+(?:vibes?|moods?)(?:\W+please)?"),
    ('pause', r"(?:pause|hold on|hang on)" + FILLER),
    ('resume', r"(?:resume|unpause|un-pause|continue|keep playing|play)(?:\W+(?:the music|the song|it|playing|please|now))*"),
    ('back', r"(?:go\W+)?(?:back|previous)(?:\W+a)?" + FILLER + r"|"
             r"(?:(?:play|go back to|go to)\W+)?(?:the\W+)?(?:previous|last)\W+(?:song|one|track)(?:\W+please)?"),
    ('shuffle', r"(?:shuffle|mix it up|mix up)" + QUEUE_WORDS),
    ('clear', r"(?:clear|empty)" + QUEUE_WORDS),
    ('undo', r"undo" + QUEUE_WORDS + r"|(?:bring|put)\W+(?:it|that|them|the songs?|the queue|the playlist|the radio)\W+back(?:\W+please)?"),
    ('skip', r"(?:stop|end|kill|cancel|turn off|shut off)\W+(?:(?:the|this|that|my)\W+)?(playlist|radio)(?:\W+please)?|"
             r"turn\W+(?:the\W+)?(radio)\W+off(?:\W+please)?|(radio)\W+off"),
    ('playing', r"(?:what|which) (?:radio|station)\b.*|what's (?:this|the) radio.*"),
    # Only when they say it's about the radio: "switch to the next song" isn't
    ('radio', r"(?:change|switch)\W+(?:(?:the|this)\W+)?(?:radio|station|music)\W+to\W+(?:(?:a|an|the)\W+)?(.+?)(?:\W+(?:radio|station))?(?:\W+please)?|"
              r"(?:change|switch)\W+(?:it\W+)?to\W+(?:(?:a|an|the)\W+)?(.+?)\W+(?:radio|station)(?:\W+please)?"),
    # "skip song 3", "skip songs 5 to 10": those numbers, not that many
    ('skip', r"skip\W+(?:(?:the|over)\W+)*((?:songs?|tracks?|numbers?)\W+" + ONE_NUMBER + MORE_NUMBERS + r"*)(?:\W+please)?|"
             r"skip\W+(" + ONE_NUMBER + MORE_NUMBERS + r"+)(?:\W+please)?|"
             r"skip\W*(#\d+" + MORE_NUMBERS + r"*)(?:\W+please)?"),
    ('skip', r"skip\W+(?:it|them|at|these|those)\W+(all)(?:\W+please)?"),
    ('skip', r"skip\W+(?:to the end of\W+)?(?:(?:the|this|that|whole|entire|rest of)\W+)*(playlist|radio)(?:\W+please)?"),
    ('skip', r"skip\W+(all|everything)(?:\W+(?:of|the|them|it|these|those|songs?|tracks?|music|queue|in|please))*|"
             r"skip\W+(?:the\W+)?(?:(?:whole|entire|rest of the)\W+)?(?:queue|cue)"),
    ('skip', r"skip\W+(?:(?:the|next|ahead|a|another)\W+)*(\d+|" + '|'.join(COUNTS) + r")"
             r"(?:\W+(?:of|more|songs?|tracks?|times|please))*"),
    ('skip', r"(?:skip|next)" + FILLER),
    ('jump', r"(?:jump|skip|go)\W+(?:to|2|two|too)\W+((?:songs?|tracks?|numbers?)\W+.+)|(?:jump|skip|go)\W+to\W+(.+)|play\W+(.+?)\W+(?:from|in)\W+the\W+(?:queue|cue)(?:\W+please)?"),
    ('stop', r"stop" + FILLER),
    ('playing', r"(?:what's|what is|whats|was|now) (?:currently )?playing.*|what song is (?:this|that|it).*|"
                r"(?:what's|what is|whats) (?:this|that) song.*"),
    ('queue', r"(?:(?:show|open|what's|what is|whats)\W+(?:me\W+)?(?:in\W+|on\W+)?(?:the\W+)?)?(?:queue|cue|q)|"
              r"(?:what's|what is|whats) (?:up )?next"),
    ('remove', r"(?:remove|delete)\W+(.+)"),
    ('playlists', r"(?:(?:show|list|open|what are)\W+(?:me\W+)?)?(?:(?:the|my|our|your|saved|all)\W+)*playlists|(?:what|which) playlists.*"),
    ('saveplaylist', r"save\W+(?:(?:this|that|it|these|the|my)\W+)?(?:(?:songs?|queue|cue|radio|playlist|music|mix)\W+)?as\W+"
                     r"(?:(?:a|the|my)\W+)?(?:playlist\W+)?(?:(?:called|named)\W+)?(.+)"),
    ('repeat', r"(?:put|play|keep)\W+(?:this|that|it)(?:\W+(?:song|one|track))?\W+on\W+(?:repeat|loop)(?:\W+please)?"),
    ('addto', r"(?:add|save|put)\W+(?:this|that|it|the current)(?:\W+(?:song|one|track))?\W+(?:to|two|too|2|on|in|into)\W+"
              r"(?!(?:(?:the|my|our)\W+)?(?:queue|cue|list|hold|pause|shuffle)\b)(?:(?:the\W+)?playlist\W+(?:(?:called|named)\W+)?)?(.+?)(?:\W+playlist)?(?:\W+please)?"),
    ('makeplaylist', r"(?:make|create|build)\W+(?:(?:me|us)\W+)?(?:(?:a|an|the|another|new)\W+)*playlist\W+(?:(?:of|with|from|for|by|like|based on|out of|about)\W+)*(.+)|"
                     r"(?:make|create|build)\W+(?:(?:me|us)\W+)?(?:(?:a|an|the|another|new)\W+)*(.+?)\W+playlist(?:\W+please)?"),
    ('playlist', r"(?:(?:play|start|put on|queue up|queue|add)\W+)?(?:(?:me|us)\W+)?(?:(?:a|the|my)\W+)?playlist\W+"
                 r"(?:(?:called|named|of|for|with|by)\W+)?(.+)|"
                 r"(?:play|start|put on|queue up|queue|add)\W+(?:(?:me|us)\W+)?(?:(?:a|an|the|my|some)\W+)?"
                 r"(?!(?:a|an|the|my|some|this|that)\W+playlist)(.+?)\W+playlists?(?:\W+please)?"),
    # No argument: like the song that's playing
    ('more', r"(?:play\W+)?(?:(?:some|a bit|a little|a lot)\W+)*more(?:\W+(?:songs|music|stuff))?\W+(?:like|similar to)\W+(this|that|it)(?:\W+(?:song|one|track))?(?:\W+please)?"),
    ('radio', r"(?:(?:play|start|put on|turn on|make|create)\W+)?(?:(?:me|us)\W+)?(?:(?:a|the|some|new|another|different)\W+)*radio(?:\W+(?:of|for|from|with|like))?" + THIS + "?|"
              + SIMILAR + THIS),
    # Not "play radio ...": that may be a song, like Radio Ga Ga
    ('radio', r"radio\W+(?:(?:of|for|from|with|like|by)\W+)?(?:the artist\W+)?(.+?)(?:\W+radio)?|"
              r"(?:play|start|put on|make|create)\W+(?:(?:me|us)\W+)?(?:(?:a|the)\W+)?"
              r"radio\W+(?:of|for|from|with|like|by)\W+(?:the artist\W+)?(.+?)(?:\W+radio)?|"
              # "make a radio Bassnectar", "make a Bassnectar radio"
              r"(?:start|make|create)\W+(?:(?:me|us)\W+)?(?:(?:a|the)\W+)?(?:radio\W+(.+?)(?:\W+radio)?|(.+?)\W+radio)|"
              + SIMILAR + r"\W+(.+)"),
    # "play some songs by Bassnectar", "the artist Bassnectar"
    ('radio', r"(?:(?:play|start|put on|make|create)\W+)?(?:(?:me|us)\W+)?(?:(?:some|more|the)\W+)*(?:songs|music|stuff) (?:by|from)\W+(.+)|"
              r"(?:(?:play|start|put on|make|create)\W+)?(?:(?:a|an|the)\W+)?artist(?:\W+radio)?(?:\W+(?:for|of|from))?\W+(.+)"),
    # Steer the radio that's on
    ('more', ONE_WISH + WANT + ADD + "?" + SOME_MORE + r"(?!(?:songs?|music|like|similar|volume|stuff|than)\b)(.+?)" + TO_RADIO),
    ('more', ONE_WISH + WANT + r"(?:(?:add|put|mix|throw)\W+(?:in\W+)?)" + SOME_MORE
             + r"(?!(?:songs?|music|like|similar|volume|stuff|than|to)\b)(?!.*\W(?:to|in|into|on)\W)(?!.*\W(?:next|after this)\b)(.+)"),
    ('more', r"(?:play\W+)?(?:(?:some|a bit|a little|a lot)\W+)*more\W+(?:(?:of|songs by|music by|from)\W+)?(?!(?:songs?|music|like|similar|volume|stuff|than)\b)(.+)"),
    ('less', r"(no more\W+(?!than\b)(?!.*\b(?:this|that|it|these|those|like)\b).+)"),
    ('less', r"(?:(?:play\W+)?(?:less|fewer)|no more|not so much)\W+(?!than\b)(?:(?:of|songs by|music by|from)\W+)?(.+)"),
    # "play stick figure radio", but not "play a song on the radio" or the song Car Radio
    ('radio', r"(?:play|put on)\W+(?:(?:me|us)\W+)?(?:(?:a|an|some)\W+)?(?!car\W+radio)"
              r"(?!.*\b(?:the|my|on|a|your|this)\W+radio)(.+?)\W+radio(?:\W+(?:station|please))*"),
    ('playnext', r"(?:play|queue|add|put)\W+(.+?)\W+(?:next|after this)(?:\W+please)?"),
    ('random', r"play\W+(?:(?:something|anything|a)\W+)?random(?:\W+(?:song|one|music))?"),
    ('play', r"(?:play|put on)\W+(.+)"),
    ('help', r"help.*"),
)]

# Short commands the speech model often gets nearly right, like "skip ball". Not "stop":
# that one has to be heard properly.
COMMON = ("skip", "skip all", "skip this song", "skip the playlist", "skip the radio", "skip everything", "pause", "resume",
          "go back", "previous song", "play it again", "shuffle", "shuffle the queue", "repeat this song", "repeat the queue",
          "stop repeating", "louder", "quieter", "volume up", "volume down", "undo", "bring it back", "show the queue",
          "what's playing", "remove the playlist", "remove the radio", "more like this", "play my radio", "stop listening", "help")
CLOSE_ENOUGH = 0.85

NUMBERS = {word: n for n, words in enumerate((
    'one first', 'two second to too', 'three third', 'four fourth for', 'five fifth', 'six sixth', 'seven seventh',
    'eight eighth ate', 'nine ninth', 'ten tenth'), 1) for word in words.split()}

def after_name(text):
    """What was said after "Don'Ju", or None if the bot wasn't addressed."""
    match = WAKE.match(text.replace('’', "'"))
    return match[1].strip(' .,!?') if match else None

def parse_command(text):
    """(command, argument) if the text is addressed to the bot, else None.

    The command is 'unknown' when the bot was addressed but not understood.
    """
    said = after_name(text)
    if said is None:
        return None
    # The speech model likes to write it as two words
    said = re.sub(r"\bplay[ -]+list\b", "playlist", said, flags=re.IGNORECASE)
    said = re.sub(r"^((?:show|open|shuffle|clear|empty|skip|repeat|loop)\b.*\bthe) (?:cube|cute|q|kew)$", r"\1 queue", said, flags=re.IGNORECASE)
    if command := match_rules(said):
        return command
    if not said.lower().startswith('stop') and (close := difflib.get_close_matches(said.lower(), COMMON, 1, CLOSE_ENOUGH)):
        return match_rules(close[0])
    return 'unknown', said

def two_wishes(command):
    """Whether "less Sublime and more Rebelution" was taken for one artist."""
    name, argument = command
    return name in ('more', 'less') and bool(re.search(r"\b(?:and|but|then)\W+(?:\w+\W+)?(?:more|less|fewer)\b", argument, re.IGNORECASE))

def match_rules(said):
    for name, rule in RULES:
        if found := rule.fullmatch(said):
            argument = next((group for group in found.groups() if group), '')
            if name == 'skip' and re.search(r'queue|cue', said, re.IGNORECASE):
                argument = 'all'
            if name == 'repeat':
                argument = repeat_mode(said)
            # "play some reggae" is a radio too
            if name in ('play', 'radio') and (genre := find_genre(argument)):
                return 'radio', genre
            return name, argument
    return None

def words(text):
    return re.findall(r"\w+", text.lower())

def skip_count(said):
    """What to skip: a number of songs (1 if they didn't say), the numbers of songs as song_numbers gives them, 'all', 'radio', or 'playlist' for the rest of what's on."""
    said = said.strip().lower()
    if said in ('playlist', 'radio'):
        return said
    if said in ('all', 'everything'):
        return 'all'
    if said.isdecimal() or said in COUNTS:
        return max(int(said) if said.isdecimal() else COUNTS[said], 1)
    return song_numbers(said) or 1

def song_numbers(said):
    """[(5, 10)] for "songs 5 to 10", [(3, 3), (7, 7)] for "3 and 7". None if it's anything but numbers."""
    parts = [part for part in re.findall(r"\w+|[-–]", said.lower())
             if part not in ('the', 'song', 'songs', 'track', 'tracks', 'number', 'numbers', 'item', 'and', 'please')]
    if len(parts) == 2 and parts[1] == 'one':  # "the third one"
        parts.pop()
    ranges, upto = [], False
    for i, part in enumerate(parts):
        # "to" is also how "two" is heard
        if ranges and not upto and i + 1 < len(parts) and part in ('-', '–', 'to', 'through', 'thru', 'until', 'till'):
            upto = True
            continue
        number = int(part) if part.isdecimal() else COUNTS.get(part) or NUMBERS.get(part)
        if not number:
            return None
        if upto:
            first = ranges.pop()[0]
            ranges.append((min(first, number), max(first, number)))
        else:
            ranges.append((number, number))
        upto = False
    return ranges or None

def amount(word):
    if word.isdecimal():
        return int(word)
    return 1 if word in ('a', 'an') else {**COUNTS, **TENS}.get(word, 0)

def repeat_mode(said):
    """What a voice command wants repeated: 'song', 'queue' or 'off'."""
    if re.search(r"stop|quit|no\b|don't|off|cancel|unloop", said, re.IGNORECASE):
        return 'off'
    return 'queue' if re.search(r"queue|cue|playlist|radio|everything|all", said, re.IGNORECASE) else 'song'

def new_volume(said, now):
    """The volume "up", "half" or "80" means, from 0 to 200. 100 is the usual one."""
    said = str(said).lower()
    steps = {'up': 25, 'louder': 25, 'down': -25, 'quieter': -25, 'softer': -25}
    named = {'max': 200, 'full': 200, 'half': 50, 'mute': 0, 'unmute': 100}
    wanted = now + steps[said] if said in steps else named[said] if said in named else amount(said)
    return min(max(wanted, 0), 200)

def seek_target(said, position):
    """Where in the song "1:30", "+30" or "back twenty seconds" means, in seconds. None if it's no time."""
    said = said.strip().lower()
    if clock := re.search(r"(?:(\d+):)?(\d+):(\d\d)", said):
        seconds = int(clock[1] or 0) * 3600 + int(clock[2]) * 60 + int(clock[3])
    elif parts := re.findall(r"(\w+)\W+(hour|hr|min|sec)", said):
        seconds = sum(amount(number) * {'hour': 3600, 'hr': 3600, 'min': 60, 'sec': 1}[unit] for number, unit in parts)
    elif plain := re.fullmatch(r"[+-]?\s*(\d+)\s*s?", said):
        seconds = int(plain[1])
    else:
        return None
    if said.startswith('-') or re.search(r"\b(?:back|backwards?|rewind)\b", said):
        return max(position - seconds, 0)
    if said.startswith('+') or re.search(r"\b(?:forwards?|ahead)\b|^skip\b(?!.*\bto\b)", said):
        return position + seconds
    return seconds

def pick_item(titles, said):
    """Which of the queue's titles someone means: its number, or part of its name. None if unclear."""
    spoken = [word for word in words(said) if word not in ('the', 'number', 'song', 'item', 'please')]
    if not spoken or not titles:
        return None
    if spoken == ['last'] or spoken == ['last', 'one']:
        return len(titles) - 1
    if len(spoken) == 1 or (len(spoken) == 2 and spoken[1] == 'one'):
        number = int(spoken[0]) if spoken[0].isdecimal() else NUMBERS.get(spoken[0])
        if number:
            return number - 1 if number <= len(titles) else None
        # How /playlist and /radio groups are marked
        mark = {'radio': '📻', 'playlist': '📃'}.get(spoken[0])
        if mark:
            return next((i for i, title in enumerate(titles) if title.startswith(mark)), None)

    def score(title):
        in_title = words(title)
        return sum(bool(difflib.get_close_matches(word, in_title, 1, 0.75)) for word in spoken) / len(spoken)

    best = max(range(len(titles)), key=lambda i: score(titles[i]))
    return best if score(titles[best]) >= 0.6 else None
