"""Building one crossfaded FSEQ out of several sequences."""
import os
import random
import struct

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
    ({"flags20": 1}, "compressed sequences are not supported"),
    ({"sparse": 1}, "sparse sequences are not supported"),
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
