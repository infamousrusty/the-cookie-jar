"""The binary frames: read back as written, and refused when damaged."""

from __future__ import annotations

import math
import struct
from dataclasses import replace

import pytest
from export_sdr_schemas import frame_layout
from hypothesis import given
from hypothesis import strategies as st

from cookie_jar_sdr.contracts import (
    AudioFrame,
    ContractError,
    Flag,
    SpectrumFrame,
    Stamp,
    decode_frame,
)
from cookie_jar_sdr.contracts.frames import HEADER_BYTES, MAX_BODY_BYTES, MAX_POINTS, RULES

STAMP = Stamp(
    subscription=1,
    sequence=2,
    time_us=1_798_372_800_000_000,
    frequency_hz=5_800_000_000,
    run=3,
    revision=4,
    interval_us=100_000,
    lost_samples=512,
    flags=Flag.GAP | Flag.SIMULATED,
    analysed=0.5,
)
SPECTRUM = SpectrumFrame(
    stamp=STAMP,
    span_hz=80_000_000,
    floor_dbfs=-140.0,
    step_db=0.5,
    noise_dbfs=-95.5,
    point_width_hz=878.90625,
    levels=bytes(range(256)) * 16,
)
AUDIO = AudioFrame(
    stamp=STAMP, rate_sps=48_000, level_dbfs=-20.25, channels=2, samples=b"\x01\x02\x03\x04" * 480
)
BOTH = pytest.mark.parametrize("frame", [SPECTRUM, AUDIO], ids=["spectrum", "audio"])


def _refusal(raw: bytes) -> str:
    with pytest.raises(ContractError) as refusal:
        decode_frame(raw)
    return refusal.value.code


@BOTH
def test_a_frame_comes_back_as_it_was(frame):
    raw = frame.encode()
    assert decode_frame(raw) == frame
    assert len(raw) == HEADER_BYTES + len(getattr(frame, "levels", None) or frame.samples)


@BOTH
def test_the_published_layout_is_the_layout(frame):
    """A reader that knows only the published file finds every value."""
    layout = frame_layout()
    letters = {"uint8": "B", "uint16": "H", "uint32": "I", "uint64": "Q", "float32": "f"}
    raw = frame.encode()
    kind = "spectrum" if isinstance(frame, SpectrumFrame) else "audio"
    found = {
        field["name"]: struct.unpack_from("<" + letters[field["type"]], raw, field["offset"])[0]
        for field in layout["common"][1:] + layout[kind]
    }
    assert raw[:4].decode() == layout["magic"]
    assert found["kind"] == layout["kinds"][kind]
    assert found["header_bytes"] == layout["header_bytes"]
    for name in ("sequence", "time_us", "frequency_hz", "run", "revision", "interval_us"):
        assert found[name] == getattr(frame.stamp, name)
    assert found["flags"] == layout["flags"]["gap"] | layout["flags"]["simulated"]
    if kind == "spectrum":
        assert found["points"] == len(frame.levels)
        assert found["noise_dbfs"] == frame.noise_dbfs
        assert found["point_width_hz"] == frame.point_width_hz
        assert found["encoding"] == layout["encodings"]["u8"]
    else:
        assert found["samples"] == 480
        assert found["channels"] == 2
        assert found["encoding"] == layout["encodings"]["s16"]


def test_the_largest_spectrum_fits():
    frame = replace(SPECTRUM, levels=bytes(65_536))
    assert decode_frame(frame.encode()) == frame


@BOTH
def test_a_longer_header_of_a_later_release_is_skipped(frame):
    raw = frame.encode()
    longer = raw[:6] + struct.pack("<H", HEADER_BYTES + 8) + raw[8:HEADER_BYTES]
    assert decode_frame(longer + b"\xff" * 8 + raw[HEADER_BYTES:]) == frame


@BOTH
def test_a_frame_of_a_later_version_is_named_as_such(frame):
    raw = frame.encode()
    assert _refusal(raw[:4] + b"\x02" + raw[5:]) == "newer_schema"


@BOTH
def test_a_shortened_frame_is_refused_at_every_length(frame):
    raw = frame.encode()
    for length in range(HEADER_BYTES + 40):
        assert _refusal(raw[:length]) == "bad_frame"
    assert _refusal(raw + b"\x00") == "bad_frame"


@pytest.mark.parametrize(
    ("offset", "value"),
    [
        (0, b"X"),  # magic
        (4, b"\x00"),  # version
        (5, b"\x07"),  # kind
        (6, b"\x5f\x00"),  # header shorter than the version's own
        (6, b"\xff\xff"),  # header longer than the frame
        (6, b"\x61\x00"),  # data that does not begin at a multiple of 8
        (16, b"\xff" * 8),  # time beyond what a console can hold exactly
        (24, struct.pack("<Q", 2**53)),  # frequency, too
        (56, b"\x00\x00\x00\x00"),  # span
        (52, struct.pack("<f", 1.5)),  # analysed
        (52, struct.pack("<f", math.nan)),
        (60, b"\x00\x00\x00\x00"),  # points
        (64, struct.pack("<f", math.inf)),  # floor
        (68, struct.pack("<f", 0.0)),  # step
        (72, struct.pack("<f", math.nan)),  # noise
        (76, struct.pack("<f", -1.0)),  # width of a point
        (80, b"\x01"),  # encoding
    ],
)
def test_a_damaged_header_is_refused(offset, value):
    raw = bytearray(SPECTRUM.encode())
    raw[offset : offset + len(value)] = value
    assert _refusal(bytes(raw)) == "bad_frame"


