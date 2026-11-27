# -*- coding: utf-8 -*-
"""Tests for .vstpreset handling and preset drivers (T-116).

Fixtures are built straight from the format specifications verified
in T-110/T-114/T-116 (VST3 preset container, JUCE 'VstW' wrapper,
Toontrack DSL text), not from the library's own writers.
"""
import os
import struct
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from songfile import SongFile  # noqa: E402
from songfile import mcp_tools, preset_drivers, vstpreset  # noqa: E402

TRAILER = b"\x00" * 8 + b"JUCEPrivateData" + b"\x00\x01\x01Bypass\x00"

DSL = (
    "PlugVersion 3.0.6\n"
    "SAMPLER {\n"
    "HQ {\n"
    'soundlib "EZX3_EZdrummer3_MainRoom"\n'
    "mastervol 1\n"
    "mastervol2 1\n"
    "}\n"
    "}\n"
)


def _vstpreset(comp, class_id=b"A" * 32):
    info = b"<Info><x/></Info>"
    chunks = [(b"Comp", comp), (b"Cont", b""), (b"Info", info)]
    body = bytearray()
    entries = []
    off = 48
    for cid, blob in chunks:
        entries.append((cid, off, len(blob)))
        body.extend(blob)
        off += len(blob)
    header = bytearray()
    header.extend(b"VST3")
    header.extend(b"\x01\x00\x00\x00")
    header.extend(class_id)
    header.extend(struct.pack("<q", off))
    lst = bytearray(b"List")
    lst.extend(struct.pack("<i", len(entries)))
    for cid, o, s in entries:
        lst.extend(cid)
        lst.extend(struct.pack("<qq", o, s))
    return bytes(header) + bytes(body) + bytes(lst)


def _wrapped_comp(text):
    body = text.encode() + TRAILER
    total = 176 + len(body)
    head = bytearray(176)
    head[0:4] = b"VstW"
    struct.pack_into(">i", head, 4, 8)
    struct.pack_into(">i", head, 8, 1)
    head[16:20] = b"CcnK"
    struct.pack_into(">i", head, 20, total - 24)
    head[24:28] = b"FBCh"
    struct.pack_into(">i", head, 28, 2)
    head[32:36] = b"EZd3"
    head[36:40] = b"\x00\x03\x00\x06"
    struct.pack_into(">i", head, 172, total - 176)
    return bytes(head) + body


def _raw_comp(text):
    return text.encode() + TRAILER


ENTRY = "Presets/Synths/15 - EZdrummer 3.vstpreset"


def _make_song(tmp_path, comp, name="test.song"):
    path = os.path.join(tmp_path, name)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(ENTRY, _vstpreset(comp))
        z.writestr("Devices/dummy.txt", "untouched")
    return path


# --- container -------------------------------------------------------------

def test_parse_and_identity_rebuild():
    data = _vstpreset(_wrapped_comp(DSL))
    preset = vstpreset.parse_vstpreset(data)
    assert preset.class_id == "A" * 32
    assert [c.id for c in preset.chunks] == ["Comp", "Cont", "Info"]
    assert preset.rebuild({}) == data


def test_rebuild_with_longer_comp():
    data = _vstpreset(_raw_comp(DSL))
    preset = vstpreset.parse_vstpreset(data)
    new_comp = _raw_comp(DSL.replace("mastervol 1", "mastervol 0.5"))
    out = preset.rebuild({"Comp": new_comp})
    again = vstpreset.parse_vstpreset(out)
    assert again.chunk_bytes("Comp") == new_comp
    assert again.chunk_bytes("Info") == preset.chunk_bytes("Info")
    assert again.chunk("Info").offset == 48 + len(new_comp)


# --- Toontrack driver --------------------------------------------------------

def test_driver_matches_wrapped_and_raw():
    driver = preset_drivers.find_driver("A" * 32, _wrapped_comp(DSL))
    assert driver is not None and driver.name == "toontrack"
    assert preset_drivers.find_driver("A" * 32, _raw_comp(DSL)) is driver
    assert preset_drivers.find_driver("A" * 32, b"\x00\x01\x02binary") is None


def test_list_params_paths():
    params = preset_drivers.ToontrackDriver().list_params(_wrapped_comp(DSL))
    by_key = {(p["path"], p["key"]): p["value"] for p in params}
    assert by_key[("SAMPLER/HQ", "mastervol")] == "1"
    assert by_key[("SAMPLER/HQ", "soundlib")] == '"EZX3_EZdrummer3_MainRoom"'
    assert by_key[("", "PlugVersion")] == "3.0.6"


