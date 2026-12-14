# -*- coding: utf-8 -*-
"""Tests for the C series: fader automation (C1/C2), ducking (C3),
mixer snapshots (C4), cross-song channel copy (C5) and mute/solo
settings (C6).

Synthetic .song data is built straight from the format facts measured
on real files: AutomationRegion elements in Song/song.xml point at
Envelopes/<track>/<name>.envelopex entries whose documents are
{events: [...]} (volume) or {bipolar: 1, events: [...]} (pan), times
in beats, the first event holding only a value.
"""
import os
import struct
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from songfile import SongFile  # noqa: E402
from songfile import mcp_tools, mixer  # noqa: E402


def _diff_entries(path_a, path_b):
    def crcs(p):
        with zipfile.ZipFile(p) as z:
            return {i.filename: i.CRC for i in z.infolist()}
    a, b = crcs(path_a), crcs(path_b)
    return sorted(n for n in set(a) | set(b) if a.get(n) != b.get(n))


def _member(key, value_bytes):
    return b"i" + bytes([len(key)]) + key.encode() + value_bytes


def _vint(v):
    return b"i" + struct.pack(">b", v)


def _vdouble(v):
    return b"D" + struct.pack(">d", v)


def _event(start, value):
    if start is None:
        return b"{" + _member("value", _vdouble(value)) + b"}"
    return (b"{" + _member("start", _vdouble(start))
            + _member("value", _vdouble(value)) + b"}")


def _envelopex(events, bipolar=False):
    doc = b"{"
    if bipolar:
        doc += _member("bipolar", _vint(1))
    doc += _member("events", b"[" + b"".join(events) + b"]")
    return doc + b"}"


def _note(start, pitch, note_id, length=0.25, velocity=1.0):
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
    <AutomationRegion title="Volume" identity="param:///AudioMixer/{11111111-1111-1111-1111-111111111111}/volume" metaIdentity="AudioTrackChannel/volume" userRenamed="0" color="FFFFD829" mute="0">
      <Url x:id="points" type="1" url="media:///Envelopes/Synth A/Volume.envelopex"/>
    </AutomationRegion>
    <AutomationRegion title="Pan" identity="param:///AudioMixer/{11111111-1111-1111-1111-111111111111}/panL_R" metaIdentity="AudioTrackChannel/pan" userRenamed="0" color="FFFFD829" mute="0">
      <Url x:id="points" type="1" url="media:///Envelopes/Synth A/Pan.envelopex"/>
    </AutomationRegion>
  </MediaTrack>
  <MediaTrack mediaType="Audio" trackNumber="2" trackID="{B}" timeFormat="2" name="Audio B">
    <AutomationRegion title="Volume" identity="param:///AudioMixer/{22222222-2222-2222-2222-222222222222}/volume" metaIdentity="AudioTrackChannel/volume" userRenamed="0" color="FFFFD829" mute="0">
      <Url x:id="points" type="1" url="media:///Envelopes/Audio B/Volume.envelopex"/>
    </AutomationRegion>
  </MediaTrack>
</Song>
"""

AUDIOMIXER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<AudioMixer>
  <AudioSynthChannel gain="1" pan="0.5" name="Channel01" label="Synth A" mute="0" solo="0"/>
  <AudioTrackChannel gain="0.5" pan="0.25" name="Channel02" label="Audio B" mute="1" solo="0"/>
</AudioMixer>
"""

VOL_ENTRY = "Envelopes/Synth A/Volume.envelopex"
PAN_ENTRY = "Envelopes/Synth A/Pan.envelopex"


def _make_song(tmp_path, name="test.song"):
    path = os.path.join(tmp_path, name)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr("Devices/audiomixer.xml", AUDIOMIXER_XML)
        z.writestr(VOL_ENTRY, _envelopex(
            [_event(None, 0.3162355422973633), _event(4.0, 0.2)]))
        z.writestr(PAN_ENTRY, _envelopex([_event(None, 0.5)],
                                         bipolar=True))
        z.writestr("Envelopes/Audio B/Volume.envelopex",
                   _envelopex([_event(None, 0.1)]))
        z.writestr("Performances/Synth A/Synth A(0).musicx", _musicx([
            _note(0.0, 36, 1), _note(4.0, 36, 2), _note(8.0, 38, 3)]))
    return path


