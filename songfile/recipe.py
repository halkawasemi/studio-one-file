"""Export and apply portable Studio One settings in one container rewrite."""

import json
import math
import re
import struct
from collections import Counter, defaultdict
from html import unescape
from pathlib import Path
from zlib import crc32

from . import chords, mixer, vstpreset, xformat
from .mcp_tools import _verify
from .song import SongFile, _xml_root

FORMAT = "studio-one-file/recipe-1"
UNITS = {"volume": "dB", "pan": "0=left, 1=right", "time": "beats"}
MIXER_ENTRY = "Devices/audiomixer.xml"
SONG_ENTRY = "Song/song.xml"
SYNTH_ENTRY = "Devices/audiosynthfolder.xml"


def _xid(element):
    return element.get("{urn:presonus:x}id")


def _preset_slots(song, entries):
    if SYNTH_ENTRY not in entries:
        return []
    slots = []
    for slot in _xml_root(song.read(SYNTH_ENTRY)):
        device = next((el for el in slot if _xid(el) == "deviceData"), None)
        if device is None or not device.get("name"):
            continue
        class_id = next((el.get("uid") for el in slot
                         if _xid(el) == "deviceClassID"), None)
        if class_id is not None:
            class_id = class_id.strip("{}").replace("-", "").upper()
        paths = [el.get("text", "") for el in slot
                 if el.tag == "String" and _xid(el) == "presetPath"]
        entry = paths[0] if len(paths) == 1 else ""
        if not entry.startswith("Presets/Synths/") or not entry.endswith(".vstpreset"):
            entry = None
        slots.append((device.get("name"), entry, class_id))
    return slots


def _automation_points(data, param):
    points = []
    for event in xformat.parse(data).get("events", []):
        if not isinstance(event, dict) or "value" not in event:
            continue
        value = event["value"]
        if param == "volume":
            value = mixer.db_from_gain(mixer.gain_from_env(value))
        else:
            value = mixer.pan_from_stored(value)
        points.append({"beat": event.get("start", 0), "value": value})
    return points


def _chord_rows(track):
    return [{"start_beat": ev["start_beats"], "length_beat": ev["length_beats"],
             "root": ev["root"], "type": ev["type"], "name": ev["name"],
             "intervals": ev["intervals"]}
            for ev in track["events"]]


def _pan_state(text, channel, channels):
    pan = channel.describe()["pan"]
    child = mixer._find_panner(text, channel, channels) if pan is not None else None
    if child is None:
        return pan, pan
    stored = dict(mixer._ATTR_RE.findall(child[2])).get("panX1")
    return pan, mixer.pan_from_stored(float(stored)) if stored is not None else pan


def extract_recipe(song, out_dir) -> dict:
    """Write recipe.json and presets/ and return the recipe manifest.

    Accepts a .song path or an open SongFile. Existing output files are
    protected. JSON null represents zero gain (minus infinity dB).
    """
    if not isinstance(song, SongFile):
        with SongFile(song) as opened:
            return extract_recipe(opened, out_dir)

    entries = {name for name, _, _ in song.entries()}
    recipe = {
        "format": FORMAT, "source_name": Path(song.path).name, "units": dict(UNITS),
        "tempo": [{"start_beat": beat, "bpm": 60.0 / period}
                  for beat, period in song.tempo_segments()],
        "mixer": [], "presets": [], "automation": [],
        "tracks": [{"name": t.name, "kind": t.media_type} for t in song.tracks()],
    }
    if MIXER_ENTRY in entries:
        text = song.read(MIXER_ENTRY).decode("utf-8")
        channels = mixer.scan_channels(text)
        for channel in channels:
            state = channel.describe()
            _, pan = _pan_state(text, channel, channels)
            recipe["mixer"].append({
                "label": unescape(channel.label) if channel.label is not None else None,
                "kind": channel.kind, "gain_db": mixer.db_from_gain(state["gain"]),
                "pan": pan, "mute": state.get("mute", False),
                "solo": state.get("solo", False),
            })

    blobs = {}
    for label, entry, _ in _preset_slots(song, entries):
        if entry in entries:
            data = song.read(entry)
            preset = vstpreset.parse_vstpreset(data)
            if not re.fullmatch(r"[0-9A-Fa-f]{32}", preset.class_id):
                raise ValueError("embedded preset has an invalid VST3 class id")
            filename = f"{len(blobs) + 1:03d}.vstpreset"
            blobs[filename] = data
            recipe["presets"].append({"label": label, "class_id": preset.class_id,
                                      "file": filename})

    root = _xml_root(song.read(SONG_ENTRY))
    for track, params in mixer.automation_regions(root):
        for param, regions in params.items():
            for entry in regions:
                if _is_envelope(entry) and entry in entries:
                    recipe["automation"].append({
                        "track": track, "param": param,
                        "points": _automation_points(song.read(entry), param),
                    })
    chord_track = song.chord_track(include_intervals=True)
    if chord_track and chord_track["events"]:
        recipe["chord_track"] = _chord_rows(chord_track)

    manifest = json.dumps(recipe, indent=2, ensure_ascii=False, allow_nan=False)
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    preset_dir = directory / "presets"
    manifest_path = directory / "recipe.json"
    if manifest_path.exists() or manifest_path.is_symlink():
        raise FileExistsError(manifest_path)
    preset_dir.mkdir()
    created = []
    try:
        for filename, data in blobs.items():
            path = preset_dir / filename
            with path.open("xb") as output:
                created.append(path)
                output.write(data)
        with manifest_path.open("x", encoding="utf-8") as output:
            created.append(manifest_path)
            output.write(manifest + "\n")
    except BaseException:
        for path in reversed(created):
            path.unlink()
        preset_dir.rmdir()
        raise
    return recipe


