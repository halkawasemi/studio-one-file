# -*- coding: utf-8 -*-
"""Mixer (Devices/audiomixer.xml) gain / pan editing.

The mixer document is plain XML text inside the .song zip. Channel
elements (AudioTrackChannel, AudioSynthChannel, ...) carry the fader
state as attributes: ``gain`` (linear, 1.0 = unity) on every channel and
``pan`` on channels that have a pan control. Stage A of T-068 verified
these attributes exist nowhere else in the file (the only other
gain=/pan= hits are inside an FX-chain preset binary, unrelated to the
mixer).

Pan direction: this module's API uses the intuitive scale
(0.0 = left, 0.5 = centre, 1.0 = right), but the file stores pan
INVERTED (stored 1.0 = hard left, stored 0.0 = hard right) and the
conversion happens at the file boundary (pan_to_stored /
pan_from_stored). Evidence (T-086): values 0.25 / 0.75 written raw
displayed as R50 / L50 in the DAW, and across 2,339 songs the channels
labelled L sit above stored 0.5 (80 vs 1) while channels labelled R
sit below it (61 vs 22), extremes matching exactly
("GTR L" stored 1.0, "GTR R" stored 0.0).

Edits are surgical text replacements inside the target channel's tag,
so the rest of the document stays byte-identical. Values are written
the way the DAW writes them: rounded to float32 precision, integral
values as plain integers ("1", "0"), others as full decimals.
"""
import re
import struct

_CHANNEL_RE = re.compile(r"<(\w*Channel)\b([^>]*)>")
_ATTR_RE = re.compile(r'([\w:]+)="([^"]*)"')

# AutomationRegion titles the DAW uses for fader automation (ja / en).
_VOLUME_TITLES = {"ボリューム", "Volume"}
_PAN_TITLES = {"パン", "Pan"}


def _f32(value: float) -> float:
    return struct.unpack("f", struct.pack("f", float(value)))[0]


def pan_from_stored(stored: float) -> float:
    """Stored pan -> intuitive pan (0 = left, 0.5 = centre, 1 = right)."""
    return 1.0 - float(stored)


def pan_to_stored(pan: float) -> float:
    """Intuitive pan (0 = left, 0.5 = centre, 1 = right) -> stored pan."""
    return 1.0 - float(pan)


def format_value(value: float) -> str:
    """Format a gain/pan value the way the DAW writes it in the XML."""
    f = _f32(value)
    if f == int(f) and abs(f) < 1e15:
        return str(int(f))
    return repr(f)


def gain_from_db(db: float) -> float:
    return 10.0 ** (float(db) / 20.0)


# Fader automation (.envelopex) stores volume in a normalised domain:
# value = gain * VOL_ENV_PER_GAIN, measured on a real mix session
# (T-225 recon for the C series): across 18 tracks the first envelope
# value divided by the channel's static gain was exactly this constant
# (0.31623..., i.e. 1.0 in the envelope domain is about +10 dB).
VOL_ENV_PER_GAIN = 0.3162355422973633


def env_from_gain(gain: float) -> float:
    """Linear gain -> fader-automation envelope value."""
    return float(gain) * VOL_ENV_PER_GAIN


def gain_from_env(value: float) -> float:
    """Fader-automation envelope value -> linear gain."""
    return float(value) / VOL_ENV_PER_GAIN


def env_from_db(db: float) -> float:
    return env_from_gain(gain_from_db(db))


def db_from_gain(gain: float):
    if gain <= 0:
        return None  # -inf
    import math
    return 20.0 * math.log10(gain)


class ChannelTag:
    """One channel element's opening tag, with its span in the text."""

    def __init__(self, kind, attrs, start, end, tag_text):
        self.kind = kind
        self.attrs = attrs
        self.start = start
        self.end = end
        self.tag_text = tag_text

    @property
    def name(self):
        return self.attrs.get("name")

    @property
    def label(self):
        return self.attrs.get("label")

    def describe(self):
        out = {"kind": self.kind, "name": self.name, "label": self.label,
               "gain": float(self.attrs["gain"]) if "gain" in self.attrs else None,
               "pan": (pan_from_stored(float(self.attrs["pan"]))
                       if "pan" in self.attrs else None)}
        for key in ("mute", "solo"):
            if key in self.attrs:
                out[key] = self.attrs[key] == "1"
        return out


