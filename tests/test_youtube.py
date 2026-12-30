import itertools
import json

import yt_dlp

import youtube


def test_lazy_search_results_survive_the_trip_between_processes(monkeypatch):
    def extract_info(self, url, **kwargs):
        return {'id': 'x', 'entries': itertools.islice(iter([{'id': 'a'}, None, {'id': 'b'}]), 5)}

    monkeypatch.setattr(yt_dlp.YoutubeDL, 'extract_info', extract_info)
    data = json.loads(json.dumps(youtube.extract('ytsearch5:x', {'process': False})))
    assert [entry['id'] for entry in data['entries']] == ['a', 'b']


def test_a_single_song_has_no_entries(monkeypatch):
    monkeypatch.setattr(yt_dlp.YoutubeDL, 'extract_info', lambda self, url, **kwargs: {'id': 'x'})
    assert 'entries' not in youtube.extract('url', {})