def _number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return float(value)


def _pan(value):
    pan = _number(value, "pan")
    if not 0 <= pan <= 1:
        raise ValueError("pan must be in 0..1")
    return pan


def _gain(db):
    return 0.0 if db is None else mixer.gain_from_db(_number(db, "volume"))


def _label_key(channel):
    return channel.kind, unescape(channel.label) if channel.label is not None else None


def _match(key, counts, targets, noun):
    if counts[key] > 1:
        raise ValueError(f"ambiguous {noun} in recipe")
    hits = targets[key]
    if not hits:
        raise ValueError(f"{noun} not found in target")
    if len(hits) > 1:
        raise ValueError(f"ambiguous {noun} in target")
    return hits[0]


def _record(report, category, ident, reason=None, **detail):
    row = {"category": category, **ident, **detail}
    if reason is None:
        report["applied"].append(row)
    else:
        report["skipped"].append({**row, "reason": reason})


def _mixer_plan(song, rows, entries, report):
    targets = defaultdict(list)
    text = song.read(MIXER_ENTRY).decode("utf-8") if MIXER_ENTRY in entries else ""
    channels = mixer.scan_channels(text)
    for i, channel in enumerate(channels):
        targets[_label_key(channel)].append(i)
    counts = Counter((row["kind"], row["label"]) for row in rows)
    settings = []
    for row in rows:
        key = row["kind"], row["label"]
        ident = {"kind": key[0], "label": key[1]}
        try:
            i = _match(key, counts, targets, "channel")
            channel = channels[i]
            current = channel.describe()
            setting = {"index": i}
            gain = mixer._f32(_gain(row["gain_db"]))
            if gain != mixer._f32(current["gain"]):
                setting["gain"] = gain
            if row["pan"] is not None:
                pan = _pan(row["pan"])
                tag_pan, panner_pan = _pan_state(text, channel, channels)
                if tag_pan is None:
                    raise ValueError("target channel has no pan control")
                stored = mixer._f32(mixer.pan_to_stored(pan))
                if any(stored != mixer._f32(mixer.pan_to_stored(p))
                       for p in (tag_pan, panner_pan)):
                    setting["pan"] = pan
            for flag in ("mute", "solo"):
                value = row[flag]
                if not isinstance(value, bool):
                    raise ValueError(f"{flag} must be a boolean")
                if value != current.get(flag, False):
                    if flag not in current:
                        raise ValueError(f"target channel has no {flag} control")
                    setting[flag] = value
            if len(setting) > 1:
                settings.append(setting)
            _record(report, "mixer", ident, changed=len(setting) > 1)
        except (KeyError, ValueError, OverflowError) as exc:
            _record(report, "mixer", ident, str(exc))
    if settings:
        updated, _ = mixer.apply_settings(text, settings)
        return {MIXER_ENTRY: updated.encode("utf-8")}
    return {}


