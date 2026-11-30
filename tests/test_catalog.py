# -*- coding: utf-8 -*-
"""Tests for the G series: folder catalog (G1), health report (G2)
and render checking (G3)."""
import os
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from songfile import SongFile, mcp_tools, xformat  # noqa: E402


def _musicx(notes):
    events = []
    for i, (start, pitch, length, vel) in enumerate(notes, start=1):
        events.append({"start": start, "pitch": pitch, "noteId": i,
                       "length": length, "velocity": vel})
    return xformat.dump({"timeFormat": 2, "events": events,
                         "envelopes": []})


SONG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Song xmlns:x="urn:presonus:x">
  <TempoMapSegment start="0" tempo="0.5"/>
  <MediaTrack mediaType="Music" trackNumber="1" name="Lead">
    <List x:id="Events">
      <MusicPart length="16.0" name="Lead"/>
    </List>
  </MediaTrack>
  <MediaTrack mediaType="Music" trackNumber="2" name="Bass">
    <List x:id="Events">
      <MusicPart length="16.0" name="Bass"/>
    </List>
  </MediaTrack>
</Song>
"""

AUDIOMIXER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<AudioMixer>
  <AudioSynthChannel gain="4" pan="0.5" name="Channel01" label="Lead" mute="1" solo="0"/>
  <AudioSynthChannel gain="1" pan="0.5" name="Channel02" label="Bass" mute="0" solo="0"/>
</AudioMixer>
"""


def _make_song(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Song/song.xml", SONG_XML)
        z.writestr("Devices/audiomixer.xml", AUDIOMIXER_XML)
        z.writestr("Performances/Lead/Lead(0).musicx", _musicx([
            (0.0, 60, 2.0, 0.9), (1.0, 60, 0.5, 0.8),
            (4.0, 127, 0.25, 1.0)]))
        z.writestr("Performances/Bass/Bass(0).musicx", _musicx([]))
    return path


# --- G1: catalog --------------------------------------------------------


def test_catalog_scan(tmp_path):
    _make_song(str(tmp_path / "a.song"))
    sub = tmp_path / "sub"
    sub.mkdir()
    _make_song(str(sub / "b.song"))
    (tmp_path / "broken.song").write_text("not a zip")
    (tmp_path / "notes.txt").write_text("ignored")
    result = mcp_tools.catalog(str(tmp_path))
    assert result["count"] == 3
    assert result["ok"] == 2 and result["errors"] == 1
    assert result["total_notes"] == 6
    a = next(s for s in result["songs"] if s["name"] == "a")
    assert a["tempo_bpm"] == 120.0
    assert a["total_notes"] == 3
    assert a["channels"] == 2
    assert [t["name"] for t in a["tracks"]] == ["Lead", "Bass"]
    assert {p["performance"]: p["notes"]
            for p in a["performances"]} == {"Lead": 3, "Bass": 0}
    broken = next(s for s in result["songs"] if s["name"] == "broken")
    assert "error" in broken
    flat = mcp_tools.catalog(str(tmp_path), recursive=False)
    assert flat["count"] == 2  # a.song + broken.song only


def test_catalog_missing_folder(tmp_path):
    with pytest.raises(NotADirectoryError):
        mcp_tools.catalog(str(tmp_path / "nope"))


def test_old_file_html_entity(tmp_path):
    # Older Studio One versions wrote HTML entities (&nbsp;) into
    # song.xml; the reader must still parse such files (found in the
    # wild by the full-library G1 scan: 3 files from 2019).
    xml = SONG_XML.replace('name="Lead"', 'name="Lead&nbsp;Synth"')
    path = str(tmp_path / "old.song")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Song/song.xml", xml)
        z.writestr("Devices/audiomixer.xml", AUDIOMIXER_XML)
        z.writestr("Performances/Lead/Lead(0).musicx", _musicx([]))
    entry = mcp_tools.catalog(str(tmp_path))["songs"][0]
    assert "error" not in entry
    assert entry["tracks"][0]["name"] == "Lead\u00a0Synth"


# --- G2: health ---------------------------------------------------------


def test_health_report(tmp_path):
    src = _make_song(str(tmp_path / "a.song"))
    report = mcp_tools.health(src)
    assert report["total_notes"] == 3
    kinds = {f["kind"] for f in report["flags"]}
    assert kinds == {"pitch_out_of_range", "note_overlaps",
                     "empty_performance", "extreme_gain",
                     "muted_with_notes"}
    lead = next(p for p in report["performances"]
                if p["performance"] == "Lead")
    assert lead["notes"] == 3 and lead["pitch_max"] == 127
    assert lead["overlaps"] == 1
    lead_ch = next(c for c in report["channels"]
                   if c["label"] == "Lead")
    assert lead_ch["gain_db"] == pytest.approx(12.04, abs=0.01)
    assert lead_ch["muted"] is True


def test_health_harmony_optional(tmp_path):
    src = _make_song(str(tmp_path / "a.song"))
    with SongFile(src) as song:
        report = song.health_report(include_harmony=True)
    assert "harmony" in report
    assert report["harmony"]["bpm"] == pytest.approx(120.0)


# --- G3: render check ---------------------------------------------------


def test_render_check_without_module(monkeypatch):
    monkeypatch.setattr(mcp_tools, "_load_listen_compare", lambda: None)
    with pytest.raises(RuntimeError):
        mcp_tools.render_check("a.wav", "b.wav")


def test_render_check_real(tmp_path):
    pytest.importorskip("numpy")
    module = mcp_tools._load_listen_compare()
    if module is None:
        pytest.skip("listen_compare.py not available")
    import shutil
    import wave

    import numpy as np

    if shutil.which(module.find_ffmpeg()) is None and \
            not os.path.isfile(module.find_ffmpeg()):
        pytest.skip("ffmpeg not available")

    def write_wav(path, freq, amp=0.5):
        rate = 8000
        t = np.arange(rate) / rate
        data = (np.sin(2 * np.pi * freq * t) * amp * 32767)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(data.astype(np.int16).tobytes())

    ref = str(tmp_path / "ref.wav")
    same = str(tmp_path / "same.wav")
    quiet = str(tmp_path / "quiet.wav")
    write_wav(ref, 440)
    write_wav(same, 440)
    write_wav(quiet, 440, amp=0.1)
    assert mcp_tools.render_check(ref, same)["verdict"] == "MATCH"
    result = mcp_tools.render_check(ref, quiet)
    assert result["verdict"] == "DIFFERENT"
    assert result["failures"]
