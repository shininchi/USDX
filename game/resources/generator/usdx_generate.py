#!/usr/bin/env python3
"""Generate an UltraStar song with UltraSinger, for the in-game song generator.

The game runs this script with UltraSinger's own Python and reads its output
line by line. Lines starting with "@@" are for the game:

  @@STAGE <name>   a new step started (download, separate, transcribe, pitch, write)
  @@DONE <path>    the song txt that was written
  @@ERROR <text>   generation failed

Modes:
  --input FILE|URL --out DIR       new song folder inside DIR
  --input FILE --replace TXT       write new notes into an existing song txt,
                                   keeping its header (title, artist, cover...)
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
import urllib.request

import song_cleanup

STAGES = [
    ("Downloading", "download"),
    ("Separating vocals", "separate"),
    ("Loading whisper", "transcribe"),
    ("Transcribing", "transcribe"),
    ("Pitching", "pitch"),
    ("Creating UltraStar file", "write"),
]

ANSI = re.compile(r"\x1b\[[0-9;]*m")

# header tags whose value comes from the generated file, not the old one
# the medley's beats are those of the old notes; set_chorus_tags finds them again
REPLACED_TAGS = {"VERSION", "BPM", "GAP", "ENCODING", "RELATIVE", "NOTESGAP",
                 "MEDLEYSTARTBEAT", "MEDLEYENDBEAT"}

# better word timing than the small default models of whisperx
ALIGN_MODELS = {
    "es": "jonatasgrosman/wav2vec2-large-xlsr-53-spanish",
}

# #LANGUAGE values to the codes Whisper can align without extra models
LANGUAGE_CODES = {
    "es": ["spanish", "español", "espanol", "castellano"],
    "en": ["english", "inglés", "ingles"],
    "fr": ["french", "français", "francais", "francés", "frances"],
    "de": ["german", "deutsch", "alemán", "aleman"],
    "it": ["italian", "italiano"],
    "pt": ["portuguese", "português", "portugues", "portugués"],
    "nl": ["dutch", "nederlands", "holandés", "holandes"],
    "ja": ["japanese", "japonés", "japones"],
    "zh": ["chinese", "chino"],
    "uk": ["ukrainian", "ucraniano"],
}


CHILD = None

# what placed the lines of the song: the synced times of the lyrics
# found online, or where Whisper heard them (no synced lyrics, or they fit
# nowhere); #COMMENT says
PLACED_BY = "Whisper"
# who had the lyrics found online: LRCLIB, or the site lrcmux took them from
LYRICS_FROM = "LRCLIB"


def stop(_signum, _frame):
    # the game cancels by terminating this script; take UltraSinger with it
    if CHILD and CHILD.poll() is None:
        CHILD.terminate()
    raise KeyboardInterrupt


def say(line):
    print(line, flush=True)


LYRICS_FILES = ("lyrics.txt", "letra.txt")  # the first is the one written
LRCLIB = "https://lrclib.net/api/"
LRCMUX = "https://api.lrcmux.dev/"
LRCLIB_AGENT = "USDX song generator (https://github.com/shininchi/USDX)"


def lrclib_request(path, params, api=LRCLIB, name="LRCLIB"):
    """JSON from LRCLIB's public API (None on errors), retrying when busy."""
    url = api + path + "?" + urllib.parse.urlencode(params)
    for attempt in range(5):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": LRCLIB_AGENT})
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code not in (429, 500, 502, 503, 504):
                print("%s: %s" % (name, e), flush=True)
                return None
        except Exception as e:
            print("%s: %s" % (name, e), flush=True)
            return None
        time.sleep(2 + 3 * attempt)
    print("%s is busy" % name, flush=True)
    return None


def audio_seconds(path, ffmpeg_dir):
    ffprobe = os.path.join(ffmpeg_dir, "ffprobe") if ffmpeg_dir else "ffprobe"
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
                              "csv=p=0", path], capture_output=True, text=True, timeout=20).stdout
        return float(out.strip())
    except Exception:
        return 0


def fetch_lyrics(artist, title, seconds, folder):
    """The song's lyrics from LRCLIB (https://lrclib.net), or else from the
    sites lrcmux looks in, saved in folder; None if not found."""
    # an accent written as a separate mark (as macOS keeps file names and
    # some tags: "i" + "´") finds nothing
    artist = unicodedata.normalize("NFC", artist)
    title = without_track_number(unicodedata.normalize("NFC", title))
    return lrclib_lyrics(artist, title, seconds, folder) or lrcmux_lyrics(artist, title, seconds, folder)