def _read_preset(directory, filename):
    # Reject Windows drive/ADS syntax, separators and special device names
    # on every platform. Also keep resolved symlinks inside presets/.
    if (not isinstance(filename, str) or not filename.endswith(".vstpreset")
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', filename)
            or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³])",
                            filename.split(".")[0].rstrip())):
        raise ValueError("preset file must be a local .vstpreset filename")
    folder = directory.resolve() / "presets"
    if folder.resolve() != folder:
        raise ValueError("presets directory must be inside the recipe directory")
    try:
        path = (folder / filename).resolve()
        if path.parent != folder:
            raise ValueError("preset file resolves outside presets")
        if not path.is_file():
            raise ValueError("preset file not found")
        return path.read_bytes()
    except (OSError, RuntimeError) as exc:
        raise ValueError("preset file could not be read") from exc


def _preset_plan(song, rows, directory, entries, force, report):
    targets = defaultdict(list)
    slots = _preset_slots(song, entries)
    owners = Counter(entry for _, entry, _ in slots)
    for label, entry, class_id in slots:
        targets[label].append((entry, class_id))
    counts = Counter(row["label"] for row in rows)
    replacements = {}
    for row in rows:
        ident = {"label": row["label"]}
        try:
            entry, slot_class = _match(row["label"], counts, targets, "synth label")
            if entry not in entries:
                raise ValueError("target slot has no embedded .vstpreset")
            if owners[entry] != 1:
                raise ValueError("target preset entry is shared by multiple slots")
            data = _read_preset(directory, row["file"])
            donor_class = vstpreset.parse_vstpreset(data).class_id
            if not re.fullmatch(r"[0-9A-Fa-f]{32}", donor_class):
                raise ValueError("invalid VST3 class id")
            if donor_class != row["class_id"]:
                raise ValueError("class id mismatch between manifest and preset file")
            check = song._preset_transplant(entry, data, force)
            slot_mismatch = slot_class is not None and slot_class != donor_class.upper()
            if slot_mismatch and not force:
                raise ValueError("class id mismatch with target synth slot")
            changed = data != song.read(entry)
            if changed:
                replacements[entry] = data
            _record(report, "preset", ident, changed=changed, entry=entry,
                    forced=check["forced"] or slot_mismatch)
        except (KeyError, ValueError, struct.error) as exc:
            _record(report, "preset", ident, str(exc))
    return replacements


def _is_envelope(entry):
    return bool(entry and entry.startswith("Envelopes/") and entry.endswith(".envelopex"))


def _envelope_values(points, param):
    output = []
    for point in points:
        beat = _number(point["beat"], "beat")
        value = (mixer.env_from_gain(_gain(point["value"]))
                 if param == "volume" else mixer.pan_to_stored(_pan(point["value"])))
        output.append({"start": beat, "value": value})
    if output and output[0]["start"] != 0:
        raise ValueError("first automation point must start at beat 0")
    return output


def _automation_plan(song, rows, inventory, entries, report):
    root = _xml_root(song.read(SONG_ENTRY))
    tracks = Counter(t.name for t in song.tracks())
    donor_tracks = Counter(t["name"] for t in inventory)
    targets = defaultdict(list)
    for track, params in mixer.automation_regions(root):
        for param, regions in params.items():
            targets[track, param].extend(regions)
    references = Counter(el.get("url") for el in root.iter("Url"))
    counts = Counter((row["track"], row["param"]) for row in rows)
    replacements = {}
    for row in rows:
        track, param = row["track"], row["param"]
        ident = {"track": track, "param": param}
        try:
            if param not in ("volume", "pan"):
                raise ValueError("unsupported automation parameter")
            if donor_tracks[track] > 1 or tracks[track] > 1:
                raise ValueError("ambiguous track name")
            entry = _match((track, param), counts, targets, "automation region")
            if not _is_envelope(entry) or entry not in entries:
                raise ValueError("target region has no supported envelope entry")
            if references[f"media:///{entry}"] != 1:
                raise ValueError("target envelope is shared by multiple regions")
            current = song.read(entry)
            doc = xformat.parse(current)
            values = _envelope_values(row["points"], param)
            updated, count = song._automation_replacement(doc, values, allow_empty=True)
            previous = doc.get("events", [])
            planned = xformat.parse(updated)["events"]
            same = len(previous) == len(planned) and all(
                isinstance(a, dict) and "value" in a
                and a.get("start", 0) == b.get("start", 0)
                and math.isclose(a["value"], b["value"], rel_tol=1e-12)
                for a, b in zip(previous, planned)
            )
            if not same:
                replacements[entry] = updated
            _record(report, "automation", ident, changed=not same,
                    entry=entry, points=count)
        except (KeyError, ValueError, OverflowError, TypeError) as exc:
            _record(report, "automation", ident, str(exc))
    return replacements


