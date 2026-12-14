# -*- coding: utf-8 -*-
"""Tool logic for the Studio One MCP server (transport-independent).

Every function returns plain JSON-able data. Write operations follow the
safety design established in T-068/T-074:
  - the source .song is never modified
  - the destination must not exist yet
  - after writing, the destination is re-read and verified, and the
    verification result is part of the return value
"""
import os
import re
import zipfile
from zlib import crc32

from . import mixer, xformat
from .musicx import parse_musicx
from .song import SongFile

_CC_TITLES = {1: "Modulation", 7: "Volume", 10: "Pan",
              11: "Expression", 64: "Sustain"}


def _performance_index(name: str):
    m = re.search(r"\((\d+)\)\.musicx$", name)
    return int(m.group(1)) if m else None


def resolve_performance(song: SongFile, performance) -> str:
    """Resolve a performance selector (entry name or (n) index) to a name."""
    names = song.performance_names()
    if isinstance(performance, int):
        for n in names:
            if _performance_index(n) == performance:
                return n
        raise KeyError(f"no performance with index {performance}")
    if performance in names:
        return performance
    for n in names:  # allow the bare file name without the folder part
        if n.rsplit("/", 1)[-1] == performance:
            return n
    raise KeyError(f"no performance named {performance!r}")


def inspect_song(path: str) -> dict:
    with SongFile(path) as song:
        performances = []
        for name in song.performance_names():
            perf = parse_musicx(song.read(name))
            performances.append({
                "index": _performance_index(name),
                "name": name,
                "notes": len(perf.notes),
                "controllers": [
                    {"identity": e.identity, "title": e.title,
                     "points": len(e.points)}
                    for e in perf.controller_envelopes
                ],
            })
        tracks = [{
            "name": t.name, "media_type": t.media_type,
            "track_number": t.track_number, "muted": t.muted,
            "parts": list(t.parts),
        } for t in song.tracks()]
        return {"path": path, "size": os.path.getsize(path),
                "entries": len(song.entries()),
                "tracks": tracks, "performances": performances}


def get_notes(path: str, performance, offset: int = 0, limit: int = 200) -> dict:
    with SongFile(path) as song:
        name = resolve_performance(song, performance)
        perf = parse_musicx(song.read(name))
        notes = [{"note_id": n.note_id, "start": n.start, "pitch": n.pitch,
                  "length": n.length, "velocity": n.velocity}
                 for n in perf.notes]
        return {"performance": name, "total": len(notes),
                "notes": notes[offset:offset + limit]}


def get_mixer(path: str) -> dict:
    with SongFile(path) as song:
        return {"channels": [
            {"name": c.name, "label": c.label, "kind": c.kind,
             "gain": c.gain, "pan": c.pan, "muted": c.muted}
            for c in song.channels()]}


def get_controllers(path: str, performance) -> dict:
    with SongFile(path) as song:
        name = resolve_performance(song, performance)
        perf = parse_musicx(song.read(name))
        return {"performance": name, "controllers": [
            {"identity": e.identity, "title": e.title,
             "points": [{"start": p.start, "value": p.value,
                         "cc_value": round(p.value * 127)}
                        for p in e.points]}
            for e in perf.controller_envelopes]}


def set_mixer(source: str, dest: str, settings: list, *, dry_run=False) -> dict:
    """Apply mixer gain/pan settings and write a NEW .song.

    Each setting selects one channel by {"index": i} (position in
    song_mixer's channel list), {"label": s} (must be unique), or
    {"kind": s, "name": s}; values are "gain" (linear), "gain_db", or
    "pan" (0..1, 0.5 = centre). The result includes the before/after
    values re-read from the written file, a CRC verification, and a
    warning for channels whose fader is automated (the automation can
    override the static value during playback).
    """
    with SongFile(source) as song:
        automation = song.fader_automation()
        replacements, results = song._mixer_plan(settings)
        intended = sorted(name for name, data in replacements.items()
                          if crc32(song.read(name)) != crc32(data))
        if dry_run:
            return {"planned_entries": intended}
        song.resave_with_replacements(dest, replacements)
    with SongFile(dest) as song:
        after = {(c.kind, c.name): c for c in song.channels()}
    applied = []
    warnings = []
    for r in results:
        ch = r["channel"]
        readback = after.get((ch["kind"], ch["name"]))
        entry = dict(r)
        entry["readback"] = ({"gain": readback.gain, "pan": readback.pan}
                             if readback else None)
        applied.append(entry)
        automated = automation.get(ch["label"] or "", {})
        overridden = []
        if "gain_after" in r and (automated.get("volume") or 0) > 1:
            overridden.append(f"volume ({automated['volume']} points)")
        if "pan_after" in r and (automated.get("pan") or 0) > 1:
            overridden.append(f"pan ({automated['pan']} points)")
        if overridden:
            warnings.append(
                f"channel {ch['label']!r} has fader automation "
                f"({', '.join(overridden)}); the written value is the "
                "static fader value and may be overridden by the automation")
    return {"source": source, "dest": dest, "applied": applied,
            "warnings": warnings,
            "verified": _verify(source, dest, intended)}