def save_lrc(folder, text, length):
    """Lyrics saved as an LRC file, with the length of the recording its
    synced times are for ("[length: 03:58]"), to know if it is this one."""
    path = os.path.join(folder, "online.lyrics.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        if length and re.search(r"^\[\d+:\d", text, re.MULTILINE):
            minutes, rest = divmod(float(length), 60)
            f.write("[length: %02d:%05.2f]\n" % (minutes, rest))
        f.write(text.strip() + "\n")
    return path


def lrcmux_lyrics(artist, title, seconds, folder):
    """The song's lyrics from lrcmux (https://lrcmux.dev), which looks in
    YouTube Music and Genius and has many songs LRCLIB lacks; synced by
    line when there are. KuGou's are left out: they hide swear words."""
    global LYRICS_FROM
    params = {"artist": artist, "title": title, "level": "line", "sources": "!lrclib,!kugou"}
    if seconds:
        params["duration"] = int(round(seconds))
    found = lrclib_request("get", params, LRCMUX, "lrcmux")
    lines = (found or {}).get("lines") or []
    if not lines:
        return None
    text = []
    for n, line in enumerate(lines):
        if line.get("start") is None:
            text.append(line.get("text", ""))
            continue
        text.append("[%s] %s" % (lrc_time(line["start"]), line.get("text", "")))
        # an empty timed line where the singing stops before the next one
        end, next_start = line.get("end"), lines[n + 1].get("start") if n + 1 < len(lines) else None
        if end is not None and (next_start is None or next_start - end > 50):
            text.append("[%s]" % lrc_time(end))
    track = found.get("track") or {}
    source = ((found.get("meta") or {}).get("source") or {}).get("name") or "lrcmux"
    LYRICS_FROM = source
    path = save_lrc(folder, "\n".join(text), track.get("duration"))
    print("Lyrics from %s via lrcmux (%s): %s - %s" % (source, (found.get("meta") or {}).get("level"),
                                                      track.get("artist"), track.get("title")), flush=True)
    return path


def lrc_time(ms):
    minutes, rest = divmod(ms / 1000.0, 60)
    return "%02d:%05.2f" % (minutes, rest)


def lrclib_lyrics(artist, title, seconds, folder):
    """The song's lyrics from LRCLIB (https://lrclib.net), the synced ones
    ("[mm:ss.xx] line") when there are, saved in folder; None if not found."""
    global LYRICS_FROM
    found = None
    if seconds:
        found = lrclib_request("get", {"artist_name": artist, "track_name": title,
                                       "duration": int(round(seconds))})
    if found and found.get("instrumental"):
        return None
    if not found or not found.get("syncedLyrics"):
        results = [r for r in lrclib_request("search", {"artist_name": artist, "track_name": title}) or []
                   if (r.get("plainLyrics") or r.get("syncedLyrics")) and not r.get("instrumental")]
        if seconds:
            results.sort(key=lambda r: abs((r.get("duration") or 0) - seconds))
        # the same song: the closest length, within a few seconds
        close = [r for r in results if not seconds or abs((r.get("duration") or 0) - seconds) <= 8]
        if not found and close:
            found = close[0]
        # synced lyrics of another version (a videoclip, a long silent
        # ending) still place the lines: lyrics_hook moves them to fit this
        # one, or leaves them out when they do not fit
        synced = [r for r in results if r.get("syncedLyrics")
                  and (not seconds or abs((r.get("duration") or 0) - seconds) <= 30)]
        if synced and not (found and found.get("syncedLyrics")):
            found = synced[0]
    if not found:
        return None
    text = found.get("syncedLyrics") or found.get("plainLyrics")
    if not text:
        return None
    LYRICS_FROM = "LRCLIB"
    path = save_lrc(folder, text, found.get("duration"))
    print("Lyrics from LRCLIB (%s): %s - %s" % ("synced" if found.get("syncedLyrics") else "plain",
                                               found.get("artistName"), found.get("trackName")), flush=True)
    return path


def plain_lyrics(path):
    """The lines of a lyrics file without LRC times."""
    lines = []
    for line in read_text(path).splitlines():
        line = re.sub(r"^(\[\d+:\d+(?:[.:]\d+)?\])+", "", line).strip()
        if line and not re.fullmatch(r"\[length:[^\]]*\]", line, re.IGNORECASE):
            lines.append(line)
    return lines


# everyday words that tell a language from the others. Catalan and Galician
# are only here so they are not taken for Spanish or Portuguese: Whisper is
# left to recognise them
COMMON_WORDS = {
    "es": "que de la el en y no me a mi tu te se lo un una es con por para si yo los las del más qué como cuando está "
          "estoy pero todo ya sin porque soy eres quiero ser hay su al le nos muy aquí nada este esta",
    "en": "the you i to and a me my it in of that is on your we be for all no do don't i'm it's but so with this just "
          "what can when are was have not they she he will know if there like up out now from at",
    "fr": "je de la le et que tu les à un pas en une mon dans est pour des moi ne qui ce sur toi plus on mais me te j'ai "
          "c'est du se comme il elle nous vous si au avec tout ma",
    "de": "ich du und die der das nicht ist ein mich in mir wir es dich zu den mit so wie auf war wenn sie was dir nur "
          "für bin eine von mein aber auch noch alles hast kann",
    "it": "che di la il non e mi un è per ti a una in sono più se ma con io tu come lo ho del della perché cosa questo "
          "quando gli nel sei mio chi anche già le",
    "pt": "que de o a não e eu você me um uma é pra do da em no na se meu te com mais minha os as por seu quando tudo "
          "sem vai tem ser só mas está sua muito bem aqui já",
    "ca": "que de la el i no em amb un una per és les els tu jo si meu com del més però quan tot sóc són aquest aquesta "
          "al va vull res sense ets estic molt ja d'un l'amor nosaltres",
    "gl": "que de a o e non me unha un do da no na eu ti é os as por máis cando coa co meu miña son sen todo pero polo "
          "pola dun dunha teu túa moi xa hai",
}
LYRICS_WORDS = 25       # fewer do not tell the language
COMMON_SHARE = 0.2      # words of the lyrics that are everyday ones
LANGUAGE_MARGIN = 1.35  # times more everyday words than the next language


def lyrics_language(path):
    """The language of a lyrics file, None if it is not clear.

    Whisper tells it from the first 30 seconds, which are often music: it took
    a Spanish song with a long intro for an English one."""
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)*",
                       unicodedata.normalize("NFC", " ".join(plain_lyrics(path))).lower().replace("\u2019", "'"))
    if len(words) < LYRICS_WORDS:
        return None
    shares = sorted(((sum(w in common for w in words) / len(words), code)
                     for code, common in ((c, set(t.split())) for c, t in COMMON_WORDS.items())), reverse=True)
    (share, code), (second, _) = shares[:2]
    if share < COMMON_SHARE or share < second * LANGUAGE_MARGIN or code not in LANGUAGE_CODES:
        return None
    return code