def scan_channels(xml_text: str):
    """All channel opening tags in document order."""
    out = []
    for m in _CHANNEL_RE.finditer(xml_text):
        attrs = dict(_ATTR_RE.findall(m.group(2)))
        if "gain" not in attrs:
            continue
        out.append(ChannelTag(m.group(1), attrs, m.start(), m.end(), m.group(0)))
    return out


def _select(channels, selector) -> ChannelTag:
    """Resolve a selector: {"index": i} | {"label": s} | {"kind","name"}."""
    if "index" in selector:
        i = int(selector["index"])
        if not 0 <= i < len(channels):
            raise IndexError(f"channel index out of range: {i}")
        return channels[i]
    if "kind" in selector and "name" in selector:
        for c in channels:
            if c.kind == selector["kind"] and c.name == selector["name"]:
                return c
        raise KeyError(f"no channel {selector['kind']}/{selector['name']}")
    if "label" in selector:
        hits = [c for c in channels if c.label == selector["label"]]
        if not hits:
            raise KeyError(f"no channel labelled {selector['label']!r}")
        if len(hits) > 1:
            raise ValueError(
                f"label {selector['label']!r} matches {len(hits)} channels; "
                "select by index or kind+name instead: "
                + ", ".join(f"{c.kind}/{c.name}" for c in hits))
        return hits[0]
    raise ValueError(f"selector needs index, label, or kind+name: {selector!r}")


def _set_attr(tag_text: str, attr: str, value: str) -> str:
    pattern = re.compile(r'(?<![\w:.-])' + re.escape(attr) + r'="[^"]*"')
    if pattern.search(tag_text):
        return pattern.sub(f'{attr}="{value}"', tag_text, count=1)
    raise KeyError(f"channel carries no {attr!r} attribute")


_PANNER_RE = re.compile(r'<Attributes\b[^>]*x:id="Panner"[^>]*>')


def _find_panner(xml_text: str, channel: ChannelTag, channels):
    """Locate the channel's Panner child tag (span + text), or None.

    Current-format channels carry their operative pan in a child
    element ``<Attributes x:id="Panner" panX1="..." ...>``; the DAW
    writes the same value to the opening tag's ``pan`` attribute and
    to ``panX1``, and on load the Panner wins when they disagree
    (verified in T-086: a tag-only edit was ignored by the DAW).
    Older-format files have no Panner child and the tag is the store.
    """
    if channel.tag_text.endswith("/>"):
        return None
    later = [c.start for c in channels if c.start > channel.start]
    limit = min(later) if later else len(xml_text)
    closing = xml_text.find(f"</{channel.kind}>", channel.end, limit)
    if closing != -1:
        limit = closing
    m = _PANNER_RE.search(xml_text, channel.end, limit)
    if not m:
        return None
    return m.start(), m.end(), m.group(0)


