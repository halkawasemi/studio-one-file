# -*- coding: utf-8 -*-
"""Song-level tests for the T-201 A-series (chord analysis & friends).

Synthetic .song built from the format spec, like test_songfile.py:
120 BPM (0.5 s/beat), 4/4, a C-F-G-C synth performance, a drum
performance that must be excluded from the harmony, and an empty
guide performance as the write target.
"""
import os
import struct
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from songfile import SongFile, mcp_tools, parse_musicx  # noqa: E402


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


def _musicx(notes):
    return (b"{" + _member("timeFormat", _vint(2))
            + _member("events", b"[" + b"".join(notes) + b"]")
            + _member("envelopes", b"[]") + b"}")


SONG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Song xmlns:x="urn:presonus:x">
  <TempoMap x:id="tempoMap">
    <TempoMapSegment curveType="0" start="0" end="1.8e+200" tempo="0.5"/>
  </TempoMap>
  <TimeSignatureMap x:id="timeSignatureMap">
    <TimeSignatureMapSegment start="0" numerator="4" denominator="4" type="0"/>
  </TimeSignatureMap>
  <ChordTrack version="1" timeFormat="2" followEnabled="1">
    <Attributes x:id="attributes" hidden="1"/>
    <UID x:id="channelID" uid="{11111111-2222-3333-4444-555555555555}"/>
  </ChordTrack>
  <MediaTrack mediaType="Music" trackNumber="1" trackID="{A}" timeFormat="2" name="Synth A">
    <List x:id="Events">
      <MusicPart length="16.0" name="Synth A"/>
    </List>
  </MediaTrack>
  <MediaTrack mediaType="Music" trackNumber="2" trackID="{B}" timeFormat="2" name="ドラム">
    <List x:id="Events">
      <MusicPart length="16.0" name="ドラム"/>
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
DRUMS = "Performances/ドラム/ドラム(1).musicx"
GUIDE = "Performances/Guide/Guide(2).musicx"


def _progression_musicx():
    # .musicx times are beats: one chord per 4-beat bar
    notes = []
    nid = 1
    for bar, (root, iv) in enumerate([
            (0, (0, 4, 7)), (5, (0, 4, 7)), (7, (0, 4, 7)), (0, (0, 4, 7))]):
        for i in iv:
            notes.append(_note(bar * 4.0, 60 + root + i, nid, 4.0))
            nid += 1
        notes.append(_note(bar * 4.0, 36 + root, nid, 4.0))
        nid += 1
    # one out-of-chord F# in bar 1 for the snap test
    notes.append(_note(1.0, 66, nid, 0.5))
    return _musicx(notes)


def _make_song(tmp_path):
    path = os.path.join(tmp_path, "chords.song")
    drums = _musicx([_note(i * 0.5, 38 + (i % 3), i + 1, 0.1, 1.0)
                     for i in range(16)])
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr(SYNTH, _progression_musicx())
        z.writestr(DRUMS, drums)
        z.writestr(GUIDE, _musicx([]))
    return path


def test_tempo_and_signature(tmp_path):
    with SongFile(_make_song(tmp_path)) as song:
        assert song.sec_per_beat() == 0.5
        assert song.bpm() == 120.0
        assert song.time_signature() == (4, 4)


def test_chord_track_empty(tmp_path):
    with SongFile(_make_song(tmp_path)) as song:
        track = song.chord_track()
        assert track["attributes"]["followEnabled"] == "1"
        assert track["events"] == []


def test_chord_track_write_roundtrip(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "with-chords.song")
    result = mcp_tools.write_chord_track(src, dest)
    assert result["verified"]["only_intended_changed"] is True
    # C - F - G - C, one 4-beat event each (a bar is 4 beats = 2 s at 120 BPM)
    assert [e["name"] for e in result["events"]] == ["C", "F", "G", "C"]
    with SongFile(dest) as song:
        track = song.chord_track()
        assert [e["name"] for e in track["events"]] == ["C", "F", "G", "C"]
        assert track["events"][0]["start_beats"] == 0.0
        assert track["events"][1]["start_beats"] == 4.0
        assert track["events"][0]["length_beats"] == 4.0
        # the UID child of ChordTrack survived the surgery
        assert "11111111" in song.read("Song/song.xml").decode("utf-8")