def lyrics_in(folder):
    for name in sorted(os.listdir(folder)):
        if name.lower() in LYRICS_FILES or name.lower().endswith(".lyrics.txt"):
            return os.path.join(folder, name)
    return None


MISSING_LINE_SECONDS = 1.2  # voice without lyrics this long is marked in lyrics.txt


def voiced_spans(vocals_wav, start, end):
    """Share of 0.1 s steps between start and end with the voice singing."""
    try:
        import librosa
        import numpy as np
        y, sr = librosa.load(vocals_wav, sr=16000, mono=True, offset=start, duration=end - start)
        rms = librosa.feature.rms(y=y, hop_length=1600)[0]
        return float((librosa.amplitude_to_db(rms, ref=1.0) > -30).mean()) if len(rms) else 0.0
    except Exception:
        return 0.0


def write_heard_lyrics(song_txt, vocals=None):
    """Saves the lyrics of the song as lyrics.txt, to be corrected by hand
    and used in the next generation, unless the folder already has one.

    Where the voice sings but the transcription heard nothing (Whisper skips
    repeated choruses), a "(...)" line marks that a line is missing."""
    folder = os.path.dirname(song_txt)
    if lyrics_in(folder):
        return
    header, body = split_song(read_text(song_txt))
    bpm = tag_value(header, "BPM")
    gap = tag_value(header, "GAP") / 1000.0
    beat = 60.0 / (bpm * 4) if bpm > 0 else 0
    lines = []  # (text, start, end) in seconds
    text, start, end = "", None, None
    for line in body + ["E"]:
        if line[:1] in song_cleanup.NOTE_TYPES:
            parts = line.split(" ", 4)
            text += (parts[4] if len(parts) > 4 else "").replace("~", "")
            if start is None:
                start = gap + int(parts[1]) * beat
            end = gap + (int(parts[1]) + int(parts[2])) * beat
        elif line[:1] in ("-", "E"):
            if text.strip():
                lines.append((" ".join(text.split()), start, end))
            text, start, end = "", None, None

    out = []
    prev_end = 0.0
    for text, start, end in lines:
        if vocals and beat and start - prev_end >= MISSING_LINE_SECONDS \
                and voiced_spans(vocals, prev_end, start) >= 0.6:
            minute, second = divmod(int(prev_end), 60)
            out.append("(¿falta una frase? %d:%02d)" % (minute, second))
        out.append(text)
        prev_end = end
    with open(os.path.join(folder, LYRICS_FILES[0]), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")


def find_lyrics(args):
    """A lyrics file next to the song, or the one given with --lyrics."""
    if args.lyrics:
        return args.lyrics if os.path.isfile(args.lyrics) else None
    if args.replace:
        folder = os.path.dirname(args.replace)
    elif os.path.isfile(args.input):
        folder = os.path.dirname(os.path.abspath(args.input))
    else:
        return None
    return lyrics_in(folder)


AUDIO_EXTS = (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wav")


def audio_only(path, work, ffmpeg_dir):
    """A copy of an audio file without the cover picture inside it.

    UltraSinger takes an mp3 with an embedded cover for a video and then
    fails writing the audio over the file it reads. The audio is copied as
    it is, so the timing does not change."""
    if not os.path.isfile(path) or os.path.splitext(path)[1].lower() not in AUDIO_EXTS:
        return path
    ffmpeg = os.path.join(ffmpeg_dir, "ffmpeg") if ffmpeg_dir else "ffmpeg"
    folder = os.path.join(work, "input")
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, os.path.basename(path))
    result = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", path,
                             "-map", "0:a:0", "-c", "copy", "-map_metadata", "0", target],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.returncode != 0 or not os.path.isfile(target):
        print("Could not copy the audio: " + result.stdout.strip(), flush=True)
        return path
    return target


def run_ultrasinger(args, out_dir, language, lyrics):
    global PLACED_BY
    PLACED_BY = "Whisper"
    script = os.path.join(args.ultrasinger, "src", "UltraSinger.py")
    if lyrics:
        print("Using the lyrics in " + lyrics, flush=True)
    hook = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "lyrics_hook.py"), lyrics or "-"]
    cmd = [sys.executable, "-u", "-B"] + hook + [script,
           "-i", audio_only(args.input, out_dir, args.ffmpeg), "-o", out_dir,
           "--format_version", "1.0.0",
           "--disable_karaoke",
           "--keep_cache",
           "--whisper", args.whisper]
    if language:
        cmd += ["--language", language]
        if language in ALIGN_MODELS:
            cmd += ["--whisper_align_model", ALIGN_MODELS[language]]
    if args.ffmpeg:
        cmd += ["--ffmpeg", args.ffmpeg]
    env = dict(os.environ, PYTHONUNBUFFERED="1", USDX_CHAR_TIMES=os.path.join(out_dir, CHAR_TIMES))
    if os.path.isfile(args.input):
        # its tags and cover are used, not what MusicBrainz says (minutes)
        env["USDX_SKIP_MUSICBRAINZ"] = "1"
    # ffmpeg must be on the PATH for the libraries that do not take a path
    if args.ffmpeg:
        env["PATH"] = args.ffmpeg + os.pathsep + env.get("PATH", "")
    global CHILD
    proc = CHILD = subprocess.Popen(cmd, cwd=os.path.join(args.ultrasinger, "src"),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, text=True, errors="replace", bufsize=1)
    last = None
    tail = []
    song_written = False
    for raw in proc.stdout:
        line = ANSI.sub("", raw.rstrip("\r\n"))
        print(line, flush=True)
        tail = (tail + [line])[-20:]
        # what comes after the song file (points, midi, sheet) is extra
        if "Calculating Ultrastar Points" in line:
            song_written = True
        if "lines placed by their synced times" in line:  # lyrics_hook
            PLACED_BY = LYRICS_FROM
        for text, stage in STAGES:
            if text in line and stage != last:
                last = stage
                say("@@STAGE " + stage)
                break
    if proc.wait() != 0 and song_written:
        print("UltraSinger failed after writing the song, which is kept", flush=True)
    elif proc.returncode != 0:
        errors = [l for l in tail if "Error" in l or "error" in l]
        raise RuntimeError((errors or tail or ["UltraSinger failed"])[-1].strip())


