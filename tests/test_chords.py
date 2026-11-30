# -*- coding: utf-8 -*-
"""Tests for songfile.chords (T-201, A-series)."""
import pytest

from songfile import chords

SPB = 0.5  # 120 BPM: 0.5 sec per beat, 2.0 sec per 4/4 bar


def block(root_pc, intervals, bar, octave=4, length=2.0):
    base = (octave + 1) * 12 + root_pc
    return [(bar * 2.0, length, base + i) for i in intervals]


def progression_notes():
    notes = []
    # C - F - G - C, plain triads, root in the bass
    for bar, (root, iv) in enumerate([
            (0, (0, 4, 7)), (5, (0, 4, 7)), (7, (0, 4, 7)), (0, (0, 4, 7))]):
        notes += block(root, iv, bar)
        notes.append((bar * 2.0, 2.0, 36 + root))  # bass root
    return notes


def test_estimate_key_major():
    key = chords.estimate_key(progression_notes())
    assert key.root == 0 and key.mode == "major"


def test_estimate_key_minor():
    notes = []
    for bar, (root, iv) in enumerate([
            (9, (0, 3, 7)), (5, (0, 4, 7)), (7, (0, 4, 7)), (9, (0, 3, 7)),
            (9, (0, 3, 7)), (4, (0, 4, 7)), (9, (0, 3, 7)), (9, (0, 3, 7))]):
        notes += block(root, iv, bar)
        notes.append((bar * 2.0, 2.0, 36 + root))
    key = chords.estimate_key(notes)
    assert key.root == 9 and key.mode == "minor"


def test_analyze_segments_names():
    segs = chords.analyze_segments(progression_notes(), SPB)
    assert [s.name for s in segs] == ["C", "F", "G", "C"]
    assert segs[0].bar == 1 and segs[3].bar == 4


def test_analyze_segments_power_chord_and_carry():
    notes = block(2, (0, 7), 0)  # D5 for one bar, then silence
    notes += block(2, (0, 7), 2)
    segs = chords.analyze_segments(notes, SPB)
    assert segs[0].name == "D5"
    assert segs[1].carried and segs[1].name == "D5"
    assert segs[2].name == "D5" and not segs[2].carried


def test_non_chord_tones_kinds():
    notes = progression_notes()
    notes.append((0.5, 0.25, 66))   # F#4 in the C bar: outside key
    notes.append((0.75, 0.25, 62))  # D4 in the C bar: scale passing tone
    segs = chords.analyze_segments(progression_notes(), SPB)
    key = chords.estimate_key(progression_notes())
    found = chords.non_chord_tones(notes, segs, SPB, key)
    by_pitch = {f["pitch"]: f for f in found}
    assert by_pitch[66]["kind"] == "out"
    assert by_pitch[66]["nearest_chord_pitch"] in (64, 67)
    assert by_pitch[62]["kind"] == "scale"


def test_guide_notes_block_chords():
    segs = chords.analyze_segments(progression_notes(), SPB)
    guide = chords.guide_notes(segs)
    first = [n for n in guide if n["start"] == 0.0]
    assert sorted(n["pitch"] for n in first) == [48, 60, 64, 67]
    assert all(n["length"] == 2.0 for n in guide)


def test_pattern_notes_counts():
    segs = chords.analyze_segments(progression_notes(), SPB)
    bass = chords.pattern_notes(segs, "bass", SPB)
    assert len(bass) == 4 * 4  # 4 beats per bar, 4 bars
    arp = chords.pattern_notes(segs, "arpeggio", SPB)
    assert len(arp) == 4 * 8   # 8th notes
    with pytest.raises(ValueError):
        chords.pattern_notes(segs, "bogus", SPB)


def test_transpose_pitch():
    assert chords.transpose_pitch(60, 2) == 62
    with pytest.raises(ValueError):
        chords.transpose_pitch(127, 1)


def test_substitutions_tritone_and_borrowed():
    notes = []
    # C - C - G7 - C in C major
    for bar, (root, iv) in enumerate([
            (0, (0, 4, 7)), (0, (0, 4, 7)), (7, (0, 4, 7, 10)),
            (0, (0, 4, 7))]):
        notes += block(root, iv, bar)
        notes.append((bar * 2.0, 2.0, 36 + root))
    segs = chords.analyze_segments(notes, SPB)
    key = chords.estimate_key(notes)
    sugg = chords.suggest_substitutions(segs, key)
    kinds = {(s.segment_index, s.kind) for s in sugg}
    assert (2, "tritone") in kinds
    tri = [s for s in sugg if s.kind == "tritone"][0]
    assert tri.to_name == "C#7"
    assert (0, "borrowed") in kinds
    applied = chords.apply_substitution(segs, tri)
    assert applied[2].name == "C#7"
    assert segs[2].name == "G7"  # original untouched


def test_chord_name_slash():
    assert chords.chord_name(0, "maj", bass_pc=4) == "C/E"
    assert chords.chord_name(9, "min") == "Am"
    assert chords.chord_name(2, "5") == "D5"
