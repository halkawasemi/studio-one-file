# -*- coding: utf-8 -*-
"""VST3 preset container (.vstpreset) parsing and rebuilding (T-116).

A .vstpreset is the Steinberg VST3 preset format:
  - 48-byte header: 'VST3' magic, version, 32-char ASCII hex class id
    (bytes 8..40), and the chunk-list offset as int64 LE at byte 40
  - chunk payloads (usually 'Comp' = component state, 'Cont' =
    controller state, 'Info' = a small XML written by the host)
  - chunk list at the recorded offset: 'List', int32 count, then
    20-byte entries (4-byte id, int64 LE offset, int64 LE size)

Rebuilding preserves the header (with the list offset updated), the
chunk order and the original inter-chunk gaps, so untouched chunks
stay byte-identical.
"""
import struct
from dataclasses import dataclass


class VstPresetError(ValueError):
    pass


@dataclass
class Chunk:
    id: str
    offset: int
    size: int


class VstPreset:
    def __init__(self, data: bytes):
        if len(data) < 48 or data[:4] != b"VST3":
            raise VstPresetError("not a VST3 preset (bad magic)")
        self.data = data
        self.class_id = data[8:40].decode("ascii", "replace")
        self.list_offset = struct.unpack("<q", data[40:48])[0]
        lo = self.list_offset
        if data[lo:lo + 4] != b"List":
            raise VstPresetError("chunk list not found at recorded offset")
        num = struct.unpack("<i", data[lo + 4:lo + 8])[0]
        self.chunks = []
        pos = lo + 8
        for _ in range(num):
            cid = data[pos:pos + 4].decode("ascii", "replace")
            off, size = struct.unpack("<qq", data[pos + 4:pos + 20])
            self.chunks.append(Chunk(cid, off, size))
            pos += 20

    def chunk(self, chunk_id: str) -> Chunk:
        for c in self.chunks:
            if c.id == chunk_id:
                return c
        raise KeyError(f"no chunk {chunk_id!r}")

    def chunk_bytes(self, chunk_id: str) -> bytes:
        c = self.chunk(chunk_id)
        return self.data[c.offset:c.offset + c.size]

    def rebuild(self, new_blobs: dict) -> bytes:
        """Return new preset bytes with some chunk payloads replaced.

        ``new_blobs`` maps chunk id -> new payload bytes. Chunks are
        laid out in the original order with the original gaps; the
        chunk list is rewritten with fresh offsets/sizes and the
        header's list offset is updated.
        """
        order = sorted(self.chunks, key=lambda c: c.offset)
        first_off = order[0].offset
        header = bytearray(self.data[:first_off])
        body = bytearray()
        laid_out = {}
        cursor = first_off
        prev_end = first_off
        for c in order:
            gap = c.offset - prev_end
            if gap < 0:
                raise VstPresetError("overlapping chunks")
            body.extend(self.data[prev_end:c.offset])
            cursor += gap
            blob = new_blobs.get(c.id, self.chunk_bytes(c.id))
            laid_out[c.id] = Chunk(c.id, cursor, len(blob))
            body.extend(blob)
            cursor += len(blob)
            prev_end = c.offset + c.size
        if self.list_offset < prev_end:
            raise VstPresetError("chunk overlaps the chunk list")
        body.extend(self.data[prev_end:self.list_offset])
        struct.pack_into("<q", header, 40, cursor + self.list_offset - prev_end)
        lst = bytearray(b"List")
        lst.extend(struct.pack("<i", len(self.chunks)))
        for c in self.chunks:  # keep the original list order
            n = laid_out[c.id]
            lst.extend(n.id.encode("ascii"))
            lst.extend(struct.pack("<qq", n.offset, n.size))
        suffix = self.data[self.list_offset + 8 + 20 * len(self.chunks):]
        return bytes(header) + bytes(body) + bytes(lst) + suffix


def parse_vstpreset(data: bytes) -> VstPreset:
    return VstPreset(data)