def find_file(out_dir, name):
    for root, _dirs, files in os.walk(out_dir):
        if name in files:
            return os.path.join(root, name)
    return None


def language_code(value):
    value = (value or "").strip().lower()
    for code, names in LANGUAGE_CODES.items():
        if value == code or value in names:
            return code
    return None


def song_language(txt):
    for line in split_song(read_text(txt))[0]:
        if tag_of(line) == "LANGUAGE":
            return language_code(line.split(":", 1)[1].split(",")[0])
    return None


def tag_value(header, tag, default=0.0):
    for line in header:
        if tag_of(line) == tag:
            try:
                return float(line.split(":", 1)[1].strip().replace(",", "."))
            except ValueError:
                pass
    return default


def pitch_track_file(folder):
    """UltraSinger's cached pitch track (SwiftF0) of the song, or None."""
    for root, _dirs, files in os.walk(folder):
        for name in files:
            if name.startswith("swiftf0") and name.endswith(".json"):
                return os.path.join(root, name)
    return None


CHAR_TIMES = "char_times.json"  # the letters' times, left by lyrics_hook


def clean_up_song(txt, vocals, lyrics=None, char_times=None):
    """Rewrites UltraSinger's notes with song_cleanup."""
    header, body = split_song(read_text(txt))
    bpm = tag_value(header, "BPM")
    if bpm <= 0:
        return
    gap = tag_value(header, "GAP")
    onsets = song_cleanup.vocal_onsets(vocals) if vocals else []
    lyric_lines = None
    if lyrics:
        import lyrics_hook
        lyric_lines = lyrics_hook.read_lyrics(lyrics)
    levels = song_cleanup.vocal_levels(vocals) if vocals else []
    voiced = song_cleanup.vocal_activity(vocals, levels) if vocals else []
    pitch_track, doubtful = song_cleanup.vocal_pitch(vocals) if vocals else (None, None)
    if pitch_track is None:
        track = pitch_track_file(os.path.dirname(txt))
        pitch_track = song_cleanup.read_pitch_track(track) if track else None
    centre = song_cleanup.centre_levels(vocals) if vocals else None
    if pitch_track is not None:
        song_cleanup.write_pitch_file(os.path.splitext(txt)[0] + ".pitch", pitch_track, doubtful)
    split = song_cleanup.syllable_splitter(song_language(txt) or "")
    letters = None
    if char_times and os.path.exists(char_times):
        with open(char_times, encoding="utf-8") as f:
            letters = json.load(f)
    body = song_cleanup.clean_up(body, bpm, gap, onsets, lyric_lines, voiced, pitch_track, split, levels, letters,
                                 centre)
    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + body) + "\n")


def tags_of(path, ffmpeg_dir):
    """(artist, title) from the file's tags (ID3...), or None."""
    ffprobe = os.path.join(ffmpeg_dir, "ffprobe") if ffmpeg_dir else "ffprobe"
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format_tags=artist,title",
                              "-of", "json", path], capture_output=True, text=True, timeout=20).stdout
        tags = {k.lower(): v.strip() for k, v in json.loads(out).get("format", {}).get("tags", {}).items()}
    except Exception:
        return None
    if tags.get("artist") and tags.get("title"):
        return tags["artist"], without_track_number(tags["title"])
    return None


def without_track_number(title):
    """A title without the track number some files carry in it ("05 - Con
    un Solo Dedo", "3. Rocíos"), which no lyrics site has; a title that is
    only a number ("1999") stays."""
    return re.sub(r"^\d{1,3}\s*[-.–—]\s+(?=\S)", "", title).strip() or title


def name_from_file(path, ffmpeg_dir=None):
    """(artist, title) of an audio or video file: from its tags, or from a
    name like "02 Artist - Title.ext" (the track number is dropped); None
    if neither says."""
    tags = tags_of(path, ffmpeg_dir)
    if tags:
        return tags
    base = os.path.splitext(os.path.basename(path))[0]
    base = re.sub(r"^\d{1,3}[\s.\-_]+", "", base).strip()
    if " - " not in base:
        return None
    artist, title = (p.strip() for p in base.split(" - ", 1))
    return (artist, title) if artist and title else None


# what video sites add to a song's name: "(Official Video)", "[Videoclip]"
VIDEO_TAGS = re.compile(r"\s*[\(\[][^\)\]]*(official|oficial|video|v[ií]deo|clip|lyric|letra|audio|"
                        r"visuali[sz]er|hd|4k|remaster)[^\)\]]*[\)\]]", re.IGNORECASE)


def one_video(url):
    """The video alone of a link that also names its playlist ("watch?v=X
    &list=RD...", a YouTube Mix): the download would go through the whole
    playlist instead, until YouTube stops it for too many requests."""
    if not re.match(r"https?://", url):
        return url
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(k == "v" for k, _ in query) and parts.netloc != "youtu.be":
        return url
    query = [(k, v) for k, v in query if k not in ("list", "index", "start_radio", "pp")]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def name_from_url(url):
    """(artist, title, seconds) of a video by its page: the music
    metadata when the site has it, else its title "Artist - Song" without
    what video sites add, or the channel as the artist; None if unknown."""
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True,
                               "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:  # the lyrics are heard by Whisper then
        print("No video info: %s" % e, flush=True)
        return None
    seconds = info.get("duration") or 0
    artist = (info.get("artist") or info.get("creator") or "").split(",")[0].strip()
    track = (info.get("track") or "").strip()
    if artist and track:
        return artist, track, seconds
    title = VIDEO_TAGS.sub("", info.get("title") or "").strip()
    for dash in (" - ", " – ", " — "):
        if dash in title:
            artist, track = (p.strip() for p in title.split(dash, 1))
            if artist and track:
                return artist, track, seconds
    channel = re.sub(r"(\s*-\s*Topic|VEVO)$", "", info.get("channel") or info.get("uploader") or "").strip()
    return (channel, title, seconds) if channel and title else None


