# -*- coding: utf-8 -*-
"""Minimal CLI for the songfile reading library.

Usage:
  python -m songfile.cli inspect <file.song>
  python -m songfile.cli notes   <file.song>
  python -m songfile.cli mixer   <file.song>
"""
import sys

from .song import SongFile


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] not in ("inspect", "notes", "mixer"):
        print(__doc__.strip())
        return 2
    command, path = argv
    with SongFile(path) as song:
        if command == "inspect":
            print(f"entries: {len(song.entries())}")
            for track in song.tracks():
                print(f"track {track.track_number:2d} "
                      f"[{track.media_type}] {track.name}"
                      f"{' (muted)' if track.muted else ''}")
        elif command == "notes":
            total = 0
            for name, count in song.note_counts().items():
                print(f"{count:6d}  {name}")
                total += count
            print(f"{total:6d}  TOTAL")
        elif command == "mixer":
            for ch in song.channels():
                print(f"{ch.name} [{ch.kind}] label={ch.label!r} "
                      f"gain={ch.gain:.4f} pan={ch.pan}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
