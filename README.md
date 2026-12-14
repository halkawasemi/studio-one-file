# studio-one-file

An MCP server that reads and **edits Studio One song files (`.song`) directly** —
no DAW window required. Point your MCP client at a song file and it can inspect
notes and controllers, change the mixer, edit plug-in preset parameters, and
transplant whole preset states between songs.

[日本語版 (Japanese)](README.ja.md)

> **Unofficial project.** Not affiliated with, endorsed by, or sponsored by
> Fender or PreSonus. "Studio One" and "Studio Pro" are trademarks of their
> respective owners.

## Why

Existing Studio One MCP servers drive the running DAW through a bridge device.
That is great for transport and live tweaks, but the song *file* itself —
the notes, CC data, mixer state and plug-in presets stored inside `.song` —
was not something those tools touched. This server fills that gap: it parses the
`.song` container (ZIP + XML + PreSonus' x-format serialization + VST3 preset
chunks) and writes edited copies of it.

## What you can do with it

You don't call these tools yourself — your AI assistant does, in plain
language. Things that work today:

- **Ask what's inside a song** — "List the tracks in this song and how
  many notes each one has." "Show me the mixer settings."
- **Edit MIDI without opening the DAW** — "Add a modulation ramp from 0
  to 127 over the first 8 bars of the guitar track." "Delete the stray
  note at bar 32 of the lead."
- **Set the mix from a list** — "Apply these mixer settings: Falcon
  L50, Kontakt 8 −2 dB and R50, drums −6 dB." The assistant turns your
  list into one batch write.
- **Move a sound you dialed in to another song** — "Copy the Kontakt
  preset state from song A into song B." Works even for plug-ins whose
  parameters can't be read (the whole state moves).
- **Fine-tune readable presets** — "Set EZdrummer's master volume to
  0.5 in this song." (Driver-based; see the supported list below.)
- **Analyse the harmony** — "What key is this song in, and what's the
  chord progression?" The server estimates the key and per-bar chords
  from the notes, flags notes that fall outside the chords, writes
  the progression to the DAW's own chord track, generates guide /
  bass / arpeggio parts from it, and can transpose or suggest chord
  substitutions.
- **Work on the MIDI itself** — "Quantize the bass to 16ths at 80%
  strength." "Humanize the drums a little (seed 7, so I can redo
  it)." "Make the guitar crescendo across the part." "Repeat this
  4-bar loop three more times." "Give the lead the rhythm of the
  piano part." Retrograde, inversion, octave shifts and range
  folding are in the same toolbox, as are drum pitch remapping,
  ghost notes and open-hat placement.
- **Move MIDI between songs and DAWs** — "Export the string parts as
  a MIDI file." "Import this .mid into the guide track." "Paste
  Dm7 – G7 – Cmaj7 – Am7 as block chords." CC curves can be
  generated as linear / exponential fades, and any automation
  envelope the DAW stores (CC, plug-in parameters, …) can be read
  and written by name.
- **Shape the mix over time** — "Fade the guitars out over the last
  eight bars." "Duck the bass against the kick." "Start the intro
  hard left and bring it back to centre." Volume and pan automation
  can be read and drawn (individual points, generated fades, ducking
  drafts), the whole mixer's state can be captured as a snapshot and
  restored later, and one channel's settings can be copied into
  another song. Mixer settings now include mute and solo alongside
  gain and pan.
- **Take stock, and check a song's health** — "Catalogue every song
  in this folder." "Give this song a health check." The catalog
  lists tracks, note counts, channels and tempo for a whole library
  in one pass; the health report flags empty parts, out-of-range
  notes, overlapping notes, extreme fader settings and muted
  channels that still carry parts.
- **Carry a whole song setup to another song** — "Export this song's
  recipe and apply it to the new song." A recipe (`recipe.json` plus a
  `presets/` folder) captures the mixer, VST3 synth presets, volume/pan
  automation, chord track, tempo and track inventory — no note data.
  Applying it previews matches and skips first (`dry_run`), then writes a
  new `.song` with CRC verification of exactly which entries changed.
- **Apply the same setup to a whole folder, or queue it for later** —
  "Apply this recipe to every song in the folder." Batch apply runs a
  recipe or mixer settings over every `.song` in a tree (preview first
  with `dry_run`), and the file-based job queue lets you submit that
  work and run it later from your own scheduler — no daemon, and an
  interrupted job can resume where it left off.