def lyrics_origin(source, lyrics):
    """Where the lyrics came from, for the comment of the song."""
    if source in ("lrclib", "lrcmux"):
        synced = any(re.match(r"\[\d+:\d", l) for l in read_text(lyrics).splitlines())
        return "letra de %s, %s" % (LYRICS_FROM, "sincronizada" if synced else "sin tiempos")
    if source == "user":
        return "letra de %s" % os.path.basename(lyrics)
    return "letra oída por Whisper"


COMMENT_PREFIX = "Generada"


def set_origin_comment(txt, source, lyrics):
    """Says in the song's #COMMENT where the lyrics came from and what
    placed the lines; a comment of someone else's is kept."""
    header, body = split_song(read_text(txt))
    old = [l for l in header if tag_of(l) == "COMMENT"]
    if old and old[0].split(":", 1)[1].strip() and \
            not old[0].split(":", 1)[1].strip().startswith((COMMENT_PREFIX, "UltraSinger")):
        return
    comment = "#COMMENT:%s: %s; líneas colocadas por %s" % (
        COMMENT_PREFIX, lyrics_origin(source, lyrics), PLACED_BY)
    header = [l for l in header if tag_of(l) != "COMMENT"] + [comment]
    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + body) + "\n")


END_QUIET_SECONDS = 4.0  # a silent or noisy ending this long is cut with #END
END_QUIET_DB = 20       # that far below the song's usual loudness
END_AFTER_SECONDS = 1.0  # the song ends this long after the quiet starts
SILENCE_DB = -60        # quieter than this is silence


def loudness(audio, ffmpeg_dir, per_second):
    """The audio's loudness in dB, per_second values a second; None if it
    cannot be read."""
    ffmpeg = os.path.join(ffmpeg_dir, "ffmpeg") if ffmpeg_dir else "ffmpeg"
    try:
        import numpy as np
        raw = subprocess.run([ffmpeg, "-v", "error", "-i", audio, "-ac", "1", "-ar", "8000",
                              "-f", "s16le", "-"], capture_output=True, timeout=120).stdout
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
        size = 8000 // per_second
        windows = x[:len(x) // size * size].reshape(-1, size)
        return 10 * np.log10((windows ** 2).mean(axis=1) + 1e-12)
    except Exception:
        return None


def quiet_ending(audio, ffmpeg_dir):
    """Where the quiet that lasts to the end of the audio starts (s): silence,
    or the noise after the music of a recording made live or for a video.
    None if the audio does not end that way."""
    import numpy as np
    db = loudness(audio, ffmpeg_dir, 1)
    if db is None or len(db) < 30:
        return None
    # silence: the last chord rings out into it, as quiet as such noise
    k = len(db)
    while k > 0 and db[k - 1] < SILENCE_DB:
        k -= 1
    if len(db) - k >= END_QUIET_SECONDS:
        return float(k)
    # over 5 s, so a knock or a cough in the noise does not end it
    smooth = [np.median(db[max(0, i - 2):i + 3]) for i in range(len(db))]
    quiet = np.median(db) - END_QUIET_DB
    k = len(db)
    while k > 0 and smooth[k - 1] < quiet:
        k -= 1
    return float(k) if len(db) - k >= END_QUIET_SECONDS else None


def set_end_at_silence(txt, ffmpeg_dir):
    """Ends a song that ends in silence (a hidden track, a long fade into
    nothing, a video's credits) soon after the sound stops, with #END; an
    #END already there is kept."""
    header, body = split_song(read_text(txt))
    tags = {tag_of(l): l.split(":", 1)[1].strip() for l in header if ":" in l}
    audio = tags.get("AUDIO") or tags.get("MP3")
    bpm = tag_value(header, "BPM")
    if "END" in tags or not audio or bpm <= 0:
        return
    silence = quiet_ending(os.path.join(os.path.dirname(txt), audio), ffmpeg_dir)
    if silence is None:
        return
    last = max((int(l.split()[1]) + int(l.split()[2]) for l in body
                if l[:1] in ":*FRG" and len(l.split()) >= 4), default=0)
    sung_until = tag_value(header, "GAP") / 1000.0 + last * 60.0 / (bpm * 4)
    end = max(silence, sung_until) + END_AFTER_SECONDS
    header.append("#END:%d" % round(end * 1000))
    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + body) + "\n")


START_QUIET_SECONDS = 3.0   # silence or noise this long before the music is skipped with #START
START_BEFORE_SECONDS = 0.5  # the song starts this long before the music
START_STEP = 10             # loudness values a second to find where the music starts


def quiet_start(audio, ffmpeg_dir):
    """Where the music starts (s) after the silence or noise that a video
    often has first (a title, people talking), None if the audio starts
    with the music."""
    import numpy as np
    db = loudness(audio, ffmpeg_dir, START_STEP)
    if db is None or len(db) < 30 * START_STEP:
        return None
    # over half a second, so a click does not start it
    half = START_STEP // 2
    smooth = np.array([np.median(db[i:i + half]) for i in range(len(db))])
    quiet = max(SILENCE_DB, np.median(db) - END_QUIET_DB)
    k = int(np.argmax(smooth >= quiet))
    return k / START_STEP if k >= START_QUIET_SECONDS * START_STEP else None


