"""The calls to YouTube, made with yt-dlp.

Runs as its own process, one per call (see _run_youtube in cogs/music.py): reads
a call as JSON on stdin and writes the result, or the error, as JSON on stdout.
"""
import contextlib
import json
import os
import shutil
import sys
import tempfile

import yt_dlp

# yt-dlp options
ytdl_format_options = {
    'format': 'ba/b',
    'outtmpl': 'songs/%(id)s.%(ext)s',
    'writeinfojson': True,
    'updatetime': False,  # mtime = download time, which cache eviction relies on
    'restrictfilenames': True,
    'noplaylist': True,
    'quiet': True,
    'noprogress': True,
    'default_search': 'auto',
    'source_address': '0.0.0.0',
    # No player_client override: yt-dlp picks the YouTube clients. Forcing
    # android,web with cookies skipped android and left web only format 18, a
    # 360p video with 96 kbps audio, instead of 130 kbps Opus.
    # JS challenges are solved with Node.js and the yt-dlp-ejs package
    'js_runtimes': {
        'node': {}
    },
}

# A Netscape cookie file from a logged-in YouTube session. In the cluster it
# is a read-only Secret mount that External Secrets keeps up to date.
COOKIES_FILE = os.getenv('COOKIES_FILE_PATH', '/app/cookies.txt')

# How much of a playlist is read. More than PLAYLIST_MAX_SONGS in cogs/music.py,
# to make up for the songs that can't be played.
PLAYLIST_READ_ENTRIES = 150


@contextlib.contextmanager
def _ytdl():
    """A YoutubeDL with its own copy of the cookie file.

    yt-dlp writes cookies back when it closes, which a read-only mount can't
    take, and a fresh copy per call picks up refreshed cookies without a restart.
    """
    opts = dict(ytdl_format_options)
    cookies = None
    if os.path.exists(COOKIES_FILE):
        fd, cookies = tempfile.mkstemp(suffix='.txt')
        os.close(fd)
        shutil.copyfile(COOKIES_FILE, cookies)
        opts['cookiefile'] = cookies
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            yield ydl
    finally:
        if cookies:
            os.unlink(cookies)


def extract(url, kwargs):
    with _ytdl() as ydl:
        data = ydl.extract_info(url, **kwargs)
        # Search results are lazy, and sanitize_info would turn them into a
        # string; read them while ydl is open
        if data and data.get('entries') is not None:
            data['entries'] = [entry for entry in data['entries'] if entry]
        return ydl.sanitize_info(data)


def download(info):
    with _ytdl() as ydl:
        ydl.process_ie_result(info, download=True)


def playlist(url):
    # No cookies: with them, anyone could list the account's private playlists
    opts = dict(ytdl_format_options, extract_flat='in_playlist', noplaylist=False,
                playlistend=PLAYLIST_READ_ENTRIES, writeinfojson=False)
    with yt_dlp.YoutubeDL(opts) as ydl:
        data = ydl.sanitize_info(ydl.extract_info(url, download=False))
        if not data:
            raise RuntimeError("YouTube sent an empty playlist")
        data['entries'] = [entry for entry in data.get('entries') or [] if entry]
        return data


def version():
    return yt_dlp.version.__version__


CALLS = {'extract': extract, 'download': download, 'playlist': playlist, 'version': version}


def main():
    # The result is the only thing on stdout; whatever yt-dlp prints goes to the log
    out, sys.stdout = sys.stdout, sys.stderr
    os.nice(10)  # playing audio comes first
    call, *args = json.load(sys.stdin)
    try:
        reply = {'result': CALLS[call](*args)}
    except Exception as e:
        reply = {'error': str(e)}
    json.dump(reply, out)


if __name__ == '__main__':
    main()
