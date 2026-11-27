# studio-one-file

An MCP server that reads and **edits Studio One song files (`.song`) directly** —
no DAW window required. Point your MCP client at a song file and it can inspect
notes and controllers, change the mixer, edit plug-in preset parameters, and
transplant whole preset states between songs.

> **Unofficial project.** Not affiliated with, endorsed by, or sponsored by
> Fender or PreSonus. "Studio One" and "Studio Pro" are trademarks of their
> respective owners.

## Why

Existing Studio One MCP servers drive the running DAW through a bridge device.
That is great for transport and live tweaks, but the song *file* itself —
the notes, CC data, mixer state and plug-in presets stored inside `.song` —
could only be read, not written. This server fills that gap: it parses the
`.song` container (ZIP + XML + PreSonus' x-format serialization + VST3 preset
chunks) and writes edited copies of it.

## Safety by design

Your original song is never modified.

- Every write operation produces a **new file**.
- Writing over the source file is refused, and writing to a path that already
  exists is refused.
- Preset transplants check that the source and destination plug-ins share the
  same VST3 class id (an explicit `force` flag is required otherwise).

Still: work on copies of songs you care about, and keep your own backups.
The `.song` format is reverse engineered and can change with DAW updates.

## MCP tools

| Tool | What it does |
| --- | --- |
| `song_inspect` | Song overview: tracks, note counts, channels |
| `song_notes` | Read note events of a track |
| `song_controllers` | Read CC / envelope data of a track |
| `song_mixer` | Read mixer channel gain / pan and fader automation |
| `song_copy` | Byte-exact copy of a song file |
| `song_edit` | Add / delete / update notes, set or remove controllers |
| `song_set_mixer` | Write channel gain / pan into a new copy |
| `song_presets` | List plug-in preset entries in a song |
| `song_preset_params` | Read parameters of a preset (driver-based, see below) |
| `song_set_preset_param` | Write a preset parameter into a new copy |
| `song_transplant_preset` | Copy a whole preset state from another song or a `.vstpreset` file |

### Preset parameter drivers

Preset internals differ per plug-in, so parameter access is implemented as
small per-vendor **drivers** (`songfile/preset_drivers.py`). The first driver
covers Toontrack products (EZdrummer 3 / EZbass / EZkeys 2), whose state is a
plain-text format. Text-based formats (XML / JSON style states) can be added
the same way. Binary-only formats (e.g. Kontakt) cannot expose parameters —
use `song_transplant_preset` to move the whole state instead.

**Only use preset editing/transplanting with presets you own the rights to.**

## Also included: `listen_compare.py`

A standalone CLI that compares two rendered WAV files objectively —
integrated LUFS and true peak (EBU R128 via ffmpeg), block RMS curves,
4-band spectral balance, and stereo correlation — and reports `MATCH` or
`DIFFERENT` against fixed thresholds. Useful for verifying that an automated
export really matches a reference render.

```
python listen_compare.py reference.wav candidate.wav [--json]
```

Exit code: 0 = MATCH, 1 = DIFFERENT, 2 = error. Requires ffmpeg
(found via PATH, or the WinGet Gyan.FFmpeg package on Windows).

## Measured timings

Reference figures from the author's machine (Windows desktop), for a
5 min 26 s song (48 kHz / 24-bit stereo WAV, 94 MB):

| Step | Time |
|---|---|
| Full unattended run: launch the DAW, open the song, export the mixdown, measure it, and compare it against a reference render | ~55 s |
| Mixdown export alone (this is Studio One's own rendering time) | ~18-24 s |
| `listen_compare.py` on a pair of 5 min 26 s renders | ~26 s |

This tool is built for unattended and parallel work - set it running
while you are away from the desk, or busy doing something else - rather
than for interactive, in-the-moment editing.

## Requirements

- Python 3.11+ (developed and verified on 3.13)
- `mcp` Python package (see `requirements.txt`)
- Developed and verified against **Fender Studio Pro 8** song files on
  Windows. Other Studio One / Studio Pro versions are untested; the parser
  will raise an error rather than guess if it meets an unknown structure.

## Setup

```
pip install -r requirements.txt
```

Register with your MCP client as a stdio server running `run_server.py`,
for example (Claude Code):

```
claude mcp add studio-one-file -- python /path/to/run_server.py
```

## Companion: live DAW control

This server deliberately covers the file side only. For controlling the
running DAW (transport, tracks, mixdown export), use it together with
[NeanderthalMan/studio-one-mcp](https://github.com/NeanderthalMan/studio-one-mcp)
by Adam Morgan (MIT License) — a separate project that is **not** bundled here.

## Development

```
python -m pytest tests/
```

Tests use synthetic fixtures only; no real song files are included.

## License

MIT — see [LICENSE](LICENSE).
