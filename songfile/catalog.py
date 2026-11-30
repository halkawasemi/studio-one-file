# -*- coding: utf-8 -*-
"""Folder-level inventory of .song files (G1).

Structure-only scan: names, sizes, tracks, per-performance note
counts, channel counts, chord-track presence and the opening tempo.
A file that fails to parse is reported with its error and never
aborts the scan.
"""

import glob
import os
from datetime import datetime

from .song import SongFile


def _performance_label(entry):
    parts = entry.split("/")
    if len(parts) >= 3:
        return parts[1]
    return os.path.splitext(parts[-1])[0]


def catalog_entry(path):
    """Inventory one .song file. Parse failures land in ``error``."""
    entry = {
        "file": path,
        "name": os.path.splitext(os.path.basename(path))[0],
        "size": os.path.getsize(path),
        "modified": datetime.fromtimestamp(
            os.path.getmtime(path)).isoformat(timespec="seconds"),
    }
    try:
        with SongFile(path) as song:
            tracks = song.tracks()
            entry["tracks"] = [
                {"name": t.name, "media_type": t.media_type,
                 "parts": len(t.parts)} for t in tracks]
            perfs = []
            total = 0
            for name, perf in song.performances().items():
                perfs.append({"performance": _performance_label(name),
                              "notes": len(perf.notes)})
                total += len(perf.notes)
            entry["performances"] = perfs
            entry["total_notes"] = total
            try:
                entry["channels"] = len(song.channels())
            except Exception:
                entry["channels"] = None
            try:
                entry["has_chord_track"] = bool(song.chord_track())
            except Exception:
                entry["has_chord_track"] = False
            try:
                segments = song.tempo_segments()
                entry["tempo_bpm"] = (round(60.0 / segments[0][1], 3)
                                      if segments else None)
            except Exception:
                entry["tempo_bpm"] = None
    except Exception as exc:
        entry["error"] = "%s: %s" % (type(exc).__name__, exc)
    return entry


def scan_folder(folder, recursive=True):
    """Catalogue every .song under *folder*."""
    if not os.path.isdir(folder):
        raise NotADirectoryError(folder)
    pattern = (os.path.join(folder, "**", "*.song") if recursive
               else os.path.join(folder, "*.song"))
    paths = sorted(glob.glob(pattern, recursive=recursive))
    songs = [catalog_entry(p) for p in paths]
    return {
        "folder": folder,
        "recursive": recursive,
        "count": len(songs),
        "ok": sum(1 for s in songs if "error" not in s),
        "errors": sum(1 for s in songs if "error" in s),
        "total_notes": sum(s.get("total_notes", 0) for s in songs),
        "songs": songs,
    }
