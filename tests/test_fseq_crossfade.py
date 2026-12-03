"""Building one crossfaded FSEQ out of several sequences."""
import os
import random
import struct
import zlib

import pytest

from app import fseq_crossfade as xf
from fseq_helpers import read_fseq, solid, write_fseq


@pytest.fixture
def clips(tmp_path):
    """A (200s) and B (100s), 40 frames each, 4 channels, 25 ms."""
    return (write_fseq(tmp_path / "a.fseq", solid(200, 40)),
            write_fseq(tmp_path / "b.fseq", solid(100, 40)))


def level(frame):
    return frame[0]


def test_two_clips_without_wrap(tmp_path, clips):
    out = str(tmp_path / "out.fseq")
    result = xf.build([(clips[0], 1), (clips[1], 1)], out, fade_ms=250)  # 10 frames
    frames, _ = read_fseq(out)

    assert len(frames) == 40 + 40 - 10 == result.frames
    assert [level(f) for f in frames[:30]] == [200] * 30        # A, untouched
    assert [level(f) for f in frames[40:]] == [100] * 30        # B, untouched
    fade = [level(f) for f in frames[30:40]]
    assert fade == sorted(fade, reverse=True)                   # always heading down
    assert 100 < fade[0] < 200 and 100 < fade[-1] < 200         # neither end repeats a source frame
    assert result.fades == [(30, 10, 0, 1)]
    assert result.blended_frames == 10 and result.step_ms == 25 and result.channels == 4


