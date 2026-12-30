"""What people say to the bot, and which command they mean."""
import difflib
import re

from genres import find_genre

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

# First match wins; a group is the command's argument
RULES = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in (
    ('stats', r"(?:(?:show|open)\W+(?:me\W+)?(?:the\W+)?)?(?:stats|statistics)"),
    ('unlisten', r"(?:stop|quit) listening.*"),
    ('skip', r"skip\W+(?:to the end of\W+)?(?:(?:the|this|that|whole|entire|rest of)\W+)*(playlist|radio)(?:\W+please)?"),
    ('skip', r"skip\W+(all|everything)(?:\W+(?:of|the|them|it|these|those|songs?|tracks?|music|queue|in|please))*|"
             r"skip\W+(?:the\W+)?(?:(?:whole|entire|rest of the)\W+)?(?:queue|cue)"),
    ('skip', r"skip\W+(?:(?:the|next|ahead|a|another)\W+)*(\d+|" + '|'.join(COUNTS) + r")"
             r"(?:\W+(?:of|more|songs?|tracks?|times|please))*"),
    ('skip', r"(?:skip|next)" + FILLER),
    ('stop', r"stop" + FILLER),
    ('playing', r"(?:what's|what is|whats|was|now) (?:currently )?playing.*|what song is (?:this|that|it).*|"
                r"(?:what's|what is|whats) (?:this|that) song.*"),
    ('queue', r"(?:(?:show|open|what's|what is|whats)\W+(?:me\W+)?(?:in\W+|on\W+)?(?:the\W+)?)?(?:queue|cue|q)|"
              r"(?:what's|what is|whats) (?:up )?next"),
    ('remove', r"(?:remove|delete)\W+(.+)"),
    ('playlist', r"(?:(?:play|start|put on|queue up|queue|add)\W+)?(?:(?:me|us)\W+)?(?:(?:a|the|my)\W+)?playlist\W+"
                 r"(?:(?:called|named|of|for|with|by)\W+)?(.+)|"
                 r"(?:play|start|put on|queue up|queue|add)\W+(?:(?:me|us)\W+)?(?:(?:a|an|the|my|some)\W+)?"
                 r"(?!(?:a|an|the|my|some|this|that)\W+playlist)(.+?)\W+playlist(?:\W+please)?"),
    # No argument: like the song that's playing
    ('radio', r"(?:(?:play|start|put on|turn on|make|create)\W+)?(?:(?:me|us)\W+)?(?:(?:a|the)\W+)?radio(?:\W+(?:of|for|from|with|like))?" + THIS + "?|"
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
    ('random', r"play\W+(?:(?:something|anything|a)\W+)?random(?:\W+(?:song|one|music))?"),
    ('play', r"(?:play|put on)\W+(.+)"),
    ('help', r"help.*"),
)]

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
    for name, rule in RULES:
        if found := rule.fullmatch(said):
            argument = next((group for group in found.groups() if group), '')
            if name == 'skip' and re.search(r'queue|cue', said, re.IGNORECASE):
                argument = 'all'
            # "play some reggae" is a radio too
            if name in ('play', 'radio') and (genre := find_genre(argument)):
                return 'radio', genre
            return name, argument
    return 'unknown', said

def words(text):
    return re.findall(r"\w+", text.lower())

def skip_count(said):
    """What to skip: a number of songs (1 if they didn't say), 'all', or 'playlist' for the rest of a playlist or radio."""
    said = said.strip().lower()
    if said in ('playlist', 'radio'):
        return 'playlist'
    if said in ('all', 'everything'):
        return 'all'
    return max(int(said) if said.isdecimal() else COUNTS.get(said, 1), 1)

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
