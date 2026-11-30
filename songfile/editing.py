# -*- coding: utf-8 -*-
"""Editing operations on a parsed .musicx document (raw x-format dict).

All functions mutate the document dict in place and follow the shapes
the DAW itself writes (verified against real files in T-068/T-074):
  - note events stay sorted by ``start`` ascending
  - existing noteIds are never renumbered; a new note gets max+1
  - note event key order is start, pitch, noteId, length, velocity
  - controller envelopes keep the DAW's {identity, title, events} shape

Serialization back to bytes is xformat.dump; parse->dump is byte-exact
for unedited documents, so edits stay surgical.
"""
from .musicx import build_controller_envelope, EnvelopePoint

_NOTE_ORDER = ("start", "pitch", "noteId", "length", "velocity")


def _notes(doc):
    return doc["events"]


def _check_note(event):
    return isinstance(event, dict) and "noteId" in event and "pitch" in event


def list_notes(doc) -> list:
    """All note events of the document, as raw dicts in file order."""
    return [e for e in _notes(doc) if _check_note(e)]


def next_note_id(doc) -> int:
    ids = [e["noteId"] for e in list_notes(doc)]
    return (max(ids) + 1) if ids else 1


def _resort_notes(doc):
    """Stable-sort note events by start, keeping non-note events in place."""
    events = _notes(doc)
    notes = sorted((e for e in events if _check_note(e)),
                   key=lambda e: e["start"])
    it = iter(notes)
    doc["events"] = [next(it) if _check_note(e) else e for e in events]


def add_note(doc, start: float, pitch: int, length: float, velocity: float) -> int:
    """Append a note, keeping events sorted by start. Returns the new noteId."""
    if not 0 <= pitch <= 127:
        raise ValueError(f"pitch out of range: {pitch}")
    if length <= 0:
        raise ValueError(f"length must be positive: {length}")
    note = {"start": float(start), "pitch": int(pitch),
            "noteId": next_note_id(doc), "length": float(length),
            "velocity": float(velocity)}
    _notes(doc).append(note)
    _resort_notes(doc)
    return note["noteId"]


def delete_notes(doc, note_ids) -> int:
    """Delete notes by noteId. Returns how many were removed."""
    targets = set(note_ids)
    before = len(_notes(doc))
    doc["events"] = [e for e in _notes(doc)
                     if not (_check_note(e) and e["noteId"] in targets)]
    return before - len(doc["events"])


def update_note(doc, note_id: int, *, start=None, pitch=None,
                length=None, velocity=None) -> dict:
    """Change fields of one note. Re-sorts events if start changed."""
    for e in _notes(doc):
        if _check_note(e) and e["noteId"] == note_id:
            if pitch is not None:
                if not 0 <= pitch <= 127:
                    raise ValueError(f"pitch out of range: {pitch}")
                e["pitch"] = int(pitch)
            if length is not None:
                if length <= 0:
                    raise ValueError(f"length must be positive: {length}")
                e["length"] = float(length)
            if velocity is not None:
                e["velocity"] = float(velocity)
            if start is not None:
                e["start"] = float(start)
                _resort_notes(doc)
            return e
    raise KeyError(f"no note with noteId {note_id}")


def set_controller(doc, cc_number: int, title: str, points) -> dict:
    """Set (or replace) the envelope for one CC number.

    ``points`` is a list of EnvelopePoint (start=None makes the initial
    point). An existing envelope with the same identity is replaced;
    others are kept.
    """
    env = build_controller_envelope(cc_number, title, points)
    envelopes = doc.setdefault("envelopes", [])
    for i, existing in enumerate(envelopes):
        if isinstance(existing, dict) and existing.get("identity") == env["identity"]:
            envelopes[i] = env
            return env
    envelopes.append(env)
    return env


def remove_controller(doc, cc_number: int) -> bool:
    """Remove the envelope for one CC number. Returns True if removed."""
    identity = f"Control/{cc_number}"
    envelopes = doc.get("envelopes", [])
    kept = [e for e in envelopes
            if not (isinstance(e, dict) and e.get("identity") == identity)]
    doc["envelopes"] = kept
    return len(kept) != len(envelopes)


