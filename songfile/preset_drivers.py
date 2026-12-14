# -*- coding: utf-8 -*-
"""Per-plugin preset state drivers (T-116).

The .vstpreset 'Comp' chunk holds each plugin's state in its own
format. A *driver* knows one family of formats: how to list its
parameters and how to rewrite one parameter value, keeping every
length field consistent. Drivers are registered in DRIVERS; the
generic code (songfile.vstpreset, SongFile.preset_copy, the MCP
tools) never hard-codes a plugin family, so new drivers can be added
one at a time as formats are verified (see T-110 survey).

Parameters use a '/'-joined path and a key. Occurrence disambiguates
repeated (path, key) pairs. Values are strings in the preset's units.
"""
import json
import re
import struct
import zlib
from dataclasses import dataclass
from xml.parsers import expat
from xml.sax.saxutils import escape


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


_NUMBER = rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?"
_JSON_NUMBER = rb"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?"
_JSON_STRING = rb'"(?:[^"\\]|\\.)*"'
_JSON_TOKEN = re.compile(
    rb'\s*(' + _JSON_STRING + rb'|' + _JSON_NUMBER + rb'|true|false|null|[][{}:,])')
_XML_TAG = re.compile(rb"""<[^\s/>]+(?:[^"'>]|"[^"]*"|'[^']*')*>""")
_XML_ATTR = re.compile(rb"""([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_VSTW_START = 176


@dataclass
class _Parameter:
    path: str
    key: str
    value: str
    start: int
    end: int
    syntax: str

    def replacement(self, value):
        if self.syntax == "xml":
            if re.search(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", value):
                raise PresetDriverError("invalid XML attribute character")
            return escape(value, {'"': "&quot;", "'": "&apos;", "\t": "&#9;",
                                  "\n": "&#10;", "\r": "&#13;"}).encode("utf-8")
        if self.syntax == "string":
            return json.dumps(value, ensure_ascii=True).encode("ascii")
        encoded = value.encode("utf-8")
        types = {"number": _JSON_NUMBER, "boolean": rb"true|false",
                 "null": rb"null", "waves": _NUMBER}
        if not re.fullmatch(types[self.syntax], encoded):
            raise PresetDriverError(f"invalid value for {self.syntax} parameter")
        return encoded


@dataclass
class _State:
    start: int
    end: int
    payload: bytes
    params: list
    lengths: tuple = ()
    compressed: bool = False
    juce_record_size: tuple = ()

    def write(self, comp, target, value):
        original = comp[self.start:self.end]
        if self.compressed and zlib.compress(self.payload, 6) != original:
            raise PresetDriverError(
                "Falcon is read-only for this preset: level-6 recompression differs")
        if value == target.value:
            return comp
        edited = (self.payload[:target.start] + target.replacement(value)
                  + self.payload[target.end:])
        blob = zlib.compress(edited, 6) if self.compressed else edited
        delta = len(blob) - len(original)
        header = bytearray(comp[:self.start])
        if self.juce_record_size:
            start, end = self.juce_record_size
            size = len(edited) + 10  # type byte, XML header and terminator
            width = (size.bit_length() + 7) // 8
            size_bytes = bytes([width]) + size.to_bytes(width, "little")
            delta += len(size_bytes) - (end - start)
        for offset, fmt in self.lengths:
            length = struct.unpack_from(fmt, header, offset)[0]
            change = len(edited) - len(self.payload) if (
                self.juce_record_size and offset == self.start - 4) else delta
            struct.pack_into(fmt, header, offset, length + change)
        if self.juce_record_size:
            header[start:end] = size_bytes
        if self.compressed:
            struct.pack_into("<I", header, 184, len(edited))
        return bytes(header) + blob + comp[self.end:]


def _vstw_lengths(comp):
    if (len(comp) < _VSTW_START or not comp.startswith(b"VstW")
            or comp[16:20] != b"CcnK" or comp[24:28] != b"FBCh"
            or struct.unpack_from(">I", comp, 20)[0] != len(comp) - 24
            or struct.unpack_from(">I", comp, 172)[0] != len(comp) - _VSTW_START):
        raise PresetDriverError("unverified VstW layout")
    return ((20, ">I"), (172, ">I"))


def _juce_xml(comp, offset):
    if comp[offset:offset + 4] != b"VC2!" or offset + 8 > len(comp):
        raise PresetDriverError("missing JUCE XML header")
    start = offset + 8
    end = start + struct.unpack_from("<I", comp, offset + 4)[0]
    if comp[end:end + 1] != b"\0":
        raise PresetDriverError("invalid JUCE XML length")
    return start, end


def _juce_binary_record_size(comp, offset, xml_size):
    end = offset - 1
    size = xml_size + 10
    width = (size.bit_length() + 7) // 8
    start = end - width - 1
    if (comp[end] != 8 or
            comp[start:end] != bytes([width]) + size.to_bytes(width, "little")):
        raise PresetDriverError("unverified MODO BASS binary record length")
    return start, end


def _xml_params(payload, root=None, waves=False):
    # Expat supplies byte positions and decoded attribute values. Splice the
    # lexical attribute span so indentation, entities and siblings survive.
    parser = expat.ParserCreate("UTF-8")
    stack = []
    params = []

    def reject_doctype(*_):
        raise PresetDriverError("unsupported XML document type")

    def start(tag, attrs):
        if not stack and root is not None and tag != root:
            raise PresetDriverError(f"expected XML root {root}")
        index = parser.CurrentByteIndex
        opening = _XML_TAG.match(payload, index)
        if opening is None:
            raise PresetDriverError("invalid XML opening tag")
        real_world = waves and tag == "Parameters" and attrs.get("Type") == "RealWorld"
        stack.append((tag, opening.end() if real_world else None))
        if waves or not attrs:
            return
        path = "/".join(name for name, _ in stack)
        for attr in _XML_ATTR.finditer(payload, index + len(tag.encode("utf-8")) + 1,
                                       opening.end()):
            key = attr[1].decode("utf-8")
            group = 2 if attr[2] is not None else 3
            params.append(_Parameter(path, key, attrs[key], *attr.span(group), "xml"))

    def end(_):
        begin = stack[-1][1]
        if begin is not None:
            path = "/".join(name for name, _ in stack)
            finish = parser.CurrentByteIndex
            tokens = list(re.finditer(rb"\S+", payload[begin:finish]))
            if any(t[0] != b"*" and not re.fullmatch(_NUMBER, t[0]) for t in tokens):
                raise PresetDriverError("unsupported Waves RealWorld token")
            for index, token in enumerate(tokens):
                if token[0] != b"*":
                    params.append(_Parameter(path, str(index), token[0].decode("ascii"),
                                             begin + token.start(), begin + token.end(), "waves"))
        stack.pop()

    parser.StartDoctypeDeclHandler = reject_doctype
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(payload, True)
    except (expat.ExpatError, UnicodeError) as exc:
        raise PresetDriverError("invalid UTF-8 preset XML") from exc
    return params


def _json_params(payload):
    # Validate before walking tokens. Offsets refer to the original UTF-8,
    # and duplicate object keys retain their occurrence order.
    def reject_constant(_):
        raise PresetDriverError("non-finite JSON constant")

    def child_path(path, key):
        segment = key.replace("~", "~0").replace("/", "~1") if key else "~2"
        return path + (segment,)

    params = []
    tokens = iter(_JSON_TOKEN.finditer(payload))

    def walk(token, path, key):
        raw = token[1]
        if raw == b"{":
            member = next(tokens)[1]
            while member != b"}":
                name = json.loads(member)
                next(tokens)  # colon
                walk(next(tokens), child_path(path, key) if key is not None else path, name)
                member = next(tokens)[1]
                if member == b",":
                    member = next(tokens)[1]
        elif raw == b"[":
            element = next(tokens)
            index = 0
            while element[1] != b"]":
                walk(element, child_path(path, key), str(index))
                index += 1
                element = next(tokens)
                if element[1] == b",":
                    element = next(tokens)
        else:
            syntax = {b"true": "boolean", b"false": "boolean", b"null": "null"}.get(
                raw, "number")
            if raw.startswith(b'"'):
                value, syntax = json.loads(raw), "string"
            else:
                value = raw.decode("ascii")
            params.append(_Parameter("/".join(path), key, value, *token.span(1), syntax))

    try:
        state = json.loads(payload.decode("utf-8"), parse_constant=reject_constant)
        if not isinstance(state, dict):
            raise PresetDriverError("expected a JSON object")
        walk(next(tokens), (), None)
    except (ValueError, RecursionError, StopIteration) as exc:
        raise PresetDriverError("invalid UTF-8 preset JSON") from exc
    return state, params


class _StructuredDriver(PresetDriver):
    class_ids = ()

    def matches(self, class_id, comp):
        if class_id.upper() not in self.class_ids:
            return False
        try:
            return any(state.params for state in self._states(comp))
        except PresetDriverError:
            return False

    def list_params(self, comp):
        params = []
        occurrences = {}
        for state in self._states(comp):
            for p in state.params:
                address = (p.path, p.key)
                occurrence = occurrences.get(address, 0)
                params.append({"path": p.path, "key": p.key, "value": p.value,
                               "occurrence": occurrence})
                occurrences[address] = occurrence + 1
        return params

    def set_param(self, comp, path, key, value, occurrence=0):
        hits = [(state, p) for state in self._states(comp) for p in state.params
                if p.path == path and p.key == key]
        if not 0 <= occurrence < len(hits):
            raise PresetDriverError(
                f"parameter not found: path={path!r} key={key!r} occurrence={occurrence}")
        state, target = hits[occurrence]
        out = state.write(comp, target, value)
        return out, {"before": target.value, "after": value, "path": path,
                     "key": key, "occurrence": occurrence, "delta_bytes": len(out) - len(comp)}


class ModoBassDriver(_StructuredDriver):
    name = "modo_bass"
    class_ids = ("5653544D6462316D6F646F2062617373",)

    def _states(self, comp):
        lengths = _vstw_lengths(comp)
        trailer = comp.rfind(b"\0" * 8 + _TRAILER_MARK)
        offset = comp.find(b"VC2!", _VSTW_START, trailer)
        if trailer < 0 or offset < 192 or offset > 195:
            raise PresetDriverError("missing MODO BASS state records")
        states = []
        while offset >= 0:
            start, end = _juce_xml(comp, offset)
            if end >= trailer:
                raise PresetDriverError("MODO BASS XML extends into host trailer")
            payload = comp[start:end]
            params = _xml_params(payload, root="Main" if not states else None)
            record_size = _juce_binary_record_size(comp, offset, end - start)
            if not states and record_size[0] != 189:
                raise PresetDriverError("unverified first MODO BASS record")
            states.append(_State(start, end, payload, params, lengths + ((offset + 4, "<I"),),
                                 juce_record_size=record_size))
            offset = comp.find(b"VC2!", end + 1, trailer)
        return states


class OmnisphereDriver(_StructuredDriver):
    name = "omnisphere"
    class_ids = ("84E8DE5F9255222296FAE4133C935A18",)

    def _states(self, comp):
        if len(comp) < 29 or struct.unpack_from("<4I", comp) != (999999999, 0, 1, 0):
            raise PresetDriverError("unverified Omnisphere header")
        start = 24
        end = start + struct.unpack_from("<I", comp, 16)[0] - 1
        if end < start or comp[end:] != b"\0" * 5:
            raise PresetDriverError("invalid Omnisphere XML length")
        payload = comp[start:end]
        return [_State(start, end, payload, _xml_params(payload, "SynthMaster"), ((16, "<I"),))]


class ScalerDriver(_StructuredDriver):
    name = "scaler"
    class_ids = ("ABCDEF019182FAEB654D616953636C32",)

    def _states(self, comp):
        start, end = _juce_xml(comp, 0)
        if not comp.startswith(b"\0" * 9 + _TRAILER_MARK, end):
            raise PresetDriverError("unverified Scaler host trailer")
        payload = comp[start:end]
        return [_State(start, end, payload, _xml_params(payload, "Scaler"), ((4, "<I"),))]


def _json_state(comp, start, trailer, state_key, state_type, lengths=()):
    end = comp.rfind(trailer, start)
    if end < 0 or not comp.startswith(b"{", start):
        raise PresetDriverError("JSON state or host trailer missing")
    payload = comp[start:end]
    state, params = _json_params(payload)
    if not isinstance(state.get(state_key), state_type):
        raise PresetDriverError("missing expected JSON state field")
    return [_State(start, end, payload, params, lengths)]


class VitalDriver(_StructuredDriver):
    name = "vital"
    class_ids = ("56535456697461766974616C00000000",)

    def _states(self, comp):
        lengths = _vstw_lengths(comp)
        # The observed Vital wrapper has 17 NULs before JUCEPrivateData.
        return _json_state(comp, _VSTW_START, b"\0" * 17 + _TRAILER_MARK,
                           "settings", dict, lengths)


class UjamDriver(_StructuredDriver):
    name = "ujam"
    class_ids = ("ABCDEF019182FAEB554A414D5647414D", "ABCDEF019182FAEB554A414D56474952")

    def _states(self, comp):
        return _json_state(comp, 0, b"\0" * 8 + _TRAILER_MARK, "dsp_settings", list)


class WavesDriver(_StructuredDriver):
    name = "waves"
    class_ids = ("565354434C414D682D636F6D70206D6F", "5653544E56434D76636F6D70206D6F6E",
                 "5653545752484973747564696F766572")

    def _states(self, comp):
        start = 28
        if len(comp) < start or struct.unpack_from(">II", comp, 4) != (3, 1):
            raise PresetDriverError("unverified Waves header")
        end = start + struct.unpack_from(">I", comp, 20)[0]
        if end > len(comp) or struct.unpack_from(">I", comp)[0] - end not in (0, 4):
            raise PresetDriverError("invalid Waves XML length")
        payload = comp[start:end]
        return [_State(start, end, payload, _xml_params(payload, "PresetChunkXMLTree", waves=True),
                       ((0, ">I"), (20, ">I")))]


class FalconDriver(_StructuredDriver):
    name = "falcon"
    class_ids = ("565354466C636E66616C636F6E000000",)

    def _states(self, comp):
        lengths = _vstw_lengths(comp)
        start = 188
        if len(comp) <= start or comp[176:184] != b"UVI4\x01\0\0\0":
            raise PresetDriverError("unverified Falcon compression header")
        size = struct.unpack_from("<I", comp, 184)[0]
        if size > 64 * 1024 * 1024:
            raise PresetDriverError("Falcon XML exceeds the decompression limit")
        decoder = zlib.decompressobj()
        try:
            payload = decoder.decompress(comp[start:], size + 1)
        except zlib.error as exc:
            raise PresetDriverError("invalid Falcon zlib stream") from exc
        end = len(comp) - len(decoder.unused_data)
        if (not decoder.eof or len(payload) != size
                or not comp.startswith(b"\0" * 8 + _TRAILER_MARK, end)):
            raise PresetDriverError("invalid Falcon stream size or trailer")
        return [_State(start, end, payload, _xml_params(payload, "UVI4"),
                       lengths, compressed=True)]


DRIVERS = [
    ModoBassDriver(), OmnisphereDriver(), VitalDriver(), ScalerDriver(),
    UjamDriver(), WavesDriver(), FalconDriver(), ToontrackDriver(),
]


def find_driver(class_id: str, comp: bytes):
    """The registered driver handling this Comp chunk, or None."""
    candidates = [driver for driver in DRIVERS
                  if class_id.upper() in getattr(driver, "class_ids", ())]
    for driver in candidates or DRIVERS:
        if driver.matches(class_id, comp):
            return driver
    return None
