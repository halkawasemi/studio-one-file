"""Synthetic .song coverage for the D3 recipe tools."""

import json
import zipfile

import pytest

from songfile import SongFile, xformat
from songfile.recipe import FORMAT, UNITS, apply_recipe, extract_recipe
from test_automation import AUDIOMIXER_XML, PAN_ENTRY, SONG_XML, VOL_ENTRY
from test_automation import _diff_entries, _event, _envelopex, _musicx, _note
from test_vstpreset import _vstpreset

MIXER_XML = "Devices/audiomixer.xml"
SONG_ENTRY = "Song/song.xml"
SYNTH_XML = "Devices/audiosynthfolder.xml"
PRESET = "Presets/Synths/02 - local file.vstpreset"
NOTES = "Performances/Synth A/Synth A(0).musicx"
CHORD_INTERVALS = "FF 0 FF 0 FF 0 0 FF 0 0 FF 0"
CHORD = ('<ChordEvent start="4.0" length="3.0" timeFormat="2">'
         f'<Attributes x:id="chord" root="-2" intervals="{CHORD_INTERVALS}"'
         ' type="0"/></ChordEvent>')


def _make_song(tmp_path, name, *, source=False, class_id="A" * 32,
               extra_mixer="", extra_track="", slot_label="Rack &amp; Keys",
               duplicate_slot=False, empty_pan=False, legacy=False,
               chord_intervals=CHORD_INTERVALS):
    path = tmp_path / name
    chord = CHORD.replace(CHORD_INTERVALS, chord_intervals) if source else ""
    song_xml = SONG_XML.replace("</Song>", (
        f'{extra_track}<TempoMapSegment start="0" tempo="0.5"/>'
        f'<TempoMapSegment start="8" tempo="{"0.6" if source else "0.75"}"/>'
        f'<ChordTrack><Attributes x:id="trackAttributes"/>'
        f'{chord}<UID uid="preserved"/></ChordTrack></Song>'
    ))
    mixer_xml = AUDIOMIXER_XML.replace('gain="1" pan="0.5"',
                                       'gain="0" pan="1"' if source
                                       else 'gain="1" pan="0.25"')
    mixer_xml = mixer_xml.replace('label="Synth A"', 'label="Synth &amp; A"')
    mixer_xml = mixer_xml.replace("</AudioMixer>",
                                  extra_mixer + "</AudioMixer>")
    slot = (f'<Attributes name="Inst02"><UID x:id="deviceClassID" uid="{class_id}"/>'
            f'<Attributes x:id="deviceData" name="{slot_label}"/>'
            f'<String x:id="presetPath" text="{PRESET}"/></Attributes>')
    synth_xml = '<AudioSynthFolder xmlns:x="urn:presonus:x">' + slot
    if duplicate_slot:
        synth_xml += slot
    synth_xml += "</AudioSynthFolder>"
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as out:
        out.writestr(SONG_ENTRY, song_xml)
        out.writestr(MIXER_XML, mixer_xml)
        out.writestr(SYNTH_XML, synth_xml)
        out.writestr(PRESET, _vstpreset(b"donor" if source else b"target",
                                     class_id.encode()))
        out.writestr(VOL_ENTRY, _envelopex([
            _event(None, 0.0 if source else 0.5),
            _event(4, 0.2 if source else 0.3),
        ]))
        out.writestr(PAN_ENTRY, _envelopex(
            [] if empty_pan else [_event(None, 1.0 if source else 0.25)],
            bipolar=True))
        note = _note(0, 36, 1)
        notes = _musicx([note])
        if legacy:
            doc = xformat.parse(notes)
            del doc["events"][0]["noteId"]
            notes = xformat.dump(doc)
        out.writestr(NOTES, notes)
    return path