- **Check a render against a reference** — "Compare this mixdown with
  the reference WAV and tell me if anything measurably changed."
  (`listen_compare.py`, runs locally with ffmpeg.)

Every edit lands in a **new** `.song` file. Your original is never
touched, so you can always go back.

Current limits: audio files can't be placed into a song yet, and
automation can only be written on tracks that already carry an
automation region (the DAW writes a flat default for every track, so
in practice that is all of them). If it plays in the DAW, it can be
inspected; if it's notes, CC, mixer settings, fader automation or a
preset state, it can be edited.

## Quickstart

1. Clone this repository and install the requirements:
   `pip install -r requirements.txt`
2. Register the server with your MCP client (see **Setup** below) and
   restart the client.
3. Ask the client to confirm the tools are visible — it should list
   the `song_*` tools from the table below.
4. Point it at a **copy** of one of your songs and try a read first:
   "Inspect `D:\Songs\my-song-copy.song` and tell me the tracks and
   note counts."
5. Then try an edit: "Set the bass channel to −3 dB and write it as
   `my-song-mix2.song`." Open the new file in Studio One and listen.

## A typical workflow: mix variations while you're away

1. Before leaving your desk, tell your assistant the settings you want
   ("drums −6 dB, bass −3 dB, lead centered, guitar pair hard L/R")
   and which song copy to work on.
2. The assistant writes a new `.song` with those mixer settings
   applied — no DAW window involved.
3. (Combined with the companion live server — NeanderthalMan's
   studio-one-mcp, see **Companion** below) the DAW opens the new copy,
   exports the mixdown, and `listen_compare.py` checks the render
   against your reference.
4. You come back to a finished render and a verdict, instead of a
   half-finished session.

This is the shape the tool is built for: set it up, let it run in the
background, spend your own time elsewhere.

## Your music stays on your machine

This server is local by design: it runs as a stdio process on your own
machine, works on files, and makes no network calls. Nothing about your
songs is sent anywhere by the server itself.

Which AI drives it is your choice. Cloud-based MCP clients work fine.
But if you would rather not send unreleased music to external AI
services — a reasonable stance for copyrighted work in progress — you
can run the whole loop locally instead: a local MCP client and model
can drive these tools exactly the same way, and `listen_compare.py`
evaluates renders on your machine with ffmpeg, no uploads involved.

The author's own workflow keeps unreleased material on the machine:
edits through this server, renders through the companion server, and
evaluation locally (objective measurement plus a local LLM stack —
Ollama-based, on the same Windows PC, RTX 4070 Ti SUPER).

## Safety by design

Your original song is never modified.

- Every write operation produces a **new file**.
- Writing over the source file is refused, and writing to a path that already
  exists is refused.
- Preset transplants check that the source and destination plug-ins share the
  same VST3 class id (an explicit `force` flag is required otherwise).

Still: work on copies of songs you care about, and keep your own backups.
The `.song` format is reverse engineered and can change with DAW updates.
After an automated edit, open the result in the DAW (or compare its render
with `listen_compare.py`) to confirm it behaves as expected.

## MCP tools

