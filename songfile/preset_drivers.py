# -*- coding: utf-8 -*-
"""Per-plugin preset state drivers (T-116).

The .vstpreset 'Comp' chunk holds each plugin's state in its own
format. A *driver* knows one family of formats: how to list its
parameters and how to rewrite one parameter value, keeping every
length field consistent. Drivers are registered in DRIVERS; the
generic code (songfile.vstpreset, SongFile.preset_copy, the MCP
tools) never hard-codes a plugin family, so new drivers can be added
one at a time as formats are verified (see T-110 survey).

Parameter addressing: ``path`` is the '/'-joined block path of the
parameter line (e.g. "SAMPLER/HQ"), ``key`` its first token, and
``occurrence`` disambiguates repeated (path, key) pairs. ``value``
is the rest of the line after the key.
"""
import struct


class PresetDriverError(ValueError):
    pass


class PresetDriver:
    name = "abstract"

    def matches(self, class_id: str, comp: bytes) -> bool:
        raise NotImplementedError

    def list_params(self, comp: bytes) -> list:
        raise NotImplementedError

    def set_param(self, comp: bytes, path: str, key: str, value: str,
                  occurrence: int = 0):
        """Return (new_comp_bytes, {"before": ..., "after": ...})."""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Toontrack (EZdrummer 3 / EZbass / EZkeys 2): plain-text DSL state.

_TRAILER_MARK = b"JUCEPrivateData"


def _text_span(comp: bytes):
    """(start, end) of the DSL text inside a Toontrack Comp chunk.

    The text is preceded by a binary header (a JUCE 'VstW' wrapper for
    EZdrummer/EZbass, nothing for EZkeys) and followed by a host
    trailer (8 zero bytes + 'JUCEPrivateData' ...). Both neighbours
    are preserved verbatim by the caller.
    """
    starts = [i for i in (comp.find(b"PlugVersion"), comp.find(b"SAMPLER"))
              if i >= 0]
    if not starts:
        raise PresetDriverError("no Toontrack state text found")
    start = min(starts)
    juce = comp.find(_TRAILER_MARK)
    if juce >= 0:
        end = juce - 8 if comp[juce - 8:juce] == b"\x00" * 8 else juce
    else:
        end = len(comp)
        while end > start and comp[end - 1] == 0:
            end -= 1
    return start, end


def _parse_dsl(text: str):
    """Parse DSL lines into parameter entries with block paths."""
    params = []
    stack = []
    for lineno, raw in enumerate(text.split("\n")):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped == "}":
            if stack:
                stack.pop()
            continue
        if stripped.endswith("{"):
            stack.append(stripped[:-1].strip().split(" ")[0])
            continue
        parts = stripped.split(" ", 1)
        params.append({
            "path": "/".join(stack),
            "key": parts[0],
            "value": parts[1] if len(parts) > 1 else "",
            "line": lineno,
        })
    return params


class ToontrackDriver(PresetDriver):
    name = "toontrack"

    def matches(self, class_id: str, comp: bytes) -> bool:
        try:
            start, end = _text_span(comp)
        except PresetDriverError:
            return False
        text = comp[start:end]
        return (b"SAMPLER" in text
                and (b"soundlib \"EZ" in text or b"PlugVersion" in text))

    def list_params(self, comp: bytes) -> list:
        start, end = _text_span(comp)
        return _parse_dsl(comp[start:end].decode("utf-8"))

    def set_param(self, comp: bytes, path: str, key: str, value: str,
                  occurrence: int = 0):
        start, end = _text_span(comp)
        text = comp[start:end].decode("utf-8")
        params = _parse_dsl(text)
        hits = [p for p in params if p["path"] == path and p["key"] == key]
        if len(hits) <= occurrence:
            raise PresetDriverError(
                f"parameter not found: path={path!r} key={key!r} "
                f"occurrence={occurrence} (found {len(hits)})")
        target = hits[occurrence]
        lines = text.split("\n")
        raw = lines[target["line"]]
        indent = raw[:len(raw) - len(raw.lstrip())]
        lines[target["line"]] = indent + key + (" " + value if value else "")
        new_text = "\n".join(lines)
        delta = len(new_text.encode("utf-8")) - len(text.encode("utf-8"))
        prefix = bytearray(comp[:start])
        if comp[:4] == b"VstW":
            # JUCE wrapper length fields (verified in T-116 step 1):
            # 'CcnK' size at byte 20 (BE) == len(comp) - 24, and the
            # state length at start-4 (BE) == len(comp) - start.
            if comp[16:20] != b"CcnK":
                raise PresetDriverError("VstW wrapper without CcnK chunk")
            ccnk = struct.unpack(">i", comp[20:24])[0]
            state_len = struct.unpack(">i", comp[start - 4:start])[0]
            if ccnk != len(comp) - 24 or state_len != len(comp) - start:
                raise PresetDriverError(
                    "VstW length fields do not match the verified layout; "
                    "refusing to write")
            struct.pack_into(">i", prefix, 20, ccnk + delta)
            struct.pack_into(">i", prefix, start - 4, state_len + delta)
        new_comp = bytes(prefix) + new_text.encode("utf-8") + comp[end:]
        return new_comp, {"before": target["value"], "after": value,
                          "path": path, "key": key,
                          "occurrence": occurrence, "delta_bytes": delta}


DRIVERS = [ToontrackDriver()]


def find_driver(class_id: str, comp: bytes):
    """The registered driver handling this Comp chunk, or None."""
    for driver in DRIVERS:
        if driver.matches(class_id, comp):
            return driver
    return None