def get_presets(path: str) -> dict:
    with SongFile(path) as song:
        return {"presets": song.presets()}


def get_preset_params(path: str, entry: str, path_prefix: str = None,
                      limit: int = 500) -> dict:
    """Editable parameters of one preset entry.

    ``path_prefix`` filters by block path prefix (e.g. "SAMPLER/HQ").
    The full parameter list can run to thousands of lines; the result
    reports the total and returns at most ``limit`` entries.
    """
    with SongFile(path) as song:
        params = song.preset_params(entry)
    if path_prefix:
        params = [p for p in params
                  if p["path"] == path_prefix
                  or p["path"].startswith(path_prefix + "/")]
        total = len(params)
    else:
        total = len(params)
    return {"entry": entry, "total": total, "params": params[:limit]}


def set_preset_param(source: str, dest: str, entry: str, path: str,
                     key: str, value: str, occurrence: int = 0) -> dict:
    """Change one preset parameter and write a NEW .song.

    The parameter is addressed by its block ``path`` and ``key`` (see
    song_preset_params); ``occurrence`` disambiguates repeats. The
    result includes the before/after values re-read from the written
    file and a CRC verification that only the preset entry changed.
    """
    change = {"path": path, "key": key, "value": value,
              "occurrence": occurrence}
    with SongFile(source) as song:
        results = song.preset_copy(dest, entry, [change])
    with SongFile(dest) as song:
        params = song.preset_params(entry)
    hits = [p for p in params if p["path"] == path and p["key"] == key]
    readback = hits[occurrence]["value"] if len(hits) > occurrence else None
    return {"source": source, "dest": dest, "entry": entry,
            "change": results[0], "readback_value": readback,
            "verified": _verify(source, dest, [entry])}


def transplant_preset(source: str, dest: str, entry: str,
                      donor_song: str = None, donor_entry: str = None,
                      donor_file: str = None, force: bool = False) -> dict:
    """Replace one preset entry wholesale with a donor preset.

    The donor is either another .song (``donor_song`` + ``donor_entry``)
    or a standalone .vstpreset file (``donor_file``). The donor's VST3
    class id must match the target entry's unless ``force`` is set.
    The result verifies that the written entry is byte-identical to
    the donor and that no other entry changed.
    """
    donors = [d for d in (donor_song, donor_file) if d]
    if len(donors) != 1:
        raise ValueError("give exactly one of donor_song or donor_file")
    if donor_song:
        if not donor_entry:
            raise ValueError("donor_entry is required with donor_song")
        with SongFile(donor_song) as donor:
            donor_bytes = donor.read(donor_entry)
        donor_desc = f"{donor_song} :: {donor_entry}"
    else:
        with open(donor_file, "rb") as fh:
            donor_bytes = fh.read()
        donor_desc = donor_file
    with SongFile(source) as song:
        info = song.preset_transplant_copy(dest, entry, donor_bytes,
                                           force=force)
    with SongFile(dest) as song:
        written = song.read(entry)
    return {"source": source, "dest": dest, "entry": entry,
            "donor": donor_desc, "transplant": info,
            "entry_matches_donor": written == donor_bytes,
            "verified": _verify(source, dest, [entry])}


