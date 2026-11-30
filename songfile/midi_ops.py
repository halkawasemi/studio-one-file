# -*- coding: utf-8 -*-
"""Pure note-list transformations for the B-series MIDI editing tools.

Every function takes a list of note dicts with float ``start`` /
``length`` (in beats, the raw .musicx unit), int ``pitch`` and float
``velocity`` (0..1), and returns a NEW list of note dicts sorted by
start. Inputs are never mutated. Randomised operations take an
explicit ``seed`` so results are reproducible (and testable).

These functions know nothing about .song files; the SongFile layer
maps them onto performances via delete/add operations.
"""
import random

_MIN_LENGTH = 0.05


def _clamp_velocity(v):
    return max(0.01, min(1.0, float(v)))


def _sorted(notes):
    return sorted(notes, key=lambda n: (n["start"], n["pitch"]))


def _copy(note, **overrides):
    out = {"start": float(note["start"]), "pitch": int(note["pitch"]),
           "length": float(note["length"]),
           "velocity": float(note["velocity"])}
    out.update(overrides)
    return out


# ---------------------------------------------------------------- B1

def quantize_notes(notes, grid, strength=1.0, quantize_length=False,
                   velocity_steps=None):
    """Snap note starts (and optionally lengths) toward a beat grid.

    ``grid`` is the grid size in beats (0.25 = 16th notes in 4/4).
    ``strength`` 1.0 snaps fully, 0.5 moves halfway. When
    ``velocity_steps`` is given (e.g. 8), velocities snap to multiples
    of 1/velocity_steps in the 0..1 range with the same strength.
    """
    if grid <= 0:
        raise ValueError("grid must be positive")
    if not 0.0 <= strength <= 1.0:
        raise ValueError("strength must be within 0..1")
    out = []
    for n in notes:
        start = n["start"]
        snapped = round(start / grid) * grid
        new = _copy(n, start=start + (snapped - start) * strength)
        if quantize_length:
            length = n["length"]
            snapped_len = max(grid, round(length / grid) * grid)
            new["length"] = length + (snapped_len - length) * strength
        if velocity_steps:
            v = n["velocity"]
            step = 1.0 / velocity_steps
            snapped_v = round(v / step) * step
            new["velocity"] = _clamp_velocity(
                v + (snapped_v - v) * strength)
        out.append(new)
    return _sorted(out)


# ---------------------------------------------------------------- B2

def humanize_notes(notes, timing=0.0, velocity=0.0, length=0.0, seed=1):
    """Add seeded random offsets to start / velocity / length.

    Amounts are maximum absolute deviations: ``timing`` and ``length``
    in beats, ``velocity`` in the 0..1 scale. The same seed always
    produces the same result for the same input.
    """
    rng = random.Random(seed)
    out = []
    for n in notes:
        new = _copy(n)
        if timing:
            new["start"] = max(0.0, n["start"]
                               + rng.uniform(-timing, timing))
        if velocity:
            new["velocity"] = _clamp_velocity(
                n["velocity"] + rng.uniform(-velocity, velocity))
        if length:
            new["length"] = max(
                _MIN_LENGTH, n["length"] + rng.uniform(-length, length))
        out.append(new)
    return _sorted(out)


# ---------------------------------------------------------------- B3

