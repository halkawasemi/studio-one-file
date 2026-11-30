# -*- coding: utf-8 -*-
"""Reading of Performances/*.musicx files (note data of one music track).

A .musicx document is an x-format object:
  { timeFormat: <int>, events: [ <note>, ... ], envelopes: [ ... ] }
Each note is an object with keys:
  start (float, seconds when timeFormat=2), pitch (int), noteId (int),
  length (float, seconds), velocity (float, 0..~1)
Other event shapes are returned raw via ``MusicPerformance.other_events``
instead of being silently dropped.

Controller data (e.g. CC1 Mod Wheel) lives in the ``envelopes`` member
(found 2026-11-24, T-068 Stage B): a list of objects
  { identity: "Control/<cc number>", title: "Modulation",
    events: [ {value}, {start, value}, ... ] }
Values are normalized floats (CC 110 -> 110/127 ~= 0.86614). The first
event usually carries only ``value`` (the initial value, no start).
"""
from dataclasses import dataclass, field

from . import xformat


@dataclass
class Note:
    start: float
    pitch: int
    note_id: int
    length: float
    velocity: float


@dataclass
class EnvelopePoint:
    value: float
    start: float = None  # None for the initial point


@dataclass
class ControllerEnvelope:
    identity: str        # e.g. "Control/1" for CC1
    title: str           # e.g. "Modulation"
    points: list         # list of EnvelopePoint


@dataclass
class MusicPerformance:
    time_format: int
    notes: list
    envelopes: list = field(default_factory=list)            # raw, as parsed
    controller_envelopes: list = field(default_factory=list)  # ControllerEnvelope
    other_events: list = field(default_factory=list)


_NOTE_KEYS = {"start", "pitch", "length", "velocity"}


def parse_musicx(data: bytes) -> MusicPerformance:
    doc = xformat.parse(data)
    if not isinstance(doc, dict) or "events" not in doc:
        raise xformat.XFormatError("musicx document has no 'events' member")
    notes = []
    others = []
    for event in doc["events"]:
        if isinstance(event, dict) and _NOTE_KEYS.issubset(event.keys()):
            # Older songs (e.g. saved by Studio One 4) have no noteId;
            # number those notes sequentially in file order instead of
            # dropping them into other_events.
            note_id = event.get("noteId")
            if note_id is None:
                note_id = len(notes) + 1
            notes.append(Note(
                start=event["start"],
                pitch=event["pitch"],
                note_id=note_id,
                length=event["length"],
                velocity=event["velocity"],
            ))
        else:
            others.append(event)
    controllers = []
    for env in doc.get("envelopes", []):
        if isinstance(env, dict) and "identity" in env and "events" in env:
            points = [
                EnvelopePoint(value=e["value"], start=e.get("start"))
                for e in env["events"] if isinstance(e, dict) and "value" in e
            ]
            controllers.append(ControllerEnvelope(
                identity=env["identity"],
                title=env.get("title", ""),
                points=points,
            ))
    return MusicPerformance(
        time_format=doc.get("timeFormat"),
        notes=notes,
        envelopes=doc.get("envelopes", []),
        controller_envelopes=controllers,
        other_events=others,
    )


def build_controller_envelope(cc_number: int, title: str, points: list) -> dict:
    """Build a raw envelope dict in the DAW's shape, ready for xformat.dump.

    ``points`` is a list of EnvelopePoint; a point with start=None becomes
    the initial {value} event, as the DAW writes it.
    """
    events = []
    for p in points:
        if p.start is None:
            events.append({"value": p.value})
        else:
            events.append({"start": p.start, "value": p.value})
    return {"identity": f"Control/{cc_number}", "title": title, "events": events}