def set_start_at_silence(txt, ffmpeg_dir):
    """Starts a song that starts with silence or noise where the music
    starts, with #START; a #START already there is kept."""
    header, body = split_song(read_text(txt))
    tags = {tag_of(l): l.split(":", 1)[1].strip() for l in header if ":" in l}
    audio = tags.get("AUDIO") or tags.get("MP3")
    bpm = tag_value(header, "BPM")
    if "START" in tags or not audio or bpm <= 0:
        return
    music = quiet_start(os.path.join(os.path.dirname(txt), audio), ffmpeg_dir)
    if music is None:
        return
    first = min((int(l.split()[1]) for l in body if l[:1] in ":*FRG" and len(l.split()) >= 4), default=0)
    sung_from = tag_value(header, "GAP") / 1000.0 + first * 60.0 / (bpm * 4)
    start = min(music, sung_from) - START_BEFORE_SECONDS
    if start >= START_QUIET_SECONDS - START_BEFORE_SECONDS:
        set_tags(txt, {"START": "%.2f" % start})


CHORUS_MIN_LINES = 2    # lines sung again in the same order that make a chorus
SAME_LINE = 0.8         # lines this alike are the same line ("…la luz, oh oh")
MEDLEY_MIN_SECONDS = 30.0  # a medley part shorter than this goes on with the next lines
MEDLEY_MAX_PAUSE = 4.0  # but not over a pause this long


def song_lines(header, body):
    """(start beat, end beat, text) of each line with sung notes, its text
    without what is not sung (backing vocals) nor punctuation."""
    lines, cur = [], []
    for l in body + ["-"]:
        if l[:1] in ":*RG" and len(l.split()) >= 4:
            p = l.split(" ", 4)
            cur.append((int(p[1]), int(p[2]), p[4] if len(p) > 4 else ""))
        elif l[:1] in "-E" and cur:
            text = re.sub(r"[^\w]", "", "".join(t for _s, _l, t in cur).lower())
            lines.append((cur[0][0], cur[-1][0] + cur[-1][1], text))
            cur = []
    return lines


def chorus(lines):
    """(first, last) line of the first time the chorus is sung: the longest
    run of lines sung again later in the same order, from the first time its
    first lines are sung. None if no lines are sung again so."""
    import difflib

    def same(a, b):
        return a and b and (a == b or difflib.SequenceMatcher(None, a, b).ratio() >= SAME_LINE)

    best = None
    for i in range(len(lines)):
        for j in range(i + 1, len(lines)):
            k = 0
            while j + k < len(lines) and i + k < j and same(lines[i + k][2], lines[j + k][2]):
                k += 1
            if k >= CHORUS_MIN_LINES and (best is None or k > best[1]):
                best = (i, k)
    if not best:
        return None
    # the first chorus is often shorter than the later ones: it starts with
    # the same lines, and goes on as long as it is the same
    i, k = best
    for p in range(i):
        if all(same(lines[p + t][2], lines[i + t][2]) for t in range(CHORUS_MIN_LINES)):
            n = CHORUS_MIN_LINES
            while n < k and p + n < i and same(lines[p + n][2], lines[i + n][2]):
                n += 1
            return p, p + n - 1
    return i, i + k - 1


def set_chorus_tags(txt):
    """The song list plays a song from its chorus (#PREVIEWSTART), and the
    medley plays its first chorus (#MEDLEYSTARTBEAT, #MEDLEYENDBEAT), for
    at least 30 s. The game guesses them only with four lines or more
    written exactly the same. Tags already there are kept."""
    header, body = split_song(read_text(txt))
    tags = {tag_of(l) for l in header}
    bpm = tag_value(header, "BPM")
    if {"PREVIEWSTART", "MEDLEYSTARTBEAT", "MEDLEYENDBEAT"} <= tags or bpm <= 0:
        return
    lines = song_lines(header, body)
    found = chorus(lines)
    if not found:
        return
    beat = 60.0 / (bpm * 4)
    first, last = found
    while last + 1 < len(lines) and (lines[last][1] - lines[first][0]) * beat < MEDLEY_MIN_SECONDS \
            and (lines[last + 1][0] - lines[last][1]) * beat < MEDLEY_MAX_PAUSE:
        last += 1
    values = {}
    if "PREVIEWSTART" not in tags:
        values["PREVIEWSTART"] = "%.2f" % (tag_value(header, "GAP") / 1000.0 + lines[first][0] * beat)
    if not tags & {"MEDLEYSTARTBEAT", "MEDLEYENDBEAT"}:
        values.update(MEDLEYSTARTBEAT=str(lines[first][0]), MEDLEYENDBEAT=str(lines[last][1]))
    if values:
        set_tags(txt, values)


def save_instrumental(txt, no_vocals, ffmpeg_dir):
    """The song without the voice, from the separation that found the notes,
    for the game's karaoke: with #INSTRUMENTAL it lowers the singer as much
    as the vocals volume option says."""
    if not no_vocals:
        return
    ffmpeg = os.path.join(ffmpeg_dir, "ffmpeg") if ffmpeg_dir else "ffmpeg"
    name = os.path.splitext(os.path.basename(txt))[0] + " [Instrumental].mp3"
    try:
        subprocess.run([ffmpeg, "-v", "error", "-y", "-i", no_vocals, "-codec:a", "libmp3lame",
                        "-q:a", "2", os.path.join(os.path.dirname(txt), name)],
                       check=True, capture_output=True, timeout=300)
    except Exception as e:  # the song works without it
        print("No instrumental: %s" % e, flush=True)
        return
    set_tags(txt, {"INSTRUMENTAL": name})


def set_tags(txt, values):
    """Writes these tags, in place of the same ones if already there."""
    header, body = split_song(read_text(txt))
    header = [l for l in header if tag_of(l) not in values]
    header += ["#%s:%s" % (tag, value) for tag, value in values.items()]
    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + body) + "\n")


