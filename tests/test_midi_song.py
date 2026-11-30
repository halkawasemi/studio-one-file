# -*- coding: utf-8 -*-
"""Song-level tests for the B-series MIDI editing tools.

Same synthetic .song fixture style as test_chords_song.py: 120 BPM,
a synth performance with a few notes, a second performance as a
transfer target, and an empty guide performance.
"""
import os
import struct
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from songfile import SongFile, parse_musicx  # noqa: E402
from songfile import smf as smf_mod  # noqa: E402


def _member(key, value_bytes):
    return b"i" + bytes([len(key)]) + key.encode() + value_bytes


def _vint(v):
    if -128 <= v <= 127:
        return b"i" + struct.pack(">b", v)
    if 0 <= v <= 255:
        return b"U" + struct.pack(">B", v)
    return b"I" + struct.pack(">h", v)


def _vdouble(v):
    return b"D" + struct.pack(">d", v)


def _note(start, pitch, note_id, length, velocity=0.9):
    return (b"{" + _member("start", _vdouble(start))
            + _member("pitch", _vint(pitch))
            + _member("noteId", _vint(note_id))
            + _member("length", _vdouble(length))
            + _member("velocity", _vdouble(velocity)) + b"}")


def _musicx(notes, envelopes=b"[]"):
    return (b"{" + _member("timeFormat", _vint(2))
            + _member("events", b"[" + b"".join(notes) + b"]")
            + _member("envelopes", envelopes) + b"}")


SONG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Song xmlns:x="urn:presonus:x">
  <TempoMap x:id="tempoMap">
    <TempoMapSegment curveType="0" start="0" end="1.8e+200" tempo="0.5"/>
  </TempoMap>
  <TimeSignatureMap x:id="timeSignatureMap">
    <TimeSignatureMapSegment start="0" numerator="4" denominator="4" type="0"/>
  </TimeSignatureMap>
  <MediaTrack mediaType="Music" trackNumber="1" trackID="{A}" timeFormat="2" name="Synth A">
    <List x:id="Events">
      <MusicPart length="16.0" name="Synth A"/>
    </List>
  </MediaTrack>
  <MediaTrack mediaType="Music" trackNumber="2" trackID="{B}" timeFormat="2" name="Synth B">
    <List x:id="Events">
      <MusicPart length="16.0" name="Synth B"/>
    </List>
  </MediaTrack>
  <MediaTrack mediaType="Music" trackNumber="3" trackID="{C}" timeFormat="2" name="Guide">
    <List x:id="Events">
      <MusicPart length="16.0" name="Guide"/>
    </List>
  </MediaTrack>