# --- C1 / C2: automation read & write ---------------------------------

def test_automation_read(tmp_path):
    with SongFile(_make_song(tmp_path)) as song:
        auto = song.automation("Synth A", "volume")
        assert auto["entry"] == VOL_ENTRY
        assert auto["points"] == [
            {"start": None, "value": 0.3162355422973633},
            {"start": 4.0, "value": 0.2}]
        pan = song.automation("Synth A", "pan")
        assert pan["bipolar"] is True
        assert pan["points"] == [{"start": None, "value": 0.5}]


def test_automation_errors(tmp_path):
    import pytest
    with SongFile(_make_song(tmp_path)) as song:
        with pytest.raises(KeyError):
            song.automation("Nope", "volume")
        with pytest.raises(KeyError):
            song.automation("Audio B", "pan")  # no pan region


def test_set_automation_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "out.song")
    with SongFile(src) as song:
        result = song.set_automation_copy(dest, "Synth A", "volume", [
            {"value": 0.3}, {"start": 8.0, "value": 0.1},
            {"start": 4.0, "value": 0.2}])  # unsorted on purpose
    assert result["points_written"] == 3
    with SongFile(dest) as song:
        points = song.automation("Synth A", "volume")["points"]
        assert points == [{"start": None, "value": 0.3},
                          {"start": 4.0, "value": 0.2},
                          {"start": 8.0, "value": 0.1}]
        # the pan doc keeps its bipolar key and content
        assert song.automation("Synth A", "pan")["bipolar"] is True
    assert _diff_entries(src, dest) == [VOL_ENTRY]


def test_set_automation_point_at_zero_is_startless(tmp_path):
    # The DAW writes a point at beat 0 without a start member; the
    # writer matches that canonical form.
    from songfile import xformat
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "zero.song")
    with SongFile(src) as song:
        song.set_automation_copy(dest, "Synth A", "volume", [
            {"value": 0.5}, {"start": 0.0, "value": 0.5},
            {"start": 4.0, "value": 0.9}])
    with SongFile(dest) as song:
        doc = xformat.parse(song.read(VOL_ENTRY))
    events = doc["events"]
    assert "start" not in events[0] and "start" not in events[1]
    assert events[2]["start"] == 4.0


def test_fade_automation_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "fade.song")
    with SongFile(src) as song:
        song.fade_automation_copy(dest, "Synth A", "volume",
                                  0.3, 0.0, 16.0, 32.0, steps=4)
    with SongFile(dest) as song:
        points = song.automation("Synth A", "volume")["points"]
    values = [p["value"] for p in points]
    assert values[0] == 0.3 and values[-1] == 0.0
    assert values == sorted(values, reverse=True)
    assert points[-1]["start"] == 32.0


# --- C3: ducking --------------------------------------------------------

def test_ducking_copy(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "duck.song")
    with SongFile(src) as song:
        result = song.ducking_copy(dest, "Synth A", "Synth A",
                                   depth=0.1, attack=0.05, release=1.0,
                                   pitch=36)
    assert result["hits"] == 2  # the pitch-38 note is excluded
    assert abs(result["dip"] - (result["base"] - 0.1)) < 1e-12
    with SongFile(dest) as song:
        points = song.automation("Synth A", "volume")["points"]
    dips = [p for p in points if p["value"] == result["dip"]]
    # The DAW represents a beat-zero dip without a start member.
    assert [0.0 if p["start"] is None else p["start"] for p in dips] == [0.0, 4.0]
    recoveries = [p for p in points
                  if p["value"] == result["base"] and p["start"]]
    assert 1.0 in [p["start"] for p in recoveries]
    assert 5.0 in [p["start"] for p in recoveries]