def test_fade_is_eased_and_symmetric(tmp_path, clips):
    out = str(tmp_path / "out.fseq")
    xf.build([(clips[0], 1), (clips[1], 1)], out, fade_ms=250)
    frames, _ = read_fseq(out)
    fade = [level(f) for f in frames[30:40]]
    steps = [a - b for a, b in zip(fade, fade[1:])]
    assert steps[0] < steps[len(steps) // 2] > steps[-1]        # slow, fast, slow
    assert abs((fade[0] - 100) - (200 - fade[-1])) <= 2         # mirrored around the midpoint


def test_loops_repeat_a_clip_and_the_fade_lands_at_the_end(tmp_path):
    ramp = [bytes([i * 10]) * 2 for i in range(1, 7)]           # 6 distinct frames
    a = write_fseq(tmp_path / "a.fseq", ramp)
    b = write_fseq(tmp_path / "b.fseq", solid(255, 30, channels=2))
    out = str(tmp_path / "out.fseq")
    result = xf.build([(a, 3), (b, 1)], out, fade_ms=100)       # 4 frames
    frames, _ = read_fseq(out)

    assert len(frames) == 18 + 30 - 4
    assert [level(f) for f in frames[:12]] == [10, 20, 30, 40, 50, 60] * 2   # whole passes, in order
    assert result.fades == [(14, 4, 0, 1)]
    # the last pass of A is the one that dissolves, and it is cut short by the fade
    assert [level(f) for f in frames[12:14]] == [10, 20]


def test_fade_is_shortened_to_half_of_the_shorter_neighbour(tmp_path):
    long_clip = write_fseq(tmp_path / "long.fseq", solid(200, 100))
    short_clip = write_fseq(tmp_path / "short.fseq", solid(50, 10))
    out = str(tmp_path / "out.fseq")
    result = xf.build([(long_clip, 1), (short_clip, 1)], out, fade_ms=2000)     # asks for 80 frames
    assert result.fades[0][1] == 5
    assert result.frames == 100 + 10 - 5
    assert xf.fade_lengths([100, 10], 80, wrap=False) == [5, 0]
    assert xf.fade_lengths([100, 10, 100], 80, wrap=True) == [5, 5, 50]


def test_looping_a_short_clip_makes_room_for_a_longer_fade(tmp_path):
    short_clip = write_fseq(tmp_path / "short.fseq", solid(50, 10))
    other = write_fseq(tmp_path / "other.fseq", solid(200, 100))
    out = str(tmp_path / "out.fseq")
    result = xf.build([(short_clip, 8), (other, 1)], out, fade_ms=2000)         # 80 frames of A
    assert result.fades[0][1] == 40                                             # half of A, not 5


def test_wrap_starts_with_the_end_dissolving_into_the_beginning(tmp_path, clips):
    out = str(tmp_path / "out.fseq")
    result = xf.build([(clips[0], 1), (clips[1], 1)], out, fade_ms=250, wrap=True)
    frames, _ = read_fseq(out)

    assert len(frames) == 80 - 10 - 10
    assert result.fades[0] == (0, 10, 1, 0)                      # B's tail into A's head, first
    start = [level(f) for f in frames[:10]]
    assert start == sorted(start)                                # 100 -> 200
    assert 100 < start[0] < start[-1] < 200
    # The seam is smooth: the file ends in pure B and starts one step into the blend,
    # a normal-sized step, not the full 100-level jump of a hard cut.
    assert abs(level(frames[-1]) - level(frames[0])) < 15


def test_wrap_on_a_single_clip_makes_a_seamless_loop(tmp_path):
    ramp = [bytes([i * 8]) * 3 for i in range(1, 31)]            # 8 .. 240
    a = write_fseq(tmp_path / "a.fseq", ramp)
    out = str(tmp_path / "out.fseq")
    xf.build([(a, 1)], out, fade_ms=250, wrap=True)
    frames, _ = read_fseq(out)
    assert len(frames) == 30 - 10
    biggest = max(abs(level(frames[i]) - level(frames[i - 1])) for i in range(len(frames)))
    assert biggest <= 16                                         # includes the last->first step


def test_channel_counts_are_padded_with_zeros(tmp_path):
    narrow = write_fseq(tmp_path / "n.fseq", solid(200, 20, channels=2))
    wide = write_fseq(tmp_path / "w.fseq", solid(100, 20, channels=5))
    out = str(tmp_path / "out.fseq")
    result = xf.build([(narrow, 1), (wide, 1)], out, fade_ms=100)
    frames, _ = read_fseq(out)
    assert result.channels == 5 and all(len(f) == 5 for f in frames)
    assert frames[0] == bytes([200, 200, 0, 0, 0])
    assert frames[-1] == bytes([100] * 5)


def test_dark_frames_at_either_end_are_dropped(tmp_path):
    lit = solid(90, 12)
    a = write_fseq(tmp_path / "a.fseq", solid(0, 7) + lit + solid(0, 3))
    b = write_fseq(tmp_path / "b.fseq", solid(200, 12))
    out = str(tmp_path / "out.fseq")
    result = xf.build([(a, 2), (b, 1)], out, fade_ms=100)
    frames, _ = read_fseq(out)
    assert result.frames == 24 + 12 - 4
    assert not any(f == bytes(4) for f in frames)                # no blink, including between loops
    assert level(frames[0]) == 90 and level(frames[11]) == 90 and level(frames[12]) == 90


def test_dark_frames_inside_a_clip_are_kept(tmp_path):
    a = write_fseq(tmp_path / "a.fseq", solid(90, 5) + solid(0, 4) + solid(90, 5))
    out = str(tmp_path / "out.fseq")
    xf.build([(a, 1)], out, fade_ms=0)
    frames, _ = read_fseq(out)
    assert [level(f) for f in frames] == [90] * 5 + [0] * 4 + [90] * 5


def test_a_clip_that_is_dark_throughout_is_refused(tmp_path, clips):
    dark = write_fseq(tmp_path / "dark.fseq", solid(0, 10))
    with pytest.raises(xf.FseqError, match="dark.fseq: every frame is dark"):
        xf.build([(clips[0], 1), (dark, 1)], str(tmp_path / "out.fseq"))


def test_zero_fade_is_plain_concatenation(tmp_path, clips):
    out = str(tmp_path / "out.fseq")
    result = xf.build([(clips[0], 1), (clips[1], 2)], out, fade_ms=0)
    frames, _ = read_fseq(out)
    assert [level(f) for f in frames] == [200] * 40 + [100] * 80
    assert result.blended_frames == 0


def test_matches_an_independent_reconstruction(tmp_path):
    """Random clips; expected show rebuilt the long way with floating point."""
    rng = random.Random(7)
    spec = []
    for name, count, loops in (("a", 17, 2), ("b", 11, 3), ("c", 23, 1)):
        frames = [bytes(rng.randrange(256) for _ in range(6)) for _ in range(count)]
        spec.append((write_fseq(tmp_path / f"{name}.fseq", frames), frames, loops))
    out = str(tmp_path / "out.fseq")
    xf.build([(p, n) for p, _, n in spec], out, fade_ms=150, wrap=True)    # 6 frames
    got, _ = read_fseq(out)

    items = [frames * loops for _, frames, loops in spec]
    fade = [min(6, len(items[i]) // 2, len(items[(i + 1) % 3]) // 2) for i in range(3)]

    def mix(a, b, step, steps):
        u = (step + 1) / (steps + 1)
        w = u * u * (3 - 2 * u)
        return [x * (1 - w) + y * w for x, y in zip(a, b)]

    want = [mix(items[2][len(items[2]) - fade[2] + s], items[0][s], s, fade[2]) for s in range(fade[2])]
    for i in range(3):
        want += items[i][fade[i - 1]: len(items[i]) - fade[i]]
        if i < 2:
            want += [mix(items[i][len(items[i]) - fade[i] + s], items[i + 1][s], s, fade[i]) for s in range(fade[i])]
    assert len(got) == len(want)
    assert max(abs(g - w) for gf, wf in zip(got, want) for g, w in zip(gf, wf)) <= 1


def test_header_matches_what_tape_deck_writes(tmp_path, clips):
    out = str(tmp_path / "out.fseq")
    xf.build([(clips[0], 1), (clips[1], 1)], out, fade_ms=250)
    _, data = read_fseq(out)
    tape_deck = open(clips[0], "rb").read()[:32]
    assert data[:32][:10] == tape_deck[:10]                      # magic, offset, version, header length
    assert data[18:] [:14] == tape_deck[18:32]                   # step, flags, gamma, colour order, reserved
    assert struct.unpack_from("<I", data, 14)[0] == 70


@pytest.mark.parametrize("kwargs,message", [
    ({"flags20": 3}, "compression is not supported"),
    ({"major": 1}, "only FSEQ version 2"),
])
def test_unsupported_formats_are_refused_by_name(tmp_path, clips, kwargs, message):
    bad = write_fseq(tmp_path / "xlights.fseq", solid(10, 10), **kwargs)
    with pytest.raises(xf.FseqError, match=f"xlights.fseq: .*{message}"):
        xf.build([(clips[0], 1), (bad, 1)], str(tmp_path / "out.fseq"))
    assert not os.path.exists(tmp_path / "out.fseq")


def test_damaged_and_missing_files_are_refused(tmp_path, clips):
    junk = tmp_path / "junk.fseq"
    junk.write_bytes(b"not a sequence at all, just text" * 3)
    short = tmp_path / "short.fseq"
    short.write_bytes(open(clips[0], "rb").read()[:60])
    for bad, message in ((str(junk), "not an FSEQ file"), (str(short), "shorter than its header"),
                         (str(tmp_path / "gone.fseq"), "cannot be opened")):
        with pytest.raises(xf.FseqError, match=message):
            xf.build([(clips[0], 1), (bad, 1)], str(tmp_path / "out.fseq"))


def test_different_frame_times_are_refused(tmp_path, clips):
    other = write_fseq(tmp_path / "slow.fseq", solid(10, 10), step_ms=40)
    with pytest.raises(xf.FseqError, match=r"different frame times \(25 ms in a.fseq, 40 ms in slow.fseq\)"):
        xf.build([(clips[0], 1), (other, 1)], str(tmp_path / "out.fseq"))


def test_bad_arguments_are_refused(tmp_path, clips):
    out = str(tmp_path / "out.fseq")
    with pytest.raises(xf.FseqError, match="nothing to build"):
        xf.build([], out)
    with pytest.raises(xf.FseqError, match="loops must be at least 1"):
        xf.build([(clips[0], 0)], out)
    with pytest.raises(xf.FseqError, match="cannot be negative"):
        xf.build([(clips[0], 1)], out, fade_ms=-1)
    with pytest.raises(xf.FseqError, match="overwrite one of the sequences"):
        xf.build([(clips[0], 1)], clips[0])


def test_failure_leaves_no_output_and_keeps_a_previous_good_one(tmp_path, clips):
    out = str(tmp_path / "out.fseq")
    xf.build([(clips[0], 1), (clips[1], 1)], out, fade_ms=250)
    before = open(out, "rb").read()
    bad = write_fseq(tmp_path / "bad.fseq", solid(1, 5), flags20=1)
    with pytest.raises(xf.FseqError):
        xf.build([(clips[0], 1), (bad, 1)], out)
    assert open(out, "rb").read() == before                      # still the last good build
    assert sorted(os.listdir(tmp_path)) == ["a.fseq", "b.fseq", "bad.fseq", "out.fseq"]  # no .partial


def test_sources_are_never_modified(tmp_path, clips):
    before = [open(p, "rb").read() for p in clips]
    xf.build([(clips[0], 2), (clips[1], 2)], str(tmp_path / "out.fseq"), fade_ms=250, wrap=True)
    assert [open(p, "rb").read() for p in clips] == before


def test_a_single_frame_clip_still_builds(tmp_path):
    a = write_fseq(tmp_path / "a.fseq", solid(80, 1))
    b = write_fseq(tmp_path / "b.fseq", solid(160, 1))
    out = str(tmp_path / "out.fseq")
    result = xf.build([(a, 1), (b, 1)], out, fade_ms=2000, wrap=True)
    assert result.frames == 2 and result.blended_frames == 0     # no room to fade; plain cuts


def test_check_accepts_buildable_sequences_and_names_the_problem_otherwise(tmp_path, clips):
    xf.check([(clips[0], 1), (clips[1], 3)])
    other = write_fseq(tmp_path / "slow.fseq", solid(10, 10), step_ms=40)
    with pytest.raises(xf.FseqError, match="different frame times"):
        xf.check([(clips[0], 1), (other, 1)])
    with pytest.raises(xf.FseqError, match="every frame is dark"):
        xf.check([(write_fseq(tmp_path / "dark.fseq", solid(0, 5)), 1)])


def test_estimate_bytes_covers_the_built_file(tmp_path, clips):
    items = [(clips[0], 3), (clips[1], 2)]
    out = str(tmp_path / "out.fseq")
    xf.build(items, out, fade_ms=250, wrap=True)
    assert xf.estimate_bytes(items) >= os.path.getsize(out)
    assert xf.estimate_bytes(items) == 32 + 4 * (40 * 3 + 40 * 2)


def test_length_comes_from_the_header_of_any_v2_file(tmp_path, clips):
    assert xf.length_seconds(clips[0]) == 1.0                      # 40 frames x 25 ms
    compressed = write_fseq(tmp_path / "xl.fseq", solid(9, 80), flags20=1, sparse=2)
    assert xf.length_seconds(compressed) == 2.0                    # compressed and sparse still report a length
    junk = tmp_path / "junk.fseq"
    junk.write_bytes(b"x" * 64)
    assert xf.length_seconds(str(junk)) is None
    assert xf.length_seconds(str(tmp_path / "missing.fseq")) is None


# ── xLights-style files: compressed in blocks, sometimes sparse ──────────────

def ramp(count, channels=4):
    """Frames that all differ, so a wrong block or offset shows up."""
    return [bytes([1 + (i * 7 + c) % 250 for c in range(channels)]) for i in range(count)]


def build_frames(tmp_path, paths, name="out.fseq", **kw):
    out = str(tmp_path / name)
    xf.build([(p, 1) for p in paths], out, fade_ms=250, **kw)
    return read_fseq(out)


@pytest.mark.parametrize("compression", ["zlib", "zstd"])
def test_compressed_sources_build_the_same_file_as_uncompressed(tmp_path, monkeypatch, compression):
    monkeypatch.setattr(xf, "_zstd_decompress", zlib.decompress)     # the test's "zstd" blocks are zlib
    a, b = ramp(60), ramp(50, 4)[::-1]
    plain = [write_fseq(tmp_path / "pa.fseq", a), write_fseq(tmp_path / "pb.fseq", b)]
    packed = [write_fseq(tmp_path / "xa.fseq", a, compression=compression, block_frames=7,
                         var_header=b"mf\0\0some media name\0"),
              write_fseq(tmp_path / "xb.fseq", b, compression=compression, block_frames=7)]
    for wrap in (False, True):
        assert build_frames(tmp_path, plain, "p.fseq", wrap=wrap)[1] == \
            build_frames(tmp_path, packed, "x.fseq", wrap=wrap)[1]


def test_real_zstd_blocks(tmp_path):
    zstandard = pytest.importorskip("zstandard")
    frames = ramp(40)
    path = write_fseq(tmp_path / "z.fseq", frames, compression="zstd", block_frames=9,
                      compress=zstandard.ZstdCompressor().compress)
    clip = xf.Sequence(path)
    try:
        assert [clip.frame(i) for i in (0, 8, 9, 39, 17)] == [frames[i] for i in (0, 8, 9, 39, 17)]
    finally:
        clip.close()


def test_zstd_falls_back_to_the_command_line_tool(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "zstandard", None)           # make the imports fail
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setattr(xf.shutil, "which", lambda _n: "/usr/bin/zstd")
    calls = []

    def fake_run(cmd, input=None, capture_output=None):
        calls.append(cmd)
        return type("R", (), {"returncode": 0, "stdout": zlib.decompress(input)})()
    monkeypatch.setattr(xf.subprocess, "run", fake_run)
    frames = ramp(12)
    path = write_fseq(tmp_path / "z.fseq", frames, compression="zstd", block_frames=5)
    clip = xf.Sequence(path)
    assert clip.frame(11) == frames[11] and calls and calls[0][:2] == ["/usr/bin/zstd", "-d"]
    clip.close()


def test_zstd_without_any_decoder_is_refused_clearly(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "zstandard", None)
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setattr(xf.shutil, "which", lambda _n: None)
    path = write_fseq(tmp_path / "z.fseq", ramp(12), compression="zstd")
    with pytest.raises(xf.FseqError, match="zstd tool"):
        xf.check([(path, 1)])


def test_a_file_with_hundreds_of_blocks(tmp_path):
    frames = ramp(300, 2)
    path = write_fseq(tmp_path / "many.fseq", frames, compression="zlib", block_frames=1)
    assert os.path.getsize(path) > 0
    clip = xf.Sequence(path)
    try:
        assert clip.frame(299) == frames[299] and clip.frame(256) == frames[256] and clip.frame(0) == frames[0]
    finally:
        clip.close()


def test_a_block_that_does_not_match_the_header_is_refused(tmp_path):
    path = write_fseq(tmp_path / "bad.fseq", ramp(12), compression="zlib", block_frames=4)
    raw = bytearray(open(path, "rb").read())
    raw[22 - 8 + 0:22 - 8 + 0] = b""                               # no-op: keep layout
    struct.pack_into("<I", raw, 14, 11)                            # header claims 11 frames, blocks hold 12
    open(path, "wb").write(bytes(raw))
    with pytest.raises(xf.FseqError, match="bad.fseq: .*(does not match|not valid)"):
        xf.check([(path, 1)])


def test_a_truncated_compressed_file_is_refused(tmp_path):
    path = write_fseq(tmp_path / "cut.fseq", ramp(40), compression="zlib", block_frames=4)
    data = open(path, "rb").read()
    open(path, "wb").write(data[:-20])
    with pytest.raises(xf.FseqError, match="cut.fseq: the file is shorter"):
        xf.check([(path, 1)])


def test_an_empty_block_reads_as_darkness(tmp_path):
    path = write_fseq(tmp_path / "gap.fseq", ramp(8), compression="zlib", block_frames=4)
    raw = bytearray(open(path, "rb").read())
    first_block_size = struct.unpack_from("<I", raw, 32 + 4)[0]
    struct.pack_into("<I", raw, 32 + 4, 0)                         # second block's... first block size -> 0
    del raw[32 + 16: 32 + 16 + first_block_size]                   # and drop its bytes
    open(path, "wb").write(bytes(raw))
    clip = xf.Sequence(path)
    try:
        assert clip.frame(0) == bytes(4) and clip.frame(3) == bytes(4)
        assert clip.frame(4) != bytes(4)
    finally:
        clip.close()


RANGES = [(0, 3), (10, 2)]          # 5 stored channels, spread over 12


def test_sparse_sources_stay_sparse(tmp_path):
    a, b = ramp(40, 5), ramp(40, 5)[::-1]
    srcs = [write_fseq(tmp_path / "sa.fseq", a, compression="zlib", ranges=RANGES),
            write_fseq(tmp_path / "sb.fseq", b, ranges=RANGES)]
    frames, data = build_frames(tmp_path, srcs, wrap=True)
    assert struct.unpack_from("<I", data, 10)[0] == 12                 # the full channel span, as the sources say
    assert data[22] == 2 and struct.unpack_from("<H", data, 4)[0] == 32 + 12
    assert data[32:44] == b"".join(s.to_bytes(3, "little") + c.to_bytes(3, "little") for s, c in RANGES)
    assert all(len(f) == 5 for f in frames)
    plain = [write_fseq(tmp_path / "pa.fseq", a), write_fseq(tmp_path / "pb.fseq", b)]
    assert frames == build_frames(tmp_path, plain, "p.fseq", wrap=True)[0]
    assert xf.estimate_bytes([(srcs[0], 1), (srcs[1], 1)]) == 32 + 12 + 5 * 80


def test_sparse_files_with_different_ranges_or_mixed_with_plain_are_refused(tmp_path):
    a = write_fseq(tmp_path / "a.fseq", ramp(20, 5), ranges=RANGES)
    other = write_fseq(tmp_path / "b.fseq", ramp(20, 5), ranges=[(0, 3), (20, 2)])
    plain = write_fseq(tmp_path / "c.fseq", ramp(20, 5))
    with pytest.raises(xf.FseqError, match="different channel ranges"):
        xf.check([(a, 1), (other, 1)])
    with pytest.raises(xf.FseqError, match="cannot be mixed"):
        xf.check([(a, 1), (plain, 1)])


def test_an_index_padded_with_empty_entries_is_read(tmp_path):
    """xLights ends the block index with unused (0, 0) entries; real files have them."""
    frames = ramp(50)
    path = write_fseq(tmp_path / "padded.fseq", frames, compression="zlib", block_frames=11,
                      ranges=[(0, 4)], pad_index=1)
    clip = xf.Sequence(path)
    try:
        assert [clip.frame(i) for i in (0, 10, 11, 49)] == [frames[i] for i in (0, 10, 11, 49)]
    finally:
        clip.close()