def test_recipe_round_trip_and_exact_crc_scope(tmp_path):
    source = _make_song(tmp_path, "donor.song", source=True, empty_pan=True)
    target = _make_song(tmp_path, "target.song", legacy=True)
    dest = tmp_path / "result.song"
    folder = tmp_path / "recipe"
    manifest = extract_recipe(source, folder)
    assert json.loads((folder / "recipe.json").read_text("utf-8")) == manifest
    assert manifest["format"] == FORMAT and manifest["units"] == UNITS
    assert manifest["source_name"] == source.name
    assert manifest["mixer"][0] == {
        "kind": "AudioSynthChannel", "label": "Synth & A", "gain_db": None,
        "pan": 0.0, "mute": False, "solo": False,
    }
    assert manifest["presets"][0]["label"] == "Rack & Keys"
    assert manifest["automation"][0]["points"][0] == {"beat": 0, "value": None}
    assert manifest["tempo"] == [{"start_beat": 0, "bpm": 120},
                                  {"start_beat": 8, "bpm": 100}]
    before = target.read_bytes()
    planned = apply_recipe(target, dest, folder, dry_run=True)
    assert not dest.exists() and planned["verification"] is None
    report = apply_recipe(target, dest, folder)
    expected = sorted([MIXER_XML, SONG_ENTRY, PRESET, VOL_ENTRY, PAN_ENTRY])
    assert report["applied"] == planned["applied"]
    assert report["skipped"] == planned["skipped"]
    assert [row["category"] for row in report["skipped"]] == ["tempo"]
    assert report["planned_entries"] == planned["planned_entries"] == expected
    assert report["verification"]["only_intended_changed"]
    assert _diff_entries(target, dest) == expected
    assert target.read_bytes() == before
    with SongFile(source) as donor, SongFile(dest) as result, SongFile(target) as original:
        assert donor.channels() == result.channels()
        assert donor.read(PRESET) == result.read(PRESET)
        assert result.automation("Synth A", "volume")["points"] == (
            donor.automation("Synth A", "volume")["points"])
        assert result.automation("Synth A", "pan")["points"] == []
        assert result.chord_track()["events"][0]["name"] == "Bb9"
        assert result.chord_track()["events"][0]["start_beats"] == 4.0
        assert result.tempo_segments() == original.tempo_segments()
        assert result.read(NOTES) == original.read(NOTES)
    second = apply_recipe(dest, tmp_path / "second.song", folder)
    assert second["planned_entries"] == []
    assert second["verification"]["only_intended_changed"]


def test_recipe_omits_empty_chord_track(tmp_path):
    source = _make_song(tmp_path, "empty-chords.song")
    with SongFile(source) as song:
        assert song.chord_track()["events"] == []
    assert "chord_track" not in extract_recipe(source, tmp_path / "recipe")


def test_recipe_skips_legacy_empty_chord_track(tmp_path):
    target = _make_song(tmp_path, "with-chords.song", source=True)
    folder = tmp_path / "old-recipe"
    folder.mkdir()
    manifest = {"format": FORMAT, "units": UNITS, "chord_track": []}
    (folder / "recipe.json").write_text(json.dumps(manifest), encoding="utf-8")
    dest = tmp_path / "result.song"
    for dry_run in (True, False):
        report = apply_recipe(target, dest, folder, dry_run=dry_run)
        assert report["skipped"] == [
            {"category": "chord_track", "reason": "recipe chord track is empty"},
        ]
        assert report["planned_entries"] == []
        assert dest.exists() is not dry_run
    with SongFile(target) as original, SongFile(dest) as result:
        assert original.chord_track()["events"]
        assert result.read(SONG_ENTRY) == original.read(SONG_ENTRY)


@pytest.mark.parametrize(("intervals", "plain_intervals"), [
    ("FF 0 9 0 FF 0 0 FF 0 0 FF 0", "FF 0 0 0 FF 0 0 FF 0 0 FF 0"),
    ("1 0 0 0 3 0 0 5 0 0 7 0", "FF 0 0 0 FF 0 0 FF 0 0 FF 0"),
])
def test_recipe_preserves_raw_chord_intervals(tmp_path, intervals, plain_intervals):
    source = _make_song(tmp_path, "donor.song", source=True, chord_intervals=intervals)
    target = _make_song(tmp_path, "target.song", source=True, chord_intervals=plain_intervals)
    folder = tmp_path / "recipe"
    dest = tmp_path / "result.song"
    manifest = extract_recipe(source, folder)
    with SongFile(target) as original:
        assert manifest["chord_track"][0]["name"] == original.chord_track()["events"][0]["name"]
    assert manifest["chord_track"][0]["intervals"] == intervals
    report = apply_recipe(target, dest, folder)
    assert report["planned_entries"] == [SONG_ENTRY]
    with SongFile(dest) as result:
        assert result.chord_track(include_intervals=True)["events"][0]["intervals"] == intervals
    assert apply_recipe(dest, tmp_path / "preview.song", folder, dry_run=True)["planned_entries"] == []


def test_recipe_legacy_chord_rows_encode_from_display_name(tmp_path):
    source = _make_song(tmp_path, "donor.song", source=True)
    target = _make_song(tmp_path, "target.song")
    folder = tmp_path / "recipe"
    manifest = extract_recipe(source, folder)
    del manifest["chord_track"][0]["intervals"]
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "recipe.json").write_text(json.dumps(manifest), encoding="utf-8")
    dest = tmp_path / "result.song"
    apply_recipe(target, dest, legacy)
    with SongFile(dest) as result:
        event, = result.chord_track(include_intervals=True)["events"]
        assert event["name"] == "Bb9"
        assert event["intervals"] == CHORD_INTERVALS