def analyze_chords(path: str, segment_beats: float = None) -> dict:
    """Chord progression + key estimate for a whole song (A1/A2/A8).

    Segments are one bar by default (segment_beats=2 gives half bars
    at 4/4). Drum tracks are excluded from the harmony. The result
    includes substitution/borrowing suggestions (data only; apply one
    by passing its index to song_chord_guide's ``substitution``).
    """
    from . import chords as chord_mod

    with SongFile(path) as song:
        a = song.chord_analysis(segment_beats=segment_beats)
        sugg = chord_mod.suggest_substitutions(a["segments"], a["key"])
        return {
            "bpm": round(a["bpm"], 2),
            "time_signature": list(a["time_signature"]),
            "note_count": a["note_count"],
            "key": {"name": a["key"].name, "root": a["key"].root,
                    "mode": a["key"].mode,
                    "confidence": round(a["key"].confidence, 3)},
            "segments": [
                {"index": s.index, "bar": s.bar,
                 "beat_in_bar": s.beat_in_bar,
                 "start_sec": round(s.start_sec, 3),
                 "chord": s.name, "confidence": s.confidence,
                 "carried": s.carried}
                for s in a["segments"]],
            "suggestions": [
                {"index": i, "segment_index": s.segment_index,
                 "bar": s.bar, "kind": s.kind, "from": s.from_name,
                 "to": s.to_name, "reason": s.reason}
                for i, s in enumerate(sugg)],
        }


def check_chords(path: str, performance=None) -> dict:
    """Non-chord-tone findings for a song or one performance (A4).

    kind "scale" = in the key's scale but outside the chord (usually
    a passing tone); kind "out" = outside both.
    """
    from . import chords as chord_mod

    with SongFile(path) as song:
        a = song.chord_analysis()
        spb = a["sec_per_beat"]
        if performance is not None:
            name = resolve_performance(song, performance)
            perf = parse_musicx(song.read(name))
            notes = [(n.start * spb, n.length * spb, n.pitch)
                     for n in perf.notes]
            targets = [(name, notes)]
        else:
            targets = []
            for name in song.performance_names():
                parts = name.split("/")
                folder = parts[1] if len(parts) > 2 else ""
                if "drum" in folder.lower() or "ドラム" in folder:
                    continue  # kit pieces are not harmony; skip drums
                perf = parse_musicx(song.read(name))
                targets.append(
                    (name, [(n.start * spb, n.length * spb, n.pitch)
                            for n in perf.notes]))
        findings = []
        for name, notes in targets:
            for f in chord_mod.non_chord_tones(
                    notes, a["segments"], a["sec_per_beat"], a["key"]):
                findings.append({"performance": name, **f})
        return {"key": a["key"].name, "total": len(findings),
                "out": sum(1 for f in findings if f["kind"] == "out"),
                "scale": sum(1 for f in findings if f["kind"] == "scale"),
                "findings": findings}


def chord_track_info(path: str) -> dict:
    """The song's ChordTrack, decoded (A5): each event with its
    position in beats and seconds and its spelled chord name."""
    with SongFile(path) as song:
        track = song.chord_track()
        return {"chord_track": track,
                "event_count": len(track["events"]) if track else 0}


def write_chord_track(source: str, dest: str) -> dict:
    """Write the analysed progression into the ChordTrack (A5).

    The destination is a NEW .song (the source is never modified);
    only Song/song.xml changes. Consecutive identical chords are
    merged into one event. Roots are spelled to match the song's
    key signature.
    """
    with SongFile(source) as song:
        events = song.write_chord_track_copy(dest)
    return {"dest": dest, "events_written": len(events),
            "events": events,
            "verified": _verify(source, dest, ["Song/song.xml"])}


def write_chord_guide(source: str, dest: str, performance,
                      style: str = "guide", base_octave: int = None,
                      substitution: int = None) -> dict:
    """Generate chord guide / pattern notes into a performance (A3/A6).

    The target performance should be an empty guide track prepared in
    the DAW; the generated notes are appended to it in a NEW .song.
    style: "guide" (block chords), "bass", "arpeggio", "strum".
    ``substitution`` is an index into song_chords' suggestions; that
    one segment's chord is replaced before generating.
    """
    from . import chords as chord_mod

    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        a = song.chord_analysis()
        segments = a["segments"]
        if substitution is not None:
            sugg = chord_mod.suggest_substitutions(segments, a["key"])
            segments = chord_mod.apply_substitution(
                segments, sugg[substitution])
        if style == "guide":
            notes = chord_mod.guide_notes(
                segments, base_octave=base_octave or 4)
        else:
            notes = chord_mod.pattern_notes(
                segments, style, a["sec_per_beat"],
                beats_per_bar=a["time_signature"][0],
                base_octave=base_octave or 2)
        results = song.write_notes_copy(dest, name, notes)
    return {"source": source, "dest": dest, "performance": name,
            "style": style, "notes_added": len(notes),
            "results": results[name],
            "verified": _verify(source, dest, [name])}


