"""Helpers for tests that need real FSEQ files."""
import struct


def write_fseq(path, frames, step_ms=25, flags20=0, sparse=0, major=2):
    """A minimal FSEQ V2 file, laid out like FSEQ Tape Deck writes them."""
    channels = len(frames[0])
    head = struct.pack("<4sHBBHIIBBHHBBHI", b"PSEQ", 32, 0, major, 32, channels, len(frames),
                       step_ms, 0, 0, 0, 1, 2, 0, 0)
    head = bytearray(head)
    head[20] = flags20
    head[22] = sparse
    with open(path, "wb") as fh:
        fh.write(bytes(head))
        for frame in frames:
            fh.write(frame)
    return str(path)


def read_fseq(path):
    data = open(path, "rb").read()
    assert data[:4] == b"PSEQ"
    offset = struct.unpack_from("<H", data, 4)[0]
    channels, count = struct.unpack_from("<II", data, 10)
    assert len(data) == offset + channels * count
    return [data[offset + i * channels: offset + (i + 1) * channels] for i in range(count)], data


def solid(value, count, channels=4):
    return [bytes([value]) * channels for _ in range(count)]
