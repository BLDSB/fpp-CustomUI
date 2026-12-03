"""Helpers for tests that need real FSEQ files."""
import struct
import zlib


def write_fseq(path, frames, step_ms=25, flags20=0, sparse=0, major=2, compression=None,
               block_frames=4, compress=None, ranges=(), header_channels=None, var_header=b"", pad_index=0):
    """A minimal FSEQ V2 file.

    By default it is laid out like FSEQ Tape Deck writes them.  ``compression``
    ("zlib" or "zstd") writes it the way xLights does instead: a block index,
    optional sparse ``ranges`` and a variable header, then the data in blocks of
    ``block_frames`` frames, each compressed on its own with ``compress``.
    ``flags20`` and ``sparse`` just overwrite those header bytes, to make files
    that are deliberately wrong.
    """
    width = len(frames[0])
    channels = header_channels or (max(s + c for s, c in ranges) if ranges else width)
    if compression is None and not ranges:
        head = bytearray(struct.pack("<4sHBBHIIBBHHBBHI", b"PSEQ", 32, 0, major, 32, channels, len(frames),
                                     step_ms, 0, 0, 0, 1, 2, 0, 0))
        head[20] = flags20
        head[22] = sparse
        with open(path, "wb") as fh:
            fh.write(bytes(head))
            for frame in frames:
                fh.write(frame)
        return str(path)

    blocks = []
    for first in range(0, len(frames), block_frames):
        raw = b"".join(frames[first:first + block_frames])
        if compression == "zlib":
            raw = zlib.compress(raw)
        elif compression == "zstd":
            raw = (compress or zlib.compress)(raw)
        blocks.append((first, raw))
    count = (len(blocks) + pad_index) if compression else 0     # xLights pads the index with (0, 0) entries
    kind = {None: 0, "zstd": 1, "zlib": 2}[compression]
    offset = 32 + 8 * count + 6 * len(ranges) + len(var_header)
    head = bytearray(struct.pack("<4sHBBHIIBBHHBBHI", b"PSEQ", offset, 0, major, 32, channels, len(frames),
                                 step_ms, 0, 0, 0, 1, 2, 0, 0))
    head[20] = kind | ((count >> 8) << 4)
    head[21] = count & 0xFF
    head[22] = len(ranges)
    with open(path, "wb") as fh:
        fh.write(bytes(head))
        for first, raw in blocks if compression else []:
            fh.write(struct.pack("<II", first, len(raw)))
        for _ in range(pad_index if compression else 0):
            fh.write(struct.pack("<II", 0, 0))
        for start, n in ranges:
            fh.write(start.to_bytes(3, "little") + n.to_bytes(3, "little"))
        fh.write(var_header)
        if compression:
            for _, raw in blocks:
                fh.write(raw)
        else:
            for frame in frames:
                fh.write(frame)
    return str(path)


def read_fseq(path):
    data = open(path, "rb").read()
    assert data[:4] == b"PSEQ"
    offset = struct.unpack_from("<H", data, 4)[0]
    channels, count = struct.unpack_from("<II", data, 10)
    ranges = data[22]
    if ranges:                       # sparse: a frame holds only the ranges' channels
        channels = sum(int.from_bytes(data[32 + 6 * i + 3:32 + 6 * i + 6], "little") for i in range(ranges))
    assert len(data) == offset + channels * count
    return [data[offset + i * channels: offset + (i + 1) * channels] for i in range(count)], data


def solid(value, count, channels=4):
    return [bytes([value]) * channels for _ in range(count)]
