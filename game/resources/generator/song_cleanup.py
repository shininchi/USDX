"""Clean up the notes UltraSinger writes, so the songs are nicer to sing.

UltraSinger makes a new note for every pitch step of the voice: held
syllables with vibrato or choirs turn into dozens of "~" notes. It also
breaks lines at every short pause, which gives lines of one or two words,
and never breaks long choruses sung without a pause.

clean_up() takes the lines of an UltraStar txt body (notes and line breaks)
and returns new lines with:
  - octave jumps of the pitch detection undone (the choir or the
    instruments make it jump an octave up or down every few notes)
  - the notes of each syllable merged when the pitch hardly changes or they
    are too short to sing, and at most MAX_PARTS notes per syllable
  - new line breaks: lines of a sensible length, split at pauses and at the
    end of sentences
  - words moved to where the voice really starts (onsets of the separated
    vocals), as the word times of the transcription are often a bit off
"""

import bisect
import json
import math
import re

NOTE_TYPES = (":", "*", "F", "R", "G")

MIN_PART_SECONDS = 0.18  # shorter parts of a syllable are merged with a neighbour
PITCH_TOLERANCE = 1      # semitones; closer parts are merged
MAX_PARTS = 3            # notes per syllable at most

LINE_IDEAL_CHARS = 26
LINE_MAX_CHARS = 40      # longer lines always break
LINE_MAX_SECONDS = 8.0
LONG_PAUSE_SECONDS = 1.5 # a pause that always ends a line
SENTENCE_END = (".", "!", "?", ",", ";", ":")
SNAP_SECONDS = 0.3       # words move at most this much to a vocal onset


def starts_sentence(text):
    return text[:1] in ("¡", "¿") or text[:1].isupper()


class Note:
    def __init__(self, kind, start, length, pitch, text):
        self.kind = kind
        self.start = start
        self.length = length
        self.pitch = pitch
        self.text = text

    @property
    def end(self):
        return self.start + self.length

    @property
    def is_continuation(self):
        return self.text.strip().startswith("~") or self.text.strip() == ""

    @property
    def ends_word(self):
        return self.text.endswith(" ")

    def line(self):
        return "%s %d %d %d %s" % (self.kind, self.start, self.length, self.pitch, self.text)


def parse_notes(body):
    notes = []
    for line in body:
        if line[:1] in NOTE_TYPES:
            parts = line.split(" ", 4)
            if len(parts) < 4:
                continue
            text = parts[4] if len(parts) > 4 else ""
            try:
                notes.append(Note(parts[0], int(parts[1]), int(parts[2]), int(parts[3]), text))
            except ValueError:
                continue
    return notes


FOLD_AROUND = 6  # notes on each side that tell the singer's usual pitch
FOLD_USUAL = 7   # semitones: a note this close to it is not an octave off