def test_recipe_skips_missing_and_ambiguous_targets(tmp_path):
    donor = _make_song(tmp_path, "donor.song", source=True, slot_label="Other")
    duplicate = ('<AudioSynthChannel name="Another" label="Synth &amp; A" gain="1"/>')
    track = '<MediaTrack name="Synth A" mediaType="Music"/>'
    target = _make_song(tmp_path, "target.song", extra_mixer=duplicate, extra_track=track)
    folder = tmp_path / "recipe"
    extract_recipe(donor, folder)
    result = apply_recipe(target, tmp_path / "applied.song", folder, dry_run=True, force=True)
    skips = {(row["category"], row["reason"]) for row in result["skipped"]}
    assert ("mixer", "ambiguous channel in target") in skips
    assert ("automation", "ambiguous track name") in skips
    assert ("preset", "synth label not found in target") in skips
    assert MIXER_XML not in result["planned_entries"]
    assert PRESET not in result["planned_entries"]


def test_recipe_class_mismatch_and_force(tmp_path):
    donor = _make_song(tmp_path, "donor.song", source=True)
    target = _make_song(tmp_path, "target.song", class_id="B" * 32)
    duplicate = _make_song(tmp_path, "duplicate.song", duplicate_slot=True)
    folder = tmp_path / "recipe"
    extract_recipe(donor, folder)
    dest = tmp_path / "applied.song"
    mismatch = apply_recipe(target, dest, folder, dry_run=True)
    assert any("class id mismatch" in row["reason"] for row in mismatch["skipped"])
    assert PRESET not in mismatch["planned_entries"]
    ambiguous = apply_recipe(duplicate, dest, folder, dry_run=True, force=True)
    assert any(row["reason"] == "ambiguous synth label in target"
               for row in ambiguous["skipped"])
    forced = apply_recipe(target, dest, folder, force=True)
    assert any(row.get("forced") for row in forced["applied"])
    assert PRESET in forced["verification"]["entries_differing"]


def test_recipe_mixer_kind_disambiguates_and_missing_region_is_skipped(tmp_path):
    donor = _make_song(tmp_path, "donor.song", source=True)
    extra = '<AudioBusChannel name="Bus" label="Synth &amp; A" gain="0.875"/>'
    target = _make_song(tmp_path, "target.song", extra_mixer=extra)
    folder = tmp_path / "recipe"
    manifest = extract_recipe(donor, folder)
    manifest["automation"].append({
        "track": "Audio B", "param": "pan",
        "points": [{"beat": 0, "value": 0.75}],
    })
    (folder / "recipe.json").write_text(json.dumps(manifest), encoding="utf-8")
    dest = tmp_path / "applied.song"
    review = apply_recipe(target, dest, folder)
    assert any(row["category"] == "automation" and row["track"] == "Audio B"
               and row["reason"] == "automation region not found in target"
               for row in review["skipped"])
    with SongFile(dest) as result:
        synth, _, bus = result.channels()
        assert synth.label == bus.label == "Synth & A"
        assert synth.gain == 0.0 and bus.gain == 0.875


@pytest.mark.parametrize("filename", ["../outside.vstpreset", r"..\outside.vstpreset",
                                      "X:outside.vstpreset", "NUL.vstpreset"])
def test_recipe_rejects_preset_paths_outside_folder(tmp_path, filename):
    source = _make_song(tmp_path, "donor.song", source=True)
    folder = tmp_path / "recipe"
    manifest = extract_recipe(source, folder)
    manifest["presets"][0]["file"] = filename
    (folder / "recipe.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = apply_recipe(source, tmp_path / "out.song", folder, dry_run=True, force=True)
    assert any(row["reason"] == "preset file must be a local .vstpreset filename"
               for row in result["skipped"])


def test_recipe_refuses_existing_outputs(tmp_path):
    source = _make_song(tmp_path, "donor.song", source=True)
    folder = tmp_path / "recipe"
    extract_recipe(source, folder)
    with pytest.raises(FileExistsError):
        extract_recipe(source, folder)
    with pytest.raises(ValueError, match="overwrite the source"):
        apply_recipe(source, source, folder)
    target = tmp_path / "existing.song"
    target.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        apply_recipe(source, target, folder)
    assert target.read_bytes() == b"keep"
