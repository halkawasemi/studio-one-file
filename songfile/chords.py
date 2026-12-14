# -*- coding: utf-8 -*-
"""Chord / key analysis and chord-driven note generation (T-201, A-series).

Everything here works on plain note tuples (start, length in seconds,
pitch) plus a tempo (seconds per beat), so it can be unit-tested without
a .song file. Song-level glue lives in songfile.song.

Analysis approach:
  - Notes are segmented into bars (or half bars) using the tempo.
  - Per segment, a duration-weighted pitch-class histogram is matched
    against chord templates for all 12 roots; the bass pitch class
    (lowest sounding pitch) breaks ties toward the real root and
    produces slash-chord names when it differs.
  - Key estimation is Krumhansl-Schmuckler over the whole note set.

Generation approach (guide / patterns): the analysed progression is
turned back into note dicts in the shape songfile.editing.add_note
accepts, so the caller writes them into a prepared guide performance
with the existing, verified edit machinery.
"""
from dataclasses import dataclass, field

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F",
              "F#", "G", "G#", "A", "A#", "B"]

# quality -> (pitch-class intervals from the root, display suffix)
CHORD_TEMPLATES = {
    "maj":    ((0, 4, 7), ""),
    "min":    ((0, 3, 7), "m"),
    "5":      ((0, 7), "5"),
    "dim":    ((0, 3, 6), "dim"),
    "aug":    ((0, 4, 8), "aug"),
    "sus4":   ((0, 5, 7), "sus4"),
    "sus2":   ((0, 2, 7), "sus2"),
    "7":      ((0, 4, 7, 10), "7"),
    "maj7":   ((0, 4, 7, 11), "maj7"),
    "m7":     ((0, 3, 7, 10), "m7"),
    "dim7":   ((0, 3, 6, 9), "dim7"),
    "m7b5":   ((0, 3, 6, 10), "m7b5"),
    "6":      ((0, 4, 7, 9), "6"),
    "m6":     ((0, 3, 7, 9), "m6"),
    "add9":   ((0, 2, 4, 7), "add9"),
    "9":      ((0, 2, 4, 7, 10), "9"),
    "m9":     ((0, 2, 3, 7, 10), "m9"),
}

# Krumhansl-Schmuckler key profiles.
_KS_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09,
             2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_KS_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53,
             2.54, 4.75, 3.98, 2.69, 3.34, 3.17)

MAJOR_SCALE = (0, 2, 4, 5, 7, 9, 11)
MINOR_SCALE = (0, 2, 3, 5, 7, 8, 10)  # natural minor


def chord_name(root: int, quality: str, bass_pc=None) -> str:
    suffix = CHORD_TEMPLATES[quality][1]
    name = NOTE_NAMES[root % 12] + suffix
    if bass_pc is not None and bass_pc % 12 != root % 12:
        name += "/" + NOTE_NAMES[bass_pc % 12]
    return name


def chord_tones(root: int, quality: str) -> tuple:
    return tuple((root + i) % 12 for i in CHORD_TEMPLATES[quality][0])


_ROOT_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_QUALITY_ALIASES = {"M7": "maj7", "min": "min", "-": "min"}


def parse_chord_name(name: str):
    """Parse a chord name like "Dm7" / "Bbmaj7" / "F#dim".

    Returns (root_pc, quality, intervals) using CHORD_TEMPLATES, or
    None when the name cannot be parsed. Slash basses are ignored
    (the part after "/" is dropped).
    """
    if not name:
        return None
    text = name.strip().split("/", 1)[0]
    if not text or text[0].upper() not in _ROOT_PC:
        return None
    root = _ROOT_PC[text[0].upper()]
    rest = text[1:]
    if rest.startswith("#"):
        root += 1
        rest = rest[1:]
    elif rest.startswith("b"):
        root -= 1
        rest = rest[1:]
    root %= 12
    if rest == "":
        quality = "maj"
    elif rest in _QUALITY_ALIASES:
        quality = _QUALITY_ALIASES[rest]
    else:
        quality = None
        for key, (_ivs, suffix) in CHORD_TEMPLATES.items():
            if suffix and suffix == rest:
                quality = key
                break
    if quality is None or quality not in CHORD_TEMPLATES:
        return None
    intervals = CHORD_TEMPLATES[quality][0]
    return (root, quality, intervals)


@dataclass
class KeyEstimate:
    root: int
    mode: str            # "major" | "minor"
    confidence: float    # correlation of the winning profile, -1..1

    @property
    def name(self) -> str:
        return NOTE_NAMES[self.root % 12] + (" minor" if self.mode == "minor"
                                             else " major")

    def scale_pcs(self) -> tuple:
        scale = MINOR_SCALE if self.mode == "minor" else MAJOR_SCALE
        return tuple((self.root + i) % 12 for i in scale)