| Tool | What it does |
| --- | --- |
| `song_inspect` | Song overview: tracks, note counts, channels |
| `song_notes` | Read note events of a track |
| `song_controllers` | Read CC / envelope data of a track |
| `song_mixer` | Read mixer channel gain / pan and fader automation |
| `song_copy` | Copy of a song file, preserving every entry's contents |
| `song_edit` | Add / delete / update notes, set or remove controllers |
| `song_set_mixer` | Write channel gain / pan / mute / solo into a new copy |
| `song_presets` | List plug-in preset entries in a song |
| `song_preset_params` | Read parameters of a preset (driver-based, see below) |
| `song_set_preset_param` | Write a preset parameter into a new copy |
| `song_transplant_preset` | Copy a whole preset state from another song or a `.vstpreset` file |
| `song_chords` | Analyse key and per-bar chord progression from the notes |
| `song_chord_check` | List notes that fall outside the chord / key scale |
| `song_chord_track` | Read the DAW chord track |
| `song_write_chord_track` | Write the analysed progression to the chord track |
| `song_chord_guide` | Generate guide / bass / arpeggio / strum notes from the progression |
| `song_transpose` | Transpose notes by semitones |
| `song_chord_snap` | Snap non-chord tones to the nearest chord tone |
| `song_quantize` | Quantize starts (optionally lengths / velocities), with strength |
| `song_humanize` | Seeded random timing / velocity / length offsets |
| `song_velocity_shape` | Velocity scale / compress / ramp / curve |
| `song_duplicate_range` | Copy the notes in a beat range to new offsets |
| `song_expand_loop` | Repeat a loop region back to back |
| `song_transfer_notes` | Transfer rhythm or pitch between two tracks |
| `song_transform_notes` | Retrograde / inversion / octave shift / range fold |
| `song_drum_remap` | Remap drum pitches through a {from: to} map |
| `song_ghost_notes` | Add quiet ghost notes on a grid |
| `song_hat_openness` | Turn every Nth closed hat into an open hat |
| `song_cc_curve` | Generate a CC fade (linear / exp / log) |
| `song_envelopes` | List all automation envelopes of a track, any kind |
| `song_set_envelope` | Write an envelope by its identity string |
| `song_export_midi` | Export tracks to a Standard MIDI File |
| `song_import_midi` | Import a Standard MIDI File into tracks |
| `song_paste_progression` | Paste chord names (e.g. "Dm7 G7 Cmaj7") as notes |
| `song_automation` | Read a track's volume / pan automation points |
| `song_set_automation` | Replace a track's volume / pan automation |
| `song_fade` | Draw a fade on a track's volume / pan automation |
| `song_ducking` | Draft volume ducking against another track's notes |
| `song_mixer_snapshot` | Capture all channels' gain / pan / mute / solo |
| `song_mixer_restore` | Re-apply a mixer snapshot to a copy |
| `song_copy_channel` | Copy one channel's settings to another song |
| `song_catalog` | Inventory every .song in a folder (tracks, notes, tempo) |
| `song_health` | Health report: ranges, overlaps, extreme settings, flags |
| `song_render_check` | Compare two WAV renders objectively (MATCH / DIFFERENT) |
| `song_recipe_extract` | Export a song recipe: mixer, synth presets, automation, chords, tempo |
| `song_recipe_apply` | Apply a recipe to a new .song, or preview with `dry_run` |
| `song_batch_apply` | Batch-apply a recipe or mixer settings to every song in a folder |
| `song_job_submit` | Validate and enqueue a job (batch / recipe / mixer steps) |
| `song_job_status` | Get a job's status and results, or list jobs |
| `song_job_run` | Run the oldest queued job, or run / resume a job by ID |
| `song_job_cancel` | Cancel a queued job, or request a running job to stop |

### Song recipes

`song_recipe_extract(path, out_dir)` exports a `studio-one-file/recipe-1`
manifest and a `presets/` directory. It captures the mixer, VST3 synth
presets, volume/pan automation, chord track, tempo and track inventory.
The manifest contains no notes. Units are dB (`null` for silence), pan
from 0 (left) to 1 (right), and beats.

`song_recipe_apply(source, recipe_dir, dest, dry_run=True)` previews
matches, skips and planned entry changes. Applying creates a new `.song`
and returns the ZIP entry CRC verification. Mixer channels match by kind
and label. VST3 synth presets match by slot label and class ID. Set
`force=True` to allow a class mismatch for a uniquely matched slot.
Current limits: tempo is export-only. Automation and chords require an
existing matching region or writable chord track, respectively. Export
omits chord tracks with no events, and applying a legacy
`chord_track: []` skips the chord track. Chord recipes capture the beat
position, duration, root, type, display name and raw `intervals`,
including FF added-tone markers and degree-based encodings. Legacy rows
without `intervals` can only restore what their display names encode.

### Batch apply and the job queue

`song_batch_apply(folder, out_dir, operation, recursive=True, dry_run=True)`
previews the target songs and output paths without writing. The operation
is either `{"type": "recipe", "recipe_dir": "recipes/demo"}` or
`{"type": "mixer", "settings": [{"index": 0, "gain_db": -6}]}` — an
allowlist, with no arbitrary code or shell execution. Set `dry_run=False`
(the default) to apply. The output tree must not overlap the input folder;
relative paths are preserved and a configurable `_batch` suffix is added.
Existing outputs are skipped, per-song errors are recorded while
processing continues, and every song goes through the same write and CRC
verification as the single-song tools. `summary.applied` counts songs
written (or, in a dry run, songs that can be written); check the per-song
details for how many recipe rows actually matched. Discovery does not
follow symlinks or junctions, and finding more than `max_files` songs
(default 100) stops the batch before anything is written.

