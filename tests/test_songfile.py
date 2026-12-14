# -*- coding: utf-8 -*-
"""Tests for the songfile reading library (T-074).

Unit tests build synthetic .musicx / .song data straight from the format
specification (T-068 Stage A) so they do not depend on the library's own
writer (there is none in the read stage).

Integration test (real .song copy) runs only when the environment
variable SONGFILE_TEST_SONG points at a copy of a real .song file.
The original .song must never be used; pass a copy.
"""
import os
import struct
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from songfile import SongFile, parse_musicx, verify_same_content  # noqa: E402


# --- synthetic data builders (from the format spec, not from the library) ---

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


def _note(start, pitch, note_id, length, velocity):
    return (b"{" + _member("start", _vdouble(start))
            + _member("pitch", _vint(pitch))
            + _member("noteId", _vint(note_id))
            + _member("length", _vdouble(length))
            + _member("velocity", _vdouble(velocity)) + b"}")


def _musicx(notes):
    return (b"{" + _member("timeFormat", _vint(2))
            + _member("events", b"[" + b"".join(notes) + b"]")
            + _member("envelopes", b"[]") + b"}")


SONG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Song xmlns:x="urn:presonus:x">
  <MediaTrack mediaType="Music" trackNumber="1" trackID="{A}" timeFormat="2" name="Synth A">
    <List x:id="Events">
      <MusicPart length="320.0" name="Synth A"/>
    </List>
  </MediaTrack>
  <MediaTrack mediaType="Audio" trackNumber="2" trackID="{B}" timeFormat="2" mute="1" name="Audio B">
  </MediaTrack>
</Song>
"""

AUDIOMIXER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<AudioMixer>
  <AudioSynthChannel gain="1" pan="0.5" name="Channel01" label="Synth A" mute="0"/>
  <AudioTrackChannel gain="0.5" pan="0.25" name="Channel02" label="Audio B" mute="1"/>
</AudioMixer>
"""


def _make_song(tmp_path):
    path = os.path.join(tmp_path, "test.song")
    musicx = _musicx([
        _note(0.0, 36, 1, 0.25, 1.0),
        _note(0.5, 42, 200, 0.25, 0.8),     # noteId 200 -> 'U' encoding
        _note(1.0, 50, 300, 0.5, 0.9),      # noteId 300 -> 'I' encoding
    ])
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr("Devices/audiomixer.xml", AUDIOMIXER_XML)
        z.writestr("Performances/Synth A/Synth A(0).musicx", musicx)
    return path


# --- unit tests -------------------------------------------------------


# --- unit tests -------------------------------------------------------

def _note_no_id(start, pitch, length, velocity):
    return (b"{" + _member("start", _vdouble(start))
            + _member("pitch", _vint(pitch))
            + _member("length", _vdouble(length))
            + _member("velocity", _vdouble(velocity)) + b"}")


def test_parse_musicx_without_note_id():
    # Studio One 4-era performances carry no noteId member; the notes
    # must still parse (numbered sequentially), not fall to other_events.
    perf = parse_musicx(_musicx([
        _note_no_id(0.0, 36, 0.25, 1.0),
        _note_no_id(0.5, 42, 0.25, 0.8),
    ]))
    assert [n.pitch for n in perf.notes] == [36, 42]
    assert [n.note_id for n in perf.notes] == [1, 2]
    assert perf.other_events == []


def test_is_drum_folder():
    from songfile.song import _is_drum_folder
    for name in ("5 KICK", "5 Snare 1", "5 hat", "Tom-Low", "Hihat",
                 "Crash 2", "Ride", "Tam 1", "6 Drums", "ドラム"):
        assert _is_drum_folder(name), name
    for name in ("Guitar.Close", "Org", "Custom Synth", "8 Bass A",
                 "Piano", "Str Stack", "アタッチメント"):
        assert not _is_drum_folder(name), name

def test_parse_musicx_int_encodings():
    perf = parse_musicx(_musicx([
        _note(0.0, 36, 1, 0.25, 1.0),
        _note(0.5, 42, 200, 0.25, 0.8),
        _note(1.0, 50, 300, 0.5, 0.9),
    ]))
    assert perf.time_format == 2
    assert [n.note_id for n in perf.notes] == [1, 200, 300]
    assert [n.pitch for n in perf.notes] == [36, 42, 50]
    assert perf.notes[2].start == 1.0
    assert perf.notes[0].velocity == 1.0
    assert perf.other_events == []


def test_tracks_and_parts(tmp_path):
    with SongFile(_make_song(str(tmp_path))) as song:
        tracks = song.tracks()
        assert [(t.name, t.media_type) for t in tracks] == [
            ("Synth A", "Music"), ("Audio B", "Audio")]
        assert tracks[0].parts == ["Synth A"]
        assert tracks[1].muted is True
        assert [t.name for t in song.music_tracks()] == ["Synth A"]


def test_note_counts(tmp_path):
    with SongFile(_make_song(str(tmp_path))) as song:
        counts = song.note_counts()
        assert list(counts.values()) == [3]