def shape_velocity(notes, mode, **params):
    """Reshape velocities. Modes:

    - ``scale``:    v' = v * factor + offset (factor=1.0, offset=0.0)
    - ``compress``: v' = pivot + (v - pivot) * ratio (pivot=0.5)
    - ``ramp``:     linear from ``from_value`` to ``to_value`` across
                    the notes' time span (crescendo / decrescendo)
    - ``curve``:    v' = v ** gamma (gamma=1.0)
    """
    out = []
    if mode == "scale":
        factor = params.get("factor", 1.0)
        offset = params.get("offset", 0.0)
        for n in notes:
            out.append(_copy(n, velocity=_clamp_velocity(
                n["velocity"] * factor + offset)))
    elif mode == "compress":
        ratio = params.get("ratio", 0.5)
        pivot = params.get("pivot", 0.5)
        for n in notes:
            out.append(_copy(n, velocity=_clamp_velocity(
                pivot + (n["velocity"] - pivot) * ratio)))
    elif mode == "ramp":
        if not notes:
            return []
        from_v = params.get("from_value", 0.4)
        to_v = params.get("to_value", 1.0)
        t0 = min(n["start"] for n in notes)
        t1 = max(n["start"] for n in notes)
        span = (t1 - t0) or 1.0
        for n in notes:
            f = (n["start"] - t0) / span
            out.append(_copy(n, velocity=_clamp_velocity(
                from_v + (to_v - from_v) * f)))
    elif mode == "curve":
        gamma = params.get("gamma", 1.0)
        if gamma <= 0:
            raise ValueError("gamma must be positive")
        for n in notes:
            out.append(_copy(n, velocity=_clamp_velocity(
                max(0.0, n["velocity"]) ** gamma)))
    else:
        raise ValueError(f"unknown velocity shape mode: {mode!r}")
    return _sorted(out)


# ---------------------------------------------------------------- B4

def duplicate_range(notes, start, end, offsets):
    """Copy the notes inside [start, end) to each beat offset.

    Returns the full new list (originals + copies). Copies keep their
    relative timing; a copy landing before beat 0 is dropped.
    """
    if end <= start:
        raise ValueError("end must be after start")
    region = [n for n in notes if start <= n["start"] < end]
    out = [_copy(n) for n in notes]
    for offset in offsets:
        for n in region:
            new_start = n["start"] + offset
            if new_start < 0:
                continue
            out.append(_copy(n, start=new_start))
    return _sorted(out)


def expand_loop(notes, loop_start, loop_end, times):
    """Repeat a loop region ``times`` additional times, back to back."""
    if times < 1:
        raise ValueError("times must be >= 1")
    width = loop_end - loop_start
    offsets = [width * i for i in range(1, times + 1)]
    return duplicate_range(notes, loop_start, loop_end, offsets)


# ---------------------------------------------------------------- B5

def transfer_notes(source, target, mode):
    """Transfer one aspect of ``source`` onto ``target``, in order.

    - ``rhythm``: target keeps its pitches; starts and lengths are
      replaced by the source's pattern (relative to the source's
      first note, anchored at the target's first note).
    - ``pitch``: target keeps its timing; pitches are replaced by the
      source's pitches in order.
    Pairs are formed in start order; the shorter side truncates.
    Returns (new_target_notes, paired_count).
    """
    src = _sorted([_copy(n) for n in source])
    tgt = _sorted([_copy(n) for n in target])
    count = min(len(src), len(tgt))
    if count == 0:
        return [], 0
    out = []
    if mode == "rhythm":
        s0 = src[0]["start"]
        t0 = tgt[0]["start"]
        for i in range(count):
            out.append(_copy(
                tgt[i],
                start=t0 + (src[i]["start"] - s0),
                length=src[i]["length"]))
    elif mode == "pitch":
        for i in range(count):
            out.append(_copy(tgt[i], pitch=src[i]["pitch"]))
    else:
        raise ValueError(f"unknown transfer mode: {mode!r}")
    return _sorted(out), count


# ---------------------------------------------------------------- B6