@dataclass
class SegmentChord:
    index: int           # segment number from song start
    bar: int             # bar number (1-based)
    beat_in_bar: float   # segment start within the bar, in beats
    start_sec: float
    length_sec: float
    root: int = None     # None = no chord (N.C.)
    quality: str = None
    bass_pc: int = None
    confidence: float = 0.0
    carried: bool = False  # silent segment: previous chord carried over

    @property
    def name(self) -> str:
        if self.root is None:
            return "N.C."
        return chord_name(self.root, self.quality, self.bass_pc)


def _pc_histogram(notes):
    """Duration-weighted pitch-class histogram (12 floats)."""
    hist = [0.0] * 12
    for _start, length, pitch in notes:
        hist[pitch % 12] += max(float(length), 0.05)
    return hist


def _correlate(hist, profile, root):
    n = 12
    xs = [hist[(root + i) % 12] for i in range(n)]
    ys = list(profile)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = (sum((x - mx) ** 2 for x in xs) *
           sum((y - my) ** 2 for y in ys)) ** 0.5
    return num / den if den else 0.0


def estimate_key(notes) -> KeyEstimate:
    """Krumhansl-Schmuckler key estimation over (start, length, pitch)."""
    hist = _pc_histogram(notes)
    best = None
    for root in range(12):
        for mode, profile in (("major", _KS_MAJOR), ("minor", _KS_MINOR)):
            corr = _correlate(hist, profile, root)
            if best is None or corr > best[0]:
                best = (corr, root, mode)
    corr, root, mode = best
    return KeyEstimate(root=root, mode=mode, confidence=corr)


def _score_segment(hist, bass_pc):
    """Best (root, quality, score, matched_ratio) for one segment."""
    total = sum(hist)
    if total <= 0:
        return None
    best = None
    for root in range(12):
        for quality, (intervals, _suffix) in CHORD_TEMPLATES.items():
            tones = {(root + i) % 12 for i in intervals}
            matched = sum(hist[pc] for pc in tones)
            extra = total - matched
            score = matched - 0.6 * extra
            if bass_pc is not None and bass_pc == root:
                score += 0.30 * total
            score -= 0.02 * len(intervals) * total / 4.0
            if best is None or score > best[2]:
                best = (root, quality, score, matched / total)
    return best