def test_channels(tmp_path):
    with SongFile(_make_song(str(tmp_path))) as song:
        channels = song.channels()
        assert len(channels) == 2
        assert channels[0].gain == 1.0 and channels[0].pan == 0.5
        # Stored pan is inverted in the file (see songfile.mixer):
        # the fixture's stored 0.25 reads back as intuitive 0.75.
        assert channels[1].gain == 0.5 and channels[1].pan == 0.75
        assert channels[1].muted is True


def test_resave_copy_integrity(tmp_path):
    src = _make_song(str(tmp_path))
    dest = os.path.join(str(tmp_path), "copy.song")
    with SongFile(src) as song:
        song.resave_copy(dest)
    assert verify_same_content(src, dest)
    with SongFile(dest) as song:
        assert list(song.note_counts().values()) == [3]


def test_resave_refuses_source_and_existing(tmp_path):
    src = _make_song(str(tmp_path))
    with SongFile(src) as song:
        for bad in (src,):
            try:
                song.resave_copy(bad)
            except (ValueError, FileExistsError):
                pass
            else:
                raise AssertionError("resave_copy must refuse the source path")


# --- integration test against a real .song copy ------------------------

EXPECTED_COUNTS = {0: 1194, 1: 644, 2: 644, 3: 96, 4: 201, 5: 648, 6: 648}


def test_real_song_copy():
    path = os.environ.get("SONGFILE_TEST_SONG")
    if not path:
        import pytest
        pytest.skip("SONGFILE_TEST_SONG not set")
    with SongFile(path) as song:
        assert len(song.entries()) == 83
        tracks = song.tracks()
        assert len(tracks) == 27
        t063 = [t for t in tracks if t.name and t.name.startswith("T063_")]
        assert len(t063) == 7
        counts = {}
        for name, count in song.note_counts().items():
            idx = int(name.rsplit("(", 1)[1].split(")")[0])
            counts[idx] = count
        assert counts == EXPECTED_COUNTS
        channels = song.channels()
        assert channels, "expected mixer channels"
    # resave integrity on the real copy
    dest = path + ".resaved.song"
    assert not os.path.exists(dest)
    with SongFile(path) as song:
        song.resave_copy(dest)
    try:
        assert verify_same_content(path, dest)
    finally:
        os.remove(dest)


# --- Stage B additions: strings, serializer round-trip, CC envelopes ---

import pytest  # noqa: E402

from songfile import xformat  # noqa: E402
from songfile.musicx import (  # noqa: E402
    EnvelopePoint,
    build_controller_envelope,
    parse_musicx,
)


def test_string_value_round_trip():
    doc = {"identity": "Control/1", "title": "Modulation"}
    assert xformat.parse(xformat.dump(doc)) == doc


def test_dump_int_tag_boundaries():
    for value, tag in [(127, b"i"), (128, b"U"), (255, b"U"), (256, b"I")]:
        assert xformat.dump(value)[:1] == tag
        assert xformat.parse(xformat.dump(value)) == value


def test_fixture_musicx_round_trip_byte_exact():
    import glob
    fixtures = sorted(glob.glob(os.path.join(
        os.path.dirname(__file__), "..", "..", "..", "..",
        "fixture", "*.musicx")))
    if not fixtures:
        # fixture directory layout differs; fall back to the zip bundle
        import zipfile
        bundle = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                              "..", "fixture", "fixture.zip")
        if os.path.exists(bundle):
            with zipfile.ZipFile(bundle) as z:
                blobs = [z.read(n) for n in z.namelist() if n.endswith(".musicx")]
        elif path := os.environ.get("SONGFILE_TEST_SONG"):
            with SongFile(path) as song:
                blobs = [song.read(n) for n in song.performance_names()]
        else:
            pytest.skip("no fixture musicx available")
    else:
        blobs = [open(p, "rb").read() for p in fixtures]
    assert blobs
    for blob in blobs:
        assert xformat.dump(xformat.parse(blob)) == blob


def test_controller_envelope_build_and_parse():
    env = build_controller_envelope(1, "Modulation", [
        EnvelopePoint(value=110 / 127),
        EnvelopePoint(value=110 / 127, start=17.0),
        EnvelopePoint(value=110 / 127, start=17.0),
    ])
    doc = {"timeFormat": 2, "events": [], "envelopes": [env]}
    perf = parse_musicx(xformat.dump(doc))
    assert len(perf.controller_envelopes) == 1
    got = perf.controller_envelopes[0]
    assert got.identity == "Control/1"
    assert got.title == "Modulation"
    assert len(got.points) == 3
    assert got.points[0].start is None
    assert got.points[1].start == 17.0


def test_resave_with_replacements(tmp_path):
    src = tmp_path / "a.song"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr("Devices/audiomixer.xml", AUDIOMIXER_XML)
    dest = str(tmp_path / "b.song")
    with SongFile(str(src)) as song:
        song.resave_with_replacements(dest, {"Song/song.xml": b"<Song/>"})
    with zipfile.ZipFile(dest) as z:
        assert z.read("Song/song.xml") == b"<Song/>"
        assert z.read("Devices/audiomixer.xml") == AUDIOMIXER_XML.encode()
    with SongFile(str(src)) as song:
        with pytest.raises(KeyError):
            song.resave_with_replacements(str(tmp_path / "c.song"),
                                          {"nope": b"x"})