# --- C6: mute / solo ----------------------------------------------------

def test_mixer_mute_solo(tmp_path):
    src = _make_song(tmp_path)
    dest = os.path.join(tmp_path, "ms.song")
    with SongFile(src) as song:
        results = song.mixer_copy(dest, [
            {"label": "Synth A", "mute": True, "solo": True},
            {"label": "Audio B", "mute": False}])
    by_label = {r["channel"]["label"]: r for r in results}
    assert by_label["Synth A"]["mute_after"] is True
    assert by_label["Synth A"]["solo_after"] is True
    assert by_label["Audio B"]["mute_before"] is True
    assert by_label["Audio B"]["mute_after"] is False
    with SongFile(dest) as song:
        chans = {c.label: c for c in song.channels()}
    assert chans["Synth A"].muted is True
    assert chans["Synth A"].solo is True
    assert chans["Audio B"].muted is False


def test_env_gain_conversion():
    assert abs(mixer.gain_from_env(mixer.env_from_gain(0.5)) - 0.5) < 1e-12
    assert abs(mixer.env_from_gain(1.0) - 0.3162355422973633) < 1e-15
    assert abs(mixer.env_from_db(0.0) - mixer.env_from_gain(1.0)) < 1e-15


# --- C4 / C5 at the MCP layer -------------------------------------------

def test_snapshot_and_restore(tmp_path):
    src = _make_song(tmp_path)
    snap = mcp_tools.mixer_snapshot(src)
    assert snap["format"] == "studio-one-file/mixer-snapshot-1"
    assert len(snap["channels"]) == 2
    # change the source settings, then restore onto a fresh copy
    changed = os.path.join(tmp_path, "changed.song")
    mcp_tools.set_mixer(src, changed,
                        [{"label": "Synth A", "gain": 0.25, "mute": True}])
    restored = os.path.join(tmp_path, "restored.song")
    mcp_tools.mixer_restore(changed, restored, snap)
    with SongFile(restored) as song:
        chans = {c.label: c for c in song.channels()}
    assert chans["Synth A"].gain == 1.0
    assert chans["Synth A"].muted is False
    assert chans["Audio B"].gain == 0.5


def test_copy_channel(tmp_path):
    src = _make_song(tmp_path, "a.song")
    other = _make_song(tmp_path, "b.song")
    dest = os.path.join(tmp_path, "b2.song")
    result = mcp_tools.copy_channel(src, other, dest,
                                    {"label": "Audio B"},
                                    {"label": "Synth A"})
    assert result["from"]["gain"] == 0.5
    with SongFile(dest) as song:
        chans = {c.label: c for c in song.channels()}
    assert chans["Synth A"].gain == 0.5
    assert chans["Synth A"].muted is True  # mute travels with the copy


def test_mcp_automation_units(tmp_path):
    src = _make_song(tmp_path)
    out = mcp_tools.get_automation(src, "Synth A", "volume")
    first = out["points"][0]
    assert abs(first["gain"] - 1.0) < 1e-9  # env 0.31623.. == unity gain
    assert abs(first["db"]) < 1e-9
    dest = os.path.join(tmp_path, "db.song")
    mcp_tools.set_automation_song(src, dest, "Synth A", "volume", [
        {"db": -6.0}, {"start": 4.0, "db": -12.0}])
    with SongFile(dest) as song:
        points = song.automation("Synth A", "volume")["points"]
    assert abs(mixer.gain_from_env(points[0]["value"])
               - 10 ** (-6.0 / 20.0)) < 1e-9
    pan_dest = os.path.join(tmp_path, "pan.song")
    mcp_tools.set_automation_song(src, pan_dest, "Synth A", "pan", [
        {"pan": 0.5}, {"start": 4.0, "pan": 0.0}])  # intuitive: 0 = left
    with SongFile(pan_dest) as song:
        points = song.automation("Synth A", "pan")["points"]
    assert points[1]["value"] == 1.0  # stored scale: 1.0 = left