def _chord_plan(song, rows, report):
    if not rows:
        _record(report, "chord_track", {}, "recipe chord track is empty")
        return {}
    current = song.chord_track(include_intervals=True)
    if current is None:
        _record(report, "chord_track", {}, "target has no chord track")
        return {}
    current_rows = _chord_rows(current)
    if len(rows) == len(current_rows) and all(
        {"intervals": existing["intervals"], **row} == existing
        for row, existing in zip(rows, current_rows)
    ):
        _record(report, "chord_track", {}, changed=False, events=len(rows))
        return {}
    try:
        built = []
        for row in rows:
            start = _number(row["start_beat"], "chord start")
            length = _number(row["length_beat"], "chord length")
            if start < 0 or length < 0 or type(row["type"]) is not int:
                raise ValueError("invalid chord time or type")
            if "intervals" in row:
                root = chords.fifths_of_name(row["root"])
                intervals = row["intervals"]
                if not isinstance(intervals, str) or re.search(
                    r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]",
                    intervals,
                ):
                    raise ValueError("invalid chord intervals")
            else:
                root, intervals = chords.encode_named_chord(row["root"], row["name"])
            built.append({"start_beats": start, "length_beats": length,
                          "root_fifths": root, "intervals": intervals,
                          "type": row["type"]})
        data = song._chord_track_replacement(built)
    except (KeyError, ValueError, TypeError) as exc:
        _record(report, "chord_track", {}, str(exc))
        return {}
    _record(report, "chord_track", {}, changed=True, events=len(rows))
    return {SONG_ENTRY: data}


def apply_recipe(source, dest, recipe_dir, dry_run=False, force=False) -> dict:
    """Plan or write a new .song and report matches, skips and CRC verification."""
    if type(dry_run) is not bool or type(force) is not bool:
        raise ValueError("dry_run and force must be booleans")
    directory = Path(recipe_dir).resolve()
    manifest_path = (directory / "recipe.json").resolve()
    if manifest_path.parent != directory:
        raise ValueError("recipe.json resolves outside the recipe directory")
    recipe = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(recipe, dict) or recipe.get("format") != FORMAT:
        raise ValueError("recipe format mismatch")
    if recipe.get("units") != UNITS:
        raise ValueError("recipe units mismatch")
    for section in ("tempo", "mixer", "presets", "automation", "tracks", "chord_track"):
        rows = recipe.get(section, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"recipe {section} must be a list of objects")

    report = {"dry_run": dry_run, "applied": [], "skipped": [], "verification": None}
    with SongFile(source) as song:
        names = [name for name, _, _ in song.entries()]
        entries = set(names)
        if len(names) != len(entries):
            raise ValueError("source .song contains duplicate ZIP entries")
        changes = _mixer_plan(song, recipe.get("mixer", []), entries, report)
        changes.update(_preset_plan(song, recipe.get("presets", []),
                                    directory, entries, force, report))
        changes.update(_automation_plan(song, recipe.get("automation", []),
                                        recipe.get("tracks", []), entries, report))
        if "chord_track" in recipe:
            changes.update(_chord_plan(song, recipe["chord_track"], report))
        if recipe.get("tempo"):
            _record(report, "tempo", {}, "tempo writing is not supported",
                    segments=len(recipe["tempo"]))
        # Match the verifier's CRC semantics, including identical entries.
        intended = sorted(name for name, data in changes.items()
                          if crc32(song.read(name)) != crc32(data))
        report["planned_entries"] = intended
        if not dry_run:
            song.resave_with_replacements(dest, changes)
            report["verification"] = _verify(source, dest, intended)
    return report
