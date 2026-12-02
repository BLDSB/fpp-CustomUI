"""Build one crossfaded FSEQ from several sequences.

A playlist item plays a sequence and then the next one starts, so FPP itself can
only cut between them.  To fade instead, the controller renders the whole run
into a single new file ahead of time and the playlist plays that.  Nothing here
touches the source sequences.

Scope of the first version: uncompressed, non-sparse FSEQ V2, which is what FSEQ
Tape Deck writes.  Anything else is refused with a message naming the file, so
the caller can fall back to plain hard cuts rather than guess.

Standard library only — it has to run on a stock FPP image, and measured on a
Raspberry Pi 3 B+ a 12-minute, 1,024-channel show builds in a few seconds.

Layout of the result, for items A, B, C with a fade of F frames::

    A[0 .. |A|-F)  ->  blend(A tail, B head)  ->  B[F .. |B|-F)  ->  blend(B tail, C head)  ->  ...

Each item is its clip repeated ``loops`` times.  With ``wrap`` the last item's
tail is also dissolved into the first item's head and that blend becomes the
start of the file, so a player that repeats the file sees no cut at the seam.
"""
import os
import struct
import time
from dataclasses import dataclass, field

HEADER_LENGTH = 32
SMOOTH_ONE = 65536


class FseqError(ValueError):
    """A sequence cannot be used; the message names the file and says why."""


class Sequence:
    """Random-access reader for an uncompressed, non-sparse FSEQ V2 file."""

    def __init__(self, path):
        self.path = path
        name = os.path.basename(path)
        try:
            self._file = open(path, "rb")
        except OSError as exc:
            raise FseqError(f"{name}: cannot be opened ({exc.strerror or exc})") from exc
        try:
            head = self._file.read(HEADER_LENGTH)
            if len(head) < HEADER_LENGTH or head[:4] != b"PSEQ":
                raise FseqError(f"{name}: not an FSEQ file")
            if head[7] != 2:
                raise FseqError(f"{name}: only FSEQ version 2 is supported")
            self.offset = struct.unpack_from("<H", head, 4)[0]
            self.channels, self.frames = struct.unpack_from("<II", head, 10)
            self.step_ms = head[18]
            if head[20] & 0x0F:
                raise FseqError(f"{name}: compressed sequences are not supported yet")
            if head[22]:
                raise FseqError(f"{name}: sparse sequences are not supported yet")
            if self.offset < HEADER_LENGTH or not (self.channels and self.frames and self.step_ms):
                raise FseqError(f"{name}: the file header is not valid")
            if os.path.getsize(path) < self.offset + self.channels * self.frames:
                raise FseqError(f"{name}: the file is shorter than its header says")
        except BaseException:
            self._file.close()
            raise
        self._blank = bytes(self.channels)

    def frame(self, index):
        self._file.seek(self.offset + index * self.channels)
        return self._file.read(self.channels)

    def is_dark(self, index):
        return self.frame(index) == self._blank

    def lit_range(self):
        """``(first, count)`` of the frames left after dropping all-dark frames
        at either end.  A dark frame there blinks the rig at every repeat and at
        every fade, however smooth the rest is."""
        first, last = 0, self.frames - 1
        while first <= last and self.is_dark(first):
            first += 1
        if first > last:
            raise FseqError(f"{os.path.basename(self.path)}: every frame is dark")
        while self.is_dark(last):
            last -= 1
        return first, last - first + 1

    def close(self):
        self._file.close()


@dataclass
class BuildResult:
    path: str
    frames: int
    channels: int
    step_ms: int
    bytes: int
    blended_frames: int
    seconds_to_build: float
    # (start_frame, length_in_frames, from_item, to_item), in output order.
    fades: list = field(default_factory=list)

    @property
    def seconds(self):
        return self.frames * self.step_ms / 1000


def _header(channels, frames, step_ms):
    """The same 32-byte layout FSEQ Tape Deck writes: V2.0, uncompressed."""
    return struct.pack("<4sHBBHIIBBHHBBHI", b"PSEQ", HEADER_LENGTH, 0, 2, HEADER_LENGTH,
                       channels, frames, step_ms, 0, 0, 0, 1, 2, 0, 0)