def apply_operations(doc, operations) -> list:
    """Apply a list of operation dicts; returns a per-op result list.

    Operation shapes:
      {"op": "add_note", "start": f, "pitch": i, "length": f, "velocity": f}
      {"op": "delete_notes", "note_ids": [i, ...]}
      {"op": "update_note", "note_id": i, "start"/"pitch"/"length"/"velocity": ...}
      {"op": "set_controller", "cc": i, "title": s,
       "points": [{"value": f, "start": f or null}, ...]}
      {"op": "remove_controller", "cc": i}
    Raises on the first invalid operation; the caller decides whether to
    write anything (the MCP layer writes only when all ops succeed).
    """
    results = []
    for op in operations:
        kind = op["op"]
        if kind == "add_note":
            nid = add_note(doc, op["start"], op["pitch"],
                           op["length"], op["velocity"])
            results.append({"op": kind, "note_id": nid})
        elif kind == "delete_notes":
            results.append({"op": kind,
                            "removed": delete_notes(doc, op["note_ids"])})
        elif kind == "update_note":
            fields = {k: op[k] for k in ("start", "pitch", "length", "velocity")
                      if k in op}
            update_note(doc, op["note_id"], **fields)
            results.append({"op": kind, "note_id": op["note_id"]})
        elif kind == "set_controller":
            points = [EnvelopePoint(value=p["value"], start=p.get("start"))
                      for p in op["points"]]
            set_controller(doc, op["cc"], op.get("title", ""), points)
            results.append({"op": kind, "cc": op["cc"]})
        elif kind == "remove_controller":
            results.append({"op": kind, "cc": op["cc"],
                            "removed": remove_controller(doc, op["cc"])})
        elif kind == "set_envelope":
            points = [EnvelopePoint(value=p["value"], start=p.get("start"))
                      for p in op["points"]]
            set_envelope(doc, op["identity"], op.get("title", ""), points)
            results.append({"op": kind, "identity": op["identity"]})
        elif kind == "remove_envelope":
            results.append({"op": kind, "identity": op["identity"],
                            "removed": remove_envelope(doc, op["identity"])})
        else:
            raise ValueError(f"unknown operation: {kind!r}")
    return results



# ------------------------------------------------------- B7/B8 layer

def list_envelopes(doc) -> list:
    """All envelopes of the document, as raw dicts (any identity)."""
    return [e for e in doc.get("envelopes", []) if isinstance(e, dict)]


def set_envelope(doc, identity: str, title: str, points) -> dict:
    """Set (or replace) the envelope with the given identity string.

    Generalises set_controller beyond "Control/<cc>": VST parameter
    envelopes and any other identity the DAW writes keep the same
    {identity, title, events} shape. ``points`` is a list of
    EnvelopePoint (start=None makes the initial point).
    """
    events = []
    for p in points:
        if p.start is None:
            events.append({"value": p.value})
        else:
            events.append({"start": p.start, "value": p.value})
    env = {"identity": identity, "title": title, "events": events}
    envelopes = doc.setdefault("envelopes", [])
    for i, existing in enumerate(envelopes):
        if isinstance(existing, dict) and existing.get("identity") == identity:
            envelopes[i] = env
            return env
    envelopes.append(env)
    return env


def remove_envelope(doc, identity: str) -> bool:
    """Remove the envelope with the given identity. True if removed."""
    envelopes = doc.get("envelopes", [])
    kept = [e for e in envelopes
            if not (isinstance(e, dict) and e.get("identity") == identity)]
    doc["envelopes"] = kept
    return len(kept) != len(envelopes)


def curve_points(from_value, to_value, start, end, steps=8,
                 curve="linear"):
    """Generate EnvelopePoint list for a fade between two values (B7).

    ``curve`` is "linear", "exp" (slow start) or "log" (fast start).
    The first point sits at ``start``; ``steps`` segments are used.
    """
    if steps < 1:
        raise ValueError("steps must be >= 1")
    if end <= start:
        raise ValueError("end must be after start")
    points = []
    for i in range(steps + 1):
        f = i / steps
        if curve == "exp":
            f = f * f
        elif curve == "log":
            f = f ** 0.5
        elif curve != "linear":
            raise ValueError(f"unknown curve: {curve!r}")
        points.append(EnvelopePoint(
            value=from_value + (to_value - from_value) * f,
            start=start + (end - start) * (i / steps)))
    return points
