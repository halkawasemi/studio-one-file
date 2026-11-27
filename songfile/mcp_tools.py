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

from . import xformat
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


def set_mixer(source: str, dest: str, settings: list) -> dict:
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
        results = song.mixer_copy(dest, settings)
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
            "verified": _verify(source, dest, ["Devices/audiomixer.xml"])}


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