</Song>
"""

SYNTH = "Performances/Synth A/Synth A(0).musicx"
SYNTH_B = "Performances/Synth B/Synth B(1).musicx"
GUIDE = "Performances/Guide/Guide(2).musicx"


def _make_song(tmp_path):
    path = os.path.join(tmp_path, "midi.song")
    synth = _musicx([
        _note(0.13, 60, 1, 0.9, 0.5),
        _note(1.02, 64, 2, 0.9, 0.6),
        _note(2.07, 67, 3, 0.9, 0.7),
        _note(3.0, 36, 4, 0.4, 0.9),   # drum-ish kick pitch
        _note(3.5, 42, 5, 0.2, 0.9),   # closed hat pitch
    ])
    synth_b = _musicx([
        _note(0.0, 48, 1, 1.0, 0.8),
        _note(1.0, 50, 2, 1.0, 0.8),
        _note(2.0, 52, 3, 1.0, 0.8),
    ])
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr(SYNTH, synth)
        z.writestr(SYNTH_B, synth_b)
        z.writestr(GUIDE, _musicx([]))
    return path


def _notes(song, name):
    perf = parse_musicx(song.read(name))
    return [(n.start, n.pitch, n.length, n.velocity) for n in perf.notes]


# ---------------------------------------------------------------- B1

def test_quantize_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "q.song")
    with SongFile(src) as song:
        out = song.quantize_copy(dest, SYNTH, 0.25)
    assert out["notes_before"] == 5 and out["notes_after"] == 5
    with SongFile(dest) as song:
        starts = [s for s, *_ in _notes(song, SYNTH)]
    assert starts == [0.25, 1.0, 2.0, 3.0, 3.5]


# ---------------------------------------------------------------- B4

def test_expand_loop_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "loop.song")
    with SongFile(src) as song:
        song.quantize_copy(dest, SYNTH, 0.25)
    dest2 = os.path.join(tmp_path, "loop2.song")
    with SongFile(dest) as song:
        out = song.expand_loop_copy(dest2, SYNTH, 0.0, 4.0, 1)
    assert out["notes_after"] == 10
    with SongFile(dest2) as song:
        starts = sorted(s for s, *_ in _notes(song, SYNTH))
    assert starts == [0.25, 1.0, 2.0, 3.0, 3.5,
                      4.25, 5.0, 6.0, 7.0, 7.5]


# ---------------------------------------------------------------- B5

def test_transfer_rhythm_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "tr.song")
    with SongFile(src) as song:
        out = song.transfer_copy(dest, SYNTH, SYNTH_B, "rhythm")
    assert out["paired"] == 3
    with SongFile(dest) as song:
        got = _notes(song, SYNTH_B)
    # rhythm transfers as a relative pattern, anchored at the
    # target's own first note (0.0): source gaps are 0.89 and 1.94
    assert [g[0] for g in got] == [0.0, 0.89, 1.94]
    assert [g[1] for g in got] == [48, 50, 52]


# ---------------------------------------------------------------- B9

def test_drum_remap_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "dr.song")
    with SongFile(src) as song:
        out = song.drum_remap_copy(dest, SYNTH, {36: 35})
    assert out["remapped"] == 1
    with SongFile(dest) as song:
        pitches = [p for _, p, *_ in _notes(song, SYNTH)]
    assert 35 in pitches and 36 not in pitches


# --------------------------------------------------------------- B10

def test_hat_openness_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "hat.song")
    # seed a hat line: 8 closed hats every half beat
    hats = _musicx([_note(i * 0.5, 42, i + 1, 0.2, 0.9) for i in range(8)])
    path = os.path.join(tmp_path, "hats.song")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr(SYNTH, hats)
        z.writestr(SYNTH_B, _musicx([]))
        z.writestr(GUIDE, _musicx([]))
    with SongFile(path) as song:
        out = song.hat_openness_copy(dest, SYNTH, 42, 46, 0.5, open_every=4)
    assert out["converted"] == 2
    with SongFile(dest) as song:
        opens = [s for s, p, *_ in _notes(song, SYNTH) if p == 46]
    assert opens == [1.5, 3.5]


# ------------------------------------------------------------ B7/B8

def test_cc_curve_and_envelopes(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "cc.song")
    with SongFile(src) as song:
        out = song.cc_curve_copy(dest, SYNTH, 1, "Modulation",
                                 0.0, 1.0, 0.0, 4.0, steps=4)
        assert out["points"] == 5
        envs = song.envelopes(SYNTH)
    assert envs == []
    with SongFile(dest) as song:
        envs = song.envelopes(SYNTH)
    assert len(envs) == 1
    assert envs[0]["identity"] == "Control/1"
    assert envs[0]["points"][0] == {"start": 0.0, "value": 0.0}
    assert envs[0]["points"][-1] == {"start": 4.0, "value": 1.0}


def test_set_envelope_by_identity(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "env.song")
    ident = "{56535433-4446-4262-6664-330000000000}/vst-p0"
    with SongFile(src) as song:
        song.set_envelope_copy(dest, SYNTH, ident, "Cutoff",
                               [{"value": 0.5, "start": None},
                                {"value": 0.9, "start": 2.0}])
    with SongFile(dest) as song:
        envs = song.envelopes(SYNTH)
    assert envs[0]["identity"] == ident
    assert envs[0]["points"][0] == {"start": None, "value": 0.5}


# ---------------------------------------------------------------- B11

def test_export_import_smf_round_trip(tmp_path):
    src = _make_song(tmp_path)
    mid = os.path.join(tmp_path, "out.mid")
    with SongFile(src) as song:
        out = song.export_smf(mid, [SYNTH])
    assert out["tracks"] == 1 and out["notes"] == 5
    parsed = smf_mod.read_smf(open(mid, "rb").read())
    assert parsed["bpm"] == 120.0
    dest = os.path.join(tmp_path, "imp.song")
    with SongFile(src) as song:
        info = song.import_smf_copy(dest, mid, {0: GUIDE})
    assert info["imported"][0]["notes"] == 5
    with SongFile(dest) as song:
        got = _notes(song, GUIDE)
    assert [g[1] for g in got] == [60, 64, 67, 36, 42]


# ---------------------------------------------------------------- B12

def test_paste_progression_block(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "paste.song")
    with SongFile(src) as song:
        out = song.paste_progression_copy(dest, GUIDE,
                                          ["Dm7", "G7", "Cmaj7", "Am7"])
    assert out["notes"] == 16
    with SongFile(dest) as song:
        got = _notes(song, GUIDE)
    # Dm7 block at beat 0: D F A C above base 48+2
    first = sorted(p for s, p, *_ in got if s == 0.0)
    assert first == [50, 53, 57, 60]
    assert max(s for s, *_ in got) == 12.0


def test_parse_chord_name():
    from songfile.chords import parse_chord_name

    assert parse_chord_name("Dm7") == (2, "m7", (0, 3, 7, 10))
    assert parse_chord_name("Bbmaj7")[0] == 10
    assert parse_chord_name("C") == (0, "maj", (0, 4, 7))
    assert parse_chord_name("nonsense") is None
