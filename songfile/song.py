# -*- coding: utf-8 -*-
"""Reading of Studio One .song files (T-074, read side only).

A .song file is a ZIP container (83 entries in the T-068 reference song):
  - Song/song.xml            track / part structure (XML)
  - Performances/<track>/<track>(<n>).musicx   note data per music track
  - Devices/audiomixer.xml   channel gain / pan (plain XML attributes)
  - Envelopes/*.envelopex    automation (x-format, start/value pairs)
  - Presets/Synths/*.vstpreset  plugin state (opaque VST3 binary chunks)

Safety rule: this module never writes to the file it was opened from.
``resave_copy`` always writes to a *different* path and refuses to
overwrite the source path.
"""
import os
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from .musicx import parse_musicx, MusicPerformance


# HTML entities older Studio One versions wrote into song.xml; none
# of them are predefined XML entities, so map them to numeric
# character references before parsing (fallback path only).
_HTML_ENTITIES = {
    "nbsp": "#160", "copy": "#169", "reg": "#174", "trade": "#8482",
    "hellip": "#8230", "ndash": "#8211", "mdash": "#8212",
    "lsquo": "#8216", "rsquo": "#8217", "ldquo": "#8220",
    "rdquo": "#8221",
}


def _xml_root(data: bytes):
    text = data.decode("utf-8-sig")
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        import re
        # Older files use HTML entities such as &nbsp; that XML does
        # not define; rewrite the known ones as numeric references.
        text = re.sub(
            r"&(%s);" % "|".join(_HTML_ENTITIES),
            lambda m: "&%s;" % _HTML_ENTITIES[m.group(1)], text)
        # Studio One writes attribute prefixes such as x:id without
        # declaring the namespace. Declare every prefix that appears
        # in an attribute name on the root element, then parse again.
        prefixes = sorted(
            p for p in set(re.findall(
                r"\s([A-Za-z_][\w.-]*):[\w.-]+\s*=", text))
            if p not in ("xmlns", "xml")
            and "xmlns:%s=" % p not in text)
        if prefixes:
            decls = "".join(
                f' xmlns:{p}="urn:presonus:{p}"' for p in prefixes)
            text = re.sub(r"<([A-Za-z][\w:.-]*)", r"<\1" + decls,
                          text, count=1)
        return ET.fromstring(text)


_DRUM_TOKENS = {"drum", "drums", "kick", "snare", "hat", "hihat", "tom",
                "toms", "tam", "crash", "ride", "cymbal", "cymbals", "clap",
                "perc", "percussion", "shaker"}
_DRUM_SUBSTRINGS = ("ドラム", "太鼓", "ハット", "スネア", "キック", "タム",
                    "クラッシュ")


def _is_drum_folder(folder: str) -> bool:
    """True when a performance folder (= track) name denotes drums.

    Kit pieces are matched as whole name tokens ("5 KICK", "Tom-Low",
    "Hihat") so harmonic tracks like "Custom Synth" stay included;
    Japanese kit names are matched as substrings.
    """
    if any(s in folder for s in _DRUM_SUBSTRINGS):
        return True
    tokens = "".join(c if c.isalnum() else " " for c in folder.lower()).split()
    return any(t in _DRUM_TOKENS for t in tokens)


_ATTACHMENT_FOLDERS = {"アタッチメント", "Attachments", "Attachment"}


def _is_attachment_folder(folder: str) -> bool:
    """True for the .song container's attachment performances.

    These belong to the Scratch Pad / attached material, not to the
    main timeline (confirmed by the song owner, 2026-11-29): trial
    copies and leftovers that can sit in another key or arrangement
    version. Across 10 real songs, analyses dominated by attachment
    notes degraded measurably, so they are excluded by default.
    """
    return folder in _ATTACHMENT_FOLDERS


@dataclass
class Track:
    name: str
    media_type: str
    track_number: int
    muted: bool = False
    solo: bool = False
    parts: list = field(default_factory=list)  # MusicPart names on this track



@dataclass
class Channel:
    kind: str          # AudioTrackChannel / AudioSynthChannel / ...
    name: str          # e.g. "Channel07"
    label: str         # display label, usually the track name
    gain: float        # linear gain (1.0 = 0 dB)
    pan: float = None  # 0.0 = left, 0.5 = centre, 1.0 = right; None if the
                       # channel element carries no pan attribute (e.g. outputs)
    muted: bool = False
    solo: bool = False


