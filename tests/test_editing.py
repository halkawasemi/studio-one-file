# -*- coding: utf-8 -*-
"""Tests for songfile.editing and songfile.mcp_tools (T-079)."""
import os
import zipfile

import pytest

from songfile import SongFile, mcp_tools, xformat
from songfile.editing import apply_operations
from songfile.musicx import parse_musicx


def _doc(notes=((0.0, 60, 0.5, 0.8), (1.0, 62, 0.5, 0.9), (2.0, 64, 0.25, 1.0))):
    events = []
    for i, (start, pitch, length, vel) in enumerate(notes, start=1):
        events.append({"start": start, "pitch": pitch, "noteId": i,
                       "length": length, "velocity": vel})
    return {"timeFormat": 2, "events": events, "envelopes": []}


def test_add_note_keeps_sort_and_ids():
    doc = _doc()
    results = apply_operations(doc, [
        {"op": "add_note", "start": 0.5, "pitch": 61,
         "length": 0.5, "velocity": 0.7}])
    assert results[0]["note_id"] == 4
    starts = [e["start"] for e in doc["events"]]
    assert starts == sorted(starts)
    assert [e["pitch"] for e in doc["events"]] == [60, 61, 62, 64]


def test_update_and_delete():
    doc = _doc()
    apply_operations(doc, [
        {"op": "update_note", "note_id": 1, "start": 3.0, "pitch": 59},
        {"op": "delete_notes", "note_ids": [2]}])
    remaining = [(e["noteId"], e["start"], e["pitch"]) for e in doc["events"]]
    assert remaining == [(3, 2.0, 64), (1, 3.0, 59)]


def test_update_unknown_note_raises():
    with pytest.raises(KeyError):
        apply_operations(_doc(), [{"op": "update_note", "note_id": 99,
                                   "pitch": 40}])


def test_set_and_remove_controller():
    doc = _doc()
    apply_operations(doc, [
        {"op": "set_controller", "cc": 1, "title": "Modulation",
         "points": [{"value": 0.5}, {"value": 0.5, "start": 1.0}]}])
    perf = parse_musicx(xformat.dump(doc))
    assert len(perf.controller_envelopes) == 1
    env = perf.controller_envelopes[0]
    assert env.identity == "Control/1" and env.title == "Modulation"
    assert env.points[0].start is None and env.points[1].start == 1.0
    # replace, not duplicate
    apply_operations(doc, [
        {"op": "set_controller", "cc": 1, "title": "Modulation",
         "points": [{"value": 0.25}]}])
    assert len(doc["envelopes"]) == 1
    results = apply_operations(doc, [{"op": "remove_controller", "cc": 1}])
    assert results[0]["removed"] is True
    assert doc["envelopes"] == []


def _make_song(tmp_path):
    musicx = xformat.dump(_doc())
    src = tmp_path / "src.song"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("Performances/T/T(0).musicx", musicx)
        z.writestr("Performances/T/T(1).musicx", musicx)
        z.writestr("Song/song.xml", "<Song/>")
    return str(src)


def test_mcp_tools_edit_song_end_to_end(tmp_path):
    src = _make_song(tmp_path)
    dest = str(tmp_path / "out.song")
    result = mcp_tools.edit_song(src, dest, 0, [
        {"op": "add_note", "start": 0.5, "pitch": 61,
         "length": 0.5, "velocity": 0.7},
        {"op": "set_controller", "cc": 1,
         "points": [{"cc_value": 110}, {"cc_value": 110, "start": 1.0}]},
    ])
    assert result["notes_before"] == 3 and result["notes_after"] == 4
    assert result["controllers_after"][0]["title"] == "Modulation"
    assert result["controllers_after"][0]["points"][1]["value"] == \
        pytest.approx(110 / 127)
    v = result["verified"]
    assert v["only_intended_changed"] is True
    assert v["entries_differing"] == ["Performances/T/T(0).musicx"]
    # source untouched, other performance untouched
    with SongFile(src) as song:
        assert len(parse_musicx(song.read("Performances/T/T(0).musicx")).notes) == 3
    with SongFile(dest) as song:
        assert len(parse_musicx(song.read("Performances/T/T(1).musicx")).notes) == 3


def test_mcp_tools_write_refuses_existing_dest(tmp_path):
    src = _make_song(tmp_path)
    dest = str(tmp_path / "out.song")
    mcp_tools.copy_song(src, dest)
    with pytest.raises(FileExistsError):
        mcp_tools.copy_song(src, dest)


def test_mcp_server_imports():
    from songfile import mcp_server  # noqa: F401