@pytest.mark.parametrize(
    ("offset", "value"),
    [
        (56, b"\x00\x00\x00\x00"),  # rate
        (56, struct.pack("<I", 7_999)),
        (56, struct.pack("<I", 50_001)),
        (60, b"\x01\x00\x00\x00"),  # samples
        (64, struct.pack("<f", math.nan)),  # level
        (68, b"\x00"),  # channels
        (68, b"\x03"),
        (69, b"\x00"),  # encoding
    ],
)
def test_a_damaged_audio_header_is_refused(offset, value):
    raw = bytearray(AUDIO.encode())
    raw[offset : offset + len(value)] = value
    assert _refusal(bytes(raw)) == "bad_frame"


@pytest.mark.parametrize(
    "frame",
    [
        replace(SPECTRUM, levels=b""),
        replace(SPECTRUM, levels=bytes(MAX_POINTS + 1)),
        replace(SPECTRUM, step_db=0.0),
        replace(SPECTRUM, step_db=1e-46),  # zero as a 32-bit float
        replace(SPECTRUM, span_hz=0),
        replace(SPECTRUM, stamp=replace(STAMP, frequency_hz=2**53)),
        replace(SPECTRUM, stamp=replace(STAMP, sequence=2**32)),
        replace(AUDIO, samples=bytes(MAX_BODY_BYTES + 4)),
        replace(SPECTRUM, floor_dbfs=math.nan),
        replace(SPECTRUM, noise_dbfs=1e300),
        replace(SPECTRUM, span_hz=2**32),
        replace(SPECTRUM, stamp=replace(STAMP, sequence=-1)),
        replace(SPECTRUM, stamp=replace(STAMP, analysed=1.01)),
        replace(AUDIO, channels=3),
        replace(AUDIO, samples=b"\x00\x00\x00"),
        replace(AUDIO, samples=b""),
        replace(AUDIO, rate_sps=0),
        replace(AUDIO, rate_sps=2**32),
        replace(AUDIO, level_dbfs=math.inf),
    ],
)
def test_a_frame_that_nobody_could_read_is_not_written(frame):
    with pytest.raises(ContractError) as refusal:
        frame.encode()
    assert refusal.value.code == "bad_frame"


def test_a_frame_that_is_too_large_is_refused():
    raw = bytearray(SPECTRUM.encode()[:HEADER_BYTES] + bytes(MAX_POINTS + 1))
    raw[60:64] = struct.pack("<I", MAX_POINTS + 1)
    assert _refusal(bytes(raw)) == "bad_frame"
    samples = MAX_BODY_BYTES // 4 + 1
    raw = bytearray(AUDIO.encode()[:HEADER_BYTES] + bytes(samples * 4))
    raw[60:64] = struct.pack("<I", samples)
    assert _refusal(bytes(raw)) == "bad_frame"


def test_a_frame_of_sound_is_short():
    """Whoever plays it has to work it out at another rate, and can do nothing else then."""
    longest = replace(AUDIO, rate_sps=8_000, channels=1, samples=bytes(2 * 2_000))
    assert decode_frame(longest.encode()) == longest
    with pytest.raises(ContractError):
        replace(longest, samples=bytes(2 * 2_001)).encode()
    raw = bytearray(replace(longest, rate_sps=8_010, samples=bytes(4_004)).encode())
    raw[56:60] = struct.pack("<I", 8_000)
    assert _refusal(bytes(raw)) == "bad_frame"


def test_what_the_table_cannot_say_is_published_with_it():
    rules = frame_layout()["rules"]
    assert rules == RULES
    assert set(rules) == {"points", "samples", "rate_sps", "sequence", "header_bytes"}
    # The first point lies half a span below the centre, as the rule says.
    names = {"i": 0, "points": 4096, "span_hz": 2_400_000, "frequency_hz": 100_000_000}
    formula = rules["points"].split(" is at ")[1]
    assert eval(formula, {}, names) == 98_800_000
    assert HEADER_BYTES % 8 == 0


@given(st.binary(max_size=300))
def test_any_bytes_are_read_or_refused(raw):
    for data in (raw, b"CJSF\x01\x01\x60\x00" + raw, b"CJSF\x01\x02\x60\x00" + raw):
        try:
            frame = decode_frame(data)
        except ContractError:
            continue
        # NaN is refused, so what was read can be written and compared.
        assert decode_frame(frame.encode()) == frame