class SongFile:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self._zip = zipfile.ZipFile(self.path)
        self._names = self._zip.namelist()

    # -- container ------------------------------------------------------
    def entries(self):
        """List of (name, uncompressed size, compressed size) for all entries."""
        return [(i.filename, i.file_size, i.compress_size)
                for i in self._zip.infolist()]

    def read(self, name: str) -> bytes:
        return self._zip.read(name)

    def close(self):
        self._zip.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- tracks and parts (Song/song.xml) -------------------------------
    def tracks(self):
        root = _xml_root(self.read("Song/song.xml"))
        tracks = []
        for el in root.iter("MediaTrack"):
            parts = [p.get("name") for p in el.iter("MusicPart")]
            tracks.append(Track(
                name=el.get("name"),
                media_type=el.get("mediaType"),
                track_number=int(el.get("trackNumber") or 0),
                muted=el.get("mute") == "1",
                parts=parts,
            ))
        return tracks

    def music_tracks(self):
        return [t for t in self.tracks() if t.media_type == "Music"]

    # -- note data (Performances/*.musicx) ------------------------------
    def performance_names(self):
        return [n for n in self._names
                if n.startswith("Performances/") and n.endswith(".musicx")]

    def performances(self):
        """Dict of entry name -> MusicPerformance, in container order."""
        result = {}
        for name in self.performance_names():
            result[name] = parse_musicx(self.read(name))
        return result

    def note_counts(self):
        """Dict of entry name -> number of notes."""
        return {name: len(perf.notes)
                for name, perf in self.performances().items()}

    # -- mixer (Devices/audiomixer.xml) ---------------------------------
    def channels(self):
        from . import mixer

        root = _xml_root(self.read("Devices/audiomixer.xml"))
        channels = []
        for el in root.iter():
            if el.tag.endswith("Channel") and el.get("gain") is not None:
                channels.append(Channel(
                    kind=el.tag,
                    name=el.get("name"),
                    label=el.get("label"),
                    gain=float(el.get("gain")),
                    # The file stores pan inverted; report the intuitive
                    # scale (0 = left, 1 = right). See songfile.mixer.
                    pan=(mixer.pan_from_stored(float(el.get("pan")))
                         if el.get("pan") is not None else None),
                    muted=el.get("mute") == "1",
                    solo=el.get("solo") == "1",
                ))
        return channels

    # -- resave (write side of the read stage: container integrity) -----
    def resave_copy(self, dest_path):
        """Write a new .song containing byte-identical entries.

        Returns the destination path. Refuses to write over the source
        file or over an existing file.
        """
        dest = os.path.abspath(dest_path)
        if dest == self.path:
            raise ValueError("refusing to overwrite the source .song")
        if os.path.exists(dest):
            raise FileExistsError(f"destination already exists: {dest}")
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
            for info in self._zip.infolist():
                out.writestr(info.filename, self._zip.read(info.filename))
        return dest

    def resave_with_replacements(self, dest_path, replacements: dict):
        """Write a new .song with some entries replaced by new bytes.

        ``replacements`` maps entry name -> bytes. Every key must name an
        existing entry. Same safety rules as resave_copy: the source and
        existing files are never overwritten.
        """
        dest = os.path.abspath(dest_path)
        if dest == self.path:
            raise ValueError("refusing to overwrite the source .song")
        if os.path.exists(dest):
            raise FileExistsError(f"destination already exists: {dest}")
        names = {i.filename for i in self._zip.infolist()}
        unknown = set(replacements) - names
        if unknown:
            raise KeyError(f"no such entries in .song: {sorted(unknown)}")
        # Exclusive creation also covers a destination created after the check.
        output = open(dest, "xb")
        try:
            with output, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as out:
                for info in self._zip.infolist():
                    data = replacements.get(info.filename)
                    if data is None:
                        data = self._zip.read(info.filename)
                    out.writestr(info.filename, data)
        except BaseException:
            os.unlink(dest)
            raise
        return dest

    def edited_copy(self, dest_path, edits: dict):
        """Write a new .song with editing operations applied to performances.

        ``edits`` maps a performance entry name (see performance_names())
        to a list of operation dicts for songfile.editing.apply_operations.
        All operations are applied in memory first; the file is written
        only when every operation succeeds. Returns {name: [op results]}.
        Same overwrite protections as resave_copy.
        """
        from . import editing, xformat

        replacements = {}
        results = {}
        for name, operations in edits.items():
            doc = xformat.parse(self.read(name))
            results[name] = editing.apply_operations(doc, operations)
            replacements[name] = xformat.dump(doc)
        self.resave_with_replacements(dest_path, replacements)
        return results

    # -- mixer writing (Devices/audiomixer.xml) --------------------------

    def mixer_copy(self, dest_path, settings):
        """Write a new .song with mixer gain/pan settings applied.

        ``settings`` is a list of selector+value dicts for
        songfile.mixer.apply_settings. Only Devices/audiomixer.xml
        changes. Returns the per-setting result list. Same overwrite
        protections as resave_copy.
        """
        replacements, results = self._mixer_plan(settings)
        self.resave_with_replacements(dest_path, replacements)
        return results

    def _mixer_plan(self, settings):
        from . import mixer

        entry = "Devices/audiomixer.xml"
        text = self.read(entry).decode("utf-8")
        new_text, results = mixer.apply_settings(text, settings)
        return {entry: new_text.encode("utf-8")}, results

    def fader_automation(self) -> dict:
        """Track name -> {param: point count} for channel fader automation.

        A count above 1 means real automation exists; a single point is
        the flat default every channel carries.
        """
        from . import mixer, xformat

        root = _xml_root(self.read("Song/song.xml"))
        by_track = mixer.automation_by_track(root)
        out = {}
        for name, params in by_track.items():
            counts = {}
            for param, entry in params.items():
                count = None
                if entry:
                    try:
                        doc = xformat.parse(self.read(entry))
                        count = len(doc.get("events", []))
                    except Exception:
                        count = None
                counts[param] = count
            out[name] = counts
        return out

    # -- fader automation (C series) ------------------------------------
    # Points live in the track's .envelopex entry (see
    # mixer.automation_by_track). Times are beats, like .musicx.
    # Volume values use the envelope domain (mixer.env_from_gain);
    # pan values use the file's stored scale (mixer.pan_to_stored at
    # the caller's boundary when an intuitive scale is wanted).

    def _automation_doc(self, track_name, param):
        from . import mixer, xformat

        if param not in ("volume", "pan"):
            raise ValueError(f"param must be 'volume' or 'pan': {param!r}")
        root = _xml_root(self.read("Song/song.xml"))
        by_track = mixer.automation_by_track(root)
        if track_name not in by_track:
            raise KeyError(
                f"no automation for track {track_name!r}; tracks with "
                f"automation: {sorted(by_track)}")
        entry = by_track[track_name].get(param)
        if not entry:
            raise KeyError(
                f"track {track_name!r} has no {param} automation region; "
                f"it carries: {sorted(by_track[track_name])}")
        if entry not in self._names:
            raise KeyError(f"envelope entry missing from file: {entry}")
        return entry, xformat.parse(self.read(entry))

    def automation(self, track_name, param="volume") -> dict:
        """Read one track's fader-automation points.

        Returns {track, param, entry, bipolar, points} where each point
        is {start, value}; the first point's start is None (it is the
        initial value, held from time zero). Times are beats. Volume
        values are envelope-domain (see mixer.env_from_gain); pan
        values are on the stored scale (1.0 = left, 0.0 = right).
        """
        entry, doc = self._automation_doc(track_name, param)
        points = []
        for ev in doc.get("events", []):
            if not isinstance(ev, dict) or "value" not in ev:
                continue
            points.append({"start": ev.get("start"),
                           "value": float(ev["value"])})
        return {"track": track_name, "param": param, "entry": entry,
                "bipolar": bool(doc.get("bipolar")),
                "points": points}

    def health_report(self, include_harmony=False):
        """Per-song diagnostics (G2): ranges, counts and flags.

        Flags are observations, not judgements: an empty performance,
        notes outside the piano range, same-pitch overlaps, extreme
        channel gains, and (best effort, matched by channel label)
        muted channels whose track still carries notes.
        """
        from . import mixer as _mixer

        flags = []

        def flag(level, kind, detail):
            flags.append({"level": level, "kind": kind,
                          "detail": detail})

        perf_rows = []
        noted_labels = set()
        for t in self.tracks():
            if t.parts:
                noted_labels.add(t.name)
        total_notes = 0
        for entry, perf in self.performances().items():
            notes = perf.notes
            total_notes += len(notes)
            label = entry.split("/")[1] if "/" in entry else entry
            row = {"performance": label, "notes": len(notes)}
            if not notes:
                flag("info", "empty_performance",
                     "%s has no notes" % label)
            else:
                pitches = [n.pitch for n in notes]
                row["pitch_min"] = min(pitches)
                row["pitch_max"] = max(pitches)
                row["velocity_max"] = max(n.velocity for n in notes)
                row["end_beat"] = max(n.start + n.length for n in notes)
                extreme = [n for n in notes
                           if n.pitch < 21 or n.pitch > 108]
                if extreme:
                    flag("warn", "pitch_out_of_range",
                         "%s: %d notes outside A0-C8 (min %d, max %d)"
                         % (label, len(extreme), min(pitches),
                            max(pitches)))
                by_pitch = {}
                for n in notes:
                    by_pitch.setdefault(n.pitch, []).append(n)
                overlaps = 0
                for pitch, group in by_pitch.items():
                    group.sort(key=lambda n: n.start)
                    for a, b in zip(group, group[1:]):
                        if b.start < a.start + a.length - 1e-9:
                            overlaps += 1
                row["overlaps"] = overlaps
                if overlaps:
                    flag("info", "note_overlaps",
                         "%s: %d same-pitch overlaps" % (label, overlaps))
            perf_rows.append(row)

        channel_rows = []
        try:
            channels = self.channels()
        except Exception:
            channels = []
        for ch in channels:
            gain_db = _mixer.db_from_gain(ch.gain)
            if gain_db is None:  # gain 0.0 is silence, not a number
                gain_db = -120.0
            channel_rows.append({
                "label": ch.label, "kind": ch.kind,
                "gain_db": round(gain_db, 2),
                "pan": (None if ch.pan is None
                        else _mixer.pan_from_stored(ch.pan)),
                "muted": ch.muted, "solo": ch.solo})
            if gain_db > 6.0 or gain_db < -40.0:
                flag("info", "extreme_gain",
                     "%s gain is %+.1f dB" % (ch.label, gain_db))
            if ch.muted and ch.label in noted_labels:
                flag("warn", "muted_with_notes",
                     "%s is muted in the mixer but its track has parts"
                     % ch.label)

        report = {
            "path": self.path,
            "total_notes": total_notes,
            "performances": perf_rows,
            "channels": channel_rows,
            "flags": flags,
        }
        if include_harmony:
            from . import chords as chord_mod

            analysis = self.chord_analysis()
            notes = self.harmonic_notes()
            findings = chord_mod.non_chord_tones(
                notes, analysis["segments"], analysis["sec_per_beat"],
                analysis["key"])
            out_count = sum(1 for f in findings if f["kind"] == "out")
            report["harmony"] = {
                "key": analysis["key"].name,
                "bpm": analysis["bpm"],
                "note_count": analysis["note_count"],
                "non_chord_tones": len(findings),
                "out_of_key": out_count,
            }
            if analysis["note_count"]:
                ratio = len(findings) / analysis["note_count"]
                if ratio > 0.25:
                    flag("info", "many_non_chord_tones",
                         "%.0f%% of notes fall outside the estimated "
                         "chords" % (100.0 * ratio))
        return report

    def set_automation_copy(self, dest_path, track_name, param, points):
        """Write a new .song with one track's automation replaced.

        ``points`` is a list of {value, start} dicts in envelope units
        (beats for start). The first point may omit ``start`` (the
        initial value); the rest must carry one and are written in
        start order. Only the track's .envelopex entry changes.
        Returns {track, param, entry, points_written}.
        """
        entry, doc = self._automation_doc(track_name, param)
        data, count = self._automation_replacement(doc, points)
        self.resave_with_replacements(dest_path, {entry: data})
        return {"track": track_name, "param": param, "entry": entry,
                "points_written": count}

    @staticmethod
    def _automation_replacement(doc, points, *, allow_empty=False):
        from math import isfinite

        from . import xformat

        if not points and not allow_empty:
            raise ValueError("points must not be empty")
        norm = []
        for i, p in enumerate(points):
            value = float(p["value"])
            if not 0.0 <= value <= 1.0:
                raise ValueError(
                    f"automation value out of range 0..1: {value}")
            start = p.get("start")
            if start is not None:
                start = float(start)
                if not isfinite(start) or start < 0:
                    raise ValueError(f"invalid automation start: {start}")
            elif i != 0:
                raise ValueError("only the first point may omit start")
            norm.append((start, value))
        rest = sorted(norm[1:], key=lambda sv: sv[0])
        if any(s is None for s, _v in rest):
            raise ValueError("only the first point may omit start")
        events = [{"value": norm[0][1]}] if norm else []
        for s, v in rest:
            # The DAW serialises a point at beat 0 without a start
            # member (measured in the C-series DAW roundtrip: a
            # written {start: 0} point came back start-less, values
            # bit-exact). Write it the same way.
            if s == 0.0:
                events.append({"value": v})
            else:
                events.append({"start": s, "value": v})
        new_doc = dict(doc)
        new_doc["events"] = events
        return xformat.dump(new_doc), len(events)

    def fade_automation_copy(self, dest_path, track_name, param,
                             from_value, to_value, start, end,
                             steps=16, curve="linear"):
        """Write a fade: hold ``from_value`` until ``start`` (beats),
        then ramp to ``to_value`` at ``end``. Envelope units; replaces
        the track's whole automation for ``param``."""
        from .editing import curve_points

        generated = curve_points(from_value, to_value, start, end,
                                 steps=steps, curve=curve)
        points = [{"value": float(from_value)}]
        points += [{"start": p.start, "value": p.value}
                   for p in generated]
        result = self.set_automation_copy(dest_path, track_name, param,
                                          points)
        result.update({"from_value": float(from_value),
                       "to_value": float(to_value),
                       "start": float(start), "end": float(end),
                       "curve": curve})
        return result

    def ducking_copy(self, dest_path, track_name, source_performance,
                     depth, attack=0.05, release=1.0, base=None,
                     pitch=None):
        """Draft volume ducking: dip ``track_name``'s volume at every
        note of ``source_performance`` (optionally one ``pitch``).

        All values are envelope units. ``base`` defaults to the track's
        current first envelope value, or its static gain converted
        when it has no points yet. Each hit dips to base - depth,
        starting ``attack`` beats before the hit and recovering
        ``release`` beats after it. Returns a summary including the
        number of hits and points written.
        """
        from . import mixer

        entry, doc = self._automation_doc(track_name, "volume")
        if base is None:
            events = [e for e in doc.get("events", [])
                      if isinstance(e, dict) and "value" in e]
            if events:
                base = float(events[0]["value"])
            else:
                base = None
                for ch in self.channels():
                    if ch.label == track_name:
                        base = mixer.env_from_gain(ch.gain)
                        break
                if base is None:
                    raise ValueError(
                        "base could not be derived (no envelope points "
                        "and no channel with this label); pass base")
        base = float(base)
        depth = float(depth)
        if depth <= 0:
            raise ValueError(f"depth must be > 0: {depth}")
        dip = max(0.0, base - depth)
        matched = [perf for name, perf in self.performances().items()
                   if name == source_performance
                   or ("/" in name
                       and name.split("/")[1] == source_performance)]
        if not matched:
            raise KeyError(
                f"no performance named {source_performance!r}")
        times = sorted({round(n.start, 6)
                        for perf in matched for n in perf.notes
                        if pitch is None or n.pitch == pitch})
        if not times:
            raise ValueError(
                f"no notes in performance {source_performance!r}"
                + ("" if pitch is None else f" at pitch {pitch}"))
        candidates = []
        for t in times:
            if t - attack > 0:
                candidates.append((t - attack, base, 0))
            candidates.append((t, dip, 1))
            candidates.append((t + release, base, 0))
        candidates.sort(key=lambda c: (c[0], -c[2]))
        points = [{"value": base}]
        last_start = None
        for start, value, _prio in candidates:
            if last_start is not None and start - last_start < 0.005:
                # Too close to the previous timed point: a dip wins.
                if value < points[-1]["value"]:
                    points[-1]["value"] = value
                continue
            points.append({"start": start, "value": value})
            last_start = start
        result = self.set_automation_copy(dest_path, track_name,
                                          "volume", points)
        result.update({"hits": len(times), "base": base, "dip": dip,
                       "source_performance": source_performance})
        return result

    def channel_settings(self, selector) -> dict:
        """One mixer's channel as a settings dict (C5 helper).

        ``selector`` follows mixer.apply_settings (index / label /
        kind+name). Returns the describe() dict: kind, name, label,
        gain, pan (intuitive scale) and mute / solo when present.
        """
        from . import mixer

        text = self.read("Devices/audiomixer.xml").decode("utf-8")
        channel = mixer._select(mixer.scan_channels(text), selector)
        return channel.describe()


    # -- plugin presets (Presets/*.vstpreset) ----------------------------

    def preset_names(self):
        return [n for n in self._names
                if n.startswith("Presets/") and n.endswith(".vstpreset")]

    def presets(self):
        """Preset entries with their VST3 class id and the name of the
        registered preset driver that can edit them (None = the state
        format is not editable by any driver yet)."""
        from . import preset_drivers, vstpreset

        out = []
        for name in self.preset_names():
            data = self.read(name)
            info = {"name": name, "size": len(data),
                    "class_id": None, "driver": None}
            try:
                preset = vstpreset.parse_vstpreset(data)
                info["class_id"] = preset.class_id
                driver = preset_drivers.find_driver(
                    preset.class_id, preset.chunk_bytes("Comp"))
                info["driver"] = driver.name if driver else None
            except Exception as exc:  # unparsable entry: report, don't fail
                info["error"] = str(exc)
            out.append(info)
        return out

    def _preset_driver(self, name):
        from . import preset_drivers, vstpreset

        preset = vstpreset.parse_vstpreset(self.read(name))
        driver = preset_drivers.find_driver(
            preset.class_id, preset.chunk_bytes("Comp"))
        if driver is None:
            raise KeyError(f"no preset driver can edit {name!r}")
        return preset, driver

    def preset_params(self, name):
        """All editable parameters of one preset entry (driver format)."""
        preset, driver = self._preset_driver(name)
        return driver.list_params(preset.chunk_bytes("Comp"))

    def preset_copy(self, dest_path, name, changes):
        """Write a new .song with preset parameter changes applied.

        ``changes`` is a list of {"path", "key", "value", "occurrence"?}
        dicts for the entry's preset driver, applied in order. Only the
        one preset entry changes. Returns the per-change result list.
        Same overwrite protections as resave_copy.
        """
        from . import vstpreset

        preset, driver = self._preset_driver(name)
        comp = preset.chunk_bytes("Comp")
        results = []
        for change in changes:
            comp, info = driver.set_param(
                comp, change["path"], change["key"], change["value"],
                change.get("occurrence", 0))
            results.append(info)
        new_preset = preset.rebuild({"Comp": comp})
        self.resave_with_replacements(dest_path, {name: new_preset})
        return results

    def preset_transplant_copy(self, dest_path, name, donor_bytes,
                               force=False):
        """Write a new .song with one preset entry replaced wholesale
        by a donor .vstpreset (from another song or a preset file).

        This is the only way to "edit" plugins whose state is opaque
        binary (e.g. Kontakt): a state built on screen in one song is
        carried into another. Safety: the donor's VST3 class id must
        equal the target entry's, unless ``force`` is given — a state
        blob for a different plugin cannot load. The entry NAME in the
        target song is kept; only its content is replaced. Same
        overwrite protections as resave_copy.
        """
        result = self._preset_transplant(name, donor_bytes, force)
        self.resave_with_replacements(dest_path, {name: donor_bytes})
        return result

    def _preset_transplant(self, name, donor_bytes, force=False):
        from . import vstpreset

        target = vstpreset.parse_vstpreset(self.read(name))
        donor = vstpreset.parse_vstpreset(donor_bytes)
        if target.class_id != donor.class_id and not force:
            raise ValueError(
                f"class id mismatch: target {target.class_id} vs donor "
                f"{donor.class_id} (pass force=True to override)")
        return {"class_id": donor.class_id,
                "size_before": len(self.read(name)),
                "size_after": len(donor_bytes),
                "forced": bool(force and target.class_id != donor.class_id)}


    # -- tempo / signature / chord track (Song/song.xml) -----------------

    def tempo_segments(self):
        """[(start_beat, sec_per_beat)] from the TempoMap, sorted.

        The TempoMapSegment ``tempo`` attribute is the beat period in
        seconds (verified against the reference song: 0.4288 s/beat
        = 139.9 BPM).
        """
        root = _xml_root(self.read("Song/song.xml"))
        out = []
        for el in root.iter("TempoMapSegment"):
            out.append((float(el.get("start")), float(el.get("tempo"))))
        return sorted(out)

    def sec_per_beat(self):
        segs = self.tempo_segments()
        return segs[0][1] if segs else None

    def bpm(self):
        spb = self.sec_per_beat()
        return 60.0 / spb if spb else None

    def time_signature(self):
        """(numerator, denominator) of the first TimeSignatureMap
        segment, or None."""
        root = _xml_root(self.read("Song/song.xml"))
        for el in root.iter("TimeSignatureMapSegment"):
            return (int(el.get("numerator")), int(el.get("denominator")))
        return None

    def key_fifths(self):
        """The KeySignatureMap root: a circle-of-fifths index
        (1 = G major / E minor), or 0 when unset. The scale string
        ("major" / "minor" / "") is returned alongside as [1]."""
        root = _xml_root(self.read("Song/song.xml"))
        for el in root.iter("KeySignatureMap"):
            for attr in el:
                if attr.get("root") is not None:
                    return (int(attr.get("root")),
                            attr.get("scale") or "")
        return (0, "")

    def chord_track(self, *, include_intervals=False):
        """The ChordTrack of song.xml, decoded (T-201 A5).

        Event times are stored in beats; seconds use the song's
        (first) tempo segment. Roots are circle-of-fifths indexes;
        each event carries its spelled name ("Bbm7") built the same
        way the DAW displays it. See songfile.chords for the format
        notes. In songs where no chords were entered or detected,
        the element exists but the event list is empty. Set
        include_intervals to retain the original interval encoding.
        """
        from . import chords as chord_mod

        root = _xml_root(self.read("Song/song.xml"))
        spb = self.sec_per_beat()
        for el in root.iter("ChordTrack"):
            events = []
            for child in el:
                if child.tag != "ChordEvent":
                    continue
                chord_attr = None
                for sub in child:
                    if sub.get("root") is not None:
                        chord_attr = sub
                if chord_attr is None:
                    continue
                fifths = int(chord_attr.get("root"))
                tones = set()
                extra = {}
                intervals = chord_attr.get("intervals", "")
                slots = intervals.split()
                # Two interval encodings exist in the wild: the "FF"
                # form (FF = chord tone, a bare digit = added tone in
                # extra) and a degree form (each slot holds its scale
                # degree: 1, 3, 5, ...), seen on detected chord
                # tracks saved by newer versions.
                degree_format = "FF" not in slots
                for i, v in enumerate(slots):
                    if v == "FF":
                        tones.add(i)
                    elif v != "0":
                        if degree_format:
                            tones.add(i)
                        else:
                            extra[i] = v
                start_b = float(child.get("start"))
                # Some songs store chord events without a length
                # (open-ended final event); treat as zero-length.
                length_b = float(child.get("length") or 0)
                events.append({
                    "start_beats": start_b,
                    "length_beats": length_b,
                    "start_sec": start_b * spb if spb else None,
                    "length_sec": length_b * spb if spb else None,
                    "root_fifths": fifths,
                    "root": chord_mod.fifths_name(fifths),
                    "pitch_class": chord_mod.pc_of_fifths(fifths),
                    "type": int(chord_attr.get("type") or 0),
                    "tones": sorted(tones),
                    "extra": extra,
                    "name": chord_mod.decode_chord_name(
                        fifths, tones, extra),
                })
                if include_intervals:
                    events[-1]["intervals"] = intervals
            events.sort(key=lambda e: e["start_beats"])
            return {"attributes": dict(el.attrib), "events": events}
        return None

    def write_chord_track_copy(self, dest_path, events=None):
        """Write a new .song whose ChordTrack holds ``events``.

        ``events`` is a list of dicts with start_beats, length_beats,
        root_pc (pitch class) and quality (a CHORD_TEMPLATES key);
        when omitted, the events come from this song's own chord
        analysis, with consecutive identical chords merged. Only
        Song/song.xml changes. Returns the events written (with
        their spelled names). Same overwrite protections as
        resave_copy.
        """
        from . import chords as chord_mod

        key_fifths, _scale = self.key_fifths()
        if events is None:
            spb = self.sec_per_beat()
            if not spb:
                raise ValueError("song has no tempo map")
            analysis = self.chord_analysis()
            merged = []
            for seg in analysis["segments"]:
                if seg.root is None:
                    continue
                start_b = seg.start_sec / spb
                length_b = seg.length_sec / spb
                if (merged and merged[-1]["root_pc"] == seg.root
                        and merged[-1]["quality"] == seg.quality
                        and abs(merged[-1]["start_beats"]
                                + merged[-1]["length_beats"]
                                - start_b) < 1e-6):
                    merged[-1]["length_beats"] += length_b
                else:
                    merged.append({"start_beats": start_b,
                                   "length_beats": length_b,
                                   "root_pc": seg.root,
                                   "quality": seg.quality})
            events = merged
        built = []
        for ev in events:
            fifths, iv_str, ctype = chord_mod.encode_chord_event(
                ev["root_pc"], ev["quality"], key_fifths)
            built.append({
                "start_beats": float(ev["start_beats"]),
                "length_beats": float(ev["length_beats"]),
                "root_fifths": fifths, "intervals": iv_str,
                "type": ctype,
                "name": chord_mod.decode_chord_name(
                    fifths,
                    {i for i, v in enumerate(iv_str.split())
                     if v == "FF"},
                    {i: v for i, v in enumerate(iv_str.split())
                     if v not in ("FF", "0")}),
            })
        data = self._chord_track_replacement(built)
        self.resave_with_replacements(dest_path, {"Song/song.xml": data})
        return sorted(built, key=lambda e: e["start_beats"])

    def _chord_track_replacement(self, events):
        import re

        # The DAW stores events in descending start order.
        chunks = []
        for ev in sorted(events, key=lambda e: -e["start_beats"]):
            intervals = escape(ev["intervals"], {
                '"': "&quot;", "\t": "&#9;", "\n": "&#10;", "\r": "&#13;",
            })
            chunks.append(
                '\n\n\t\t\t\t<ChordEvent start="%s" timeFormat="2" '
                'length="%s">\n\n\t\t\t\t\t<Attributes x:id="chord" '
                'root="%d" intervals="%s" type="%d"/>\n\n\t\t\t\t'
                '</ChordEvent>' % (
                    repr(ev["start_beats"]), repr(ev["length_beats"]),
                    ev["root_fifths"], intervals, ev["type"]))
        text = self.read("Song/song.xml").decode("utf-8")
        m = re.search(r"<ChordTrack\b[^>]*>(.*?)</ChordTrack>",
                      text, re.S)
        if not m:
            if re.search(r"<ChordTrack\b[^>]*/>", text):
                raise ValueError(
                    "ChordTrack is self-closing; cannot add events")
            raise ValueError("no ChordTrack element in song.xml")
        inner = m.group(1)
        # Drop every existing ChordEvent element (and the whitespace
        # glued to it), keep all other children (UID, any extra
        # Attributes) exactly where they are, then insert the new
        # events right after the track Attributes.
        stripped = re.sub(
            r"\s*<ChordEvent\b[^>]*>.*?</ChordEvent>", "", inner,
            flags=re.S)
        head_m = re.search(r"<Attributes\b[^>]*/>", stripped)
        if not head_m:
            raise ValueError("ChordTrack has no Attributes element")
        cut = head_m.end()
        new_inner = (stripped[:cut] + "".join(chunks)
                     + stripped[cut:])
        new_text = text[:m.start(1)] + new_inner + text[m.end(1):]
        return new_text.encode("utf-8")

    # -- chord analysis (T-201, A-series) --------------------------------

    def harmonic_notes(self, exclude_drums: bool = True,
                       exclude_attachments: bool = True):
        """Merged (start, length, pitch) across all performances,
        in seconds.

        Drum tracks are skipped when exclude_drums is set: their
        pitches are kit pieces, not harmony. Detection is by the
        performance folder (= track) name: kit-piece names such as
        "Kick", "5 Snare 1", "Hihat", "Tom-Low" count as drums, not
        only folders literally named "drum"/"ドラム" (real songs
        split the kit into per-piece tracks; missing them polluted
        the key/chord estimates with e.g. the kick's pitch class).
        Attachment performances (Scratch Pad material, not the main
        timeline) are skipped when exclude_attachments is set.
        .musicx note times are stored in beats (verified against
        the DAW's own note readout in T-201's accuracy check), so
        they are converted with the song's sec_per_beat. Parts are
        assumed to start at 0 (true for the reference songs, whose
        MusicParts carry no start offset).
        """
        spb = self.sec_per_beat() or 1.0
        notes = []
        for name in self.performance_names():
            parts = name.split("/")
            folder = parts[1] if len(parts) > 2 else ""
            if exclude_drums and _is_drum_folder(folder):
                continue
            if exclude_attachments and _is_attachment_folder(folder):
                continue
            perf = parse_musicx(self.read(name))
            notes.extend((n.start * spb, n.length * spb, n.pitch)
                         for n in perf.notes)
        notes.sort()
        return notes

    def chord_analysis(self, segment_beats: float = None,
                       exclude_drums: bool = True,
                       exclude_attachments: bool = True) -> dict:
        """Key estimate + per-segment chord progression (A1/A2)."""
        from . import chords as chord_mod

        spb = self.sec_per_beat()
        if spb is None:
            raise ValueError("song has no TempoMap")
        num, _den = self.time_signature() or (4, 4)
        notes = self.harmonic_notes(exclude_drums=exclude_drums,
                                    exclude_attachments=exclude_attachments)
        key = chord_mod.estimate_key(notes)
        segments = chord_mod.analyze_segments(
            notes, spb, beats_per_bar=num, segment_beats=segment_beats)
        return {"sec_per_beat": spb, "bpm": 60.0 / spb,
                "time_signature": (num, _den), "key": key,
                "segments": segments, "note_count": len(notes)}

    def write_notes_copy(self, dest_path, performance_name, note_dicts):
        """Append generated notes to one performance in a new copy.

        ``note_dicts`` are {start, pitch, length, velocity} dicts in
        seconds (the output shape of songfile.chords.guide_notes /
        pattern_notes); they are converted to the .musicx beat
        timebase before writing. Returns the apply_operations
        results. Same overwrite protections as resave_copy.
        """
        spb = self.sec_per_beat() or 1.0
        ops = []
        for nd in note_dicts:
            nd = dict(nd)
            nd["start"] = nd["start"] / spb
            nd["length"] = nd["length"] / spb
            ops.append({"op": "add_note", **nd})
        return self.edited_copy(dest_path, {performance_name: ops})

    def transpose_copy(self, dest_path, semitones: int,
                       performance_name: str = None) -> dict:
        """Transpose all notes (or one performance's) in a new copy.

        Raises before writing anything if any note would leave the
        0..127 pitch range. Returns {performance: notes transposed}.
        """
        from . import chords as chord_mod

        names = ([performance_name] if performance_name
                 else self.performance_names())
        edits = {}
        counts = {}
        for name in names:
            perf = parse_musicx(self.read(name))
            ops = []
            for n in perf.notes:
                new_pitch = chord_mod.transpose_pitch(n.pitch, semitones)
                ops.append({"op": "update_note", "note_id": n.note_id,
                            "pitch": new_pitch})
            edits[name] = ops
            counts[name] = len(ops)
        self.edited_copy(dest_path, edits)
        return counts

    def chord_snap_copy(self, dest_path, performance_name,
                        include_scale: bool = False) -> dict:
        """Snap one performance's non-chord tones to the nearest chord
        tone, in a new copy (A4 write side).

        Only findings of kind "out" (outside chord AND key scale) are
        snapped by default; scale passing tones are kept unless
        include_scale is set. Returns {"snapped": [...], "count": n}.
        """
        from . import chords as chord_mod

        analysis = self.chord_analysis()
        spb = analysis["sec_per_beat"]
        perf = parse_musicx(self.read(performance_name))
        notes = [(n.start * spb, n.length * spb, n.pitch)
                 for n in perf.notes]
        findings = chord_mod.non_chord_tones(
            notes, analysis["segments"], spb, analysis["key"])
        id_by_key = {(n.start * spb, n.pitch): n.note_id
                     for n in perf.notes}
        ops = []
        snapped = []
        for f in findings:
            if f["kind"] == "scale" and not include_scale:
                continue
            if f["nearest_chord_pitch"] is None:
                continue
            nid = id_by_key.get((f["start"], f["pitch"]))
            if nid is None:
                continue
            ops.append({"op": "update_note", "note_id": nid,
                        "pitch": f["nearest_chord_pitch"]})
            snapped.append({**f, "note_id": nid,
                            "new_pitch": f["nearest_chord_pitch"]})
        if ops:
            self.edited_copy(dest_path, {performance_name: ops})
        return {"snapped": snapped, "count": len(ops)}

    # ------------------------------------------------------ B series
    # Note transforms (B1-B6, B9, B10) work on the raw beat timebase
    # of one performance and always write a fresh copy. Performances
    # in the legacy format (notes without noteId) cannot be edited
    # surgically; those raise instead of writing a corrupt file.

    def _perf_note_dicts(self, performance_name):
        from . import xformat

        doc = xformat.parse(self.read(performance_name))
        legacy = 0
        for e in doc.get("events", []):
            if isinstance(e, dict) and {"start", "pitch", "length",
                                        "velocity"}.issubset(e.keys()) \
                    and "noteId" not in e:
                legacy += 1
        if legacy:
            raise ValueError(
                f"{performance_name}: {legacy} notes use the legacy "
                "format without noteId; editing is not supported for "
                "this performance")
        perf = parse_musicx(self.read(performance_name))
        return [{"start": n.start, "pitch": n.pitch,
                 "length": n.length, "velocity": n.velocity}
                for n in perf.notes]

    def replace_perf_notes_copy(self, dest_path, performance_name,
                                new_notes):
        """Replace all notes of one performance (beats) in a copy."""
        perf = parse_musicx(self.read(performance_name))
        ops = []
        if perf.notes:
            ops.append({"op": "delete_notes",
                        "note_ids": [n.note_id for n in perf.notes]})
        for nd in new_notes:
            ops.append({"op": "add_note", "start": nd["start"],
                        "pitch": nd["pitch"], "length": nd["length"],
                        "velocity": nd["velocity"]})
        return self.edited_copy(dest_path, {performance_name: ops})

    def _transform_perf_copy(self, dest_path, performance_name, fn):
        notes = self._perf_note_dicts(performance_name)
        new_notes = fn(notes)
        self.replace_perf_notes_copy(dest_path, performance_name,
                                     new_notes)
        return {"performance": performance_name,
                "notes_before": len(notes), "notes_after": len(new_notes)}

    def quantize_copy(self, dest_path, performance_name, grid,
                      strength=1.0, quantize_length=False,
                      velocity_steps=None):
        from . import midi_ops

        return self._transform_perf_copy(
            dest_path, performance_name,
            lambda notes: midi_ops.quantize_notes(
                notes, grid, strength=strength,
                quantize_length=quantize_length,
                velocity_steps=velocity_steps))

    def humanize_copy(self, dest_path, performance_name, timing=0.0,
                      velocity=0.0, length=0.0, seed=1):
        from . import midi_ops

        return self._transform_perf_copy(
            dest_path, performance_name,
            lambda notes: midi_ops.humanize_notes(
                notes, timing=timing, velocity=velocity, length=length,
                seed=seed))

    def velocity_shape_copy(self, dest_path, performance_name, mode,
                            **params):
        from . import midi_ops

        return self._transform_perf_copy(
            dest_path, performance_name,
            lambda notes: midi_ops.shape_velocity(notes, mode, **params))

    def duplicate_range_copy(self, dest_path, performance_name, start,
                             end, offsets):
        from . import midi_ops

        return self._transform_perf_copy(
            dest_path, performance_name,
            lambda notes: midi_ops.duplicate_range(notes, start, end,
                                                   offsets))

    def expand_loop_copy(self, dest_path, performance_name, loop_start,
                         loop_end, times):
        from . import midi_ops

        return self._transform_perf_copy(
            dest_path, performance_name,
            lambda notes: midi_ops.expand_loop(notes, loop_start,
                                               loop_end, times))

    def transform_copy(self, dest_path, performance_name, mode, **params):
        from . import midi_ops

        return self._transform_perf_copy(
            dest_path, performance_name,
            lambda notes: midi_ops.transform_notes(notes, mode, **params))

    def transfer_copy(self, dest_path, source_name, target_name, mode):
        from . import midi_ops

        source = self._perf_note_dicts(source_name)
        target = self._perf_note_dicts(target_name)
        new_target, paired = midi_ops.transfer_notes(source, target, mode)
        self.replace_perf_notes_copy(dest_path, target_name, new_target)
        return {"source": source_name, "target": target_name,
                "mode": mode, "paired": paired}

    def drum_remap_copy(self, dest_path, performance_name, mapping,
                        drop_unmapped=False):
        from . import midi_ops

        mapping = {int(k): int(v) for k, v in mapping.items()}
        result = {}

        def fn(notes):
            new_notes, changed = midi_ops.remap_pitches(
                notes, mapping, drop_unmapped=drop_unmapped)
            result["remapped"] = changed
            return new_notes

        out = self._transform_perf_copy(dest_path, performance_name, fn)
        out.update(result)
        return out

    def ghost_notes_copy(self, dest_path, performance_name, pitch, grid,
                         **kwargs):
        from . import midi_ops

        result = {}

        def fn(notes):
            new_notes, added = midi_ops.add_ghost_notes(
                notes, pitch, grid, **kwargs)
            result["added"] = added
            return new_notes

        out = self._transform_perf_copy(dest_path, performance_name, fn)
        out.update(result)
        return out

    def hat_openness_copy(self, dest_path, performance_name, hat_pitch,
                          open_pitch, grid, open_every=4):
        from . import midi_ops

        result = {}

        def fn(notes):
            new_notes, converted = midi_ops.adjust_hat_openness(
                notes, hat_pitch, open_pitch, grid, open_every=open_every)
            result["converted"] = converted
            return new_notes

        out = self._transform_perf_copy(dest_path, performance_name, fn)
        out.update(result)
        return out

    def envelopes(self, performance_name) -> list:
        """All envelopes of one performance (B8 read side).

        Returns [{identity, title, points: [{start, value}]}] for
        every envelope, whatever its identity (CC, VST parameters,
        or anything else the DAW stored).
        """
        from . import xformat

        doc = xformat.parse(self.read(performance_name))
        out = []
        for env in doc.get("envelopes", []) or []:
            if not isinstance(env, dict):
                continue
            points = [{"start": e.get("start"), "value": e.get("value")}
                      for e in env.get("events", [])
                      if isinstance(e, dict) and "value" in e]
            out.append({"identity": env.get("identity"),
                        "title": env.get("title", ""), "points": points})
        return out

    def cc_curve_copy(self, dest_path, performance_name, cc, title,
                      from_value, to_value, start, end, steps=8,
                      curve="linear"):
        """Write a generated CC fade into a copy (B7)."""
        from . import editing

        points = editing.curve_points(from_value, to_value, start, end,
                                      steps=steps, curve=curve)
        ops = [{"op": "set_controller", "cc": cc, "title": title,
                "points": [{"value": p.value, "start": p.start}
                           for p in points]}]
        self.edited_copy(dest_path, {performance_name: ops})
        return {"performance": performance_name, "cc": cc,
                "points": len(points)}

    def set_envelope_copy(self, dest_path, performance_name, identity,
                          title, points):
        """Write an envelope by identity into a copy (B8 write side).

        ``points`` is a list of {value, start} dicts (start=None for
        the initial point).
        """
        ops = [{"op": "set_envelope", "identity": identity,
                "title": title,
                "points": [{"value": p["value"], "start": p.get("start")}
                           for p in points]}]
        self.edited_copy(dest_path, {performance_name: ops})
        return {"performance": performance_name, "identity": identity,
                "points": len(points)}

    # ------------------------------------------------------------ B11

    def export_smf(self, out_path, performance_names=None):
        """Export performances as a Standard MIDI File (B11 out).

        One track per performance; Control/N envelopes become CC
        events (value = round(v * 127)). Notes use the beat
        timebase; the file's tempo is the song's first tempo.
        """
        from . import smf as smf_mod

        names = performance_names or self.performance_names()
        tracks = []
        for name in names:
            notes = self._perf_note_dicts(name)
            controllers = []
            for env in self.envelopes(name):
                identity = env["identity"] or ""
                if identity.startswith("Control/"):
                    try:
                        cc = int(identity.split("/", 1)[1])
                    except ValueError:
                        continue
                    for p in env["points"]:
                        if p["start"] is not None:
                            controllers.append({
                                "start": p["start"], "cc": cc,
                                "value": max(0, min(127, round(
                                    p["value"] * 127)))})
            short = name.split("/")[-2] if "/" in name else name
            tracks.append({"name": short, "notes": notes,
                           "controllers": controllers})
        data = smf_mod.write_smf(tracks, bpm=self.bpm())
        with open(out_path, "wb") as f:
            f.write(data)
        return {"path": out_path, "tracks": len(tracks),
                "notes": sum(len(t["notes"]) for t in tracks)}

    def import_smf_copy(self, dest_path, smf_path, track_map,
                        mode="replace"):
        """Import a Standard MIDI File into performances (B11 in).

        ``track_map`` maps an SMF track index (int) or track name to
        a performance name. Notes replace the target performance's
        notes (mode="replace") or are appended (mode="merge"). CC
        events become Control/N envelopes. Returns per-track info.
        """
        from . import smf as smf_mod

        with open(smf_path, "rb") as f:
            parsed = smf_mod.read_smf(f.read())
        edits = {}
        info = []
        for idx, track in enumerate(parsed["tracks"]):
            target = track_map.get(idx, track_map.get(track["name"]))
            if target is None:
                continue
            ops = []
            if mode == "replace":
                perf = parse_musicx(self.read(target))
                if perf.notes:
                    ops.append({"op": "delete_notes",
                                "note_ids": [n.note_id
                                              for n in perf.notes]})
            elif mode != "merge":
                raise ValueError(f"unknown import mode: {mode!r}")
            for nd in track["notes"]:
                ops.append({"op": "add_note", **nd})
            by_cc = {}
            for c in track["controllers"]:
                by_cc.setdefault(c["cc"], []).append(c)
            for cc, events in by_cc.items():
                points = [{"value": e["value"] / 127.0,
                           "start": e["start"]} for e in events]
                ops.append({"op": "set_controller", "cc": cc,
                            "title": "", "points": points})
            edits[target] = ops
            info.append({"track": track["name"], "index": idx,
                         "performance": target,
                         "notes": len(track["notes"]),
                         "controllers": len(by_cc)})
        self.edited_copy(dest_path, edits)
        return {"imported": info, "bpm": parsed["bpm"]}

    # ------------------------------------------------------------ B12

    def paste_progression_copy(self, dest_path, performance_name,
                               chord_names, beats_per_chord=4.0,
                               style="block", velocity=0.8,
                               start_beat=0.0, mode="append"):
        """Paste a chord progression as notes into a copy (B12).

        ``chord_names`` is a list like ["Dm7", "G7", "Cmaj7"] (names
        are decoded with the A5 chord-name machinery). style="block"
        writes root-position chord tones for the whole chord
        duration; style="root" writes the root only. Notes are
        appended (mode="append") or replace the performance
        (mode="replace"). Returns the written note count.
        """
        from . import chords as chord_mod

        notes = []
        for i, name in enumerate(chord_names):
            decoded = chord_mod.parse_chord_name(name)
            if decoded is None:
                raise ValueError(f"cannot parse chord name: {name!r}")
            root_pc, _quality, intervals = decoded
            start = start_beat + i * beats_per_chord
            if style == "root":
                pitches = [36 + root_pc]
            elif style == "block":
                base = 48 + root_pc
                pitches = [base + iv for iv in intervals]
            else:
                raise ValueError(f"unknown paste style: {style!r}")
            for pitch in pitches:
                notes.append({"start": start, "pitch": pitch,
                              "length": beats_per_chord,
                              "velocity": velocity})
        if mode == "replace":
            self.replace_perf_notes_copy(dest_path, performance_name,
                                         notes)
        elif mode == "append":
            ops = [{"op": "add_note", **nd} for nd in notes]
            self.edited_copy(dest_path, {performance_name: ops})
        else:
            raise ValueError(f"unknown paste mode: {mode!r}")
        return {"performance": performance_name,
                "chords": len(chord_names), "notes": len(notes)}


def verify_same_content(path_a, path_b) -> bool:
    """True when both .song files hold identical entry names and CRCs."""
    with zipfile.ZipFile(path_a) as za, zipfile.ZipFile(path_b) as zb:
        ia = [(i.filename, i.CRC) for i in za.infolist()]
        ib = [(i.filename, i.CRC) for i in zb.infolist()]
    return ia == ib
