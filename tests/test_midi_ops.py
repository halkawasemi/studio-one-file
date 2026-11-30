# -*- coding: utf-8 -*-
import pytest

from songfile import midi_ops as mo
from songfile import smf


def n(start, pitch=60, length=1.0, velocity=0.8):
    return {"start": start, "pitch": pitch, "length": length,
            "velocity": velocity}


# ---------------------------------------------------------------- B1

def test_quantize_snaps_starts():
    out = mo.quantize_notes([n(0.13), n(0.62), n(1.02)], 0.25)
    assert [x["start"] for x in out] == [0.25, 0.5, 1.0]


def test_quantize_strength_halfway():
    out = mo.quantize_notes([n(0.13)], 0.25, strength=0.5)
    assert out[0]["start"] == pytest.approx(0.19)


def test_quantize_length_and_velocity():
    out = mo.quantize_notes([n(0.0, length=0.3, velocity=0.83)], 0.25,
                            quantize_length=True, velocity_steps=4)
    assert out[0]["length"] == 0.25
    assert out[0]["velocity"] == 0.75


# ---------------------------------------------------------------- B2

def test_humanize_is_seeded_and_bounded():
    notes = [n(i * 1.0) for i in range(8)]
    a = mo.humanize_notes(notes, timing=0.05, velocity=0.1, seed=42)
    b = mo.humanize_notes(notes, timing=0.05, velocity=0.1, seed=42)
    assert a == b
    for orig, new in zip(notes, a):
        assert abs(new["start"] - orig["start"]) <= 0.05
        assert abs(new["velocity"] - orig["velocity"]) <= 0.1 + 1e-9


def test_humanize_zero_amount_is_identity():
    notes = [n(0.0), n(1.0)]
    assert mo.humanize_notes(notes, seed=9) == notes


# ---------------------------------------------------------------- B3

def test_shape_velocity_modes():
    notes = [n(0.0, velocity=0.4), n(2.0, velocity=0.6)]
    out = mo.shape_velocity(notes, "scale", factor=0.5)
    assert [x["velocity"] for x in out] == [0.2, 0.3]
    out = mo.shape_velocity(notes, "compress", ratio=0.0, pivot=0.5)
    assert [x["velocity"] for x in out] == [0.5, 0.5]
    out = mo.shape_velocity(notes, "ramp", from_value=0.2, to_value=1.0)
    assert [x["velocity"] for x in out] == [0.2, 1.0]
    out = mo.shape_velocity(notes, "curve", gamma=2.0)
    assert out[0]["velocity"] == pytest.approx(0.16)


# ---------------------------------------------------------------- B4

def test_duplicate_range_and_expand_loop():
    notes = [n(0.0), n(1.0), n(4.0)]
    out = mo.duplicate_range(notes, 0.0, 2.0, [4.0])
    assert [x["start"] for x in out] == [0.0, 1.0, 4.0, 4.0, 5.0]
    out = mo.expand_loop(notes, 0.0, 2.0, 2)
    assert [x["start"] for x in out] == [0.0, 1.0, 2.0, 3.0, 4.0, 4.0, 5.0]


# ---------------------------------------------------------------- B5

def test_transfer_rhythm_and_pitch():
    src = [n(0.0, 62, 0.5), n(0.5, 64, 0.5), n(1.5, 65, 1.0)]
    tgt = [n(4.0, 40), n(5.0, 41), n(6.0, 42), n(7.0, 43)]
    out, count = mo.transfer_notes(src, tgt, "rhythm")
    assert count == 3
    assert [(x["start"], x["length"], x["pitch"]) for x in out] == [
        (4.0, 0.5, 40), (4.5, 0.5, 41), (5.5, 1.0, 42)]
    out, count = mo.transfer_notes(src, tgt, "pitch")
    assert [x["pitch"] for x in out] == [62, 64, 65]
    assert [x["start"] for x in out] == [4.0, 5.0, 6.0]


# ---------------------------------------------------------------- B6

def test_transform_retrograde_inversion_octave_range():
    notes = [n(0.0, 60, 1.0), n(1.0, 64, 1.0), n(3.0, 67, 2.0)]
    out = mo.transform_notes(notes, "retrograde", start=0.0, end=5.0)
    assert [(x["start"], x["pitch"]) for x in out] == [
        (0.0, 67), (3.0, 64), (4.0, 60)]
    out = mo.transform_notes(notes, "inversion", axis=60)
    assert [x["pitch"] for x in out] == [60, 56, 53]
    out = mo.transform_notes(notes, "octave", octaves=1)
    assert [x["pitch"] for x in out] == [72, 76, 79]
    out = mo.transform_notes([n(0.0, 24), n(1.0, 96)], "range",
                             low=36, high=84)
    assert [x["pitch"] for x in out] == [36, 84]


# ---------------------------------------------------------------- B9

def test_remap_pitches():
    notes = [n(0.0, 36), n(1.0, 38), n(2.0, 99)]
    out, changed = mo.remap_pitches(notes, {36: 35, 38: 40})
    assert changed == 2
    assert [x["pitch"] for x in out] == [35, 40, 99]
    out, changed = mo.remap_pitches(notes, {36: 35}, drop_unmapped=True)
    assert [x["pitch"] for x in out] == [35]


# --------------------------------------------------------------- B10

def test_add_ghost_notes_fills_gaps():
    notes = [n(0.0, 42, 0.25), n(2.0, 42, 0.25)]
    out, added = mo.add_ghost_notes(notes, 42, 1.0, velocity=0.3,
                                    start=0.0, end=4.0)
    assert added == 2
    assert [x["start"] for x in out] == [0.0, 1.0, 2.0, 3.0]


def test_adjust_hat_openness():
    notes = [n(i * 0.5, 42, 0.2) for i in range(8)]
    out, converted = mo.adjust_hat_openness(notes, 42, 46, 0.5,
                                            open_every=4)
    assert converted == 2
    opens = [x for x in out if x["pitch"] == 46]
    assert [x["start"] for x in opens] == [1.5, 3.5]


# --------------------------------------------------------------- B11

def test_smf_round_trip():
    tracks = [{
        "name": "Lead",
        "notes": [n(0.0, 60, 1.0, 0.5), n(1.0, 64, 0.5, 1.0),
                  n(2.0, 67, 2.0, 0.25)],
        "controllers": [{"start": 0.0, "cc": 1, "value": 100}],
    }, {
        "name": "Bass",
        "notes": [n(0.0, 36, 4.0, 0.8)],
        "controllers": [],
    }]
    data = smf.write_smf(tracks, ppq=480, bpm=120.0)
    parsed = smf.read_smf(data)
    assert parsed["format"] == 1
    assert parsed["bpm"] == pytest.approx(120.0)
    assert parsed["tracks"][0]["name"] == "Lead"
    got = parsed["tracks"][0]["notes"]
    assert [(x["start"], x["pitch"]) for x in got] == [
        (0.0, 60), (1.0, 64), (2.0, 67)]
    assert got[0]["velocity"] == pytest.approx(0.5, abs=0.01)
    assert parsed["tracks"][0]["controllers"] == [
        {"start": 0.0, "cc": 1, "value": 100}]
    assert parsed["tracks"][1]["notes"][0]["pitch"] == 36


def test_smf_single_track_format0():
    data = smf.write_smf([{"name": "x", "notes": [n(0.0)], "controllers": []}])
    parsed = smf.read_smf(data)
    assert parsed["format"] == 0
    assert len(parsed["tracks"]) == 1