def fold_octaves(notes):
    """Moves back a lone note an octave away from the notes on both sides.

    The detected octave is right nearly always (it is what is sung):
    moving every note to the octave closest to the previous one put many
    a fourth or a fifth on the wrong side, so only a note that jumps far
    from both neighbours the same way, the pitch tracker slipping, is
    moved. Notes jumping up and down by an octave are hard to read and
    keep the parts of a syllable from being merged. A note in the singer's
    usual range (the notes around it) stays: its neighbours are the ones
    off ("orgu-llo a un" and "do" tracked an octave low, "la~~" right).
    """
    original = [n.pitch for n in notes]
    for i, note in enumerate(notes):
        around = [original[j] for j in (i - 1, i + 1) if 0 <= j < len(notes)]
        if not around:
            continue
        diffs = [original[i] - p for p in around]
        wider = sorted(original[max(0, i - FOLD_AROUND):i] + original[i + 1:i + 1 + FOLD_AROUND])
        if abs(original[i] - wider[len(wider) // 2]) < FOLD_USUAL:
            continue
        if all(d >= 9 for d in diffs) or all(d <= -9 for d in diffs):
            note.pitch = original[i] - 12 * round(sum(diffs) / len(diffs) / 12.0)


FAR_SEMITONES = 15  # a note further than this from the rest of its line is an octave off


def pull_far_octaves(line):
    """Moves a note far from the other notes of its line to the octave
    nearest them. The pitch tracker slips an octave or two on a line's last
    notes ("po-der", "cre-cer", "ve-jez" two octaves up in En las calles de
    Madrid), several in a row, which fold_octaves leaves, and rules after
    it take pitches from the track again. The game scores any octave, so
    this only puts the note where the singer sees it."""
    original = [n.pitch for n in line]
    for i, note in enumerate(line):
        others = sorted(original[:i] + original[i + 1:])
        if len(others) < 3:
            continue
        usual = others[len(others) // 2]
        if abs(note.pitch - usual) > FAR_SEMITONES:
            note.pitch -= 12 * round((note.pitch - usual) / 12.0)


def syllables(notes):
    """Groups of a syllable note and the "~" notes that continue it."""
    groups = []
    for note in notes:
        if groups and note.is_continuation and not groups[-1][-1].ends_word:
            groups[-1].append(note)
        else:
            groups.append([note])
    return groups


def merge_into(target, other):
    """target takes over other (its neighbour); the longer one keeps its pitch."""
    if other.length > target.length:
        target.pitch = other.pitch
    start = min(target.start, other.start)
    end = max(target.end, other.end)
    target.start, target.length = start, end - start


def merge_syllable(group, beat_seconds):
    min_beats = max(1, round(MIN_PART_SECONDS / beat_seconds))
    word_end = group[-1].ends_word
    first_text = group[0].text.rstrip(" ")
    parts = [Note(n.kind, n.start, n.length, n.pitch, n.text) for n in group]

    changed = True
    while changed and len(parts) > 1:
        changed = False
        for i in range(len(parts) - 1):
            a, b = parts[i], parts[i + 1]
            if (abs(a.pitch - b.pitch) <= PITCH_TOLERANCE
                    or a.length < min_beats or b.length < min_beats):
                merge_into(a, b)
                del parts[i + 1]
                changed = True
                break

    # still too many: merge the shortest part into its closest neighbour
    while len(parts) > MAX_PARTS:
        i = min(range(len(parts)), key=lambda k: parts[k].length)
        if i == 0:
            j = 1
        elif i == len(parts) - 1:
            j = i - 1
        else:
            j = min((i - 1, i + 1), key=lambda k: abs(parts[k].pitch - parts[i].pitch))
        merge_into(parts[j], parts[i])
        del parts[i]

    # parts keep touching: the gaps inside a syllable are not pauses
    for a, b in zip(parts, parts[1:]):
        a.length = max(1, b.start - a.start)

    # Whisper writes chants in capitals ("VIVA EL VELEZ")
    if len(first_text) > 1 and first_text.isupper():
        first_text = first_text.lower()
    for i, part in enumerate(parts):
        part.text = first_text if i == 0 else "~"
    if word_end:
        parts[-1].text += " "
    return parts


def words(notes):
    result, current = [], []
    for note in notes:
        current.append(note)
        if note.ends_word:
            result.append(current)
            current = []
    if current:
        result.append(current)
    return result


def word_text(word):
    return "".join(n.text for n in word).replace("~", "").strip()


def join_split_words(notes, known):
    """UltraSinger sometimes ends a word after its first syllable and a held
    note, breaking the line there ("Pre~~ / fiero", "Si / go"): pieces that
    together are a word of the lyrics, and are not both words of their own,
    are one word again. known: the words of the lyrics, normalized."""
    if not known:
        return
    ws = words(notes)
    i = 0
    while i < len(ws) - 1:
        a, b = Normalize(word_text(ws[i])), Normalize(word_text(ws[i + 1]))
        if a and b and a + b in known and not (a in known and b in known):
            ws[i][-1].text = ws[i][-1].text.rstrip(" ")
            ws[i:i + 2] = [ws[i] + ws[i + 1]]
            continue
        i += 1


def join_words_like_lyrics(notes, lyric_lines):
    """Sung words that are one word of the lyrics at that place ("Lléva me"
    where the lyrics say "Llévame") are one word again, also where each
    piece is a word of the lyrics somewhere else."""
    import difflib
    ws = words(notes)
    sung = [Normalize(word_text(w)) for w in ws]
    lyric = [Normalize(w) for line in lyric_lines for w in line.split()]
    joins = []
    matcher = difflib.SequenceMatcher(None, sung, lyric, autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "replace" and b2 - b1 == 1 and a2 - a1 > 1 and \
                "".join(sung[a1:a2]) == lyric[b1]:
            joins.append((a1, a2))
    for a1, a2 in joins:
        for w in ws[a1:a2 - 1]:
            w[-1].text = w[-1].text.rstrip(" ")


def snap_words(notes, onsets, gap, beat_seconds):
    """Moves the start of each word to the nearest vocal onset (seconds)."""
    if not onsets:
        return
    onset_beats = [(t - gap) / beat_seconds for t in onsets]
    max_shift = SNAP_SECONDS / beat_seconds
    prev_start = -1  # start of the last note of the previous word
    j = 0
    for word in words(notes):
        first = word[0]
        while j + 1 < len(onset_beats) and onset_beats[j + 1] <= first.start:
            j += 1
        candidates = onset_beats[j:j + 2]
        target = min(candidates, key=lambda b: abs(b - first.start))
        start = int(round(target))
        if (abs(target - first.start) <= max_shift
                and start > prev_start and start < first.end):
            first.length = first.end - start
            first.start = start
        prev_start = word[-1].start


LONG_SYLLABLE = 0.8   # seconds: a middle syllable longer than this (and than
                      # 2.5 times the song's usual one) is stretched


def shorten_long_syllables(notes, beat_seconds):
    """Gives back to the last syllable the time UltraSinger spread over the
    others: it shares a word's time, long held last vowel included, among
    its syllables, so in "sal...va...ción" sung slowly "va" comes a second
    or two after it is heard. Sung syllables follow each other and the last
    one holds, so a middle syllable much longer than usual is shortened and
    the next one starts sooner. Returns the new list of notes."""
    sylls_of = []
    lengths = []
    for word in words(notes):
        sylls = []
        for note in word:
            if sylls and note.is_continuation:
                sylls[-1].append(note)
            else:
                sylls.append([note])
        sylls_of.append(sylls)
        for syll, nxt in zip(sylls, sylls[1:]):
            lengths.append((nxt[0].start - syll[0].start) * beat_seconds)
    if not lengths:
        return notes
    usual = sorted(lengths)[len(lengths) // 2]
    too_long = max(LONG_SYLLABLE, 2.5 * usual)
    target = max(0.6, 1.5 * usual)
    target_beats = max(1, round(target / beat_seconds))
    result = []
    for sylls in sylls_of:
        for i, syll in enumerate(sylls):
            if i == len(sylls) - 1:
                result.extend(syll)
                continue
            nxt = sylls[i + 1]
            span = nxt[0].start - syll[0].start
            if span * beat_seconds <= too_long:
                result.extend(syll)
                continue
            # one note of a usual length, the next syllable starts sooner
            main = max(syll, key=lambda n: n.length)
            start = syll[0].start
            result.append(Note(syll[0].kind, start, target_beats, main.pitch, syll[0].text.rstrip(" ")))
            first = nxt[0]
            new_start = start + target_beats
            first.length = first.end - new_start
            first.start = new_start
    return result


BREAK_AFTER_SECONDS = 2.0  # where a line break goes after the line's end
BACKING_LINE_SECONDS = 1.0  # backing vocals this long get a line of their own


def break_cost(prev_text, next_text, pause, in_exclamation):
    """Cost of a line break between two words; negative = a good place."""
    cost = -4.0 * min(pause, 2.0)
    if prev_text.endswith(SENTENCE_END):
        cost -= 3.0
    if starts_sentence(next_text):
        cost -= 3.0
    if in_exclamation:
        cost += 8.0
    if pause < 0.1:
        cost += 3.0
    return cost


def line_cost(chars, seconds, longest_pause):
    if chars > LINE_MAX_CHARS:
        return 1000.0 + chars
    cost = ((chars - LINE_IDEAL_CHARS) / 8.0) ** 2
    if longest_pause >= LONG_PAUSE_SECONDS:
        cost += 100.0
    if seconds > LINE_MAX_SECONDS:
        cost += 10.0 * (seconds - LINE_MAX_SECONDS)
    return cost


def break_lines(notes, beat_seconds):
    """Splits the words into lines with the lowest total cost."""
    ws = words(notes)
    n = len(ws)
    if n == 0:
        return []
    texts = [word_text(w) for w in ws]
    pauses = [max(0.0, (ws[i + 1][0].start - ws[i][-1].end) * beat_seconds)
              for i in range(n - 1)] + [0.0]
    # inside "¡...!" or "¿...?" after word i
    open_marks, inside = 0, []
    for t in texts:
        open_marks += t.count("¡") + t.count("¿") - t.count("!") - t.count("?")
        open_marks = max(open_marks, 0)
        inside.append(open_marks > 0)

    best = [0.0] + [float("inf")] * n  # best[j]: cost of words[:j]
    back = [0] * (n + 1)
    for j in range(1, n + 1):
        chars, longest = -1, 0.0
        for i in range(j - 1, -1, -1):
            chars += len(texts[i]) + 1
            if i < j - 1:
                longest = max(longest, pauses[i])
            if chars > LINE_MAX_CHARS and i < j - 1:
                break
            seconds = (ws[j - 1][-1].end - ws[i][0].start) * beat_seconds
            cost = best[i] + line_cost(chars, seconds, longest)
            if j < n:
                cost += break_cost(texts[j - 1], texts[j], pauses[j - 1], inside[j - 1])
            if cost < best[j]:
                best[j], back[j] = cost, i

    lines, j = [], n
    while j > 0:
        lines.append(ws[back[j]:j])
        j = back[j]
    return lines[::-1]


LINE_SILENCE_SECONDS = 0.5  # a silence this long inside a line ends it
SHORTEST_LINE_SECONDS = 0.5  # unless what is left would show up for an instant


def split_at_silences(lines, beat_seconds):
    """A line of the lyrics sung with a silence in it, as two lines: there is
    time to change them, and the singer sees each part when it is sung. A
    line sung again is cut the same each time, where most of the times have
    the silence, or the chorus would not read as the same lines. Lines are
    lists of words, so a word is never cut. Returns the new lines."""
    def key(line):
        return tuple(Normalize(word_text(w)) for w in line)

    times, silences = {}, {}
    for line in lines:
        times[key(line)] = times.get(key(line), 0) + 1
        start = 0
        for k in range(1, len(line)):
            silence = (line[k][0].start - line[k - 1][-1].end) * beat_seconds
            before = (line[k - 1][-1].end - line[start][0].start) * beat_seconds
            after = (line[-1][-1].end - line[k][0].start) * beat_seconds
            if silence >= LINE_SILENCE_SECONDS and min(before, after) >= SHORTEST_LINE_SECONDS:
                silences[key(line), k] = silences.get((key(line), k), 0) + 1
                start = k
    out = []
    for line in lines:
        current = line[:1]
        for k in range(1, len(line)):
            if 2 * silences.get((key(line), k), 0) >= times[key(line)]:
                out.append(current)
                current = []
            current.append(line[k])
        out.append(current)
    return out


def lines_like_lyrics(notes, lyric_lines):
    """The lines of the given lyrics: each sung word is matched with the
    lyrics, so a word that was lost or split does not shift the lines after
    it; words without a match stay in the line of the word before."""
    import difflib
    ws = words(notes)
    lyric_words, owner = [], []
    for i, line in enumerate(lyric_lines):
        for w in line.split():
            lyric_words.append(Normalize(w))
            owner.append(i)
    sung = [Normalize(word_text(w)) for w in ws]
    line_of = [None] * len(ws)
    matcher = difflib.SequenceMatcher(None, sung, lyric_words, autojunk=False)
    for a, b, size in matcher.get_matching_blocks():
        for k in range(size):
            line_of[a + k] = owner[b + k]
    # words that do not match (a lost syllable changed them): by position
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "replace":
            for k in range(a1, a2):
                if line_of[k] is None and b1 < b2:
                    line_of[k] = owner[min(b2 - 1, b1 + (k - a1))]
    lines, current, current_line = [], [], None
    for w, line in zip(ws, line_of):
        if line is not None and current and line != current_line:
            lines.append(current)
            current = []
        if line is not None:
            current_line = line
        current.append(w)
    if current:
        lines.append(current)
    return lines


def Normalize(text):
    import unicodedata
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if c.isalnum() and unicodedata.category(c) != "Mn")


LINE_END_MIN = 0.15   # seconds the last syllable of a line keeps at least
VOICE_GONE = 0.12     # seconds of silence that end the voice


def trim_line_end(note, voiced, gap, beat_seconds):
    """Ends the last syllable of a line where the voice stops: the notes
    often hold on over the music after the singer is done."""
    if not voiced:
        return
    start = gap + note.start * beat_seconds
    end = gap + note.end * beat_seconds
    frame = 0.01
    need = int(VOICE_GONE / frame)
    i = int((start + LINE_END_MIN) / frame)
    last = min(len(voiced), int(end / frame))
    while i < last:
        if not voiced[i] and all(not v for v in voiced[i:i + need]):
            new_end = i * frame
            note.length = max(1, int(round((new_end - gap) / beat_seconds)) - note.start)
            return
        i += 1


LINE_PAUSE_SECONDS = 0.15  # between one line and the next, as the charts of the community


def apart_lines(lines, beat_seconds):
    """Ends each line a moment before the next one: a note still going when
    its line leaves the screen is sung on by instinct and spoils a perfect
    line. The last note gets shorter, down to LINE_END_MIN; where a line runs
    into the next without a breath, the next one starts a little later."""
    need = int(round(LINE_PAUSE_SECONDS / beat_seconds))
    shortest = int(round(LINE_END_MIN / beat_seconds))
    shortest_first = int(round(MIN_TRIMMED_SECONDS / beat_seconds))
    for line, following in zip(lines, lines[1:]):
        last, first = line[-1], following[0]
        missing = need - (first.start - last.end)
        if missing > 0:
            cut = min(missing, max(0, last.length - shortest))
            last.length -= cut
            later = min(missing - cut, max(0, first.length - shortest_first))
            first.start += later
            first.length -= later


def fit_line_end(notes, voiced, gap, beat_seconds):
    """The last syllables of a line that fall after the voice stops (a long
    word split into syllables without looking at the sound) are moved into
    the voice, with the ones before them."""
    if not voiced or len(notes) < 2:
        return
    frame = 0.01
    first = int((gap + notes[0].start * beat_seconds) / frame)
    last = min(len(voiced), int((gap + notes[-1].end * beat_seconds) / frame))
    voice_end = None
    for i in range(last - 1, first - 1, -1):
        if voiced[i]:
            voice_end = (i + 1) * frame
            break
    if voice_end is None:
        return
    k = next((i for i, n in enumerate(notes) if gap + n.start * beat_seconds >= voice_end - 0.02), None)
    if not k:  # none in silence, or all of them
        return
    # the syllables from the last one with voice on are squeezed into what
    # is left of it, keeping their proportions; earlier ones join in until
    # none is shorter than MIN_FITTED_SECONDS
    end_beat = int(round((voice_end - gap) / beat_seconds))
    j = k - 1
    while True:
        begin = notes[j].start
        scale = (end_beat - begin) / float(max(1, notes[-1].end - begin))
        shortest = min(n.length for n in notes[j:]) * scale * beat_seconds
        if shortest >= MIN_FITTED_SECONDS or j == 0:
            break
        j -= 1
    if end_beat - begin < len(notes) - j:
        return
    starts = [begin + int(round((n.start - begin) * scale)) for n in notes[j:]] + [end_beat]
    for i, note in enumerate(notes[j:]):
        note.start = max(starts[i], notes[j + i - 1].end if i else starts[i])
        note.length = max(1, starts[i + 1] - note.start)


MIN_FITTED_SECONDS = 0.1  # syllables fitted into the end of the voice


PITCH_CONFIDENCE = 0.5  # pitch track frames below this are not the voice
PITCH_FRAME = 0.01      # seconds per frame of a pitch track
VOICE_BAND = (80, 900)  # Hz: where the pitch the whole voice does not give is looked for
STUCK_PITCH = 81        # MIDI: pyin gets stuck from here to its highest pitch
MIN_STEADY_SECONDS = 0.12  # a steady pitch this long inside a note is a note of its own

# Krumhansl's key profiles, to find the key of the song
KEY_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
KEY_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)


def vocal_pitch(vocals_wav):
    """The sung pitch (MIDI, NaN where none) of each 10 ms of the separated
    vocals, by pyin: against human charts it got more notes right than
    UltraSinger's own pitch track. With the overtones of a rough voice it
    hears none or gets stuck at its highest pitch (two thirds of Rock
    suave): what a second pass over VOICE_BAND alone gives is taken there.
    That is right less often (about half the time with a rough voice, 75%
    for the rest of it), so it comes marked: (track, doubtful). (None, None)
    if it cannot be had."""
    try:
        import librosa
        import numpy as np
        import scipy.signal
        y, _ = librosa.load(vocals_wav, sr=16000, mono=True)
        band = scipy.signal.butter(4, VOICE_BAND, "bandpass", fs=16000, output="sos")
        whole, filtered = [], []
        for audio, track in ((y, whole), (scipy.signal.sosfiltfilt(band, y).astype(np.float32), filtered)):
            f0, voiced, _ = librosa.pyin(audio, fmin=65, fmax=1000, sr=16000, frame_length=1024, hop_length=160)
            track.append(librosa.hz_to_midi(np.where(voiced, f0, np.nan)))
        return join_pitches(whole[0], filtered[0])
    except Exception as e:  # UltraSinger's track is used instead
        print("No vocal pitch: %s" % e, flush=True)
        return None, None


def join_pitches(whole, filtered):
    """The pitch of the whole voice, with the filtered one where it has none
    or is stuck, and which frames are the filtered one's (doubtful). A very
    high pitch that both hear is sung."""
    import numpy as np
    stuck = (whole >= STUCK_PITCH) & ~(np.abs(whole - filtered) <= 1)
    fill = np.isnan(whole) | stuck
    track = np.where(fill, filtered, whole)
    return track, fill & ~np.isnan(track)


def write_pitch_file(path, track, doubtful=None):
    """Leaves the sung pitch next to the song for the editor to draw behind
    the notes: a header line, then the MIDI pitch times 10 every 10 ms, 0
    where nobody sings, negative where it is doubtful."""
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("# sung pitch: MIDI x10 every 10 ms, 0 = silence, negative = doubtful\n")
            if doubtful is not None:
                track = [-p if d else p for p, d in zip(track, doubtful)]
            f.write("\n".join("0" if math.isnan(p) else str(int(round(p * 10))) for p in track) + "\n")
    except Exception as e:  # the song works without it
        print("No pitch file: %s" % e, flush=True)


def read_pitch_track(path):
    """UltraSinger's pitch track (SwiftF0's cache: times, frequencies,
    confidence) as a vocal_pitch() one, None if it cannot be read."""
    try:
        import numpy as np
        data = json.load(open(path))
        times = np.array(data["times"])
        freqs = np.array(data["frequencies"])
        conf = np.array(data["confidence"])
    except Exception as e:  # cleaning up still works without it
        print("No pitch track: %s" % e, flush=True)
        return None
    frames = np.arange(int(times[-1] / PITCH_FRAME) + 1) * PITCH_FRAME
    k = np.clip(np.searchsorted(times, frames), 0, len(times) - 1)
    good = (conf[k] >= PITCH_CONFIDENCE) & (freqs[k] > 65) & (freqs[k] < 1000)
    track = np.full(len(frames), np.nan)
    track[good] = 69 + 12 * np.log2(freqs[k][good] / 440.0)
    return track


def song_scale(track):
    """Pitch classes of the key the song is sung in (major or minor)."""
    import numpy as np
    sung = track[~np.isnan(track)]
    if len(sung) < 100:
        return None
    hist = np.bincount(np.mod(np.round(sung), 12).astype(int), minlength=12)
    _, key, minor = max((np.corrcoef(np.roll(profile, k), hist)[0, 1], k, minor)
                        for k in range(12) for profile, minor in ((KEY_MAJOR, False), (KEY_MINOR, True)))
    steps = (0, 2, 3, 5, 7, 8, 10) if minor else (0, 2, 4, 5, 7, 9, 11)
    return set((key + s) % 12 for s in steps)


def in_key(pitch, scale):
    """The semitone for a sung pitch: the nearest one in the key when the
    nearest of all is out of it (a voice between two notes)."""
    nearest = int(round(pitch))
    if not scale or nearest % 12 in scale:
        return nearest
    around = [c for c in (int(math.floor(pitch)), int(math.ceil(pitch))) if c % 12 in scale]
    return min(around, key=lambda c: abs(c - pitch)) if around else nearest


def steady_runs(semitones, min_frames):
    """[start, end, semitone] of the stretches of one semitone at least
    min_frames long, next ones of the same semitone joined."""
    runs, k = [], 0
    while k < len(semitones):
        j = k
        while j < len(semitones) and semitones[j] == semitones[k]:
            j += 1
        if semitones[k] is not None and j - k >= min_frames:
            if runs and runs[-1][2] == semitones[k]:
                runs[-1][1] = j
            else:
                runs.append([k, j, semitones[k]])
        k = j
    return runs


STRAY_SEMITONES = 12   # a note this far from the singer's usual pitch
STRAY_DB = 6           # and this much quieter than the loudest note around
STRAY_AROUND = 4.0     # seconds on each side, is not the singer


def note_level(note, levels, gap, beat_seconds):
    """The usual loudness of the vocals during a note, in dB."""
    a = max(0, int((gap + note.start * beat_seconds) / PITCH_FRAME))
    b = min(len(levels), max(a + 1, int((gap + note.end * beat_seconds) / PITCH_FRAME)))
    frames = sorted(levels[a:b])
    return frames[len(frames) // 2] if frames else -100


def drop_stray_notes(notes, levels, gap, beat_seconds):
    """Reverb, echoes and backing voices left in the separated vocals make
    notes far above or below the singer and quieter than them, often held
    at the end of a line where nobody is heard. Such a hold is dropped. A
    syllable there goes to the next note of its word that is the singer's,
    moving the syllables between along, as the aligner put it on the bass
    left in the vocals ("de~for~me" an octave and a half under the voice,
    20 dB quieter, before the voice sings it in Bigger Splash); with none,
    it keeps its note, moved to the singer's octave. Returns the new list
    of notes."""
    if not notes or not levels:
        return notes
    lengths = sorted((n.pitch, n.length) for n in notes)
    half, total, usual = sum(l for _, l in lengths) / 2.0, 0, lengths[0][0]
    for pitch, length in lengths:
        total += length
        if total >= half:
            usual = pitch
            break

    loudness = [note_level(n, levels, gap, beat_seconds) for n in notes]
    around = STRAY_AROUND / beat_seconds
    stray = set()
    for i, note in enumerate(notes):
        loudest = max(loudness[j] for j in range(len(notes))
                      if abs(notes[j].start - note.start) <= around)
        if abs(note.pitch - usual) > STRAY_SEMITONES and loudness[i] < loudest - STRAY_DB:
            stray.add(id(note))
    out = []
    for word in words(notes):
        word = list(word)
        ending = word[-1].ends_word
        k = 0
        while k < len(word):
            note = word[k]
            if id(note) not in stray:
                k += 1
                continue
            if note.is_continuation:
                del word[k]
                continue
            later = next((j for j in range(k + 1, len(word))
                          if word[j].is_continuation and id(word[j]) not in stray), None)
            if later is None:
                note.pitch -= 12 * round((note.pitch - usual) / 12.0)
                k += 1
                continue
            for j in range(later, k, -1):
                word[j].text = word[j - 1].text.rstrip(" ")
            del word[k]
        if word and ending and not word[-1].ends_word:
            word[-1].text = word[-1].text.rstrip(" ") + " "
        out.extend(word)
    return out


def mark_backing_vocals(notes):
    """Backing vocals, written in parentheses in the lyrics ("(no lo es)"),
    as freestyle notes: shown in italics and not scored, as nobody is to
    sing them. The held notes of the word that closes them ("uh) ~") are
    theirs too. Returns the notes."""
    inside = closing = False
    for note in notes:
        if "(" in note.text:
            inside = True
        if inside:
            note.kind = "F"
        if ")" in note.text:
            closing = True
        if closing and note.ends_word:
            inside = closing = False
    return notes


def apart_backing_vocals(notes, beat_seconds):
    """A line that ends with backing vocals, in a line of their own: the
    game draws no bars for freestyle notes, so in the same line they would
    leave the sung notes squeezed into its left side. A short one ("(no)")
    stays, rather than show up for an instant. Returns the lines."""
    k = len(notes)
    while k > 0 and notes[k - 1].kind == "F":
        k -= 1
    if 0 < k < len(notes) and \
            (notes[-1].end - notes[k].start) * beat_seconds >= BACKING_LINE_SECONDS:
        return [notes[:k], notes[k:]]
    return [notes]


GOLDEN_PER_MINUTE = 3.0  # as in SingStar's charts: 2.6 to 3.7 a minute
GOLDEN_MIN_SECONDS = 0.25  # golden notes are held ones (SingStar median 0.35 s)
GOLDEN_VOICED = 0.8      # share of a golden note's frames with the voice heard
GOLDEN_ON_PITCH = 0.7    # share of them within a semitone of its pitch
GOLDEN_MIN_POINTS = 1000 # of the 9000 for the notes, as most songs have them:
GOLDEN_MAX_POINTS = 1500 # community charts 1180 to 1460, ultrastar-es asks 1000 to 1500
SONG_POINTS = 9000       # the game's 10000 less the 1000 of the line bonus


def golden_choices(line, track, gap, beat_seconds):
    """The notes of a line that may be golden, best first: the longest and
    the highest of the line, as SingStar picks 82% of the time, then the
    next longest, if they are held and their pitch is sure to be the one
    sung, so that nobody loses the bonus over a pitch we got wrong."""
    import numpy as np
    sung = [n for n in line if n.kind == ":"]
    if not sung:
        return []

    def sure(note):
        if note.length * beat_seconds < GOLDEN_MIN_SECONDS:
            return False
        a = int((gap + note.start * beat_seconds) / PITCH_FRAME)
        b = int((gap + note.end * beat_seconds) / PITCH_FRAME)
        frames = track[max(0, a):max(0, b)]
        heard = frames[~np.isnan(frames)]
        if len(frames) == 0 or len(heard) < GOLDEN_VOICED * len(frames):
            return False
        off = np.abs((heard - 48 - note.pitch + 6) % 12 - 6)  # the game scores any octave
        return np.mean(off <= 1) >= GOLDEN_ON_PITCH

    longest = max(n.length for n in sung)
    highest = max(n.pitch for n in sung)
    ranked = sorted(sung, key=lambda n: (n.length != longest and n.pitch != highest, -n.length))
    return [n for n in ranked[:3] if sure(n)]


def golden_note_points(note, lines):
    """The points of the song a note adds by being golden. The game scores
    a golden note double and a freestyle one not at all."""
    sung = sum(n.length * (2 if n.kind == "*" else 1) for line in lines for n in line if n.kind != "F")
    return SONG_POINTS * 2.0 * note.length / max(sung, 1)


def golden_points(lines):
    """The points of the song that are in its golden notes."""
    return sum(golden_note_points(n, lines) for line in lines for n in line if n.kind == "*")


def fit_golden_points(lines, choices, chosen):
    """Keeps the golden notes within the points songs usually have them
    worth: long notes in a slow song would be worth too much, short ones in
    a fast song too little. The longest ones go first, as they are worth the
    most; more are added on the longest notes left, in lines that may have one."""
    while golden_points(lines) > GOLDEN_MAX_POINTS:
        golden = [(i, n) for i, line in enumerate(lines) for n in line if n.kind == "*"]
        points = golden_points(lines)
        i, note = max(golden, key=lambda g: (points - golden_note_points(g[1], lines) >= GOLDEN_MIN_POINTS, g[1].length))
        note.kind = ":"
        chosen.discard(i)
    while golden_points(lines) < GOLDEN_MIN_POINTS:
        free = [(i, options[0]) for i, options in enumerate(choices)
                if options and i not in chosen and i - 1 not in chosen and i + 1 not in chosen]
        points = golden_points(lines)
        fits = [(i, n) for i, n in free if points + golden_note_points(n, lines) <= GOLDEN_MAX_POINTS]
        if not fits:
            break
        i, note = max(fits, key=lambda f: f[1].length)
        note.kind = "*"
        chosen.add(i)


def mark_golden_notes(lines, track, gap, beat_seconds):
    """Golden notes the way SingStar places them in its charts: about three
    a minute, spread evenly over the song, one held note in a line and
    never in the next line nor in the first. The same line sung again gets
    its golden note in another place when it can. Their points are kept in
    the range of most songs. Returns the lines."""
    choices = [golden_choices(line, track, gap, beat_seconds) if i else [] for i, line in enumerate(lines)]
    sung = [n for line in lines for n in line if n.kind == ":"]
    if not sung:
        return lines
    first, last = sung[0].start, sung[-1].end
    count = max(1, round((last - first) * beat_seconds / 60 * GOLDEN_PER_MINUTE))
    slot = (last - first) / count
    chosen = set()
    after = first  # golden notes are at least half a slot apart
    used = {}  # a line's text: the places of its golden notes so far
    for k in range(count):
        lo, hi = first + k * slot, first + (k + 1) * slot
        best = None
        for i, options in enumerate(choices):
            if not options or i - 1 in chosen or i + 1 in chosen or not lo <= lines[i][0].start < hi:
                continue
            options = [n for n in options if n.start >= after]
            if not options:
                continue
            key = "".join(n.text for n in lines[i]).strip().lower()
            places = used.get(key, set())
            fresh = [n for n in options if lines[i].index(n) not in places] or options
            if best is None or fresh[0].length > best[1].length:
                best = (i, fresh[0], key)
        if best:
            i, note, key = best
            note.kind = "*"
            chosen.add(i)
            after = note.start + slot / 2
            used.setdefault(key, set()).add(lines[i].index(note))
    fit_golden_points(lines, choices, chosen)
    return lines


FAINT_END_DB = 20  # this far below the line, the end of a line is only reverb


def without_faint_end(line, levels, gap, beat_seconds):
    """Reverb left in the vocals looks like a held note at the end of a line
    (its pitch can be read), though the singer is done: it is much quieter
    than the line. Held notes that quiet are dropped. Returns the last word."""
    word = line[-1]
    if not levels:
        return word
    sung = sorted(note_level(n, levels, gap, beat_seconds) for w in line for n in w)
    floor = sung[len(sung) // 2] - FAINT_END_DB
    kept = list(word)
    while len(kept) > 1 and kept[-1].is_continuation and \
            note_level(kept[-1], levels, gap, beat_seconds) < floor:
        kept.pop()
    if len(kept) < len(word) and not kept[-1].ends_word:
        kept[-1].text += " "
    return kept


def without_empty_notes(line):
    """Moving notes can leave a held one with no time at all. Returns the
    notes of the line without those."""
    kept = []
    for note in line:
        if note.length >= 1 or not note.is_continuation or not kept:
            kept.append(note)
        elif note.ends_word and not kept[-1].ends_word:
            kept[-1].text += " "
    return kept


HOLD_STOP_SECONDS = 0.3    # in 23101 held line ends of human charts, 0.2% go on
HOLD_LEAP_SEMITONES = 8    # after such a stop, and 0.4% after such a leap
BAND_DB = 3                # quieter than the word: what the band left in the vocals
STOPPED_DB = 6             # all that follows the stop; as loud as the word, it is sung


def without_late_holds(word, levels, gap, beat_seconds):
    """The last word of a line, stretched by the aligner over what follows
    the voice, keeps notes of reverb or of instruments left in the vocals
    after it is sung: a held syllable does not stop and go on, nor leap far
    to a note quieter than the syllable it holds. Those notes are dropped,
    but not what is as loud as the word after a short stop (an "oh"). The
    syllable is the measure, not the loudest of the word: Olivos' "abrazar-
    les" is held 3 s, as loud as "les" and 4 dB under "a". Returns the
    word's notes."""
    for k in range(1, len(word)):
        if not word[k].is_continuation:
            continue
        pause = (word[k].start - word[k - 1].end) * beat_seconds
        stopped, leapt = pause >= LONG_PAUSE_SECONDS, False
        if levels:
            loud = [note_level(n, levels, gap, beat_seconds) for n in word]
            stopped = stopped or pause >= HOLD_STOP_SECONDS and max(loud[k:]) <= max(loud[:k]) - STOPPED_DB
            leapt = abs(word[k].pitch - word[k - 1].pitch) >= HOLD_LEAP_SEMITONES and \
                loud[k] <= loud[k - 1] - BAND_DB
        if stopped or leapt:
            kept = word[:k]
            if not kept[-1].ends_word:
                kept[-1].text += " "
            return kept
    return word


CHOIR_DB = 12  # a held note this much further from the centre than its line is not the singer


def centre_levels(vocals_wav):
    """For each 10 ms, how many dB the separated vocals lose when only what
    sounds in the middle of the stereo is kept: little for the singer, a lot
    for a choir or an instrument on one side. Empty for a mono recording."""
    try:
        import librosa
        import numpy as np
        import scipy.ndimage
        y, sr = librosa.load(vocals_wav, sr=None, mono=False)
        if y.ndim < 2 or np.allclose(y[0], y[1], atol=1e-3):
            return []
        left, right = (librosa.stft(c, n_fft=4096, hop_length=1024) for c in y[:2])

        def smooth(x):
            return scipy.ndimage.uniform_filter(x, (3, 3))
        same = 2 * smooth((left * right.conj()).real) / (smooth(abs(left) ** 2) + smooth(abs(right) ** 2) + 1e-12)
        middle = librosa.istft((left + right) / 2 * np.clip((same - 0.8) / 0.17, 0, 1), hop_length=1024,
                               length=y.shape[1])

        def level(x):
            x = librosa.resample(x, orig_sr=sr, target_sr=16000)
            return librosa.amplitude_to_db(librosa.feature.rms(y=x, frame_length=640, hop_length=160)[0],
                                           ref=1.0, amin=1e-4, top_db=None)
        return list(level((y[0] + y[1]) / 2) - level(middle))
    except Exception as e:  # cleaning up still works without it
        print("No centre levels: %s" % e, flush=True)
        return []


CHOIR_HEARD_DB = -45       # quieter than this against the loudest moment is not worth silencing
CHOIR_ALONE_SECONDS = 0.4  # only a choir alone this long is silenced
CHOIR_EDGE_SECONDS = 0.08  # left sounding at each side of it, where the singer comes and goes
CHOIR_SMOOTH = 15          # frames of 10 ms the loss is looked at over
CHOIR_CHORUS_SECONDS = 5   # a loud choir this long sings a chorus, not behind the singer...
CHOIR_CHORUS_GAP = 0.6     # ...also with breaks this short
CHOIR_CHORUS_DB = 12       # loud: up to this much below the singer
WIDE_SINGER_DB = 8         # a singer who loses this much is not in the middle (doubled voices)


def choir_alone(centre, levels):
    """The (start, end) seconds where the separated vocals are only a choir
    or a loop away from the middle of the stereo. None if the singer is not
    in the middle either. A chorus sung by a choir is left: it is what the
    player sings."""
    import numpy as np
    import scipy.ndimage
    n = min(len(centre), len(levels))
    if not n:
        return []
    lost = scipy.ndimage.median_filter(np.asarray(centre[:n], dtype=float), CHOIR_SMOOTH)
    heard = np.asarray(levels[:n]) > CHOIR_HEARD_DB
    if not heard.any():
        return []
    singer = np.median(lost[heard])
    if singer > WIDE_SINGER_DB:
        return []
    alone, spans, start = heard & (lost > singer + CHOIR_DB), [], None
    for i in range(n + 1):
        # a silence goes on with what was before it
        if i < n and (alone[i] or start is not None and not heard[i]):
            start = i if start is None else start
        elif start is not None:
            first, last = start * PITCH_FRAME + CHOIR_EDGE_SECONDS, i * PITCH_FRAME - CHOIR_EDGE_SECONDS
            if last - first >= CHOIR_ALONE_SECONDS - 2 * CHOIR_EDGE_SECONDS:
                spans.append((first, last))
            start = None
    if not spans:
        return spans
    loud, silenced = np.asarray(levels[:n], dtype=float), np.zeros(n, dtype=bool)
    for first, last in spans:
        silenced[int(first / PITCH_FRAME):int(last / PITCH_FRAME)] = True
    usual = np.median(loud[heard & ~silenced]) if (heard & ~silenced).any() else 0.0

    def is_loud(first, last):
        part = loud[int(first / PITCH_FRAME):int(last / PITCH_FRAME)]
        return len(part) and np.percentile(part, 75) > usual - CHOIR_CHORUS_DB
    kept, group = [], []
    for span in spans + [None]:
        if span and is_loud(*span) and group and span[0] - group[-1][1] < CHOIR_CHORUS_GAP:
            group.append(span)
            continue
        if group and group[-1][1] - group[0][0] < CHOIR_CHORUS_SECONDS:
            kept += group
        group = []
        if span and is_loud(*span):
            group = [span]
        elif span:
            kept.append(span)
    return kept


def silence_choir(vocals_wav):
    """Silences in the separated vocals the stretches of choir_alone, which
    would be taken for the singer by all that comes after (words, notes)."""
    centre = centre_levels(vocals_wav)
    spans = choir_alone(centre, vocal_levels(vocals_wav)) if centre else []
    if not spans:
        return spans
    import numpy as np
    import soundfile
    with soundfile.SoundFile(vocals_wav) as f:
        sr, subtype = f.samplerate, f.subtype
        y = f.read(dtype="float32", always_2d=True)
    gain, fade = np.ones(len(y), dtype="float32"), int(0.02 * sr)
    for start, end in spans:
        a, b = int(start * sr), min(int(end * sr), len(y))
        if b - a > 2 * fade:
            gain[a:b] = 0
            gain[a:a + fade] = np.linspace(1, 0, fade)
            gain[b - fade:b] = np.linspace(0, 1, fade)
    soundfile.write(vocals_wav, y * gain[:, None], sr, subtype=subtype)
    return spans


CHOIR_TAIL_DB = 10        # what is sung and the choir after it in the same note differ by this
CHOIR_ONLY_DB = 20        # losing less than this, the singer is still fading in it
CHOIR_TAIL_SECONDS = 0.3  # a shorter tail is left
CHOIR_SUNG_SECONDS = 0.15 # the syllable keeps at least this


def cut_choir_tail(line, centre, gap, beat_seconds):
    """Ends the last syllable of a line where the singer, in the middle of
    the stereo, gives way to a choir: the rules that look at the pitch would
    move it to the choir. Only where the syllable clearly has both. Returns
    the notes left out, its held ones after that."""
    import numpy as np
    word = line[-1]
    k = len(word) - 1
    while k > 0 and word[k].is_continuation:
        k -= 1
    held = word[k:]
    first, end = (int((gap + beat * beat_seconds) / PITCH_FRAME) for beat in (held[0].start, held[-1].end))
    lost = np.asarray(centre[max(0, first):max(0, end)], dtype=float)
    sung, tail = int(CHOIR_SUNG_SECONDS / PITCH_FRAME), int(CHOIR_TAIL_SECONDS / PITCH_FRAME)
    if len(lost) < sung + tail:
        return []
    levels = sorted(note_level(n, centre, gap, beat_seconds) for w in line for n in w)
    usual = levels[len(levels) // 4]
    total = np.cumsum(lost)
    cuts = np.arange(sung, len(lost) - tail + 1)
    before = total[cuts - 1] / cuts
    after = (total[-1] - total[cuts - 1]) / (len(lost) - cuts)
    best = int(np.argmax((after - before) ** 2 * cuts * (len(lost) - cuts) * (after > before)))
    if np.median(lost[cuts[best]:]) < CHOIR_ONLY_DB or after[best] - max(before[best], usual) < CHOIR_TAIL_DB:
        return []
    stop = held[0].start + max(1, int(cuts[best] * PITCH_FRAME / beat_seconds))
    left = [n for n in held if n.start >= stop]
    kept = held[:len(held) - len(left)]
    kept[-1].length = min(kept[-1].length, stop - kept[-1].start)
    if left and not kept[-1].ends_word:
        kept[-1].text += " "
    return left


WORD_PAUSE_SECONDS = 0.7  # 1 in 1200 last words of the human charts stops this long before its last syllable


def last_syllable_joined(word, beat_seconds):
    """The last syllable of a line's last word, left far after the rest of
    the word (on a choir, on the band), is sung right after it: it gets half
    the time of the note before. Returns the word."""
    k = len(word) - 1
    while k > 0 and word[k].is_continuation:
        k -= 1
    if k < 1 or word[k - 1].length < 2 or (word[k].start - word[k - 1].end) * beat_seconds < WORD_PAUSE_SECONDS:
        return word
    before, last = word[k - 1], word[k]
    ending = word[-1].ends_word
    last.length = before.length // 2
    before.length -= last.length
    last.start, last.pitch = before.end, before.pitch
    if ending and not last.ends_word:
        last.text += " "
    return word[:k + 1]


def without_choir_end(line, centre, gap, beat_seconds):
    """A choir or a loop behind the singer goes on after a line and looks
    like its last syllable, held. The singer is in the middle of the stereo
    and these usually are not. Returns the last word of the line."""
    word = line[-1]
    if not centre:
        return word
    lost = sorted(note_level(n, centre, gap, beat_seconds) for w in line for n in w)
    limit = lost[len(lost) // 4] + CHOIR_DB  # half of a line may be on the choir
    kept = list(word)
    while len(kept) > 1 and kept[-1].is_continuation and \
            note_level(kept[-1], centre, gap, beat_seconds) > limit:
        kept.pop()
    if len(kept) < len(word) and not kept[-1].ends_word:
        kept[-1].text += " "
    # its last syllable may have been placed on it, away from the one before:
    # it was sung right after that one, which gives it half its time
    if len(kept) > 1 and not kept[-1].is_continuation and kept[-2].length >= 2 and \
            (kept[-1].start - kept[-2].end) * beat_seconds >= HOLD_STOP_SECONDS and \
            note_level(kept[-1], centre, gap, beat_seconds) > limit:
        before, last = kept[-2], kept[-1]
        last.length = before.length // 2
        before.length -= last.length
        last.start, last.pitch = before.end, before.pitch
        return kept
    # the last note itself may go on into it
    last = kept[-1]
    first = int((gap + last.start * beat_seconds) / PITCH_FRAME)
    frame = int((gap + last.end * beat_seconds) / PITCH_FRAME)
    end = frame
    while end > first and end <= len(centre) and centre[end - 1] > limit:
        end -= 1
    if (frame - end) * PITCH_FRAME >= LINE_END_MIN:
        shortest = max(1, int(round(LINE_END_MIN / beat_seconds)))
        last.length = max(min(shortest, last.length), last.length - int((frame - end) * PITCH_FRAME / beat_seconds))
    return kept


def without_early_start(word, levels, gap, beat_seconds):
    """The first syllable of a line may start on the band before the voice:
    a quieter note, and then a stop or a leap to the held one where it is
    sung. The syllable goes there. Returns the word's notes."""
    word = list(word)
    while levels and len(word) > 1 and word[1].is_continuation:
        early, sung = word[0], word[1]
        apart = (sung.start - early.end) * beat_seconds >= HOLD_STOP_SECONDS or \
            abs(sung.pitch - early.pitch) >= HOLD_LEAP_SEMITONES
        if not apart or note_level(early, levels, gap, beat_seconds) > \
                note_level(sung, levels, gap, beat_seconds) - BAND_DB:
            break
        sung.text = early.text.rstrip() + sung.text.strip()[1:] + (" " if sung.ends_word or early.ends_word else "")
        del word[0]
    return word


VOWELS = set("aeiouáéíóúü")


def ends_in_vowel(text):
    text = text.strip().lower()
    return text[-1:] in VOWELS or text == "y"


def starts_with_vowel(text):
    """Whether a word sounds from a vowel: "h" is silent, and "y" is a
    vowel alone or before a consonant ("y", "yo" is not)."""
    text = text.strip().lower()
    if text[:1] == "h":
        text = text[1:]
    if text[:1] == "y":
        return len(text) == 1 or text[1:2] not in VOWELS
    return text[:1] in VOWELS and not any(c.isdigit() for c in text)


JOIN_GAP_SECONDS = 0.3  # words further apart are not sung as one syllable


def join_vowel_syllables(notes, beat_seconds, split=None):
    """A word ending in a vowel and the next one starting with one are sung
    as one syllable in Spanish ("que‿en", "mi‿objetivo"), and charts write
    them in one note ("que en"): in the human charts tried, 85% of them.
    The text of the first syllable of the second word joins the last note
    of the first word; its note stays, held ("~") at its own pitch, or is
    the same note when the pitch is the same: giving the joined note one
    pitch over both lost notes sung at another. Only inside a line, not
    after a held note. A note holding more syllables of the word ("ese",
    too short to split before) gives only its first: "Y e", "se". Returns
    the new list of notes."""
    max_gap = JOIN_GAP_SECONDS / beat_seconds
    out = []
    for note in notes:
        last = out[-1] if out else None
        if (last is not None and last.ends_word and not last.is_continuation
                and not note.is_continuation and ends_in_vowel(last.text)
                and starts_with_vowel(note.text)
                and note.start - last.end <= max_gap):
            parts = split(note.text.strip()) if split else None
            if parts:
                last.text = last.text + parts[0]
                note = Note(note.kind, note.start, note.length, note.pitch,
                            "".join(parts[1:]) + (" " if note.ends_word else ""))
                out.append(note)
                continue
            last.text = last.text + note.text.rstrip(" ")
            held = "~" + (" " if note.ends_word else "")
            if note.pitch == last.pitch:
                last.length = note.end - last.start
                last.text = last.text.rstrip(" ") + held[1:]
                continue
            note = Note(note.kind, note.start, note.length, note.pitch, held)
        out.append(note)
    return out


MIN_SYLLABLE_SECONDS = 0.08  # syllables split from a joined note last at least this


SPANISH_VOWELS = "aeiouáéíóúü"
SPANISH_STRONG = "aeoáéóíú"  # two of these are sung apart (hiatus): rí-o, ca-er
SPANISH_ONSETS = {"pl", "pr", "bl", "br", "fl", "fr", "cl", "cr", "gl", "gr", "tr", "dr", "kl", "kr"}


def spanish_syllables(word):
    """The syllables of a Spanish word by the rules of its spelling. The
    hyphenation dictionaries never split off one letter at the start or
    the end of a word, which are syllables when sung: e-se, a-mor, o-ro."""
    core = word.strip()
    lead = len(core) - len(core.lstrip("¡¿\"'(«"))
    trail = len(core) - len(core.rstrip("!?.,;:\"')»…"))
    head, body, tail = core[:lead], core[lead:len(core) - trail], core[len(core) - trail:]
    if body and any(c.isdigit() for c in body) and any(c.isalpha() for c in body):
        # "A3" is sung "a tres": each number a syllable of its own
        parts = []
        for run in re.findall(r"\d|\D+", body):
            parts.extend(spanish_syllables(run) or [run])
        parts[0], parts[-1] = head + parts[0], parts[-1] + tail
        return parts if "".join(parts) == core else None
    if not body or not body.isalpha():
        return None
    low = body.lower()
    # units: letters, with ch, ll, rr and the qu/gu before e and i as one consonant
    units, i = [], 0
    while i < len(low):
        pair = low[i:i + 2]
        if pair in ("ch", "ll", "rr") or (pair in ("qu", "gu") and low[i + 2:i + 3] in ("e", "i", "é", "í")):
            units.append((body[i:i + 2], False))
            i += 2
            continue
        c = low[i]
        vowel = c in SPANISH_VOWELS
        if c == "y":  # a vowel at the end of a word or before a consonant: hay, rey
            vowel = i + 1 == len(low) or low[i + 1] not in SPANISH_VOWELS
        units.append((body[i], vowel))
        i += 1
    # nuclei: runs of vowels, apart where two strong ones meet
    syllables, current, consonants = [], "", []
    prev_vowel = None
    for text, vowel in units:
        if vowel:
            v = text.lower()
            if prev_vowel is not None and not consonants and \
               prev_vowel in SPANISH_STRONG and v in SPANISH_STRONG:
                syllables.append(current)
                current = ""
            elif prev_vowel is not None and consonants:
                # consonants between two vowels: one goes with the next
                # syllable, two that start syllables (pr, bl...) go together
                n = len(consonants)
                pair = lambda a, b: (consonants[a] + consonants[b]).lower() in SPANISH_ONSETS
                if n == 1:
                    keep = 0
                elif n == 2:
                    keep = 0 if pair(0, 1) else 1
                elif n == 3:
                    keep = 1 if pair(1, 2) else 2
                else:
                    keep = 2
                syllables.append(current + "".join(consonants[:keep]))
                current = "".join(consonants[keep:])
                consonants = []
            current += "".join(consonants) + text
            consonants = []
            prev_vowel = v
        else:
            if prev_vowel is None:
                current += text
            else:
                consonants.append(text)
    current += "".join(consonants)
    syllables.append(current)
    if len(syllables) < 2:
        return None
    syllables[0] = head + syllables[0]
    syllables[-1] = syllables[-1] + tail
    return syllables if "".join(syllables) == core else None


def syllable_splitter(language):
    """A function giving the syllables of a word in the language (a code
    like "es"), None for words of one; None if there is no dictionary."""
    if language == "es":
        return spanish_syllables
    try:
        from hyphen import Hyphenator, dictools
        installed = [d for d in dictools.list_installed() if d.split("_")[0] == language]
        if not installed:
            return None
        hyphenator = Hyphenator(installed[0])
    except Exception as e:  # cleaning up still works without it
        print("No hyphenation: %s" % e, flush=True)
        return None

    def split(word):
        try:
            parts = hyphenator.syllables(word)
        except Exception:
            return None
        return parts if len(parts) > 1 and "".join(parts) == word else None
    return split


def letters_of(text):
    return [c for c in text.lower() if c.isalnum()]


LETTER_SLACK_SECONDS = 0.3  # a letter heard this far outside its syllable's room is moved in


def place_syllables_by_letters(notes, letters, gap, beat_seconds):
    """Starts each syllable inside a word when WhisperX heard its first
    letter, instead of sharing the word's time evenly among its syllables
    ("sal-va-ción" sung slowly on "va" put "va" where "sal" is still sung).
    letters: for each word aligned, [letter, start or None] in order; words
    are matched to them in order by their letters."""
    min_beats = max(1, round(MIN_SYLLABLE_SECONDS / beat_seconds))
    aligned = [(letters_of("".join(c for c, _ in word)), word) for word in letters]
    k = 0
    for word in words(notes):
        sylls = []
        for note in word:
            if sylls and note.is_continuation:
                sylls[-1].append(note)
            else:
                sylls.append([note])
        text = [letters_of(s[0].text) for s in sylls]
        whole = sum(text, [])
        match = next((j for j in range(k, min(k + 4, len(aligned))) if aligned[j][0] == whole), None)
        if match is None:
            continue
        k = match + 1
        times = [t for c, t in aligned[match][1] if c.isalnum() or c.lower() in "áéíóúüñ"]
        if len(sylls) < 2 or len(times) != len(whole):
            continue
        known = [t for t in times if t is not None]
        if known and known[-1] - known[0] < SQUEEZED_SECONDS:  # given no time, they say nothing
            continue
        offset = 0
        for i in range(1, len(sylls)):
            offset += len(text[i - 1])
            known = [t for t in times[offset:offset + len(text[i])] if t is not None]
            if not known:
                continue
            new = int(round((known[0] - gap) / beat_seconds))
            prev, cur = sylls[i - 1], sylls[i]
            earliest = prev[-1].start + min_beats
            latest = cur[0].end - min_beats if len(cur) == 1 else cur[1].start - min_beats
            if earliest > latest:  # no room: it would run out of its word, into the next one
                continue
            # a letter heard far outside the syllable's room is WhisperX
            # losing the word ("mierda" with its d 6 s later): keep the split
            if (new - latest) * beat_seconds > LETTER_SLACK_SECONDS or \
               (earliest - new) * beat_seconds > LETTER_SLACK_SECONDS:
                continue
            new = max(earliest, min(latest, new))
            if new == cur[0].start:
                continue
            end = cur[0].end
            cur[0].start, cur[0].length = new, end - new
            prev[-1].length = new - prev[-1].start


def give_time_to_empty_notes(notes, beat_seconds):
    """The aligner gives some short words no time at all ("y", "me"), and a
    word of less beats than syllables leaves syllables without any. They are
    sung: each takes what follows it, or a beat of the next note."""
    wanted = max(1, round(MIN_SYLLABLE_SECONDS / beat_seconds))
    for note, following in zip(notes, notes[1:] + [None]):
        if note.length >= 1 or note.is_continuation:
            continue
        room = following.start - note.start if following else wanted
        if room >= 1:
            note.length = min(room, wanted)
        elif following.length >= 2:
            note.length = 1
            following.start += 1
            following.length -= 1


SQUEEZED_SECONDS = 0.1  # a word sung in less than this was given no time by the aligner
CALL = re.compile(r"^\W*(?=\w{2})([aeou])\1*h*(?:-h?\1+h*)*\W*$", re.IGNORECASE)  # "Ah", "Uh", "Ooh"
AFTER_CALL_SECONDS = 0.15  # what a squeezed word takes from one of them
HELD_WORD_SECONDS = 1.0  # by the word before it, held this long
SYLLABLE_ROOM_SECONDS = 0.25  # what each syllable of that word keeps


def give_time_to_squeezed_words(notes, beat_seconds, split):
    """The aligner sometimes holds a word for over a second and leaves the
    next one an instant ("la" 1.7 s, "A3" 0.04 s, all of them sung in that
    time). The held word keeps time for its syllables, the rest goes to the
    squeezed one. A held "Ah" is as long as it sounds ("Aaah, en la más
    alta"): the word after it takes just what it needs. Returns nothing."""
    ws = words(notes)
    for word, following in zip(ws, ws[1:]):
        last, squeezed = word[-1], following[0]
        if len(following) > 1 or squeezed.length * beat_seconds >= SQUEEZED_SECONDS or \
                squeezed.start != last.end or last.length * beat_seconds < HELD_WORD_SECONDS:
            continue
        syllables = len(split(last.text.strip()) or [last.text]) if split else 1
        end = last.start + int(round(syllables * SYLLABLE_ROOM_SECONDS / beat_seconds))
        if CALL.match("".join(n.text for n in word).strip()):
            end = max(end, min(squeezed.start, squeezed.end - int(round(AFTER_CALL_SECONDS / beat_seconds))))
        squeezed.length += squeezed.start - end
        squeezed.start = end
        last.length = end - last.start


def split_joined_syllables(notes, beat_seconds, split):
    """UltraSinger joins the syllables of a word it hears on one pitch into
    one note ("resistir"), so the singer gets a single bar for three sung
    syllables. Each joined syllable gets its note again, sharing the time
    evenly: cutting at the consonants instead matched human charts no
    better. Returns the new list of notes."""
    min_beats = max(1, round(MIN_SYLLABLE_SECONDS / beat_seconds))
    out = []
    for word in words(notes):
        groups = []
        for note in word:
            if groups and note.is_continuation:
                groups[-1].append(note)
            else:
                groups.append([note])
        for group in groups:
            text = group[0].text.strip()
            parts = split(text) if text and not group[0].is_continuation else None
            start, end = group[0].start, group[-1].end
            if not parts or end - start < min_beats * len(parts):
                out.extend(group)
                continue
            cuts = [start + int(round((end - start) * i / len(parts))) for i in range(1, len(parts))]
            # the syllable cuts and the pitch changes already there
            bounds = sorted(set([start, end] + cuts + [n.start for n in group[1:]]))
            for s0, s1 in zip(bounds, bounds[1:]):
                source = next(n for n in reversed(group) if n.start <= s0)
                if s0 == start:
                    piece_text = parts[0]
                elif s0 in cuts:
                    piece_text = parts[cuts.index(s0) + 1]
                else:
                    piece_text = "~"
                out.append(Note(source.kind, s0, s1 - s0, source.pitch, piece_text))
            if group[-1].ends_word:
                out[-1].text += " "
    return out


def sung_pitches(notes, track, gap, beat_seconds):
    """Each note takes the pitch sung during it, in the key of the song, and
    a note over several steady pitches (a syllable sung up or down the
    scale) is split into one note per pitch. UltraSinger's notes, and more
    so once merged and moved, are often not what is sung: against the
    human charts of La salvación and Cowboys de la A3, the right pitch
    went from 66% and 73% of the time (median of UltraSinger's track) to
    89% and 93%."""
    import numpy as np
    scale = song_scale(track)
    min_frames = int(round(MIN_STEADY_SECONDS / PITCH_FRAME))
    i = 0
    while i < len(notes):
        note = notes[i]
        a = int((gap + note.start * beat_seconds) / PITCH_FRAME)
        b = int((gap + note.end * beat_seconds) / PITCH_FRAME)
        sung = track[max(0, a):max(0, b)]
        known = sung[~np.isnan(sung)]
        if len(known) < 2:
            i += 1
            continue
        note.pitch = in_key(float(np.median(known)), scale) - 48  # UltraStar 0 = MIDI 48
        runs = steady_runs([None if np.isnan(x) else in_key(x, scale) for x in sung], min_frames) \
            if b - a >= 2 * min_frames else []
        if len(runs) < 2:
            i += 1
            continue
        cuts = [note.start] + [note.start + int(round(r[0] * PITCH_FRAME / beat_seconds)) for r in runs[1:]] + [note.end]
        pieces = []
        for k, run in enumerate(runs):
            if cuts[k + 1] > cuts[k]:
                text = note.text.rstrip(" ") if not pieces else "~"
                pieces.append(Note(note.kind, cuts[k], cuts[k + 1] - cuts[k], run[2] - 48, text))
        if len(pieces) < 2:
            i += 1
            continue
        if note.text.endswith(" "):
            pieces[-1].text += " "
        notes[i:i + 1] = pieces
        i += len(pieces)


SLIDE_SECONDS = 0.03      # a slide this long into or out of a note is left out
MIN_TRIMMED_SECONDS = 0.1 # unless the note would be shorter than this


LEAD_SILENCE_SECONDS = 0.15  # silence longer than a consonant before a syllable
BREATH_SECONDS = 0.2         # a breath between the voice heard and the syllable
STRAY_START_SECONDS = 0.3    # voice before such a breath is the line before
HELD_ON_SECONDS = 1.0        # or this long, if it goes on from the word before
HELD_ON_GAP_SECONDS = 0.2    # right after it,
HELD_ON_SEMITONES = 2        # and about its pitch
HELD_APART_SECONDS = 0.5     # inside a sentence, the silence before its real start: a
                             # shorter breath is the singer's, before the next word ("tras de mí, Y")


def start_with_voice(notes, track, gap, beat_seconds):
    """Starts each syllable where its voice starts: the word timings often
    begin a line in the music before it, or on the last held note of the
    line before and a breath. A syllable with nothing sung of its own, right
    before its held "~", gives its text to that note."""
    import numpy as np
    out = []
    for i, note in enumerate(notes):
        if note.is_continuation:
            out.append(note)
            continue
        a = int((gap + note.start * beat_seconds) / PITCH_FRAME)
        b = int((gap + note.end * beat_seconds) / PITCH_FRAME)
        voiced = ~np.isnan(track[max(0, a):max(0, b)])
        first = 0
        while first < len(voiced) and not voiced[first]:
            first += 1
        if first * PITCH_FRAME < LEAD_SILENCE_SECONDS:
            first = 0
        # a short bit of voice and a breath: the line before, not this syllable
        while True:
            end = first
            while end < len(voiced) and voiced[end]:
                end += 1
            after = end
            while after < len(voiced) and not voiced[after]:
                after += 1
            if (end - first) * PITCH_FRAME < STRAY_START_SECONDS and \
               (after - end) * PITCH_FRAME >= BREATH_SECONDS and after < len(voiced):
                first = after
            else:
                break
        if first == 0 and voiced.any():
            out.append(note)
            continue
        start = note.start + int(round(first * PITCH_FRAME / beat_seconds))
        if (note.end - start) * beat_seconds < MIN_TRIMMED_SECONDS or not voiced[first:].any():
            following = notes[i + 1] if i + 1 < len(notes) else None
            if following is not None and following.is_continuation and \
               (following.start - note.end) * beat_seconds <= 0.1:
                # sung on the held note: the syllable starts there
                following.text = note.text.rstrip() + following.text.strip()[1:] + \
                    (" " if following.ends_word or note.ends_word else "")
                if voiced[first:].any() and start < following.start:
                    following.length += following.start - start
                    following.start = start
                continue
            out.append(note)
            continue
        if start > note.start:
            note.length = note.end - start
            note.start = start
        out.append(note)
    return out


def give_back_held_notes(notes, track, gap, beat_seconds, levels=None):
    """A word's first syllable that starts on the word before, still held at
    that pitch, and has its real start after a breath ("Lo" over the end of
    "todo", "Cow" over "intensidad", "se" over "verdad" 1.9 s before it is
    heard in Bigger Splash): the voice before the breath is that word's, as
    held notes of it. Returns the new list of notes."""
    import numpy as np
    out = []
    for word in words(notes):
        previous = out[-1] if out else None
        group = [word[0]]
        for note in word[1:]:
            if not note.is_continuation:
                break
            group.append(note)
        frame = lambda beat: int((gap + beat * beat_seconds) / PITCH_FRAME)
        a, b = frame(group[0].start), frame(group[-1].end)
        sung = ~np.isnan(track[max(0, a):max(0, b)]) if a >= 0 else np.array([], dtype=bool)
        if levels and a >= 0:  # the reverb after the word before keeps a pitch, quieter than any voice
            loud = np.array(levels[a:a + len(sung)], dtype=float)
            sung[:len(loud)] &= loud >= SILENT_DB
        cut = None
        if previous is not None and previous.ends_word and sung.any() and \
                (group[0].start - previous.end) * beat_seconds <= HELD_ON_GAP_SECONDS:
            breath = int(BREATH_SECONDS / PITCH_FRAME)
            first = int(np.argmax(sung))
            k = first
            while k < len(sung) and (sung[k] or sung[k:k + breath].any()):
                k += 1
            after = k + int(np.argmax(sung[k:])) if sung[k:].any() else None
            before = track[max(0, a - 10):a]
            start = track[a + first:a + first + 10]
            if first * PITCH_FRAME <= HELD_ON_GAP_SECONDS and after is not None and \
                    (k - first) * PITCH_FRAME <= HELD_ON_SECONDS and \
                    (len(sung) - after) * PITCH_FRAME >= MIN_TRIMMED_SECONDS and \
                    (~np.isnan(before)).any() and (~np.isnan(start)).any() and \
                    abs(np.nanmedian(before) - np.nanmedian(start)) <= HELD_ON_SEMITONES and \
                    (starts_sentence(group[0].text) or (after - k) * PITCH_FRAME >= HELD_APART_SECONDS):
                cut = (k, after)
        if cut is None:
            out.extend(word)
            continue
        held_until = group[0].start + int(round(cut[0] * PITCH_FRAME / beat_seconds))
        sung_from = group[0].start + int(round(cut[1] * PITCH_FRAME / beat_seconds))
        text = group[0].text.rstrip(" ")
        ending = group[-1].ends_word
        held, later = [], []
        for note in group:
            if note.start < held_until:
                piece = Note(note.kind, note.start, min(note.end, held_until) - note.start, note.pitch, "~")
                held.append(piece)
            if note.end > sung_from:
                begin = max(note.start, sung_from)
                later.append(Note(note.kind, begin, note.end - begin, note.pitch, "~"))
        if not held or not later:
            out.extend(word)
            continue
        previous.text = previous.text.rstrip(" ")
        held[-1].text = "~ "
        later[0].text = text
        if ending:
            later[-1].text = later[-1].text.rstrip(" ") + " "
        out.extend(held)
        out.extend(later)
        out.extend(word[len(group):])
    return out


LAST_SYLLABLE_SECONDS = 0.2  # a word's last syllable this short, after a hold,
HELD_SYLLABLE_SECONDS = 0.5  # of the one before it this long, was placed at the
FIRST_SYLLABLE_SECONDS = 0.25  # end of its own hold ("So~~~mos": "mos" is the hold)


def last_syllable_on_its_hold(notes, beat_seconds):
    """The aligner hears a word's last consonants where a held vowel ends, and
    puts its last syllable there, as if the syllable before were the one
    held ("So~~~mos"). The last syllable starts soon after the one before,
    and what follows is its hold. Returns the new list of notes."""
    room = int(round(FIRST_SYLLABLE_SECONDS / beat_seconds))
    out = []
    for word in words(notes):
        syllables = [k for k, n in enumerate(word) if not n.is_continuation]
        last = syllables[-1] if syllables else 0
        if len(syllables) < 2 or last != len(word) - 1 or \
                word[last].length * beat_seconds > LAST_SYLLABLE_SECONDS or \
                (word[last].start - word[syllables[-2]].start) * beat_seconds < HELD_SYLLABLE_SECONDS:
            out.extend(word)
            continue
        held = syllables[-2]
        text = word[last].text.rstrip(" ")
        ending = word[last].ends_word
        word[last].text = "~" + (" " if ending else "")
        if word[held].length > 2 * room:
            first = word[held]
            rest = Note(first.kind, first.start + room, first.length - room, first.pitch, text)
            first.length = room
            word.insert(held + 1, rest)
        else:
            # a slide into the hold is no note for the syllable to be on
            k = held + 1
            while k < last and word[k].length * beat_seconds < MIN_TRIMMED_SECONDS:
                k += 1
            word[k].text = text + (" " if ending and k == last else "")
            del word[held + 1:k]
        out.extend(word)
    return out


SYLLABLE_PAUSE_SECONDS = 0.7  # 1 in 33000 syllables of the human charts has its hold this far after it


def syllable_after_its_pause(notes, beat_seconds):
    """A syllable whose hold comes after a long silence is sung there: the
    aligner put it right after the word before, on what is left of that one
    ("verdad se~ esconde", "se" 1.9 s before it is heard, in Bigger Splash).
    The syllable goes on its hold. Returns the new list of notes."""
    out = []
    for k, note in enumerate(notes):
        after = notes[k + 1] if k + 1 < len(notes) else None
        if after is not None and not note.is_continuation and not note.ends_word and \
                after.is_continuation and (after.start - note.end) * beat_seconds >= SYLLABLE_PAUSE_SECONDS:
            after.text = note.text + after.text.strip().lstrip("~") + (" " if after.ends_word else "")
            continue
        out.append(note)
    return out


SQUEEZED_END_SECONDS = 0.4     # a word sung in this little time,
SQUEEZED_NOTE_SECONDS = 0.15   # none of its notes longer,
UNSUNG_AFTER_SECONDS = 1.0     # and nothing written this long after it
VOICE_UNDER_WORD_DB = 12       # voice this much quieter than the word is not the singer
VOICE_FOUND_SECONDS = 0.3      # the voice after it, at least this much
VOICE_BREAK_FRAMES = 3         # a gap of this many frames does not end a sound
VOICE_PIECE_SECONDS = 0.1      # a sound shorter than this is no syllable


def squeezed_word_on_its_voice(notes, track, levels, gap, beat_seconds):
    """A word the aligner squeezed at the end of the one before, and the
    voice that sings it after, with nothing written there ("pro-fun-do" in
    a quarter of a second after "pies", sung 1.5 s later in Bigger Splash):
    the word goes on that voice, a syllable on each sound, the sound the
    longest split where its pitch changes most. Returns the new list of
    notes."""
    import numpy as np
    if not levels or track is None:
        return notes
    frame = lambda beat: int((gap + beat * beat_seconds) / PITCH_FRAME)
    beat_at = lambda f: int(round((f * PITCH_FRAME - gap) / beat_seconds))
    ws = words(notes)
    out = []
    for i, word in enumerate(ws):
        following = ws[i + 1][0] if i + 1 < len(ws) else None
        sung = [n for n in word if not n.is_continuation]
        if following is None or not sung or \
                (word[-1].end - word[0].start) * beat_seconds > SQUEEZED_END_SECONDS or \
                any(n.length * beat_seconds > SQUEEZED_NOTE_SECONDS for n in word) or \
                (following.start - word[-1].end) * beat_seconds < UNSUNG_AFTER_SECONDS:
            out.extend(word)
            continue
        before = [n for n in out[-3:]] + word
        loud = max(note_level(n, levels, gap, beat_seconds) for n in before)
        a = frame(word[-1].end)
        b = min(frame(following.start) - int(VOICE_PIECE_SECONDS / PITCH_FRAME), len(track), len(levels))
        voiced = [not np.isnan(track[f]) and levels[f] >= loud - VOICE_UNDER_WORD_DB for f in range(a, b)]
        runs, f = [], 0
        while f < len(voiced):
            if not voiced[f]:
                f += 1
                continue
            g = f
            while g < len(voiced) and (voiced[g] or any(voiced[g:g + VOICE_BREAK_FRAMES])):
                g += 1
            if (g - f) * PITCH_FRAME >= VOICE_PIECE_SECONDS:
                runs.append([a + f, a + g])
            f = g
        if sum(r[1] - r[0] for r in runs) * PITCH_FRAME < VOICE_FOUND_SECONDS:
            out.extend(word)
            continue
        piece = int(VOICE_PIECE_SECONDS / PITCH_FRAME)
        while len(runs) < len(sung):
            longest = max(range(len(runs)), key=lambda r: runs[r][1] - runs[r][0])
            r0, r1 = runs[longest]
            if r1 - r0 < 2 * piece:
                break
            pitch = np.array(track[r0:r1], dtype=float)
            change = [(abs(np.nanmedian(pitch[max(0, c - piece):c]) - np.nanmedian(pitch[c:c + piece])), c)
                      for c in range(piece, r1 - r0 - piece + 1)]
            cut = r0 + max(change)[1]
            runs[longest:longest + 1] = [[r0, cut], [cut, r1]]
        if len(runs) < len(sung):
            out.extend(word)
            continue
        made = []
        for k, (r0, r1) in enumerate(runs):
            start, end = beat_at(r0), beat_at(r1)
            if end <= start:
                continue
            pitch = int(round(np.nanmedian(np.array(track[r0:r1], dtype=float)))) - 48
            text = sung[k].text.rstrip(" ") if k < len(sung) else "~"
            made.append(Note(word[0].kind, start, end - start, pitch, text))
        if len(made) < len(sung) or made[0].start < word[-1].end:
            out.extend(word)
            continue
        made[-1].text = made[-1].text.rstrip(" ") + " "
        out.extend(made)
    return out


def number_on_its_hold(notes):
    """Syllables before a number sung after a held word ("la~ a3", with no
    times heard for the number, is shared out evenly): "tres" is what is held
    at the end. The vowel goes on the held note before, as it joins that
    word, and the number starts where it was. Returns nothing."""
    previous = None
    for word in words(notes):
        syllables = [n for n in word if not n.is_continuation]
        if previous is not None and previous.is_continuation and len(syllables) == 2 and \
                syllables[1].text.strip()[:1].isdigit() and word[0] is syllables[0] and \
                syllables[0].text.strip().lower()[:1] in VOWELS and word[1] is syllables[1]:
            first, number = syllables
            ending = number.ends_word
            first_text, number_text = first.text, number.text.rstrip(" ")
            previous.text = first_text
            first.text = number_text
            number.text = "~" + (" " if ending else "")
        previous = word[-1]


SILENT_DB = -32  # as vocal_activity: quieter than this, nobody is singing
SILENT_SHARE = 0.8  # of a note's frames without pitch: the rest is the line before ending
APART_IN_WORD_SECONDS = 1.0  # no word stops this long between two syllables
QUIETER_THAN_WORD_DB = 12  # the word sung, and this much quieter: noise before or after it


SQUEEZED_WORD_SECONDS = 0.5  # from first to last syllable of a word left no time
CONSONANT_DIP_DB = 4  # how much a consonant takes from a held voice
HELD_ALONE_SECONDS = 0.5  # what the held word keeps at least
HELD_NOTES = 4  # a word on more notes than these is a melisma ("Allá~~~~"), which dips by itself
WORD_ALREADY_THERE_SECONDS = 0.2  # a dip this close to the next word is that word


def word_on_the_hold(notes, levels, gap, beat_seconds):
    """The aligner often gives a held word all the time and the next one an
    instant at the end ("Taaan duuu raaa" as a long "Tan" and "dura" in 0.3 s).
    The voice tells: the first consonant of the next word dips its loudness
    in the middle of the hold, and its last syllable comes on the next change
    of pitch. A word that starts with a vowel has no such dip. Returns the new list of notes."""
    if not levels:
        return notes
    ws = words(notes)
    out = []
    i = 0
    first_frame = lambda beat: int((gap + beat * beat_seconds) / PITCH_FRAME)

    def level_at(frame):
        part = sorted(levels[max(0, frame - 2):frame + 3])
        return part[len(part) // 2] if part else -100

    while i < len(ws):
        word = ws[i]
        following = ws[i + 1] if i + 1 < len(ws) else None
        held_from = next((k for k in range(len(word) - 1, -1, -1) if not word[k].is_continuation), 0)
        held = word[held_from:]
        fits = following is not None and not starts_sentence(following[0].text) and \
            following[0].text.strip()[:1].lower() not in "aeiouáéíóúühy" and len(held) <= HELD_NOTES and \
            (held[-1].end - held[0].start) * beat_seconds >= HELD_WORD_SECONDS and \
            (following[0].start - held[-1].end) * beat_seconds <= HELD_ON_GAP_SECONDS
        sung = [n for n in following if not n.is_continuation] if fits else []
        if not sung or (sung[-1].start - sung[0].start) * beat_seconds > SQUEEZED_WORD_SECONDS or \
                (len(sung) == 1 and sung[0].length * beat_seconds > SQUEEZED_WORD_SECONDS):
            out.extend(word)
            i += 1
            continue
        a = first_frame(held[0].start + round(HELD_ALONE_SECONDS / beat_seconds))
        b = first_frame(following[0].start - round(WORD_ALREADY_THERE_SECONDS / beat_seconds))
        usual = sorted(levels[first_frame(held[0].start):first_frame(held[-1].end)] or [-100])
        usual = usual[len(usual) // 2]
        dips = [(level_at(f), f) for f in range(a, b)]
        deepest = min(dips) if dips else (0, a)
        if deepest[0] > usual - CONSONANT_DIP_DB:
            out.extend(word)
            i += 1
            continue
        cut = int(round((deepest[1] * PITCH_FRAME - gap) / beat_seconds))
        span = held + following
        inside = next((n for n in span if n.end > cut), None)
        if inside is None:
            out.extend(word)
            i += 1
            continue
        cut = max(cut, inside.start)  # a dip between two notes: the later one
        # the last syllable: where the pitch changes after the first one
        last_cut = None
        if len(sung) > 1:
            last_cut = next((n.start for m, n in zip(span, span[1:]) if n.pitch != m.pitch and
                             (n.start - cut) * beat_seconds >= MIN_TRIMMED_SECONDS), None)
        if len(sung) > 1 and last_cut is None:
            out.extend(word)
            i += 1
            continue
        pieces = []
        for note in span:
            if note.start < cut < note.end:
                pieces.append(Note(note.kind, note.start, cut - note.start, note.pitch, "~"))
                pieces.append(Note(note.kind, cut, note.end - cut, note.pitch, "~"))
            else:
                pieces.append(Note(note.kind, note.start, note.length, note.pitch, "~"))
        texts = {cut: sung[0].text.rstrip(" ")}
        if last_cut is not None:
            texts[last_cut] = sung[-1].text.rstrip(" ")
        middle = sung[1:-1]
        if middle:  # the syllables between them share the way
            step = (last_cut - cut) // (len(middle) + 1)
            for k, note in enumerate(middle):
                beat = cut + step * (k + 1)
                host = next((p for p in pieces if p.start <= beat < p.end), None)
                if host is None:
                    continue
                if host.start < beat:
                    pieces.insert(pieces.index(host) + 1, Note(host.kind, beat, host.end - beat, host.pitch, "~"))
                    host.length = beat - host.start
                texts[beat] = note.text.rstrip(" ")
        before = [p for p in pieces if p.end <= cut]
        if not before or any(p not in {n.start for n in pieces} for p in texts):
            out.extend(word)
            i += 1
            continue
        pieces[0].text = held[0].text.rstrip(" ")
        before[-1].text = before[-1].text.rstrip(" ") + " "
        for piece in pieces:
            if piece.start in texts:
                piece.text = texts[piece.start]
        pieces[-1].text = pieces[-1].text.rstrip(" ") + " "
        out.extend(word[:held_from])
        out.extend(pieces)
        i += 2
    return out


def move_silent_syllables(notes, track, levels, gap, beat_seconds):
    """A note of a word where nobody sings goes: a held note after the voice
    stopped is dropped, and a syllable there ("gual", placed after the singer
    is done, or "Hi", before the singer starts) takes the held note nearest
    in the same word, moving the syllables between them along. Without one,
    it shares the next or the previous syllable's note, or goes right beside
    it if that one is too short. A word of one note keeps it. Returns the new
    notes."""
    import numpy as np
    if not levels:
        return notes

    def silent(note, following, loudest):
        a = int((gap + note.start * beat_seconds) / PITCH_FRAME)
        b = int((gap + note.end * beat_seconds) / PITCH_FRAME)
        frames = track[max(0, a):max(0, b)]
        if note.length < 1:
            return True
        # the pitch tracker also follows what bleeds from the band into the
        # separated vocals, 30 to 60 dB under the voice: that is no voice
        level = note_level(note, levels, gap, beat_seconds)
        if level < SILENT_DB:
            return True
        if np.isnan(frames).mean() < SILENT_SHARE:
            return False
        # a sound without pitch this far from the rest of its word, or this
        # much quieter than it, is not its syllable
        return level < loudest - QUIETER_THAN_WORD_DB or \
            (following is not None and (following.start - note.end) * beat_seconds >= APART_IN_WORD_SECONDS)

    out = []
    for word in words(notes):
        word = list(word)
        ending = word[-1].ends_word
        k = 0
        while k < len(word):
            note = word[k]
            loudest = max(note_level(n, levels, gap, beat_seconds) for n in word)
            if len(word) == 1 or not silent(note, word[k + 1] if k + 1 < len(word) else None, loudest):
                k += 1
                continue
            text = note.text.rstrip(" ")
            if not note.is_continuation:
                earlier = k
                while earlier > 0 and word[earlier - 1].is_continuation:
                    earlier -= 1
                later = next((j for j in range(k + 1, len(word)) if word[j].is_continuation), None)
                if earlier < k:
                    word[earlier].text = text
                elif later is not None:
                    for j in range(later, k, -1):
                        word[j].text = word[j - 1].text.rstrip(" ")
                else:
                    neighbour = word[k + 1] if k + 1 < len(word) else word[k - 1]
                    half = neighbour.length // 2
                    goes_before = k + 1 < len(word)
                    if half * beat_seconds < MIN_SYLLABLE_SECONDS:
                        length = max(1, min(note.length, int(round(MIN_TRIMMED_SECONDS / beat_seconds))))
                        note.start = neighbour.start - length if goes_before else neighbour.end
                        note.length = length
                    elif goes_before:
                        note.start, note.length = neighbour.start, half
                        neighbour.start += half
                        neighbour.length -= half
                    else:
                        neighbour.length -= half
                        note.start, note.length = neighbour.end, half
                    note.pitch = neighbour.pitch
                    k += 1
                    continue
            del word[k]
        if ending and not word[-1].ends_word:
            word[-1].text = word[-1].text.rstrip(" ") + " "
        out.extend(word)
    return out


NOTE_GAP_SECONDS = 0.04  # between notes, a beat of our charts; more loses too much of the notes


def in_order(lines):
    """Whatever moved them, every note lasts and starts after the one before
    ends, also from one line to the next: the note before is cut if it starts
    earlier, or else this one goes after it."""
    previous = None
    for note in (n for line in lines for n in line):
        if previous is not None and note.start < previous.end:
            if previous.start < note.start:
                previous.length = note.start - previous.start
            else:
                end = note.end
                note.start = previous.end
                note.length = end - note.start
        note.length = max(1, note.length)
        previous = note


def separate_notes(line, beat_seconds):
    """Leaves a moment between the notes of a line, by starting the later one
    after it, as charters do (40 to 100 ms after the voice): the change from
    one note to the next is not sung on either pitch and gets no points.
    Against the human charts, the same syllable within 100 ms went from 79%
    and 74% to 80% and 76%, and the right pitch from 93% and 94% to 93% and 95%."""
    need = int(round(NOTE_GAP_SECONDS / beat_seconds))
    shortest = int(round(MIN_TRIMMED_SECONDS / beat_seconds))
    for note, following in zip(line, line[1:]):
        later = min(need - (following.start - note.end), following.length - shortest)
        if later > 0:
            following.start += later
            following.length -= later


MAX_JOINED_GAP = 0.1  # seconds between the notes joined


def join_held_notes(line, beat_seconds):
    """A syllable held on one pitch as one note: a "~" on the same pitch as
    the note it follows only cuts it, and the human charts have none. Steps
    of a semitone stay, short ones too: they are sung ("moveeeEeeeEeeer"),
    and joining them got 4% of La salvación's pitch wrong."""
    joined = []
    for note in line:
        last = joined[-1] if joined else None
        if last and note.text.strip() == "~" and "F" not in (note.kind, last.kind) and \
                note.pitch == last.pitch and (note.start - last.end) * beat_seconds < MAX_JOINED_GAP:
            last.length = note.end - last.start
            last.text = last.text.rstrip(" ") + note.text.strip("~")
            if note.kind == "*":
                last.kind = "*"
        else:
            joined.append(note)
    return joined


def trim_to_steady(notes, track, gap, beat_seconds):
    """Starts each note where the voice reaches its pitch and ends it where
    the voice leaves it: the slides into and out of a note are not that
    note, and the singer got no points for them. Gaps are not scored, so
    the voice that was recorded gets the most points; against the human
    charts its score on Hard went from 78% and 75% to 86%, as theirs."""
    import numpy as np
    for note in notes:
        a = int((gap + note.start * beat_seconds) / PITCH_FRAME)
        b = int((gap + note.end * beat_seconds) / PITCH_FRAME)
        sung = track[max(0, a):max(0, b)]
        off = np.abs(np.mod(sung - 48 - note.pitch + 6, 12) - 6)  # octave apart is on pitch
        on = np.where(~np.isnan(sung) & (np.nan_to_num(off, nan=99) <= 0.5))[0]
        if len(on) < 2:
            continue
        start, end = note.start, note.end
        if on[0] * PITCH_FRAME >= SLIDE_SECONDS:
            start = note.start + int(round(on[0] * PITCH_FRAME / beat_seconds))
        if (len(sung) - 1 - on[-1]) * PITCH_FRAME >= SLIDE_SECONDS:
            end = note.start + int(round((on[-1] + 1) * PITCH_FRAME / beat_seconds))
        if end > start and (end - start) * beat_seconds >= MIN_TRIMMED_SECONDS:
            note.start, note.length = start, end - start


def clean_up(body, bpm, gap_ms=0, onsets=None, lyric_lines=None, voiced=None, pitch_track=None, split=None, levels=None, letters=None, centre=None):
    beat_seconds = 60.0 / (bpm * 4)
    notes = parse_notes(body)
    if not notes:
        return body

    if lyric_lines:
        known = [w for line in lyric_lines for w in line.split()]
    else:
        known = ["".join(c for c, _ in word) for word in letters or []]
    known = {Normalize(w) for w in known}
    join_split_words(notes, known)
    fold_octaves(notes)
    merged = []
    for group in syllables(notes):
        merged.extend(merge_syllable(group, beat_seconds))
    snap_words(merged, onsets, gap_ms / 1000.0, beat_seconds)
    merged = shorten_long_syllables(merged, beat_seconds)
    # merging and moving may not make a note run into the next one
    for a, b in zip(merged, merged[1:]):
        if a.end > b.start:
            a.length = max(1, b.start - a.start)
    # one note per sung syllable, also where UltraSinger joined them
    give_time_to_squeezed_words(merged, beat_seconds, split)
    if split:
        merged = split_joined_syllables(merged, beat_seconds, split)
    if letters:
        place_syllables_by_letters(merged, letters, gap_ms / 1000.0, beat_seconds)
    give_time_to_empty_notes(merged, beat_seconds)

    out = []
    # the last syllable of each line ends with the voice
    if voiced:
        for line in (lines_like_lyrics(merged, lyric_lines) if lyric_lines else break_lines(merged, beat_seconds)):
            if line and line[-1]:
                if centre:
                    left = cut_choir_tail(line, centre, gap_ms / 1000.0, beat_seconds)
                    if left:
                        line[-1] = [n for n in line[-1] if not any(n is x for x in left)]
                        merged = [n for n in merged if not any(n is x for x in left)]
                fit_line_end([n for word in line for n in word], voiced, gap_ms / 1000.0, beat_seconds)
                trim_line_end(line[-1][-1], voiced, gap_ms / 1000.0, beat_seconds)
    # the pitch of each note, once it is where it is sung
    if pitch_track is not None:
        merged = give_back_held_notes(merged, pitch_track, gap_ms / 1000.0, beat_seconds, levels)
        merged = start_with_voice(merged, pitch_track, gap_ms / 1000.0, beat_seconds)
        sung_pitches(merged, pitch_track, gap_ms / 1000.0, beat_seconds)
        fold_octaves(merged)
        merged = drop_stray_notes(merged, levels, gap_ms / 1000.0, beat_seconds)
        trim_to_steady(merged, pitch_track, gap_ms / 1000.0, beat_seconds)
        merged = last_syllable_on_its_hold(merged, beat_seconds)
        number_on_its_hold(merged)
        merged = move_silent_syllables(merged, pitch_track, levels, gap_ms / 1000.0, beat_seconds)
        merged = word_on_the_hold(merged, levels, gap_ms / 1000.0, beat_seconds)
        merged = syllable_after_its_pause(merged, beat_seconds)  # holds the rules above dropped open the pause
        merged = squeezed_word_on_its_voice(merged, pitch_track, levels, gap_ms / 1000.0, beat_seconds)
    # moving syllables can leave a word end inside a word ("Lléva~ / me")
    if lyric_lines:
        join_words_like_lyrics(merged, lyric_lines)
    if lyric_lines:
        lines = lines_like_lyrics(merged, lyric_lines)
    else:
        lines = break_lines(merged, beat_seconds)
    for line in lines:
        if line:
            line[0] = without_early_start(line[0], levels, gap_ms / 1000.0, beat_seconds)
            line[-1] = without_late_holds(line[-1], levels, gap_ms / 1000.0, beat_seconds)
            line[-1] = last_syllable_joined(line[-1], beat_seconds)
            line[-1] = without_choir_end(line, centre, gap_ms / 1000.0, beat_seconds)
            line[-1] = without_faint_end(line, levels, gap_ms / 1000.0, beat_seconds)
    shown = []
    for line in split_at_silences(lines, beat_seconds):
        notes_of_line = [n for word in line for n in word]
        shown.extend(apart_backing_vocals(
            mark_backing_vocals(join_vowel_syllables(notes_of_line, beat_seconds, split)), beat_seconds))
    shown = [without_empty_notes(line) for line in shown]
    if pitch_track is not None:
        for line in shown:
            pull_far_octaves(line)
    shown = [join_held_notes(line, beat_seconds) for line in shown]
    for line in shown:
        separate_notes(line, beat_seconds)
    apart_lines(shown, beat_seconds)
    in_order(shown)
    if pitch_track is not None:
        mark_golden_notes(shown, pitch_track, gap_ms / 1000.0, beat_seconds)
    for i, line in enumerate(shown):
        out.extend(n.line() for n in line)
        if i < len(shown) - 1:
            last = line[-1]
            following = shown[i + 1][0]
            # the next line shows up 2 s after this one ends, as in most
            # songs, or halfway through a shorter pause
            pause = max(0, following.start - last.end)
            out.append("- %d" % (last.end + min(pause // 2, round(BREAK_AFTER_SECONDS / beat_seconds))))
    out.append("E")
    return out


def vocal_levels(vocals_wav):
    """For each 10 ms of the separated vocals, its loudness in dB below the
    loudest moment."""
    try:
        import librosa
        import numpy as np
        y, sr = librosa.load(vocals_wav, sr=16000, mono=True)
        rms = librosa.feature.rms(y=y, frame_length=640, hop_length=160)[0]
        return list(librosa.amplitude_to_db(rms, ref=np.max))
    except Exception as e:  # cleaning up still works without it
        print("No vocal levels: %s" % e, flush=True)
        return []


def vocal_activity(vocals_wav, levels=None):
    """For each 10 ms of the separated vocals, whether the voice sounds."""
    if levels is None:
        levels = vocal_levels(vocals_wav)
    return [db > -32 for db in levels]


def vocal_onsets(vocals_wav):
    """Times (seconds) where the voice starts a sound, empty if unknown."""
    try:
        import librosa
        y, sr = librosa.load(vocals_wav, sr=16000, mono=True)
        return list(librosa.onset.onset_detect(y=y, sr=sr, hop_length=160, units="time"))
    except Exception as e:  # cleaning up still works without it
        print("No vocal onsets: %s" % e, flush=True)
        return []