def test_chord_track_decodes_daw_sample(tmp_path):
    # a DAW-written event: root is a fifths index (-2 = Bb), times in
    # beats; Bbm7 at beat 380 in the verified real-world sample
    xml = SONG_XML.replace(
        '<UID x:id="channelID"',
        '<ChordEvent start="380.0" timeFormat="2" length="7.0">'
        '<Attributes x:id="chord" root="-2" '
        'intervals="FF 0 0 FF 0 0 0 FF 0 0 FF 0" type="1"/>'
        '</ChordEvent>\n    <UID x:id="channelID"')
    path = os.path.join(tmp_path, "daw.song")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Song/song.xml", xml)
        z.writestr(GUIDE, _musicx([]))
    with SongFile(path) as song:
        (ev,) = song.chord_track()["events"]
        assert ev["name"] == "Bbm7"
        assert ev["root"] == "Bb"
        assert ev["start_sec"] == 190.0
        assert ev["tones"] == [0, 3, 7, 10]


def test_chord_track_decodes_degree_format(tmp_path):
    # newer detected chord tracks store scale degrees per slot
    # ("1 0 0 3 ..." = root, minor 3rd, 5th) instead of FF markers
    xml = SONG_XML.replace(
        '<UID x:id="channelID"',
        '<ChordEvent start="0.0" timeFormat="2" length="4.0">'
        '<Attributes x:id="chord" root="-2" '
        'intervals="1 0 0 3 0 0 0 5 0 0 0 0" type="1"/>'
        '</ChordEvent>\n    '
        '<ChordEvent start="4.0" timeFormat="2" length="4.0">'
        '<Attributes x:id="chord" root="-2" '
        'intervals="1 0 2 0 0 0 0 5 0 0 0 0" type="4"/>'
        '</ChordEvent>\n    <UID x:id="channelID"')
    path = os.path.join(tmp_path, "degree.song")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Song/song.xml", xml)
        z.writestr(GUIDE, _musicx([]))
    with SongFile(path) as song:
        evs = song.chord_track()["events"]
        assert [e["name"] for e in evs] == ["Bbm", "Bbsus2"]
        assert evs[0]["tones"] == [0, 3, 7]
        assert evs[1]["tones"] == [0, 2, 7]


def test_chord_analysis_excludes_attachments(tmp_path):
    # attachment (Scratch Pad) performances are not the main timeline:
    # a loud F# attachment must not move the C major analysis at all
    base = mcp_tools.analyze_chords(_make_song(tmp_path))
    path = os.path.join(tmp_path, "with-attachment.song")
    attach = _musicx([_note(i * 0.25, 66, i + 1, 0.2, 1.0)
                      for i in range(64)])
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr(SYNTH, _progression_musicx())
        z.writestr("Performances/アタッチメント/アタッチメント(0).musicx",
                   attach)
    result = mcp_tools.analyze_chords(path)
    assert result["key"] == base["key"]
    assert result["note_count"] == base["note_count"]
    assert [s["chord"] for s in result["segments"]] == \
        [s["chord"] for s in base["segments"]]
    # ... and opting back in sees the attachment notes again
    with SongFile(path) as song:
        assert len(song.harmonic_notes(exclude_attachments=False)) > \
            len(song.harmonic_notes())


def test_chord_analysis_excludes_drums(tmp_path):
    result = mcp_tools.analyze_chords(_make_song(tmp_path))
    assert result["key"]["name"] == "C major"
    assert [s["chord"] for s in result["segments"]] == \
        ["C", "F", "G", "C"]


def test_check_chords_skips_drums_by_default(tmp_path):
    result = mcp_tools.check_chords(_make_song(tmp_path))
    perfs = {f["performance"] for f in result["findings"]}
    assert DRUMS not in perfs
    # the planted F# in the synth performance is reported as "out"
    assert any(f["pitch"] == 66 and f["kind"] == "out"
               for f in result["findings"])
    # an explicit performance argument checks even the drums
    drum_result = mcp_tools.check_chords(_make_song(tmp_path), DRUMS)
    assert drum_result["total"] > 0


def test_write_chord_guide(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "guided.song")
    result = mcp_tools.write_chord_guide(src, dest, GUIDE, style="guide")
    assert result["notes_added"] == 16  # 4 bars x (root-12 + triad)
    assert result["verified"]["only_intended_changed"]
    with SongFile(dest) as song:
        perf = parse_musicx(song.read(GUIDE))
        assert len(perf.notes) == 16


def test_transpose_song(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "up.song")
    result = mcp_tools.transpose_song(src, dest, 2, performance=SYNTH)
    assert result["transposed"] == {SYNTH: 17}
    with SongFile(dest) as song:
        perf = parse_musicx(song.read(SYNTH))
        assert min(n.pitch for n in perf.notes) == 38


def test_snap_chords(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "snapped.song")
    result = mcp_tools.snap_chords(src, dest, SYNTH)
    assert result["count"] == 1
    assert result["snapped"][0]["pitch"] == 66
    assert result["snapped"][0]["new_pitch"] == 67
    assert result["verified"]["only_intended_changed"]