def apply_settings(xml_text: str, settings) -> tuple:
    """Apply gain/pan settings; returns (new_text, per-setting results).

    Each setting: a selector (see _select) plus optional ``gain``
    (linear) / ``gain_db``, ``pan`` (0..1 on the intuitive scale,
    0 = left; converted to the inverted stored scale on write), and
    ``mute`` / ``solo`` (booleans; channels that carry no such
    attribute, e.g. input channels, are an error). A pan
    setting writes both the opening tag's ``pan`` attribute and the
    Panner child's ``panX1`` when the channel has one (see
    _find_panner). Reported before/after pans are on the intuitive
    scale; ``panner_panX1_after`` is the raw stored value written.
    Raises on the first invalid setting; nothing is written by the
    caller in that case.
    """
    channels = scan_channels(xml_text)
    results = []
    # Apply from the end of the document backwards so spans stay valid.
    edits = []
    seen_spans = set()
    for setting in settings:
        channel = _select(channels, setting)
        if (channel.start, channel.end) in seen_spans:
            raise ValueError(
                f"channel selected twice: {channel.kind}/{channel.name}")
        seen_spans.add((channel.start, channel.end))
        edits_before = len(edits)
        entry = {"channel": channel.describe()}
        new_tag = channel.tag_text
        if "gain_db" in setting and "gain" in setting:
            raise ValueError("give only one of gain / gain_db")
        if "gain_db" in setting:
            gain = gain_from_db(setting["gain_db"])
        else:
            gain = setting.get("gain")
        if gain is not None:
            if gain < 0:
                raise ValueError(f"gain must be >= 0: {gain}")
            new_tag = _set_attr(new_tag, "gain", format_value(gain))
            entry["gain_before"] = float(channel.attrs["gain"])
            entry["gain_after"] = _f32(gain)
        if setting.get("pan") is not None:
            pan = float(setting["pan"])
            if not 0.0 <= pan <= 1.0:
                raise ValueError(f"pan out of range 0..1: {pan}")
            if "pan" not in channel.attrs:
                raise ValueError(
                    f"channel {channel.kind}/{channel.label!r} has no pan control")
            stored = pan_to_stored(pan)
            new_tag = _set_attr(new_tag, "pan", format_value(stored))
            entry["pan_before"] = pan_from_stored(float(channel.attrs["pan"]))
            entry["pan_after"] = _f32(pan)
            panner = _find_panner(xml_text, channel, channels)
            if panner is not None:
                p_start, p_end, p_tag = panner
                new_p_tag = _set_attr(p_tag, "panX1", format_value(stored))
                edits.append((p_start, p_end, new_p_tag))
                entry["panner_panX1_after"] = _f32(stored)
        for key in ("mute", "solo"):
            if key in setting:
                val = setting[key]
                if not isinstance(val, bool):
                    raise ValueError(f"{key} must be a boolean: {val!r}")
                if key not in channel.attrs:
                    raise ValueError(
                        f"channel {channel.kind}/{channel.label!r} "
                        f"has no {key} control")
                new_tag = _set_attr(new_tag, key, "1" if val else "0")
                entry[f"{key}_before"] = channel.attrs[key] == "1"
                entry[f"{key}_after"] = val
        if new_tag == channel.tag_text and len(edits) == edits_before:
            raise ValueError(f"setting changes nothing: {setting!r}")
        edits.append((channel.start, channel.end, new_tag))
        results.append(entry)
    new_text = xml_text
    for start, end, new_tag in sorted(edits, reverse=True):
        new_text = new_text[:start] + new_tag + new_text[end:]
    return new_text, results


def automation_by_track(song_xml_root) -> dict:
    """Track name -> {param: envelope entry name} for fader automation.

    Reads MediaTrack elements of Song/song.xml: their AutomationRegion
    entries with identity param:///AudioMixer/.../<param> are the
    channel's volume / pan automation, and the region's Url child
    (x:id="points") names the .envelopex entry holding the points.
    The param is classified from the identity suffix ("volume", or
    pan-like suffixes such as "panL_R").
    """
    return {name: {param: entries[-1] for param, entries in params.items()}
            for name, params in automation_regions(song_xml_root)}


def _track_regions(element):
    for child in element:
        if child.tag.endswith("AutomationRegion"):
            yield child
        elif not child.tag.endswith("MediaTrack"):
            yield from _track_regions(child)


def automation_regions(song_xml_root):
    """Yield each track's volume/pan region entries, retaining duplicates."""
    for track in song_xml_root.iter():
        if not track.tag.endswith("MediaTrack"):
            continue
        name = track.get("name")
        params = {}
        for el in _track_regions(track):
            identity = el.get("identity") or ""
            if not identity.startswith("param:///AudioMixer/"):
                continue
            suffix = identity.rsplit("/", 1)[-1].lower()
            if suffix == "volume":
                param = "volume"
            elif "pan" in suffix:
                param = "pan"
            else:
                continue
            url = None
            for child in el.iter():
                if not child.tag.endswith("Url"):
                    continue
                is_points = any(k.endswith("}id") and v == "points"
                                for k, v in child.attrib.items())
                if is_points:
                    raw_url = child.get("url") or ""
                    if raw_url.startswith("media:///"):
                        url = raw_url[len("media:///"):]
            params.setdefault(param, []).append(url)
        if name and params:
            yield name, params