def transpose_song(source: str, dest: str, semitones: int,
                   performance=None) -> dict:
    """Transpose all notes (or one performance's) in a NEW .song (A7).

    Fails before writing if any note would leave the 0..127 range.
    Drum performances are transposed too when no performance is
    given — pass a performance to limit the scope.
    """
    with SongFile(source) as song:
        name = (resolve_performance(song, performance)
                if performance is not None else None)
        counts = song.transpose_copy(dest, semitones, name)
    edited = sorted(counts)
    return {"source": source, "dest": dest, "semitones": semitones,
            "transposed": counts,
            "verified": _verify(source, dest, edited)}


def snap_chords(source: str, dest: str, performance,
                include_scale: bool = False) -> dict:
    """Snap a performance's non-chord tones to the nearest chord tone
    and save as a NEW .song (A4 write side)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.chord_snap_copy(dest, name,
                                      include_scale=include_scale)
    return {"source": source, "dest": dest, "performance": name,
            **result, "verified": _verify(source, dest, [name])}


def copy_song(source: str, dest: str) -> dict:
    with SongFile(source) as song:
        song.resave_copy(dest)
    return {"source": source, "dest": dest, "verified": _verify(source, dest, [])}


def _crc_map(path):
    with zipfile.ZipFile(path) as z:
        return {i.filename: i.CRC for i in z.infolist()}


def _verify(source: str, dest: str, edited_names) -> dict:
    a, b = _crc_map(source), _crc_map(dest)
    differing = sorted(n for n in a if a[n] != b.get(n))
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    return {"entries_differing": differing, "entries_added": added,
            "entries_removed": removed,
            "only_intended_changed": differing == sorted(edited_names)
            and not added and not removed}


def _fill_titles(operations):
    for op in operations:
        if op.get("op") == "set_controller" and not op.get("title"):
            op["title"] = _CC_TITLES.get(op.get("cc"), "")
    return operations


def edit_song(source: str, dest: str, performance, operations) -> dict:
    """Apply editing operations to one performance and write a new .song.

    ``operations`` uses songfile.editing.apply_operations shapes.
    set_controller points accept {"value": 0..1} or {"cc_value": 0..127}.
    """
    ops = []
    for raw in operations:
        op = dict(raw)
        if op.get("op") == "set_controller":
            points = []
            for p in op["points"]:
                q = dict(p)
                if "cc_value" in q:
                    q["value"] = q.pop("cc_value") / 127.0
                points.append(q)
            op["points"] = points
        ops.append(op)
    _fill_titles(ops)
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        results = song.edited_copy(dest, {name: ops})
        before = parse_musicx(song.read(name))
    with SongFile(dest) as song:
        after = parse_musicx(song.read(name))
    return {
        "source": source, "dest": dest, "performance": name,
        "results": results[name],
        "notes_before": len(before.notes), "notes_after": len(after.notes),
        "controllers_after": [
            {"identity": e.identity, "title": e.title,
             "points": [{"start": p.start, "value": p.value} for p in e.points]}
            for e in after.controller_envelopes],
        "verified": _verify(source, dest, [name]),
    }


# ------------------------------------------------------------ B series

def _one_perf_result(source, dest, name, result):
    return {"source": source, "dest": dest, "performance": name,
            **result, "verified": _verify(source, dest, [name])}


def quantize_song(source: str, dest: str, performance, grid: float,
                  strength: float = 1.0, quantize_length: bool = False,
                  velocity_steps=None) -> dict:
    """Quantize one performance's notes in a NEW .song (B1)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.quantize_copy(dest, name, grid, strength=strength,
                                    quantize_length=quantize_length,
                                    velocity_steps=velocity_steps)
    return _one_perf_result(source, dest, name, result)


