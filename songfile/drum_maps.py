# -*- coding: utf-8 -*-
"""Drum map data for the B9 remap tools.

Only the General MIDI percussion reference is bundled: it is a
published standard, and both major drum instruments in the target
library (EZdrummer 3, Addictive Drums 2) ship GM-compatible maps of
their own. Vendor-specific maps are NOT bundled, because their
authoritative source is the vendor manual; callers pass any
{from_pitch: to_pitch} mapping inline, or register named maps in
NAMED_MAPS at runtime.
"""

GM_DRUM_NAMES = {
    35: "Acoustic Bass Drum", 36: "Bass Drum 1", 37: "Side Stick",
    38: "Acoustic Snare", 39: "Hand Clap", 40: "Electric Snare",
    41: "Low Floor Tom", 42: "Closed Hi-Hat", 43: "High Floor Tom",
    44: "Pedal Hi-Hat", 45: "Low Tom", 46: "Open Hi-Hat",
    47: "Low-Mid Tom", 48: "Hi-Mid Tom", 49: "Crash Cymbal 1",
    50: "High Tom", 51: "Ride Cymbal 1", 52: "Chinese Cymbal",
    53: "Ride Bell", 54: "Tambourine", 55: "Splash Cymbal",
    56: "Cowbell", 57: "Crash Cymbal 2", 58: "Vibraslap",
    59: "Ride Cymbal 2", 60: "Hi Bongo", 61: "Low Bongo",
    62: "Mute Hi Conga", 63: "Open Hi Conga", 64: "Low Conga",
    65: "High Timbale", 66: "Low Timbale", 67: "High Agogo",
    68: "Low Agogo", 69: "Cabasa", 70: "Maracas",
    71: "Short Whistle", 72: "Long Whistle", 73: "Short Guiro",
    74: "Long Guiro", 75: "Claves", 76: "Hi Wood Block",
    77: "Low Wood Block", 78: "Mute Cuica", 79: "Open Cuica",
    80: "Mute Triangle", 81: "Open Triangle",
}

# Named {from_pitch: to_pitch} maps. "gm" is the identity over the
# GM range (a sane no-op baseline and a shape reference for callers).
NAMED_MAPS = {
    "gm": {pitch: pitch for pitch in GM_DRUM_NAMES},
}