def transform_notes(notes, mode, **params):
    """Geometric note transforms. Modes:

    - ``retrograde``: reverse in time inside [start, end) (defaults to
      the notes' own span). Lengths are preserved.
    - ``inversion``: mirror pitches around ``axis`` (defaults to the
      first note's pitch). Out-of-range pitches are clamped.
    - ``octave``: shift all pitches by ``octaves`` * 12 (clamped).
    - ``range``: fold pitches into [low, high] by octave steps; a
      pitch that cannot fold in is clamped to the nearer bound.
    """
    out = []
    if mode == "retrograde":
        if not notes:
            return []
        start = params.get("start", min(n["start"] for n in notes))
        end = params.get("end", max(n["start"] + n["length"]
                                     for n in notes))
        for n in notes:
            if start <= n["start"] < end:
                new_start = start + (end - (n["start"] + n["length"]))
                out.append(_copy(n, start=new_start))
            else:
                out.append(_copy(n))
    elif mode == "inversion":
        if not notes:
            return []
        axis = params.get("axis")
        if axis is None:
            axis = _sorted([_copy(n) for n in notes])[0]["pitch"]
        for n in notes:
            pitch = max(0, min(127, 2 * axis - n["pitch"]))
            out.append(_copy(n, pitch=pitch))
    elif mode == "octave":
        shift = 12 * int(params.get("octaves", 1))
        for n in notes:
            pitch = max(0, min(127, n["pitch"] + shift))
            out.append(_copy(n, pitch=pitch))
    elif mode == "range":
        low = int(params.get("low", 0))
        high = int(params.get("high", 127))
        if low > high:
            raise ValueError("low must be <= high")
        for n in notes:
            pitch = n["pitch"]
            while pitch < low and pitch + 12 <= 127:
                pitch += 12
            while pitch > high and pitch - 12 >= 0:
                pitch -= 12
            pitch = max(low, min(high, pitch))
            out.append(_copy(n, pitch=pitch))
    else:
        raise ValueError(f"unknown transform mode: {mode!r}")
    return _sorted(out)


# ---------------------------------------------------------------- B9

def remap_pitches(notes, mapping, drop_unmapped=False):
    """Remap pitches through a {old: new} dict (drum map conversion).

    Notes whose pitch is not in the map are kept unchanged unless
    ``drop_unmapped`` is set. Returns (new_notes, remapped_count).
    """
    out = []
    changed = 0
    for n in notes:
        if n["pitch"] in mapping:
            out.append(_copy(n, pitch=int(mapping[n["pitch"]])))
            changed += 1
        elif not drop_unmapped:
            out.append(_copy(n))
    return _sorted(out), changed


# --------------------------------------------------------------- B10

def add_ghost_notes(notes, pitch, grid, velocity=0.25, seed=1,
                    density=1.0, start=None, end=None, length=None):
    """Add quiet ghost notes of one pitch on a beat grid (B10).

    Grid points inside [start, end) (defaults: the notes' span) that
    have no existing note of the same pitch within half a grid cell
    get a ghost note with probability ``density`` (seeded). Ghost
    length defaults to half the grid. Returns (new_notes, added).
    """
    if grid <= 0:
        raise ValueError("grid must be positive")
    if not notes and (start is None or end is None):
        return [], 0
    if start is None:
        start = min(n["start"] for n in notes)
    if end is None:
        end = max(n["start"] + n["length"] for n in notes)
    if length is None:
        length = grid / 2.0
    rng = random.Random(seed)
    occupied = [n["start"] for n in notes if n["pitch"] == pitch]
    out = [_copy(n) for n in notes]
    added = 0
    t = start
    while t < end:
        if all(abs(t - o) > grid / 2.0 for o in occupied):
            if rng.random() < density:
                out.append({"start": float(t), "pitch": int(pitch),
                            "length": float(length),
                            "velocity": _clamp_velocity(velocity)})
                added += 1
        t += grid
    return _sorted(out), added


def adjust_hat_openness(notes, hat_pitch, open_pitch, grid,
                        open_every=4, start=None):
    """Turn regularly spaced closed-hat notes into open-hat notes.

    Every ``open_every``-th grid slot (counted from ``start``, the
    first hat note by default) whose note has pitch ``hat_pitch`` is
    rewritten to ``open_pitch`` with a longer length (one grid cell).
    Returns (new_notes, converted_count).
    """
    hats = _sorted([n for n in notes if n["pitch"] == hat_pitch])
    if not hats:
        return [_copy(n) for n in notes], 0
    if start is None:
        start = hats[0]["start"]
    targets = set()
    for n in hats:
        slot = round((n["start"] - start) / grid)
        if slot % open_every == open_every - 1:
            targets.add((n["start"], n["pitch"]))
    out = []
    converted = 0
    for n in notes:
        if (n["start"], n["pitch"]) in targets:
            out.append(_copy(n, pitch=int(open_pitch),
                             length=max(n["length"], grid)))
            converted += 1
        else:
            out.append(_copy(n))
    return _sorted(out), converted