def artist_title(txt):
    """(artist, title) of a song file, None if it lacks them."""
    tags = {tag_of(l): l.split(":", 1)[1].strip() for l in split_song(read_text(txt))[0] if ":" in l}
    if tags.get("ARTIST") and tags.get("TITLE"):
        return tags["ARTIST"], tags["TITLE"]
    return None


def set_artist_title(txt, artist, title):
    """UltraSinger takes them from MusicBrainz, often from another song."""
    header, body = split_song(read_text(txt))
    header = [l for l in header if tag_of(l) not in ("ARTIST", "TITLE")]
    header[1:1] = ["#ARTIST:" + artist, "#TITLE:" + title]
    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + body) + "\n")


def rename_song_files(txt, artist, title):
    """Names the files of a new song "Artist - Title.*" (UltraSinger names
    them after its MusicBrainz guess) and points the txt to them."""
    folder = os.path.dirname(txt)
    old = os.path.splitext(os.path.basename(txt))[0]
    new = re.sub(r'[\\/:*?"<>|]', "", "%s - %s" % (artist, title)).strip()
    if not new or new == old:
        return txt
    for name in os.listdir(folder):
        if name.startswith(old):
            os.replace(os.path.join(folder, name), os.path.join(folder, new + name[len(old):]))
    txt = os.path.join(folder, new + ".txt")
    header, body = split_song(read_text(txt))
    header = [l.replace(old, new) if tag_of(l) in ("MP3", "AUDIO", "VIDEO", "COVER", "BACKGROUND",
                                                    "VOCALS", "INSTRUMENTAL") else l for l in header]
    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + body) + "\n")
    return txt


def use_file_details(txt, original, ffmpeg_dir):
    """A new song made from a file keeps what that file had: its audio as it
    is (UltraSinger compresses it again, which sounds worse), its embedded
    picture as cover and its year and genre (UltraSinger takes those from
    MusicBrainz, often from another record)."""
    folder = os.path.dirname(txt)
    base = os.path.splitext(os.path.basename(txt))[0]
    header, body = split_song(read_text(txt))
    old_files = {tag_of(l): l.split(":", 1)[1].strip() for l in header
                 if tag_of(l) in ("MP3", "AUDIO", "COVER")}

    # the original audio
    ext = os.path.splitext(original)[1].lower()
    audio = base + ext
    shutil.copy2(original, os.path.join(folder, audio))
    for tag in ("MP3", "AUDIO"):
        old = old_files.get(tag)
        if old and old != audio and os.path.isfile(os.path.join(folder, old)):
            os.remove(os.path.join(folder, old))
    header = [l for l in header if tag_of(l) not in ("MP3", "AUDIO")]
    header.append("#MP3:" + audio)

    # cover, year and genre from the file
    ffprobe = os.path.join(ffmpeg_dir, "ffprobe") if ffmpeg_dir else "ffprobe"
    ffmpeg = os.path.join(ffmpeg_dir, "ffmpeg") if ffmpeg_dir else "ffmpeg"
    try:
        info = json.loads(subprocess.run([ffprobe, "-v", "error", "-show_entries",
            "format_tags:stream=codec_type:stream_disposition=attached_pic", "-of", "json", original],
            capture_output=True, text=True, timeout=20).stdout)
    except Exception:
        info = {}
    tags = {k.lower(): v.strip() for k, v in info.get("format", {}).get("tags", {}).items()}
    has_picture = any(st.get("disposition", {}).get("attached_pic") for st in info.get("streams", []))
    if has_picture:
        cover = base + " [CO].jpg"
        result = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", original,
                                 "-an", "-map", "0:v:0", "-frames:v", "1", os.path.join(folder, cover)],
                                capture_output=True, text=True)
        if result.returncode == 0:
            old = old_files.get("COVER")
            if old and old != cover and os.path.isfile(os.path.join(folder, old)):
                os.remove(os.path.join(folder, old))
            header = [l for l in header if tag_of(l) != "COVER"]
            header.append("#COVER:" + cover)
    year = re.match(r"\d{4}", tags.get("date", "") or tags.get("year", ""))
    if year:
        header = [l for l in header if tag_of(l) != "YEAR"]
        header.append("#YEAR:" + year.group(0))
    if tags.get("genre"):
        header = [l for l in header if tag_of(l) != "GENRE"]
        header.append("#GENRE:" + tags["genre"])

    with open(txt, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + body) + "\n")


def library_language(txt):
    """UltraSinger writes the language in English; the songs of the library
    say "Español" for Spanish."""
    header, body = split_song(read_text(txt))
    changed = False
    for i, line in enumerate(header):
        if tag_of(line) == "LANGUAGE" and line.split(":", 1)[1].strip().lower() == "spanish":
            header[i] = "#LANGUAGE:Español"
            changed = True
    if changed:
        with open(txt, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(header + body) + "\n")


def find_txt(out_dir):
    for root, _dirs, files in os.walk(out_dir):
        if "cache" in os.path.relpath(root, out_dir).split(os.sep):
            continue
        for name in files:
            if name.lower().endswith(".txt") and not name.lower().endswith(".lyrics.txt") \
                    and name.lower() not in LYRICS_FILES:
                return os.path.join(root, name)
    raise RuntimeError("UltraSinger did not write a song file")


def read_text(path):
    data = open(path, "rb").read()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def split_song(text):
    header, body = [], []
    for line in text.splitlines():
        if not body and line.startswith("#"):
            header.append(line)
        elif line.strip():
            body.append(line)
    return header, body


def tag_of(line):
    return line[1:].split(":", 1)[0].strip().upper()