def analyze_segments(notes, sec_per_beat: float, beats_per_bar: int = 4,
                     segment_beats: float = None) -> list:
    """Chord progression per segment.

    ``notes`` is an iterable of (start_sec, length_sec, pitch) merged
    from the harmonic tracks (drums excluded by the caller).
    Segments are ``segment_beats`` long (default: one full bar).
    Silent segments carry the previous chord (``carried=True``), or
    N.C. before the first sounded segment.
    """
    if segment_beats is None:
        segment_beats = float(beats_per_bar)
    seg_sec = segment_beats * sec_per_beat
    by_segment = {}
    last_end = 0.0
    for start, length, pitch in notes:
        if length <= 0:
            length = 0.05
        last_end = max(last_end, start + length)
        first = int(start // seg_sec)
        last = int((start + length - 1e-9) // seg_sec)
        for seg in range(first, last + 1):
            seg_start = seg * seg_sec
            overlap = min(start + length, seg_start + seg_sec) - \
                max(start, seg_start)
            if overlap <= 0:
                continue
            by_segment.setdefault(seg, []).append(
                (start, overlap, pitch))
    import math
    n_segments = int(math.ceil(last_end / seg_sec - 1e-9)) \
        if last_end > 0 else 0
    result = []
    previous = None
    for seg in range(n_segments):
        seg_notes = by_segment.get(seg, [])
        entry = SegmentChord(
            index=seg,
            bar=int(seg * segment_beats // beats_per_bar) + 1,
            beat_in_bar=(seg * segment_beats) % beats_per_bar,
            start_sec=seg * seg_sec,
            length_sec=seg_sec,
        )
        if seg_notes:
            hist = _pc_histogram(seg_notes)
            bass_pc = min(seg_notes, key=lambda n: n[2])[2] % 12
            scored = _score_segment(hist, bass_pc)
            if scored is not None:
                root, quality, _score, ratio = scored
                entry.root = root
                entry.quality = quality
                entry.bass_pc = bass_pc
                entry.confidence = round(ratio, 3)
                previous = entry
        elif previous is not None:
            entry.root = previous.root
            entry.quality = previous.quality
            entry.bass_pc = previous.bass_pc
            entry.carried = True
        result.append(entry)
    return result


def non_chord_tones(notes, segments, sec_per_beat: float,
                    key: KeyEstimate = None) -> list:
    """Notes whose pitch class is outside the segment's chord.

    Returns dicts {start, pitch, note_name, bar, chord, kind,
    nearest_chord_pitch}. kind is "scale" when the pitch class is in
    the key's scale (a passing tone, usually fine) and "out" when it
    is outside both chord and scale.
    """
    if not segments:
        return []
    seg_sec = segments[0].length_sec
    scale = set(key.scale_pcs()) if key else set()
    findings = []
    for start, _length, pitch in notes:
        seg_idx = int(start // seg_sec)
        if seg_idx >= len(segments):
            continue
        seg = segments[seg_idx]
        if seg.root is None:
            continue
        tones = set(chord_tones(seg.root, seg.quality))
        pc = pitch % 12
        if pc in tones:
            continue
        nearest = min(
            (pitch + d for d in range(-6, 7)
             if (pitch + d) % 12 in tones and 0 <= pitch + d <= 127),
            key=lambda p: abs(p - pitch), default=None)
        findings.append({
            "start": start,
            "pitch": pitch,
            "note_name": NOTE_NAMES[pc] + str(pitch // 12 - 1),
            "bar": seg.bar,
            "chord": seg.name,
            "kind": "scale" if pc in scale else "out",
            "nearest_chord_pitch": nearest,
        })
    return findings


# ----------------------------------------------------------------------
# Generation: guide chords and patterns from a progression.
# ----------------------------------------------------------------------

def guide_notes(segments, base_octave: int = 4, velocity: float = 0.8):
    """Block-chord guide notes: one chord per segment, root position
    with the root doubled at the bottom (root-12, root, third, fifth…).
    Returns note dicts for songfile.editing operations."""
    out = []
    base = (base_octave + 1) * 12
    for seg in segments:
        if seg.root is None:
            continue
        intervals = CHORD_TEMPLATES[seg.quality][0]
        pitches = [base + seg.root - 12]
        pitches += [base + seg.root + i for i in intervals]
        for p in pitches:
            out.append({"start": seg.start_sec, "pitch": p,
                        "length": seg.length_sec, "velocity": velocity})
    return out


def pattern_notes(segments, style: str, sec_per_beat: float,
                  beats_per_bar: int = 4, base_octave: int = 2,
                  velocity: float = 0.85):
    """Performance patterns from a progression.

    style "bass": root on every beat, fifth/octave approach on the
    last beat. style "arpeggio": chord tones cycling in 8th notes.
    style "strum": the full chord on every beat (short lengths).
    Returns note dicts for songfile.editing operations.
    """
    out = []
    base = (base_octave + 1) * 12
    seg_beats = segments[0].length_sec / sec_per_beat if segments else 0
    n_beats = int(round(seg_beats))
    for seg in segments:
        if seg.root is None:
            continue
        intervals = CHORD_TEMPLATES[seg.quality][0]
        root_pitch = base + seg.root
        if style == "bass":
            for b in range(n_beats):
                p = root_pitch
                if b == n_beats - 1 and n_beats > 1:
                    p = root_pitch + 7  # fifth as approach
                out.append({"start": seg.start_sec + b * sec_per_beat,
                            "pitch": p, "length": sec_per_beat * 0.9,
                            "velocity": velocity})
        elif style == "arpeggio":
            tones = [root_pitch + i for i in intervals]
            tones.append(root_pitch + 12)
            steps = n_beats * 2
            for s in range(steps):
                p = tones[s % len(tones)]
                out.append({"start": seg.start_sec + s * sec_per_beat / 2,
                            "pitch": p, "length": sec_per_beat / 2 * 0.9,
                            "velocity": velocity})
        elif style == "strum":
            tones = [root_pitch + i for i in intervals]
            for b in range(n_beats):
                for p in tones:
                    out.append({"start": seg.start_sec + b * sec_per_beat,
                                "pitch": p, "length": sec_per_beat * 0.45,
                                "velocity": velocity})
        else:
            raise ValueError(f"unknown pattern style: {style!r}")
    return out


def transpose_pitch(pitch: int, semitones: int) -> int:
    new = pitch + semitones
    if not 0 <= new <= 127:
        raise ValueError(f"transposed pitch out of range: {pitch} "
                         f"{semitones:+d} -> {new}")
    return new


# ----------------------------------------------------------------------
# Substitution / borrowing suggestions (A8).
# ----------------------------------------------------------------------

@dataclass
class Suggestion:
    segment_index: int
    bar: int
    kind: str            # "borrowed" | "tritone" | "secondary"
    from_name: str
    to_root: int
    to_quality: str
    reason: str

    @property
    def to_name(self) -> str:
        return chord_name(self.to_root, self.to_quality)


def suggest_substitutions(segments, key: KeyEstimate) -> list:
    """Data-only proposals; nothing is applied here.

    - tritone: any dominant-7 segment can be replaced by the 7 chord
      a tritone away (same function, smoother bass motion).
    - borrowed (major key): a I or IV segment can borrow from the
      parallel minor (iv, flat-VI, flat-VII) for a darker colour.
    - secondary: a segment repeating the previous chord, right before
      a diatonic target, can become V/<target> to pull forward.
    """
    out = []
    scale = set(key.scale_pcs()) if key else set()
    for i, seg in enumerate(segments):
        if seg.root is None or seg.carried:
            continue
        if seg.quality == "7":
            out.append(Suggestion(
                segment_index=i, bar=seg.bar, kind="tritone",
                from_name=seg.name, to_root=(seg.root + 6) % 12,
                to_quality="7",
                reason="tritone substitution of the dominant"))
        if key and key.mode == "major":
            degree = (seg.root - key.root) % 12
            if degree == 0:  # I -> borrowed flat-VI / flat-VII colour
                out.append(Suggestion(
                    segment_index=i, bar=seg.bar, kind="borrowed",
                    from_name=seg.name, to_root=(key.root + 8) % 12,
                    to_quality="maj",
                    reason="borrowed flat-VI from the parallel minor"))
            elif degree == 5:  # IV -> iv
                out.append(Suggestion(
                    segment_index=i, bar=seg.bar, kind="borrowed",
                    from_name=seg.name, to_root=seg.root,
                    to_quality="min",
                    reason="borrowed iv from the parallel minor"))
        if 0 < i and i + 1 < len(segments):
            prev, nxt = segments[i - 1], segments[i + 1]
            if (prev.root == seg.root and prev.quality == seg.quality
                    and nxt.root is not None
                    and nxt.root != seg.root
                    and nxt.root in scale):
                out.append(Suggestion(
                    segment_index=i, bar=seg.bar, kind="secondary",
                    from_name=seg.name,
                    to_root=(nxt.root + 7) % 12, to_quality="7",
                    reason=f"secondary dominant V/{NOTE_NAMES[nxt.root]} "
                           f"pulling into bar {nxt.bar}"))
    return out


def apply_substitution(segments, suggestion: Suggestion) -> list:
    """A new segment list with one segment's chord replaced."""
    out = []
    for seg in segments:
        if seg.index == suggestion.segment_index:
            seg = SegmentChord(
                index=seg.index, bar=seg.bar,
                beat_in_bar=seg.beat_in_bar, start_sec=seg.start_sec,
                length_sec=seg.length_sec, root=suggestion.to_root,
                quality=suggestion.to_quality, bass_pc=suggestion.to_root,
                confidence=seg.confidence)
        out.append(seg)
    return out


# -- ChordTrack encoding (T-201 A5) --------------------------------------
#
# Decoded from a real DAW-written sample (a song whose chord track was
# built by Studio One's own detection) and verified against the DAW's
# on-screen chord names at 14 points:
#
# * ChordEvent ``start`` / ``length`` are in BEATS (timeFormat="2"),
#   not seconds.
# * ``root`` is a circle-of-fifths index: pitch class = (7 * root) % 12,
#   and the spelling follows the fifths position (-2 = Bb, -1 = F,
#   0 = C, 1 = G, 6 = F#, 7 = C# ...). The KeySignatureMap root uses
#   the same encoding (1 = G major / E minor, one sharp).
# * ``intervals`` holds 12 slots relative to the root: "FF" marks a
#   chord tone, "0" an absent one. An added 6th is stored as the value
#   "6" in slot 9 on top of a plain major triad (displayed as "C#6").
# * ``type`` is the chord family: 0 = major family (the exact quality
#   comes from the intervals: triad / 7 / maj7 / 6), 1 = minor family,
#   4 = sus2, 5 = sus4.

_FIFTHS_NAMES = {
    -7: "Cb", -6: "Gb", -5: "Db", -4: "Ab", -3: "Eb", -2: "Bb",
    -1: "F", 0: "C", 1: "G", 2: "D", 3: "A", 4: "E", 5: "B",
    6: "F#", 7: "C#", 8: "G#", 9: "D#", 10: "A#", 11: "E#", 12: "B#",
}


def pc_of_fifths(fifths: int) -> int:
    return (7 * fifths) % 12


def fifths_name(fifths: int) -> str:
    if fifths in _FIFTHS_NAMES:
        return _FIFTHS_NAMES[fifths]
    return NOTE_NAMES[pc_of_fifths(fifths)]


def fifths_of_pc(pc: int, key_fifths: int = 0) -> int:
    """The fifths index for a pitch class, spelled closest to the
    song's own key (key_fifths = the KeySignatureMap root)."""
    base = (7 * (pc % 12)) % 12  # in 0..11
    candidates = (base, base - 12)
    return min(candidates, key=lambda f: (abs(f - key_fifths), f < 0))


# interval set (relative semitones) -> display suffix, for decoding
_INTERVAL_SUFFIXES = {
    frozenset((0, 4, 7)): "",
    frozenset((0, 4, 7, 10)): "7",
    frozenset((0, 4, 7, 11)): "maj7",
    frozenset((0, 3, 7)): "m",
    frozenset((0, 3, 7, 10)): "m7",
    frozenset((0, 3, 7, 11)): "mMaj7",
    frozenset((0, 2, 7)): "sus2",
    frozenset((0, 5, 7)): "sus4",
    frozenset((0, 4, 7, 9)): "6",
    frozenset((0, 3, 7, 9)): "m6",
    frozenset((0, 3, 6)): "dim",
    frozenset((0, 3, 6, 9)): "dim7",
    frozenset((0, 3, 6, 10)): "m7b5",
    frozenset((0, 4, 8)): "aug",
    frozenset((0, 7)): "5",
    frozenset((0, 2, 4, 7)): "add9",
    frozenset((0, 2, 4, 7, 10)): "9",
    frozenset((0, 2, 3, 7, 10)): "m9",
}


def decode_chord_name(root_fifths: int, tones, extra: dict) -> str:
    """Display name for one ChordEvent, DAW style (e.g. "Bbm7").

    ``tones`` is the set of relative semitones marked FF; ``extra``
    maps slot -> raw value for non-FF markers (the add-6 case).
    """
    name = fifths_name(root_fifths)
    tones = frozenset(tones)
    if tones == frozenset((0, 4, 7)) and extra.get(9) == "6":
        return name + "6"
    suffix = _INTERVAL_SUFFIXES.get(tones)
    if suffix is None:
        suffix = "(" + ",".join(str(t) for t in sorted(tones)) + ")"
    return name + suffix


def encode_chord_event(root_pc: int, quality: str, key_fifths: int = 0):
    """(root_fifths, intervals_string, type) for one chord.

    Mirrors the DAW's own storage choices seen in the sample: a "6"
    chord is a major triad plus the "6" marker in slot 9; dominant 7
    is stored in the major family (type 0).
    """
    intervals, _suffix = CHORD_TEMPLATES[quality]
    tones = set(intervals)
    slots = ["0"] * 12
    if quality == "6":
        for t in (0, 4, 7):
            slots[t] = "FF"
        slots[9] = "6"
    else:
        for t in tones:
            slots[t] = "FF"
    if quality in ("sus2",):
        ctype = 4
    elif quality in ("sus4",):
        ctype = 5
    elif 3 in tones and 4 not in tones:
        ctype = 1  # minor family
    else:
        ctype = 0  # major family
    return (fifths_of_pc(root_pc, key_fifths), " ".join(slots), ctype)


def fifths_of_name(root: str) -> int:
    """Return the circle-of-fifths index for a ChordTrack root spelling."""
    for fifths, name in _FIFTHS_NAMES.items():
        if name == root:
            return fifths
    raise ValueError("unrecognised chord root or name")


def encode_named_chord(root: str, name: str):
    """Encode a decoded ChordTrack root spelling and display name."""
    fifths = fifths_of_name(root)
    if not name.startswith(root):
        raise ValueError("unrecognised chord root or name")
    suffix = name[len(root):]
    if suffix == "6":
        return encode_chord_event(pc_of_fifths(fifths), "6", fifths)[:2]
    tones = next((tones for tones, known in _INTERVAL_SUFFIXES.items()
                  if known == suffix), None)
    if tones is None and suffix.startswith("(") and suffix.endswith(")"):
        raw = suffix[1:-1]
        tones = {int(tone) for tone in raw.split(",")} if raw else set()
    if tones is None or any(tone not in range(12) for tone in tones):
        raise ValueError("unrecognised chord intervals")
    return fifths, " ".join("FF" if i in tones else "0" for i in range(12))
