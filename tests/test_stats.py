import json
import types

import stats
from cogs import music
from stats import Stats
from tests.fakes import text_of

class Store:
    def __init__(self, objects=None):
        self.objects = objects or {}
        self.up = self.writes = True

    async def read_json(self, key):
        return (True, json.loads(json.dumps(self.objects.get(key)))) if self.up else (False, None)

    async def write_json(self, key, data):
        if self.up and self.writes:
            self.objects[key] = json.loads(json.dumps(data))
        return self.up and self.writes

    async def read_all_json(self, prefix):
        return dict(self.objects) if self.up else {}

    async def usage(self):
        return (61, 300 * 1024**2) if self.up else None

def channel(channel_id, people, bots=1):
    members = [types.SimpleNamespace(bot=i < bots) for i in range(people + bots)]
    return types.SimpleNamespace(channel=types.SimpleNamespace(id=channel_id, members=members))

def bot(bot_id, channels, guilds=(1, 2)):
    return types.SimpleNamespace(user=types.SimpleNamespace(id=bot_id), voice_clients=channels,
                                 guilds=[types.SimpleNamespace(id=g) for g in guilds])

async def test_totals_add_up_over_both_bots():
    store = Store()
    main = Stats(bot(1, [channel(5, 3), channel(6, 2)]), store)
    test = Stats(bot(2, [channel(5, 3), channel(7, 1)], guilds=(2, 3)), store)
    for _ in range(4):
        main.song_started()
    test.song_started()
    await main.save()
    totals = await test.totals()
    # The channel both are in counts once, and so does the server
    assert (totals['listeners'], totals['servers'], totals['played'], totals['most']) == (6, 3, 5, 5)

async def test_old_live_numbers_do_not_count(monkeypatch):
    store = Store()
    await Stats(bot(1, [channel(5, 3)]), store).save()
    store.objects['stats-1.json']['at'] -= stats.LIVE_SECONDS + 1
    totals = await Stats(bot(2, []), store).totals()
    assert (totals['listeners'], totals['most']) == (0, 3)

async def test_the_count_survives_restarts_and_outages():
    store = Store()
    first = Stats(bot(1, []), store)
    first.song_started()
    await first.save()
    await first.save()
    assert store.objects['stats-1.json']['played'] == 1

    second = Stats(bot(1, []), store)
    store.up = False
    second.song_started()
    await second.save()  # must not start again from zero
    store.up = True
    second.song_started()
    await second.save()
    assert store.objects['stats-1.json']['played'] == 3

async def test_plays_per_song_over_both_bots():
    store = Store()
    main, test = Stats(bot(1, []), store), Stats(bot(2, []), store)
    main.song_started('a')
    main.song_started('a')
    main.song_started('b')
    test.song_started('a')
    assert test.plays('a') == 1
    await main.save()
    await test.save()
    await test.save()  # nothing is counted twice
    test.song_started('a')
    assert (test.plays('a'), test.plays('b'), test.plays('c')) == (4, 1, 0)
    await test.save()
    again = Stats(bot(2, []), store)
    await again.save()
    assert again.plays('a') == 4

async def test_stats_card(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'songs').mkdir()
    for store, cached in ((Store(), '**61** songs cached, 300.0 MB'), (None, '**0** songs cached')):
        cog = object.__new__(music.Music)
        cog.song_store = store
        cog.stats = Stats(bot(1, [channel(5, 2)]), store)
        sent = []

        async def send(view, allowed_mentions, sent=sent):
            sent.append(text_of(view))

        async def defer():
            pass

        await cog.send_stats(types.SimpleNamespace(response=types.SimpleNamespace(defer=defer, is_done=lambda: True),
                                                   followup=types.SimpleNamespace(send=send)))
        assert '**2** listening now' in sent[0] and cached in sent[0] and '**2** servers' in sent[0]

async def test_the_status_shows_totals_and_only_changes_when_they_do():
    shown = []

    async def change_presence(activity):
        shown.append(activity.name)

    cog = object.__new__(music.Music)
    cog.song_store, cog.status = Store(), None
    cog.bot = bot(1, [channel(5, 2)])
    cog.bot.change_presence = change_presence
    cog.stats = Stats(cog.bot, cog.song_store)
    await cog.show_status()
    assert shown == ["The Don'ju | /help"]  # the totals aren't read yet
    cog.stats.song_started('a')
    await cog.stats.save()
    await cog.show_status()
    await cog.show_status()
    assert shown[1:] == ['🎧 2 listening • 1 played • 61 cached']
    await cog.show_status(again=True)
    assert len(shown) == 3
    cog.song_store.up = False
    await cog.show_status()
    assert shown[-1] == '🎧 2 listening • 1 played'