def humanize_song(source: str, dest: str, performance,
                  timing: float = 0.0, velocity: float = 0.0,
                  length: float = 0.0, seed: int = 1) -> dict:
    """Humanize one performance's notes in a NEW .song (B2, seeded)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.humanize_copy(dest, name, timing=timing,
                                    velocity=velocity, length=length,
                                    seed=seed)
    return _one_perf_result(source, dest, name, result)


def shape_velocity_song(source: str, dest: str, performance, mode: str,
                        params: dict = None) -> dict:
    """Reshape velocities (scale/compress/ramp/curve) in a NEW .song (B3)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.velocity_shape_copy(dest, name, mode,
                                          **(params or {}))
    return _one_perf_result(source, dest, name, result)


def duplicate_range_song(source: str, dest: str, performance,
                         start: float, end: float, offsets: list) -> dict:
    """Copy the notes inside [start, end) beats to each offset (B4)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.duplicate_range_copy(dest, name, start, end, offsets)
    return _one_perf_result(source, dest, name, result)


def expand_loop_song(source: str, dest: str, performance,
                     loop_start: float, loop_end: float,
                     times: int) -> dict:
    """Repeat a loop region back to back in a NEW .song (B4)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.expand_loop_copy(dest, name, loop_start, loop_end,
                                       times)
    return _one_perf_result(source, dest, name, result)


def transfer_notes_song(source: str, dest: str, source_performance,
                        target_performance, mode: str) -> dict:
    """Transfer rhythm or pitch between two performances (B5)."""
    with SongFile(source) as song:
        src_name = resolve_performance(song, source_performance)
        tgt_name = resolve_performance(song, target_performance)
        result = song.transfer_copy(dest, src_name, tgt_name, mode)
    return {"source": source, "dest": dest, **result,
            "verified": _verify(source, dest, [tgt_name])}


def transform_notes_song(source: str, dest: str, performance, mode: str,
                         params: dict = None) -> dict:
    """Geometric transforms (retrograde/inversion/octave/range) (B6)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.transform_copy(dest, name, mode, **(params or {}))
    return _one_perf_result(source, dest, name, result)


def drum_remap_song(source: str, dest: str, performance, mapping: dict = None,
                    map_name: str = None, drop_unmapped: bool = False) -> dict:
    """Remap drum pitches through a map in a NEW .song (B9).

    ``mapping`` is {from_pitch: to_pitch}; ``map_name`` selects a
    registered map from songfile.drum_maps.NAMED_MAPS (only "gm",
    the identity reference, is bundled).
    """
    from . import drum_maps

    if map_name is not None:
        if map_name not in drum_maps.NAMED_MAPS:
            raise ValueError(f"unknown drum map: {map_name!r}")
        mapping = drum_maps.NAMED_MAPS[map_name]
    if not mapping:
        raise ValueError("a mapping or map_name is required")
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.drum_remap_copy(dest, name, mapping,
                                      drop_unmapped=drop_unmapped)
    return _one_perf_result(source, dest, name, result)


def ghost_notes_song(source: str, dest: str, performance, pitch: int,
                     grid: float, velocity: float = 0.25, seed: int = 1,
                     density: float = 1.0) -> dict:
    """Add quiet ghost notes of one pitch on a grid (B10)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.ghost_notes_copy(dest, name, pitch, grid,
                                       velocity=velocity, seed=seed,
                                       density=density)
    return _one_perf_result(source, dest, name, result)