def fade_lengths(totals, fade_frames, wrap):
    """Frames in the fade out of each item.

    ``totals`` is each item's play length in frames.  A fade never takes more
    than half of either item it joins, so an item always keeps a stretch that is
    purely its own.  The last entry is the wrap-around fade (0 without ``wrap``).
    """
    count = len(totals)
    fades = [min(fade_frames, totals[i] // 2, totals[i + 1] // 2) for i in range(count - 1)]
    fades.append(min(fade_frames, totals[-1] // 2, totals[0] // 2) if wrap else 0)
    return fades


def _weights(steps):
    """Smoothstep weights for each frame of a dissolve, as integers out of 65536.

    Neither endpoint is repeated: the first blended frame already differs from
    the outgoing look and the last still differs from the incoming one.
    """
    out = []
    for step in range(steps):
        u = (step + 1) / (steps + 1)
        out.append(int(round(u * u * (3 - 2 * u) * SMOOTH_ONE)))
    return out


def _blend(a, b, weight):
    inverse = SMOOTH_ONE - weight
    half = SMOOTH_ONE // 2
    return bytes((x * inverse + y * weight + half) >> 16 for x, y in zip(a, b))


def _open_all(items, clips):
    """Open every sequence into ``clips`` and confirm they can be joined.

    Every clip opened so far is left in ``clips`` even if a later one fails, so
    the caller can close them all.
    """
    if not items:
        raise FseqError("there is nothing to build")
    for path, loops in items:
        if int(loops) < 1:
            raise FseqError(f"{os.path.basename(path)}: loops must be at least 1")
    for path, _ in items:
        clips.append(Sequence(path))
    first = clips[0]
    for clip in clips:
        if clip.step_ms != first.step_ms:
            raise FseqError(
                "the sequences use different frame times "
                f"({first.step_ms} ms in {os.path.basename(first.path)}, "
                f"{clip.step_ms} ms in {os.path.basename(clip.path)})"
            )
    return [clip.lit_range() for clip in clips]


def check(items):
    """Raise :class:`FseqError` if ``items`` could not be built.  Reads only the
    headers and the dark frames at each end, so it is cheap enough to run on a
    save before committing to a full build."""
    clips = []
    try:
        _open_all(items, clips)
    finally:
        for clip in clips:
            clip.close()


def estimate_bytes(items):
    """An upper bound on the size of the built file, for a free-space check."""
    clips = []
    try:
        _open_all(items, clips)
        channels = max(clip.channels for clip in clips)
        frames = sum(clip.frames * int(loops) for clip, (_, loops) in zip(clips, items))
        return HEADER_LENGTH + channels * frames
    finally:
        for clip in clips:
            clip.close()


def length_seconds(path):
    """Play time of any FSEQ V2 file, compressed or not, from its header alone;
    ``None`` if it is not one.  Used to show how long a sequence runs."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(HEADER_LENGTH)
    except OSError:
        return None
    if len(head) < HEADER_LENGTH or head[:4] != b"PSEQ" or head[7] != 2:
        return None
    frames = struct.unpack_from("<I", head, 14)[0]
    return frames * head[18] / 1000 if head[18] else None


def build(items, out_path, fade_ms=2000, wrap=False):
    """Render ``items`` — a list of ``(path, loops)`` — into ``out_path``.

    Raises :class:`FseqError` (nothing is written) if a sequence cannot be used or
    the frame times differ.  The file appears at ``out_path`` only once it is
    complete, so a half-built file is never played.
    """
    started = time.monotonic()
    if fade_ms < 0:
        raise FseqError("the fade length cannot be negative")
    resolved = os.path.realpath(out_path)
    if any(os.path.realpath(path) == resolved for path, _ in items):
        raise FseqError("the output would overwrite one of the sequences")

    clips = []
    partial = out_path + ".partial"
    try:
        spans = _open_all(items, clips)
        step_ms = clips[0].step_ms
        channels = max(clip.channels for clip in clips)
        totals = [count * int(loops) for (_, count), (_, loops) in zip(spans, items)]
        count = len(clips)
        fades = fade_lengths(totals, round(fade_ms / step_ms), wrap)
        out_frames = sum(totals) - sum(fades)

        def frame(i, j):
            first, n = spans[i]
            data = clips[i].frame(first + j % n)
            return data if len(data) == channels else data.ljust(channels, b"\0")

        result_fades = []
        written = 0
        with open(partial, "wb") as out:
            out.write(_header(channels, out_frames, step_ms))

            def dissolve(src, dst, length):
                nonlocal written
                result_fades.append((written, length, src, dst))
                for step, weight in enumerate(_weights(length)):
                    out.write(_blend(frame(src, totals[src] - length + step), frame(dst, step), weight))
                written += length

            if wrap:
                dissolve(count - 1, 0, fades[-1])
            for i in range(count):
                head = fades[i - 1] if (i or wrap) else 0
                for j in range(head, totals[i] - fades[i]):
                    out.write(frame(i, j))
                    written += 1
                if i < count - 1:
                    dissolve(i, i + 1, fades[i])
        os.replace(partial, out_path)
    finally:
        for clip in clips:
            clip.close()
        if os.path.exists(partial):
            os.remove(partial)

    return BuildResult(
        path=out_path, frames=out_frames, channels=channels, step_ms=step_ms,
        bytes=os.path.getsize(out_path), blended_frames=sum(f[1] for f in result_fades),
        seconds_to_build=time.monotonic() - started, fades=result_fades,
    )
