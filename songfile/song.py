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

from .musicx import parse_musicx, MusicPerformance


def _xml_root(data: bytes):
    text = data.decode("utf-8-sig")
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        # Studio One writes attribute prefixes such as x:id without
        # declaring the namespace. Declare every prefix that appears in
        # an attribute name on the root element, then parse again.
        import re
        prefixes = sorted(set(re.findall(r"\s([A-Za-z_][\w.-]*):[\w.-]+\s*=", text)))
        if not prefixes:
            raise
        decls = "".join(f' xmlns:{p}="urn:presonus:{p}"' for p in prefixes)
        text = re.sub(r"<([A-Za-z][\w:.-]*)", r"<\1" + decls, text, count=1)
        return ET.fromstring(text)


@dataclass
class Track:
    name: str
    media_type: str
    track_number: int
    muted: bool = False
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
                track_number=int(el.get("trackNumber")),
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
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
            for info in self._zip.infolist():
                data = replacements.get(info.filename)
                if data is None:
                    data = self._zip.read(info.filename)
                out.writestr(info.filename, data)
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
        from . import mixer

        text = self.read("Devices/audiomixer.xml").decode("utf-8")
        new_text, results = mixer.apply_settings(text, settings)
        self.resave_with_replacements(
            dest_path,
            {"Devices/audiomixer.xml": new_text.encode("utf-8")})
        return results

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
        from . import vstpreset

        target = vstpreset.parse_vstpreset(self.read(name))
        donor = vstpreset.parse_vstpreset(donor_bytes)
        if target.class_id != donor.class_id and not force:
            raise ValueError(
                f"class id mismatch: target {target.class_id} vs donor "
                f"{donor.class_id} (pass force=True to override)")
        self.resave_with_replacements(dest_path, {name: donor_bytes})
        return {"class_id": donor.class_id,
                "size_before": len(self.read(name)),
                "size_after": len(donor_bytes),
                "forced": bool(force and target.class_id != donor.class_id)}


def verify_same_content(path_a, path_b) -> bool:
    """True when both .song files hold identical entry names and CRCs."""
    with zipfile.ZipFile(path_a) as za, zipfile.ZipFile(path_b) as zb:
        ia = [(i.filename, i.CRC) for i in za.infolist()]
        ib = [(i.filename, i.CRC) for i in zb.infolist()]
    return ia == ib