Jobs are JSON files in a folder you choose — there is no daemon.
`song_job_submit(jobs_dir, steps)` validates and enqueues a job and
returns its ID; steps are `batch`, `recipe`, or `mixer` operations.
Relative paths in steps are resolved to absolute paths at submit time.
Run jobs with `song_job_run(jobs_dir, job_id)`, or from an external
scheduler (Task Scheduler, cron, …) with the CLI:

```text
python -m songfile.cli job-run <jobs_dir> [job_id]
python -m songfile.cli job-status <jobs_dir> [job_id]
```

Registering that schedule is up to you. Cancellation takes effect between
songs and steps. A job left in `running` by an interruption shows
`interrupted: true` in its status and resumes when run again **by ID**,
skipping recorded steps and existing outputs, so nothing is written
twice. Current limitations: the jobs folder and output folders need a
local filesystem with hard-link support (for example NTFS on Windows),
and a forcibly stopped process can leave a dot-prefixed staging folder
(`.song-batch-*`, `.job-*.tmp`) behind in the output tree.

### Preset parameter drivers

Preset internals differ per plug-in, so parameter access is implemented as
small per-vendor **drivers** (`songfile/preset_drivers.py`), matched by
verified VST3 class ID and state layout. Binary-only formats (e.g. Kontakt)
cannot expose parameters — use `song_transplant_preset` to move the whole
state instead.

| Driver | Verified products | Parameters |
|---|---|---|
| `toontrack` | EZdrummer 3 / EZbass / EZkeys 2 | DSL lines |
| `modo_bass` | MODO BASS | Wrapped XML attributes |
| `omnisphere` | Omnisphere | `SynthMaster` XML attributes |
| `vital` | Vital | JSON scalars |
| `scaler` | Scaler 2 | XML attributes |
| `ujam` | Virtual Guitarist AMBER 2 / IRON 2 | JSON scalars |
| `waves` | H-Comp Mono / VComp Mono / StudioVerse Instruments Stereo | Indexed `RealWorld` numeric tokens |
| `falcon` | Falcon | Compressed XML attributes |

Pass the `path` and `key` returned by `song_preset_params` to
`song_set_preset_param`, with `occurrence` for repeated addresses. Values are
strings in the preset's native format and units. Waves keys are zero-based
token positions; placeholder positions (`*`) are skipped.

Current limitations: Falcon presets are read-only when recompression cannot
reproduce the original zlib stream byte for byte. Parameter editing for
MODO BASS 2, the original Scaler, SampleTank 3/4, and other UJAM and Waves
products is unsupported. The added drivers are verified at the file level
(round-trip and CRC checks); after editing, open the result in the DAW and
confirm the plug-in loads and plays as expected.

**Only use preset editing/transplanting with presets you own the rights to.**
After a transplant, open the resulting song in the DAW and check that the
plug-in loads and plays as expected.

## Also included: `listen_compare.py`

A standalone CLI that compares two rendered WAV files objectively —
integrated LUFS and true peak (EBU R128 via ffmpeg), block RMS curves,
4-band spectral balance, and stereo correlation — and reports `MATCH` or
`DIFFERENT` against fixed thresholds. Useful for checking that the measured
indicators of an automated export fall within tolerance of a reference
render. The verdict covers the compared indicators only; a duration
difference is reported but is not part of the verdict, so check playback
length separately if that matters to you.

```
python listen_compare.py reference.wav candidate.wav [--json]
```

Exit code: 0 = MATCH, 1 = DIFFERENT, 2 = error. Requires ffmpeg
(found via PATH, or the WinGet Gyan.FFmpeg package on Windows).

## Measured timings

Reference figures from the author's machine (Windows desktop), for a
5 min 26 s song (48 kHz / 24-bit stereo WAV, 94 MB). The full-run figure
is the author's combined pipeline — this server for the edits, the
companion live server (below) for the DAW work, and `listen_compare.py`
for the check:

