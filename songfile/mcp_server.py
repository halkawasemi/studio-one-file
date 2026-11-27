# -*- coding: utf-8 -*-
"""MCP server (stdio) exposing the songfile library as tools.

Run:  python -m songfile.mcp_server
Requires the ``mcp`` package (see requirements.txt in tools/studio-one-mcp).

Safety design (T-068/T-074): read tools never modify anything; write
tools create a NEW .song file, refuse to overwrite, and return a
verification report re-read from the written file.
"""
from mcp.server.fastmcp import FastMCP

from . import mcp_tools

mcp = FastMCP("studio-one-file")


@mcp.tool()
def song_inspect(path: str) -> dict:
    """List a .song file's tracks, parts, performances, note counts and controllers."""
    return mcp_tools.inspect_song(path)


@mcp.tool()
def song_notes(path: str, performance, offset: int = 0, limit: int = 200) -> dict:
    """Read notes of one performance. ``performance`` is the (n) index or entry name."""
    return mcp_tools.get_notes(path, performance, offset, limit)


@mcp.tool()
def song_mixer(path: str) -> dict:
    """Read mixer channels (gain/pan/mute) from Devices/audiomixer.xml."""
    return mcp_tools.get_mixer(path)


@mcp.tool()
def song_controllers(path: str, performance) -> dict:
    """Read controller envelopes (CC) of one performance."""
    return mcp_tools.get_controllers(path, performance)


@mcp.tool()
def song_copy(source: str, dest: str) -> dict:
    """Copy a .song to a new file (byte-identical entries). Dest must not exist."""
    return mcp_tools.copy_song(source, dest)


@mcp.tool()
def song_edit(source: str, dest: str, performance, operations: list) -> dict:
    """Apply edit operations to one performance and save as a NEW .song.

    Operations:
      {"op": "add_note", "start": sec, "pitch": 0-127, "length": sec, "velocity": 0-1}
      {"op": "delete_notes", "note_ids": [..]}
      {"op": "update_note", "note_id": n, "start"/"pitch"/"length"/"velocity": ..}
      {"op": "set_controller", "cc": 1, "title": "Modulation",
       "points": [{"value": 0-1 or "cc_value": 0-127, "start": sec or null}]}
      {"op": "remove_controller", "cc": 1}
    The source is never modified; dest must not exist. The result includes
    a verification report re-read from the written file.
    """
    return mcp_tools.edit_song(source, dest, performance, operations)


@mcp.tool()
def song_set_mixer(source: str, dest: str, settings: list) -> dict:
    """Set mixer channel gain/pan and save as a NEW .song.

    Each setting selects one channel by {"index": i} (position in
    song_mixer's channel list), {"label": s} (must be unique), or
    {"kind": s, "name": s}; values: "gain" (linear, 1.0 = unity),
    "gain_db" (converted to linear), "pan" (0..1, 0.5 = centre).
    The source is never modified; dest must not exist. The result
    includes before/after values re-read from the written file, a CRC
    verification, and warnings for channels with fader automation.
    """
    return mcp_tools.set_mixer(source, dest, settings)


@mcp.tool()
def song_presets(path: str) -> dict:
    """List a .song's plugin preset entries (.vstpreset) with their VST3
    class id and the preset driver that can edit them, if any."""
    return mcp_tools.get_presets(path)


@mcp.tool()
def song_preset_params(path: str, entry: str, path_prefix: str = None,
                       limit: int = 500) -> dict:
    """List editable parameters of one preset entry.

    Parameters are addressed by block ``path`` (e.g. "SAMPLER/HQ") and
    ``key``. ``path_prefix`` filters by path; ``limit`` caps the result
    (the total count is always reported).
    """
    return mcp_tools.get_preset_params(path, entry, path_prefix, limit)


@mcp.tool()
def song_set_preset_param(source: str, dest: str, entry: str, path: str,
                          key: str, value: str, occurrence: int = 0) -> dict:
    """Change one preset parameter and save as a NEW .song.

    Works for preset formats with a registered driver (currently
    Toontrack: EZdrummer 3 / EZbass / EZkeys 2). The source is never
    modified; dest must not exist. The result includes before/after
    values re-read from the written file and a CRC verification.
    """
    return mcp_tools.set_preset_param(source, dest, entry, path, key,
                                      value, occurrence)


@mcp.tool()
def song_transplant_preset(source: str, dest: str, entry: str,
                           donor_song: str = None, donor_entry: str = None,
                           donor_file: str = None,
                           force: bool = False) -> dict:
    """Replace one preset entry wholesale with a donor preset and save
    as a NEW .song.

    The donor is another .song (donor_song + donor_entry) or a
    standalone .vstpreset file (donor_file). This carries a plugin
    state built elsewhere into this song — the way to reuse sounds
    for plugins whose state cannot be edited parameter by parameter
    (e.g. Kontakt). The donor's VST3 class id must match the target
    entry's unless force is set. The source is never modified; dest
    must not exist. The result verifies the written entry matches the
    donor byte for byte and that nothing else changed.
    """
    return mcp_tools.transplant_preset(source, dest, entry, donor_song,
                                       donor_entry, donor_file, force)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
