# -*- coding: utf-8 -*-
"""Parser for the PreSonus "x" serialization used in .musicx / .envelopex files.

Format (reverse-engineered in T-068 Stage A, 2026-11-24):
  object : '{' member* '}'
  member : 'i' <key length: 1 byte> <key bytes> <value>
  array  : '[' value* ']'
  value  : object | array | typed scalar
  scalar tags:
    'D' : float64 big-endian
    'f' : float32 big-endian (assumed, not yet observed)
    'i' : int8   signed
    'U' : uint8
    'I' : int16  big-endian signed
    'u' : uint16 big-endian (assumed, not yet observed)
    'l' : int32  big-endian (assumed, not yet observed)
    'L' : uint32 big-endian (assumed, not yet observed)
    'S' : string — a tagged integer value giving the byte length,
          followed by that many UTF-8 bytes (observed 2026-11-24 in
          controller envelopes: identity "Control/1", title "Modulation")

Observed in real data: objects, arrays, 'D', 'i', 'U', 'I', 'S'.
Unknown tags raise XFormatError instead of guessing.

Writing (dump) uses the narrowest integer tag, matching the DAW:
  -128..127 -> 'i', 128..255 -> 'U', 256..32767 -> 'I'.
Floats are always written as 'D'. Dict order is preserved, so a
parse -> dump round trip reproduces the original bytes for documents
that only use observed tags.
"""
import struct


class XFormatError(ValueError):
    pass


_INT_TAGS = {
    ord('i'): ('>b', 1),
    ord('U'): ('>B', 1),
    ord('I'): ('>h', 2),
    ord('u'): ('>H', 2),
    ord('l'): ('>i', 4),
    ord('L'): ('>I', 4),
}


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def _byte(self) -> int:
        if self.pos >= len(self.data):
            raise XFormatError("unexpected end of data")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def _take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise XFormatError("unexpected end of data")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def value(self):
        tag = self._byte()
        if tag == ord('{'):
            return self._object()
        if tag == ord('['):
            return self._array()
        if tag == ord('D'):
            return struct.unpack('>d', self._take(8))[0]
        if tag == ord('f'):
            return struct.unpack('>f', self._take(4))[0]
        if tag in _INT_TAGS:
            fmt, size = _INT_TAGS[tag]
            return struct.unpack(fmt, self._take(size))[0]
        if tag == ord('S'):
            length = self.value()
            if not isinstance(length, int) or length < 0:
                raise XFormatError(
                    f"string length is not a non-negative int at offset {self.pos}")
            return self._take(length).decode('utf-8')
        raise XFormatError(f"unknown tag 0x{tag:02x} at offset {self.pos - 1}")

    def _object(self):
        obj = {}
        while True:
            marker = self._byte()
            if marker == ord('}'):
                return obj
            if marker != ord('i'):
                raise XFormatError(
                    f"expected 'i' member marker or '}}', got 0x{marker:02x} "
                    f"at offset {self.pos - 1}")
            key_len = self._byte()
            key = self._take(key_len).decode('utf-8')
            obj[key] = self.value()

    def _array(self):
        items = []
        while True:
            if self.pos >= len(self.data):
                raise XFormatError("unterminated array")
            if self.data[self.pos] == ord(']'):
                self.pos += 1
                return items
            items.append(self.value())


def parse(data: bytes):
    """Parse one complete x-format document and return the root value."""
    reader = _Reader(data)
    result = reader.value()
    if reader.pos != len(data):
        raise XFormatError(
            f"trailing bytes: parsed {reader.pos} of {len(data)} bytes")
    return result


def _dump_int(value: int) -> bytes:
    if -128 <= value <= 127:
        return b'i' + struct.pack('>b', value)
    if 128 <= value <= 255:
        return b'U' + struct.pack('>B', value)
    if 256 <= value <= 32767:
        return b'I' + struct.pack('>h', value)
    raise XFormatError(f"integer {value} outside the observed tag ranges")


def dump(value) -> bytes:
    """Serialize a parsed document back to x-format bytes."""
    if isinstance(value, dict):
        out = bytearray(b'{')
        for key, item in value.items():
            key_bytes = key.encode('utf-8')
            if len(key_bytes) > 255:
                raise XFormatError(f"key too long: {key!r}")
            out += b'i' + bytes([len(key_bytes)]) + key_bytes
            out += dump(item)
        out += b'}'
        return bytes(out)
    if isinstance(value, list):
        out = bytearray(b'[')
        for item in value:
            out += dump(item)
        out += b']'
        return bytes(out)
    if isinstance(value, float):
        return b'D' + struct.pack('>d', value)
    if isinstance(value, int):
        return _dump_int(value)
    if isinstance(value, str):
        raw = value.encode('utf-8')
        return b'S' + _dump_int(len(raw)) + raw
    raise XFormatError(f"cannot serialize {type(value).__name__}")