def hat_openness_song(source: str, dest: str, performance,
                      hat_pitch: int = 42, open_pitch: int = 46,
                      grid: float = 0.5, open_every: int = 4) -> dict:
    """Turn every Nth closed-hat note into an open hat (B10)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.hat_openness_copy(dest, name, hat_pitch, open_pitch,
                                        grid, open_every=open_every)
    return _one_perf_result(source, dest, name, result)


def cc_curve_song(source: str, dest: str, performance, cc: int,
                  from_value: float, to_value: float, start: float,
                  end: float, steps: int = 8, curve: str = "linear",
                  title: str = None) -> dict:
    """Generate a CC fade curve into a NEW .song (B7)."""
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.cc_curve_copy(
            dest, name, cc, title or _CC_TITLES.get(cc, ""),
            from_value, to_value, start, end, steps=steps, curve=curve)
    return _one_perf_result(source, dest, name, result)


def get_envelopes(path: str, performance) -> dict:
    """List every envelope of a performance, any identity (B8 read)."""
    with SongFile(path) as song:
        name = resolve_performance(song, performance)
        envs = song.envelopes(name)
    return {"path": path, "performance": name, "envelopes": envs}


def set_envelope_song(source: str, dest: str, performance, identity: str,
                      title: str, points: list) -> dict:
    """Set an envelope by identity in a NEW .song (B8 write).

    ``points`` is a list of {"value": 0..1, "start": beats or null}.
    Works for any identity the DAW stores (CC lives under
    "Control/<n>"; VST parameters under "{uid}/vst-p<n>").
    """
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.set_envelope_copy(dest, name, identity, title,
                                        points)
    return _one_perf_result(source, dest, name, result)


def export_midi(path: str, out_path: str, performances: list = None) -> dict:
    """Export performances to a Standard MIDI File (B11 out)."""
    with SongFile(path) as song:
        names = None
        if performances is not None:
            names = [resolve_performance(song, p) for p in performances]
        result = song.export_smf(out_path, names)
    return {"path": path, **result}


def import_midi(source: str, dest: str, midi_path: str, track_map: dict,
                mode: str = "replace") -> dict:
    """Import a Standard MIDI File into performances (B11 in).

    ``track_map`` maps an SMF track index (as a string, e.g. "0") or
    track name to a performance name or index in the song.
    """
    with SongFile(source) as song:
        normalized = {}
        for key, value in track_map.items():
            try:
                key = int(key)
            except (TypeError, ValueError):
                pass
            normalized[key] = resolve_performance(song, value)
        result = song.import_smf_copy(dest, midi_path, normalized,
                                      mode=mode)
    edited = sorted({i["performance"] for i in result["imported"]})
    return {"source": source, "dest": dest, **result,
            "verified": _verify(source, dest, edited)}


def paste_progression_song(source: str, dest: str, performance,
                           chords: list, beats_per_chord: float = 4.0,
                           style: str = "block", velocity: float = 0.8,
                           start_beat: float = 0.0,
                           mode: str = "append") -> dict:
    """Paste a chord progression as notes into a NEW .song (B12).

    ``chords`` is a list of chord names like ["Dm7", "G7", "Cmaj7"].
    style "block" writes root-position chord tones, "root" the root
    only. mode "append" adds to the performance, "replace" clears it
    first.
    """
    with SongFile(source) as song:
        name = resolve_performance(song, performance)
        result = song.paste_progression_copy(
            dest, name, chords, beats_per_chord=beats_per_chord,
            style=style, velocity=velocity, start_beat=start_beat,
            mode=mode)
    return _one_perf_result(source, dest, name, result)


# --- C series: automation, snapshots, channel copy ---------------------

def get_automation(source: str, track: str, param: str = "volume") -> dict:
    """Read a track's fader automation points (C1/C2).

    Times are beats. Volume points are annotated with linear ``gain``
    and ``db``; pan points with ``pan`` on the intuitive scale
    (0 = left, 0.5 = centre, 1 = right). ``value`` is always the raw
    envelope-domain value the file stores.
    """
    with SongFile(source) as song:
        out = song.automation(track, param)
    if param == "volume":
        for p in out["points"]:
            gain = mixer.gain_from_env(p["value"])
            p["gain"] = gain
            p["db"] = mixer.db_from_gain(gain)
    else:
        for p in out["points"]:
            p["pan"] = mixer.pan_from_stored(p["value"])
    return out


def _auto_point_to_env(param, p):
    if "value" in p:
        value = float(p["value"])
    elif param == "volume":
        if "db" in p:
            value = mixer.env_from_db(p["db"])
        elif "gain" in p:
            value = mixer.env_from_gain(p["gain"])
        else:
            raise ValueError("volume points need one of db / gain / value")
    else:
        if "pan" in p:
            value = mixer.pan_to_stored(p["pan"])
        else:
            raise ValueError("pan points need one of pan / value")
    out = {"value": value}
    if p.get("start") is not None:
        out["start"] = p["start"]
    return out


def set_automation_song(source: str, dest: str, track: str, param: str,
                        points: list) -> dict:
    """Replace a track's fader automation in a copy (C1/C2).

    Each point: {start (beats; omit on the first point for the initial
    value), plus db or gain (volume) or pan (pan, intuitive scale) or
    value (raw envelope units)}. Only the track's .envelopex entry
    changes. The track must already carry an automation region for
    the parameter (Studio One writes a flat default for every track).
    """
    env_points = [_auto_point_to_env(param, p) for p in points]
    with SongFile(source) as song:
        return song.set_automation_copy(dest, track, param, env_points)


def fade_automation_song(source: str, dest: str, track: str, param: str,
                         start: float, end: float, from_db: float = None,
                         to_db: float = None, from_pan: float = None,
                         to_pan: float = None, steps: int = 16,
                         curve: str = "linear") -> dict:
    """Draw a fade on a track's automation in a copy (C1/C2).

    Holds the from-value until ``start`` (beats), then ramps to the
    to-value at ``end``. Volume endpoints are dB, pan endpoints are
    on the intuitive scale (0 = left, 1 = right). Replaces the
    track's whole automation for the parameter.
    """
    if param == "volume":
        if from_db is None or to_db is None:
            raise ValueError("volume fades need from_db and to_db")
        from_value = mixer.env_from_db(from_db)
        to_value = mixer.env_from_db(to_db)
    elif param == "pan":
        if from_pan is None or to_pan is None:
            raise ValueError("pan fades need from_pan and to_pan")
        from_value = mixer.pan_to_stored(from_pan)
        to_value = mixer.pan_to_stored(to_pan)
    else:
        raise ValueError(f"param must be 'volume' or 'pan': {param!r}")
    with SongFile(source) as song:
        return song.fade_automation_copy(dest, track, param, from_value,
                                         to_value, start, end,
                                         steps=steps, curve=curve)


def ducking_song(source: str, dest: str, track: str,
                 source_performance: str, depth_db: float,
                 attack: float = 0.05, release: float = 1.0,
                 base_db: float = None, pitch: int = None) -> dict:
    """Draft volume ducking on a track in a copy (C3).

    Dips the track's volume by ``depth_db`` at every note of
    ``source_performance`` (optionally a single MIDI ``pitch``, e.g.
    the kick). ``base_db`` defaults to the track's current first
    envelope value. This is a drawn draft, not a sidechain
    compressor: it does not follow the source's dynamics.
    """
    with SongFile(source) as song:
        if base_db is not None:
            base = mixer.env_from_db(base_db)
        else:
            current = song.automation(track, "volume")
            if current["points"]:
                base = current["points"][0]["value"]
            else:
                base = None
                for ch in song.channels():
                    if ch.label == track:
                        base = mixer.env_from_gain(ch.gain)
                        break
                if base is None:
                    raise ValueError(
                        "base_db could not be derived; pass base_db")
        depth = base * (1.0 - 10.0 ** (-float(depth_db) / 20.0))
        return song.ducking_copy(dest, track, source_performance, depth,
                                 attack=attack, release=release,
                                 base=base, pitch=pitch)


def mixer_snapshot(source: str) -> dict:
    """Capture every channel's gain / pan / mute / solo (C4).

    Returns a JSON-serialisable snapshot dict; pass it back to
    mixer_restore to re-apply the state to any copy of the song
    (channels are matched by index, verified by kind+name).
    """
    with SongFile(source) as song:
        channels = [{"index": i, "kind": c.kind, "name": c.name,
                     "label": c.label, "gain": c.gain, "pan": c.pan,
                     "mute": c.muted, "solo": c.solo}
                    for i, c in enumerate(song.channels())]
    return {"format": "studio-one-file/mixer-snapshot-1",
            "channels": channels}


def mixer_restore(source: str, dest: str, snapshot: dict) -> dict:
    """Re-apply a mixer snapshot to a copy of a song (C4).

    Channels are matched by index and verified against kind+name;
    a mismatch aborts the restore instead of writing gains onto the
    wrong channels.
    """
    if snapshot.get("format") != "studio-one-file/mixer-snapshot-1":
        raise ValueError("not a mixer snapshot (format mismatch)")
    with SongFile(source) as song:
        current = song.channels()
        settings = []
        unchanged = 0
        for snap_ch in snapshot["channels"]:
            i = snap_ch["index"]
            if not 0 <= i < len(current):
                raise ValueError(
                    f"snapshot channel index out of range: {i}")
            cur = current[i]
            if cur.kind != snap_ch["kind"] or cur.name != snap_ch["name"]:
                raise ValueError(
                    f"snapshot channel {i} is "
                    f"{snap_ch['kind']}/{snap_ch['name']} but the target "
                    f"has {cur.kind}/{cur.name}; refusing to restore")
            described = song.channel_settings({"index": i})
            setting = {"index": i, "gain": snap_ch["gain"]}
            if snap_ch.get("pan") is not None:
                setting["pan"] = snap_ch["pan"]
            if "mute" in described:
                setting["mute"] = bool(snap_ch.get("mute"))
            if "solo" in described:
                setting["solo"] = bool(snap_ch.get("solo"))
            # Skip channels already in the snapshot state: the mixer
            # writer refuses no-op settings by design.
            same = (described["gain"] == snap_ch["gain"]
                    and described.get("pan") == snap_ch.get("pan")
                    and described.get("mute", snap_ch.get("mute"))
                    == snap_ch.get("mute")
                    and described.get("solo", snap_ch.get("solo"))
                    == snap_ch.get("solo"))
            if same:
                unchanged += 1
                continue
            settings.append(setting)
        results = song.mixer_copy(dest, settings)
    return {"restored": len(settings), "unchanged": unchanged,
            "results": results}


def copy_channel(from_source: str, to_source: str, to_dest: str,
                 channel: dict, target: dict = None) -> dict:
    """Copy one channel's gain / pan / mute / solo to another song (C5).

    ``channel`` selects the source channel (index / label / kind+name,
    as in set_mixer); ``target`` selects the destination channel and
    defaults to the same selector.
    """
    with SongFile(from_source) as song:
        source_settings = song.channel_settings(channel)
    setting = dict(target or channel)
    setting["gain"] = source_settings["gain"]
    if source_settings.get("pan") is not None:
        setting["pan"] = source_settings["pan"]
    for key in ("mute", "solo"):
        if key in source_settings:
            setting[key] = source_settings[key]
    with SongFile(to_source) as song:
        results = song.mixer_copy(to_dest, [setting])
    return {"from": source_settings, "results": results}


# -- analysis / reports (G series) ---------------------------------------


def catalog(folder: str, recursive: bool = True) -> dict:
    """Inventory every .song under a folder (G1): tracks, per-part
    note counts, channels, chord-track presence, opening tempo.
    Unparseable files are reported with their error, never fatal."""
    from . import catalog as catalog_mod

    return catalog_mod.scan_folder(folder, recursive=recursive)


def health(path: str, include_harmony: bool = False) -> dict:
    """Per-song health report (G2): pitch / velocity ranges, note
    counts, same-pitch overlaps, extreme channel gains, muted
    channels whose track still has parts, empty performances.
    With include_harmony, the A-series key / chord estimate and the
    non-chord-tone count are added."""
    with SongFile(path) as song:
        return song.health_report(include_harmony=include_harmony)


def _load_listen_compare():
    """Import listen_compare.py, which ships next to the server root.

    Returns the module, or None when it cannot be found. numpy is
    required by the module itself; a missing numpy surfaces as a
    clear error from render_check, never as a DIFFERENT verdict.
    """
    import importlib.util

    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(os.path.dirname(here), "listen_compare.py"),
        os.path.join(os.getcwd(), "listen_compare.py"),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            spec = importlib.util.spec_from_file_location(
                "listen_compare", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


def render_check(reference_path: str, candidate_path: str) -> dict:
    """Objective comparison of two WAV renders (G3): integrated
    loudness, true peak, per-block RMS / band balance / stereo
    correlation differences against fixed thresholds. The same
    measurement core as the standalone listen_compare.py; audio is
    measured locally and never leaves the machine."""
    module = _load_listen_compare()
    if module is None:
        raise RuntimeError(
            "listen_compare.py not found next to the server; "
            "render checking is unavailable")
    if getattr(module, "np", None) is None:
        raise RuntimeError(
            "numpy is required for render checking but is not "
            "installed for this Python")
    ffmpeg = module.find_ffmpeg()
    ref = module.measure(ffmpeg, reference_path)
    cand = module.measure(ffmpeg, candidate_path)
    diffs, failures = module.compare(ref, cand)

    def summary(m):
        return {"duration": m["duration"], "rate": m["rate"],
                "channels": m["channels"],
                "lufs": m["lufs"], "true_peak_db": m["true_peak_db"],
                "sample_peak_db": m["sample_peak_db"]}

    return {"verdict": "MATCH" if not failures else "DIFFERENT",
            "failures": failures, "diffs": diffs,
            "reference": summary(ref), "candidate": summary(cand)}