| Step | Time |
|---|---|
| Full unattended run: launch the DAW, open the song, export the mixdown, measure it, and compare it against a reference render | ~55 s |
| Mixdown export alone (this is Studio One's own rendering time) | ~18-24 s |
| `listen_compare.py` on a pair of 5 min 26 s renders | ~26 s |

This tool is built to run unattended, in the background while you are
away from the desk or busy doing something else — rather than for
interactive, in-the-moment editing.

## Requirements

- Python 3.11+ (developed and verified on 3.13)
- `mcp` Python package (see `requirements.txt`)
- Developed and verified against **Fender Studio Pro 8** song files on
  Windows. Other Studio One / Studio Pro versions are untested; the parser
  refuses or reports structures it does not understand rather than
  guessing at them.

### Verified environment (the author's setup)

- Windows desktop, **Fender Studio Pro 8**
- Python 3.13 with `mcp` 1.30
- ffmpeg (only for `listen_compare.py`): the Gyan FFmpeg full build,
  installed via WinGet
- MCP clients: Claude Code, Codex, Antigravity
- The file tools work with the DAW closed. No bridge device, no virtual
  MIDI port, and no running DAW are needed (unlike live-control servers).

## Setup

```
pip install -r requirements.txt
```

Register with your MCP client as a stdio server running `run_server.py`.

Claude Code:

```
claude mcp add studio-one-file -- python C:\path\to\run_server.py
```

Codex:

```
codex mcp add studio-one-file -- python C:\path\to\run_server.py
```

Tip: point `python` at the interpreter where you installed the
requirements (for example your venv's `python.exe`) to avoid PATH
surprises.

Antigravity (add an entry to the existing `mcpServers` object in
`mcp_config.json` — do not replace the file):

```json
{
  "mcpServers": {
    "studio-one-file": {
      "command": "python",
      "args": ["C:\\path\\to\\run_server.py"]
    }
  }
}
```

## Caveats and known limitations

Hard-won lessons from using this in a real workflow:

- **Close the song in Studio One before swapping in an edited copy.**
  The tools never touch the file the DAW has open — they always write a
  new file. But if you replace the open song's file on disk with an
  edited copy while the DAW still has it open, the DAW's next save (or
  autosave) will overwrite your replacement, and the DAW will not see
  the edit until the song is reopened. Work on the copy, then open the
  copy.
- **One writer at a time.** Run write operations on the same song
  sequentially. The refusal of existing output paths is a check, not a
  lock: two writes aimed at the same output path at the same moment are
  not coordinated. If a write is interrupted, an incomplete output file
  may remain — only open outputs from operations that completed.
- **Copies are full copies.** A `.song` embeds plug-in states,
  including large sampler states; such songs can take tens of MB per
  copy. Mind your disk space when scripting many edits.
- **Watch memory during unattended rendering.** When the DAW renders
  a large song (for example via the companion server in an automated
  pipeline), memory usage can spike. If other heavy applications are
  open at the same time, the machine can run low on memory and the DAW
  may stall mid-export. Close heavy apps before long unattended runs.
- **Version scope is narrow on purpose.** Only Studio Pro 8 files are
  verified. The parser refuses unknown structures instead of guessing;
  treat a refusal as a safety feature, not a bug.
- **Preset parameters are driver-based.** Coverage is the verified list
  above (Toontrack, MODO BASS, Omnisphere, Vital, Scaler 2, UJAM AMBER 2 /
  IRON 2, three Waves products, Falcon). Other plug-ins need a driver;
  binary-state plug-ins (e.g. Kontakt) can only be moved whole, via
  transplant.
- **`listen_compare` is a change detector, not a quality judge.** Its thresholds
  are fixed: a DIFFERENT verdict means "measurably different", not
  "audibly worse", and borderline renders can fall on either side.
  Final judgement belongs to your ears.
- **If `listen_compare.py` cannot find ffmpeg** on Windows, install the
  Gyan FFmpeg package via WinGet (package id `Gyan.FFmpeg`), or put
  `ffmpeg` on your PATH.

## Companion: live DAW control

This server deliberately covers the file side only. For controlling the
running DAW (transport, tracks, mixdown export), use it together with
[NeanderthalMan/studio-one-mcp](https://github.com/NeanderthalMan/studio-one-mcp)
by NeanderthalMan (MIT License) — a separate project that is **not** bundled here.

## Development

```
python -m pytest tests/
```

Tests use synthetic fixtures only; no real song files are included.

## License

MIT — see [LICENSE](LICENSE).