def test_set_param_same_length():
    comp = _wrapped_comp(DSL)
    new_comp, info = preset_drivers.ToontrackDriver().set_param(
        comp, "SAMPLER/HQ", "mastervol", "0")
    assert len(new_comp) == len(comp)
    assert info["before"] == "1" and info["after"] == "0"
    params = preset_drivers.ToontrackDriver().list_params(new_comp)
    assert {(p["path"], p["key"]): p["value"] for p in params}[
        ("SAMPLER/HQ", "mastervol")] == "0"


def test_set_param_length_change_updates_fields():
    comp = _wrapped_comp(DSL)
    new_comp, info = preset_drivers.ToontrackDriver().set_param(
        comp, "SAMPLER/HQ", "mastervol", "0.5")
    assert len(new_comp) == len(comp) + 2
    assert info["delta_bytes"] == 2
    assert struct.unpack(">i", new_comp[20:24])[0] == len(new_comp) - 24
    assert struct.unpack(">i", new_comp[172:176])[0] == len(new_comp) - 176
    assert new_comp.endswith(TRAILER)


def test_set_param_raw_and_missing():
    driver = preset_drivers.ToontrackDriver()
    new_comp, _ = driver.set_param(_raw_comp(DSL), "SAMPLER/HQ",
                                   "mastervol", "0.25")
    assert b"mastervol 0.25" in new_comp
    with pytest.raises(preset_drivers.PresetDriverError):
        driver.set_param(_raw_comp(DSL), "SAMPLER/HQ", "nosuchkey", "1")


# --- SongFile / MCP tools ----------------------------------------------------

def test_song_presets_and_copy(tmp_path):
    src = _make_song(tmp_path, _wrapped_comp(DSL))
    with SongFile(src) as song:
        presets = song.presets()
        assert presets[0]["driver"] == "toontrack"
        params = song.preset_params(ENTRY)
    assert any(p["key"] == "mastervol" for p in params)

    dest = os.path.join(tmp_path, "out.song")
    result = mcp_tools.set_preset_param(
        src, dest, ENTRY, "SAMPLER/HQ", "mastervol", "0.5")
    assert result["readback_value"] == "0.5"
    assert result["verified"]["only_intended_changed"] is True
    assert result["verified"]["entries_differing"] == [ENTRY]
    with zipfile.ZipFile(src) as za, zipfile.ZipFile(dest) as zb:
        assert za.read("Devices/dummy.txt") == zb.read("Devices/dummy.txt")


# --- preset transplant -------------------------------------------------------

def test_transplant_between_songs(tmp_path):
    small = _make_song(tmp_path, b"small-state", name="small.song")
    big_comp = b"big-state" * 100
    big = _make_song(tmp_path, big_comp, name="big.song")
    dest = os.path.join(tmp_path, "out.song")
    result = mcp_tools.transplant_preset(small, dest, ENTRY,
                                         donor_song=big, donor_entry=ENTRY)
    assert result["entry_matches_donor"] is True
    assert result["transplant"]["size_before"] < result["transplant"]["size_after"]
    assert result["verified"]["only_intended_changed"] is True
    with SongFile(dest) as song:
        assert song.read(ENTRY) == _vstpreset(big_comp)


def test_transplant_class_mismatch_and_force(tmp_path):
    src = _make_song(tmp_path, b"state-a", name="a.song")
    other_comp = _vstpreset(b"state-b", class_id=b"B" * 32)
    donor_path = os.path.join(tmp_path, "donor.song")
    with zipfile.ZipFile(donor_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(ENTRY, other_comp)
    dest = os.path.join(tmp_path, "out.song")
    with pytest.raises(ValueError):
        mcp_tools.transplant_preset(src, dest, ENTRY,
                                    donor_song=donor_path, donor_entry=ENTRY)
    assert not os.path.exists(dest)
    result = mcp_tools.transplant_preset(src, dest, ENTRY,
                                         donor_song=donor_path,
                                         donor_entry=ENTRY, force=True)
    assert result["entry_matches_donor"] is True
    assert result["transplant"]["forced"] is True


def test_transplant_from_preset_file(tmp_path):
    src = _make_song(tmp_path, b"state-a", name="a.song")
    donor_file = os.path.join(tmp_path, "donor.vstpreset")
    with open(donor_file, "wb") as fh:
        fh.write(_vstpreset(b"donor-state"))
    dest = os.path.join(tmp_path, "out.song")
    result = mcp_tools.transplant_preset(src, dest, ENTRY,
                                         donor_file=donor_file)
    assert result["entry_matches_donor"] is True