def replace_notes(old_txt, new_txt):
    old_header, _ = split_song(read_text(old_txt))
    new_header, new_body = split_song(read_text(new_txt))
    if not any(l.startswith((":", "*", "F", "R", "G")) for l in new_body):
        raise RuntimeError("No lyrics were found in the song")

    header = ["#VERSION:1.0.0"]
    tags = set()
    for line in old_header:
        tag = tag_of(line)
        if tag not in REPLACED_TAGS:
            header.append(line)
            tags.add(tag)
    for line in new_header:
        if tag_of(line) in ("BPM", "GAP"):
            header.append(line)
    if "CREATOR" not in tags:
        header.append("#CREATOR:UltraSinger")

    backup = old_txt + ".bak"
    if not os.path.exists(backup):
        shutil.copy2(old_txt, backup)
    tmp = old_txt + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + new_body) + "\n")
        if new_body[-1].strip() != "E":
            f.write("E\n")
    os.replace(tmp, old_txt)
    return old_txt


def unique_dir(path):
    candidate, n = path, 2
    while os.path.exists(candidate):
        candidate = "%s (%d)" % (path, n)
        n += 1
    return candidate


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ultrasinger", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--out")
    p.add_argument("--replace")
    p.add_argument("--whisper", default="large-v2")
    p.add_argument("--language")
    p.add_argument("--lyrics")
    p.add_argument("--no-lrclib", action="store_true")
    p.add_argument("--fallback-language", default="es")
    p.add_argument("--ffmpeg")
    args = p.parse_args()
    if not args.out and not args.replace:
        p.error("--out or --replace is needed")
    args.input = one_video(args.input)
    signal.signal(signal.SIGTERM, stop)

    work_parent = os.path.dirname(args.replace) if args.replace else args.out
    os.makedirs(work_parent, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".usdx-generate-", dir=work_parent)
    try:
        # a song being filled in says its language; otherwise the one chosen
        language = song_language(args.replace) if args.replace else None
        if not language:
            language = language_code(args.language)
        # the lyrics: a file next to the song (corrected by hand), or online
        lyrics = find_lyrics(args)
        source = "user" if lyrics else "whisper"
        if not lyrics and not args.no_lrclib:
            names, seconds = None, 0
            if args.replace:
                header = split_song(read_text(args.replace))[0]
                values = {tag_of(l): l.split(":", 1)[1].strip() for l in header if ":" in l}
                if values.get("ARTIST") and values.get("TITLE"):
                    names = (values["ARTIST"], values["TITLE"])
            elif os.path.isfile(args.input):
                names = name_from_file(args.input, args.ffmpeg)
            elif re.match(r"https?://", args.input):
                found = name_from_url(args.input)
                if found:
                    names, seconds = found[:2], found[2]
            if names:
                if not seconds:
                    seconds = audio_seconds(args.input, args.ffmpeg)
                lyrics = fetch_lyrics(names[0], names[1], seconds, work)
                if lyrics:
                    source = "lrclib" if LYRICS_FROM == "LRCLIB" else "lrcmux"
        say("@@LYRICS " + source)
        if lyrics and not language:
            language = lyrics_language(lyrics)
            if language:
                print("Language of the lyrics: " + language, flush=True)
        try:
            run_ultrasinger(args, work, language, lyrics)
        except RuntimeError as e:
            # Whisper sometimes takes a song for a language it cannot align
            # (Latin for a Spanish hymn): try again in the usual language
            if "align-model" not in str(e) or language or not args.fallback_language:
                raise
            print("Retrying in %s" % args.fallback_language, flush=True)
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work)
            run_ultrasinger(args, work, language_code(args.fallback_language), lyrics)
        txt = find_txt(work)
        say("@@STAGE write")
        clean_up_song(txt, find_file(work, "vocals.wav"), lyrics, os.path.join(work, CHAR_TIMES))
        # out of UltraSinger's cache, which a new song's folder loses
        no_vocals = find_file(work, "no_vocals.wav")
        if no_vocals:
            no_vocals = shutil.move(no_vocals, os.path.join(work, "no_vocals.wav"))
        if args.replace:
            result = replace_notes(args.replace, txt)
        else:
            song_dir = os.path.dirname(txt)
            shutil.rmtree(os.path.join(song_dir, "cache"), ignore_errors=True)
            folder_name = os.path.basename(song_dir)
            names = name_from_file(args.input, args.ffmpeg) if os.path.isfile(args.input) else None
            if not names:
                names = artist_title(txt)
            if names:
                set_artist_title(txt, *names)
                txt = rename_song_files(txt, *names)
                folder_name = os.path.splitext(os.path.basename(txt))[0]
            if os.path.isfile(args.input):
                use_file_details(txt, args.input, args.ffmpeg)
            library_language(txt)
            target = unique_dir(os.path.join(args.out, folder_name))
            shutil.move(song_dir, target)
            result = os.path.join(target, os.path.basename(txt))
            if source == "user":
                shutil.copy2(lyrics, os.path.join(target, LYRICS_FILES[0]))
        if source in ("lrclib", "lrcmux") and not lyrics_in(os.path.dirname(result)):
            # the lyrics found online, to be corrected by hand if needed
            with open(os.path.join(os.path.dirname(result), LYRICS_FILES[0]), "w",
                      encoding="utf-8", newline="\n") as f:
                f.write("\n".join(plain_lyrics(lyrics)) + "\n")
        set_origin_comment(result, source, lyrics)
        set_end_at_silence(result, args.ffmpeg)
        set_start_at_silence(result, args.ffmpeg)
        set_chorus_tags(result)
        save_instrumental(result, no_vocals, args.ffmpeg)
        write_heard_lyrics(result, find_file(work, "vocals.wav"))
        say("@@DONE " + result)
    except KeyboardInterrupt:
        say("@@ERROR cancelled")
        sys.exit(2)
    except Exception as e:  # report everything to the game
        say("@@ERROR " + (str(e) or e.__class__.__name__))
        sys.exit(1)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
