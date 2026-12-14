# -*- coding: utf-8 -*-
"""MCP server (stdio) exposing the songfile library as tools.

Run:  python -m songfile.mcp_server
Requires the ``mcp`` package (see requirements.txt in tools/studio-one-mcp).

Safety design (T-068/T-074): read tools never modify anything; write
tools create a NEW .song file, refuse to overwrite, and return a
verification report re-read from the written file.
"""
from mcp.server.fastmcp import FastMCP

from . import batch, jobs, mcp_tools, recipe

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
    """List the parameters exposed by the registered preset driver.

    Parameters are addressed by block ``path`` (e.g. "SAMPLER/HQ") and
    ``key``. ``path_prefix`` filters by path; ``limit`` caps the result
    (the total count is always reported).
    """
    return mcp_tools.get_preset_params(path, entry, path_prefix, limit)


@mcp.tool()
def song_set_preset_param(source: str, dest: str, entry: str, path: str,
                          key: str, value: str, occurrence: int = 0) -> dict:
    """Change one preset parameter and save as a NEW .song.

    Requires a preset format with a writable registered driver.
    The source is never modified; dest must not exist. The result includes before/after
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


@mcp.tool()
def song_chords(path: str, segment_beats: float = None) -> dict:
    """Analyse a song's chord progression and key (drums excluded).

    Returns the estimated key, one chord per segment (one bar by
    default; segment_beats=2 gives half bars in 4/4), and
    substitution/borrowing suggestions (data only).
    """
    return mcp_tools.analyze_chords(path, segment_beats)


@mcp.tool()
def song_chord_check(path: str, performance=None) -> dict:
    """Find notes that fall outside the analysed chord of their bar.

    kind "scale" = in the key's scale (usually a passing tone);
    kind "out" = outside chord and scale. With ``performance``, only
    that performance is checked.
    """
    return mcp_tools.check_chords(path, performance)


@mcp.tool()
def song_chord_track(path: str) -> dict:
    """Read the song's ChordTrack, decoded: each chord event with
    its position (beats and seconds) and spelled chord name."""
    return mcp_tools.chord_track_info(path)


@mcp.tool()
def song_write_chord_track(source: str, dest: str) -> dict:
    """Analyse the song's progression and write it into the
    ChordTrack of a NEW .song (A5).

    Consecutive identical chords merge into one event; roots are
    spelled to match the song's key signature. The source is never
    modified; dest must not exist. Only Song/song.xml changes; the
    result includes a CRC verification.
    """
    return mcp_tools.write_chord_track(source, dest)


@mcp.tool()
def song_chord_guide(source: str, dest: str, performance,
                     style: str = "guide", base_octave: int = None,
                     substitution: int = None) -> dict:
    """Generate notes from the analysed progression into a performance
    and save as a NEW .song.

    The target performance should be an empty guide track prepared in
    the DAW. style: "guide" (block chords), "bass", "arpeggio",
    "strum". ``substitution`` applies one suggestion from song_chords
    before generating. The source is never modified; dest must not
    exist. The result includes a CRC verification.
    """
    return mcp_tools.write_chord_guide(source, dest, performance, style,
                                       base_octave, substitution)


@mcp.tool()
def song_transpose(source: str, dest: str, semitones: int,
                   performance=None) -> dict:
    """Transpose notes by semitones and save as a NEW .song.

    Without ``performance``, every performance is transposed (drums
    included). Fails before writing if any note would leave the
    0..127 range. The source is never modified; dest must not exist.
    """
    return mcp_tools.transpose_song(source, dest, semitones, performance)


@mcp.tool()
def song_chord_snap(source: str, dest: str, performance,
                    include_scale: bool = False) -> dict:
    """Snap one performance's non-chord tones to the nearest chord
    tone and save as a NEW .song.

    By default only "out" tones (outside chord and key scale) are
    snapped; set include_scale to also move scale passing tones. The
    source is never modified; dest must not exist.
    """
    return mcp_tools.snap_chords(source, dest, performance, include_scale)


@mcp.tool()
def song_quantize(source: str, dest: str, performance, grid: float,
                  strength: float = 1.0, quantize_length: bool = False,
                  velocity_steps: int = None) -> dict:
    """Quantize one performance's notes and save as a NEW .song (B1).

    ``grid`` is in beats (0.25 = 16th notes). strength 1.0 snaps
    fully, lower values move partway. Optionally quantize lengths to
    the grid and velocities to 1/velocity_steps steps. The source is
    never modified; dest must not exist.
    """
    return mcp_tools.quantize_song(source, dest, performance, grid,
                                   strength, quantize_length,
                                   velocity_steps)


@mcp.tool()
def song_humanize(source: str, dest: str, performance,
                  timing: float = 0.0, velocity: float = 0.0,
                  length: float = 0.0, seed: int = 1) -> dict:
    """Humanize one performance in a NEW .song (B2).

    Amounts are maximum deviations (timing/length in beats, velocity
    in 0..1). The seed makes the result reproducible.
    """
    return mcp_tools.humanize_song(source, dest, performance, timing,
                                   velocity, length, seed)


@mcp.tool()
def song_velocity_shape(source: str, dest: str, performance, mode: str,
                        params: dict = None) -> dict:
    """Reshape velocities in a NEW .song (B3).

    Modes: "scale" {factor, offset}, "compress" {ratio, pivot},
    "ramp" {from_value, to_value} (crescendo/decrescendo across the
    part), "curve" {gamma}.
    """
    return mcp_tools.shape_velocity_song(source, dest, performance,
                                         mode, params)


@mcp.tool()
def song_duplicate_range(source: str, dest: str, performance,
                         start: float, end: float, offsets: list) -> dict:
    """Copy notes inside [start, end) beats to each offset (B4)."""
    return mcp_tools.duplicate_range_song(source, dest, performance,
                                          start, end, offsets)


@mcp.tool()
def song_expand_loop(source: str, dest: str, performance,
                     loop_start: float, loop_end: float,
                     times: int) -> dict:
    """Repeat a loop region back to back ``times`` more times (B4)."""
    return mcp_tools.expand_loop_song(source, dest, performance,
                                      loop_start, loop_end, times)


@mcp.tool()
def song_transfer_notes(source: str, dest: str, source_performance,
                        target_performance, mode: str) -> dict:
    """Transfer "rhythm" or "pitch" between two performances (B5).

    Rhythm keeps the target's pitches and its first note's position;
    the source's relative timing/length pattern is applied in order.
    """
    return mcp_tools.transfer_notes_song(source, dest, source_performance,
                                         target_performance, mode)


@mcp.tool()
def song_transform_notes(source: str, dest: str, performance, mode: str,
                         params: dict = None) -> dict:
    """Geometric note transforms in a NEW .song (B6).

    Modes: "retrograde" {start, end}, "inversion" {axis},
    "octave" {octaves}, "range" {low, high} (octave-fold into range).
    """
    return mcp_tools.transform_notes_song(source, dest, performance,
                                          mode, params)


@mcp.tool()
def song_drum_remap(source: str, dest: str, performance,
                    mapping: dict = None, map_name: str = None,
                    drop_unmapped: bool = False) -> dict:
    """Remap drum pitches through a {from: to} map in a NEW .song (B9).

    Vendor maps are not bundled (their source is the vendor manual);
    pass any mapping inline. map_name "gm" is the identity reference.
    """
    return mcp_tools.drum_remap_song(source, dest, performance, mapping,
                                     map_name, drop_unmapped)


@mcp.tool()
def song_ghost_notes(source: str, dest: str, performance, pitch: int,
                     grid: float, velocity: float = 0.25, seed: int = 1,
                     density: float = 1.0) -> dict:
    """Add quiet ghost notes of one pitch on a beat grid (B10)."""
    return mcp_tools.ghost_notes_song(source, dest, performance, pitch,
                                      grid, velocity, seed, density)


@mcp.tool()
def song_hat_openness(source: str, dest: str, performance,
                      hat_pitch: int = 42, open_pitch: int = 46,
                      grid: float = 0.5, open_every: int = 4) -> dict:
    """Turn every Nth closed-hat note into a longer open hat (B10)."""
    return mcp_tools.hat_openness_song(source, dest, performance,
                                       hat_pitch, open_pitch, grid,
                                       open_every)


@mcp.tool()
def song_cc_curve(source: str, dest: str, performance, cc: int,
                  from_value: float, to_value: float, start: float,
                  end: float, steps: int = 8, curve: str = "linear",
                  title: str = None) -> dict:
    """Write a generated CC fade curve in a NEW .song (B7).

    Values are 0..1, times in beats. curve: "linear", "exp", "log".
    Replaces any existing envelope for that CC in the performance.
    """
    return mcp_tools.cc_curve_song(source, dest, performance, cc,
                                   from_value, to_value, start, end,
                                   steps, curve, title)


@mcp.tool()
def song_envelopes(path: str, performance) -> dict:
    """List every envelope of a performance, any identity (B8).

    Includes CC envelopes, VST parameter envelopes and anything else
    the DAW stored, with all points.
    """
    return mcp_tools.get_envelopes(path, performance)


@mcp.tool()
def song_set_envelope(source: str, dest: str, performance, identity: str,
                      title: str, points: list) -> dict:
    """Set an envelope by identity in a NEW .song (B8).

    points: [{"value": 0..1, "start": beats or null}]. Works for any
    identity string ("Control/<cc>", "{uid}/vst-p<n>", ...).
    """
    return mcp_tools.set_envelope_song(source, dest, performance,
                                       identity, title, points)


@mcp.tool()
def song_export_midi(path: str, out_path: str,
                     performances: list = None) -> dict:
    """Export performances to a Standard MIDI File (B11).

    One track per performance; Control/N envelopes become CC events.
    Without ``performances``, all performances are exported.
    """
    return mcp_tools.export_midi(path, out_path, performances)


@mcp.tool()
def song_import_midi(source: str, dest: str, midi_path: str,
                     track_map: dict, mode: str = "replace") -> dict:
    """Import a Standard MIDI File into performances (B11).

    track_map: {"0": performance, ...} by track index or track name.
    mode "replace" clears the target performance first, "merge"
    appends. CC events become Control/N envelopes.
    """
    return mcp_tools.import_midi(source, dest, midi_path, track_map, mode)


@mcp.tool()
def song_paste_progression(source: str, dest: str, performance,
                           chords: list, beats_per_chord: float = 4.0,
                           style: str = "block", velocity: float = 0.8,
                           start_beat: float = 0.0,
                           mode: str = "append") -> dict:
    """Paste chord names as notes into a NEW .song (B12).

    chords like ["Dm7", "G7", "Cmaj7", "Am7"]. style "block" writes
    root-position chord tones, "root" the root only. Prepare an
    empty guide performance in the DAW as the target.
    """
    return mcp_tools.paste_progression_song(
        source, dest, performance, chords, beats_per_chord, style,
        velocity, start_beat, mode)


@mcp.tool()
def song_automation(path: str, track: str, param: str = "volume") -> dict:
    """Read a track's fader automation points (C1/C2).

    Times are beats. Volume points carry linear gain and dB; pan
    points carry pan on the intuitive scale (0 = left, 1 = right).
    """
    return mcp_tools.get_automation(path, track, param)


@mcp.tool()
def song_set_automation(source: str, dest: str, track: str, param: str,
                        points: list) -> dict:
    """Replace a track's fader automation in a NEW .song (C1/C2).

    points: [{"start": beats or null on the first point, plus "db" or
    "gain" for volume, "pan" (0 = left, 1 = right) for pan, or
    "value" in raw envelope units}]. The track must already carry an
    automation region for the parameter (the DAW writes a flat
    default for every track).
    """
    return mcp_tools.set_automation_song(source, dest, track, param,
                                         points)


@mcp.tool()
def song_fade(source: str, dest: str, track: str, param: str,
              start: float, end: float, from_db: float = None,
              to_db: float = None, from_pan: float = None,
              to_pan: float = None, steps: int = 16,
              curve: str = "linear") -> dict:
    """Draw a fade on a track's automation in a NEW .song (C1/C2).

    Holds the from-value until start (beats), then ramps to the
    to-value at end. Volume endpoints are dB; pan endpoints are
    0 = left .. 1 = right. curve: "linear", "exp", "log".
    """
    return mcp_tools.fade_automation_song(source, dest, track, param,
                                          start, end, from_db, to_db,
                                          from_pan, to_pan, steps,
                                          curve)


@mcp.tool()
def song_ducking(source: str, dest: str, track: str,
                 source_performance: str, depth_db: float,
                 attack: float = 0.05, release: float = 1.0,
                 base_db: float = None, pitch: int = None) -> dict:
    """Draft volume ducking in a NEW .song (C3).

    Dips the track's volume by depth_db at every note of
    source_performance (optionally one MIDI pitch, e.g. the kick).
    A drawn draft, not a sidechain compressor.
    """
    return mcp_tools.ducking_song(source, dest, track,
                                  source_performance, depth_db, attack,
                                  release, base_db, pitch)


@mcp.tool()
def song_mixer_snapshot(path: str) -> dict:
    """Capture every channel's gain / pan / mute / solo (C4).

    Returns a snapshot dict to keep; pass it to song_mixer_restore
    to re-apply the state to a copy of the song later.
    """
    return mcp_tools.mixer_snapshot(path)


@mcp.tool()
def song_mixer_restore(source: str, dest: str, snapshot: dict) -> dict:
    """Re-apply a mixer snapshot in a NEW .song (C4).

    Channels are matched by index and verified by kind+name; a
    mismatch aborts instead of writing to the wrong channels.
    """
    return mcp_tools.mixer_restore(source, dest, snapshot)


@mcp.tool()
def song_copy_channel(from_source: str, to_source: str, to_dest: str,
                      channel: dict, target: dict = None) -> dict:
    """Copy one channel's gain / pan / mute / solo to another song (C5).

    channel selects the source channel (index / label / kind+name);
    target selects the destination channel (default: same selector).
    The destination is written as a NEW .song.
    """
    return mcp_tools.copy_channel(from_source, to_source, to_dest,
                                  channel, target)


@mcp.tool()
def song_catalog(folder: str, recursive: bool = True) -> dict:
    """Inventory every .song under a folder (G1).

    For each file: tracks, per-part note counts, channel count,
    chord-track presence and the opening tempo. Files that fail to
    parse are listed with their error instead of aborting the scan.
    Read-only.
    """
    return mcp_tools.catalog(folder, recursive)


@mcp.tool()
def song_health(path: str, include_harmony: bool = False) -> dict:
    """Health report for one song (G2).

    Pitch / velocity ranges, note counts, same-pitch overlaps,
    extreme channel gains, muted channels whose track still has
    parts, and empty performances, as a flag list plus the raw rows.
    include_harmony adds the key / chord estimate and the
    non-chord-tone count. Read-only.
    """
    return mcp_tools.health(path, include_harmony)


@mcp.tool()
def song_render_check(reference_path: str, candidate_path: str) -> dict:
    """Compare two WAV renders objectively (G3).

    Integrated loudness, true peak, and per-block RMS / band balance
    / stereo correlation differences against fixed thresholds;
    verdict MATCH or DIFFERENT with the failing measurements named.
    The same core as listen_compare.py; measured locally. Read-only.
    """
    return mcp_tools.render_check(reference_path, candidate_path)


@mcp.tool()
def song_recipe_extract(path: str, out_dir: str) -> dict:
    """Export tempo, mixer, synth presets, fader automation and chords.

    Writes recipe.json and a presets directory to out_dir. Returns the
    manifest. Volume is in dB, pan is 0 (left) to 1 (right), and time is
    in beats. The recipe contains no note data.
    """
    return recipe.extract_recipe(path, out_dir)


@mcp.tool()
def song_recipe_apply(source: str, recipe_dir: str, dest: str,
                      dry_run: bool = False, force: bool = False) -> dict:
    """Apply a recipe to a NEW .song, or preview with dry_run.

    Returns applied and skipped items and, after writing, CRC verification.
    Tempo is export-only. Force allows a VST3 class mismatch at an
    unambiguously matched synth label.
    """
    return recipe.apply_recipe(source, dest, recipe_dir, dry_run, force)


@mcp.tool()
def song_batch_apply(folder: str, out_dir: str, operation: dict,
                     recursive: bool = True, dry_run: bool = False,
                     max_files: int = 100, suffix: str = "_batch") -> dict:
    """Apply a recipe or mixer settings to .song files in a separate output folder.

    Use operation {"type": "recipe", "recipe_dir": ..., "force": false}
    or {"type": "mixer", "settings": [...]}. Dry run previews each song
    without creating files. Existing output songs are skipped.
    """
    return batch.batch_apply(folder, out_dir, operation, recursive, dry_run, max_files, suffix)


@mcp.tool()
def song_job_submit(jobs_dir: str, steps: list, name: str | None = None) -> dict:
    """Queue a job with batch, recipe, or mixer steps and return its ID."""
    return jobs.job_submit(jobs_dir, steps, name)


@mcp.tool()
def song_job_status(jobs_dir: str, job_id: str | None = None) -> dict:
    """List jobs, or return the state and step results for a specific job."""
    return jobs.job_status(jobs_dir, job_id)


@mcp.tool()
def song_job_run(jobs_dir: str, job_id: str | None = None) -> dict:
    """Run the oldest queued job or run/resume one by ID."""
    return jobs.job_run(jobs_dir, job_id)


@mcp.tool()
def song_job_cancel(jobs_dir: str, job_id: str) -> dict:
    """Cancel a queued job or ask a running job to stop between steps or songs."""
    return jobs.job_cancel(jobs_dir, job_id)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
