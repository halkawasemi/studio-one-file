# -*- coding: utf-8 -*-
"""Minimal Standard MIDI File (SMF) read/write, no dependencies.

Used by the B11 import/export tools. Times are handled in beats
(quarter notes); the file's PPQ division converts ticks <-> beats.
Velocities convert between the file's 1..127 and the library's
0..1 floats (v / 127). Reading collects notes and CC events per
track; other event kinds are parsed past safely (including running
status, meta and sysex events).
"""


def _vlq(value):
    if value < 0:
        raise ValueError("negative delta time")
    out = bytearray([value & 0x7F])
    value >>= 7
    while value:
        out.insert(0, 0x80 | (value & 0x7F))
        value >>= 7
    return bytes(out)


def _read_vlq(data, pos):
    value = 0
    while True:
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, pos


def _track_chunk(events):
    """events: list of (tick, bytes) already in tick order."""
    body = bytearray()
    last = 0
    for tick, payload in events:
        body += _vlq(tick - last)
        body += payload
        last = tick
    body += _vlq(0) + b"\xFF\x2F\x00"  # end of track
    return b"MTrk" + len(body).to_bytes(4, "big") + bytes(body)


def write_smf(tracks, ppq=480, bpm=None):
    """Serialize tracks to SMF bytes.

    ``tracks`` is a list of dicts: {name, notes, controllers} where
    notes are {start, pitch, length, velocity} in beats and
    controllers are {start, cc, value} with value 0..127. Format 1
    is used for multiple tracks (track 0 carries the tempo), else
    format 0.
    """
    ppq = int(ppq)
    chunks = []
    tempo_event = None
    if bpm:
        uspqn = int(round(60_000_000 / bpm))
        tempo_event = (0, b"\xFF\x51\x03" + uspqn.to_bytes(3, "big"))
    if len(tracks) > 1:
        conductor = [tempo_event] if tempo_event else []
        chunks.append(_track_chunk(conductor))
    for track in tracks:
        events = []
        if len(tracks) == 1 and tempo_event:
            # format 0 has no conductor track; the tempo rides in
            # the single track itself
            events.append(tempo_event)
        name = track.get("name")
        if name:
            raw = name.encode("utf-8", "replace")
            events.append((0, b"\xFF\x03" + _vlq(len(raw)) + raw))
        for c in track.get("controllers", []):
            tick = int(round(c["start"] * ppq))
            events.append((tick, bytes([0xB0, int(c["cc"]),
                                        int(c["value"])])))
        for n in track.get("notes", []):
            start = int(round(n["start"] * ppq))
            end = int(round((n["start"] + n["length"]) * ppq))
            vel = max(1, min(127, int(round(n["velocity"] * 127))))
            events.append((start, bytes([0x90, int(n["pitch"]), vel])))
            events.append((max(end, start + 1),
                           bytes([0x80, int(n["pitch"]), 0])))
        events.sort(key=lambda e: (e[0], 0 if e[1][0] == 0x80 else 1))
        chunks.append(_track_chunk(events))
    fmt = 1 if len(tracks) > 1 else 0
    header = (b"MThd" + (6).to_bytes(4, "big") + fmt.to_bytes(2, "big")
              + len(chunks).to_bytes(2, "big") + ppq.to_bytes(2, "big"))
    return header + b"".join(chunks)


def read_smf(data):
    """Parse SMF bytes.

    Returns {format, ppq, bpm, tracks} where each track is
    {name, notes, controllers}; notes use beats and 0..1 velocities,
    controllers are {start, cc, value} with value 0..127. The bpm is
    the first tempo event found, or None.
    """
    if data[:4] != b"MThd":
        raise ValueError("not a MIDI file (missing MThd)")
    header_len = int.from_bytes(data[4:8], "big")
    fmt = int.from_bytes(data[8:10], "big")
    n_tracks = int.from_bytes(data[10:12], "big")
    division = int.from_bytes(data[12:14], "big")
    if division & 0x8000:
        raise ValueError("SMPTE time division is not supported")
    ppq = division or 480
    pos = 8 + header_len
    bpm = None
    tracks = []
    for _ in range(n_tracks):
        if data[pos:pos + 4] != b"MTrk":
            raise ValueError("malformed MIDI file (missing MTrk)")
        size = int.from_bytes(data[pos + 4:pos + 8], "big")
        body = data[pos + 8:pos + 8 + size]
        pos += 8 + size
        tracks.append(_parse_track(body, ppq))
        for tempo in tracks[-1].pop("_tempos", []):
            if bpm is None:
                bpm = tempo
    # A format-1 conductor track (tempo only, no notes/controllers)
    # is metadata, not a music track; drop it for the caller.
    if fmt == 1 and tracks and not tracks[0]["notes"] \
            and not tracks[0]["controllers"]:
        tracks = tracks[1:]
    return {"format": fmt, "ppq": ppq, "bpm": bpm, "tracks": tracks}


def _parse_track(body, ppq):
    pos = 0
    tick = 0
    running = None
    name = None
    tempos = []
    controllers = []
    open_notes = {}
    notes = []
    while pos < len(body):
        delta, pos = _read_vlq(body, pos)
        tick += delta
        if pos >= len(body):
            break
        byte = body[pos]
        if byte & 0x80:
            status = byte
            pos += 1
            running = status if status < 0xF0 else None
        else:
            status = running
            if status is None:
                raise ValueError("running status without a status byte")
        if status == 0xFF:
            meta = body[pos]
            pos += 1
            length, pos = _read_vlq(body, pos)
            payload = body[pos:pos + length]
            pos += length
            if meta == 0x03:
                name = payload.decode("utf-8", "replace")
            elif meta == 0x51 and length == 3:
                uspqn = int.from_bytes(payload, "big")
                tempos.append(60_000_000 / uspqn)
            elif meta == 0x2F:
                break
        elif status in (0xF0, 0xF7):
            length, pos = _read_vlq(body, pos)
            pos += length
        else:
            kind = status & 0xF0
            n_data = 1 if kind in (0xC0, 0xD0) else 2
            d = body[pos:pos + n_data]
            pos += n_data
            if kind == 0x90 and d[1] > 0:
                open_notes.setdefault(d[0], []).append((tick, d[1]))
            elif kind == 0x80 or (kind == 0x90 and d[1] == 0):
                stack = open_notes.get(d[0])
                if stack:
                    start_tick, vel = stack.pop(0)
                    notes.append({
                        "start": start_tick / ppq,
                        "pitch": int(d[0]),
                        "length": max(1, tick - start_tick) / ppq,
                        "velocity": vel / 127.0,
                    })
            elif kind == 0xB0:
                controllers.append({"start": tick / ppq, "cc": int(d[0]),
                                    "value": int(d[1])})
    notes.sort(key=lambda n: (n["start"], n["pitch"]))
    return {"name": name, "notes": notes, "controllers": controllers,
            "_tempos": tempos}
