"""From the samples of a radio to complex numbers, with 1.0 as full scale.

A radio gives pairs of whole or broken numbers. A pair is one complex sample, and one
whose magnitude is 1.0 has the level 0 dBFS, whatever the format was.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

import numpy as np
import numpy.typing as npt

from ..contracts.capabilities import SampleFormat

Samples = npt.NDArray[np.complex64]
Raw = bytes | bytearray | memoryview
Converter = Callable[[Raw], Samples]

#: Bytes of one sample.
SAMPLE_BYTES: Final = {
    SampleFormat.CU8: 2,
    SampleFormat.CS8: 2,
    SampleFormat.CS16: 4,
    SampleFormat.CF32: 8,
}
#: The largest number of each format, where the radio does not name another one.
FULL_SCALE: Final = {
    SampleFormat.CU8: 127.5,
    SampleFormat.CS8: 128.0,
    SampleFormat.CS16: 32_768.0,
    SampleFormat.CF32: 1.0,
}
#: A broken number beyond this is a fault of the radio, and its square would be endless.
_LOUDEST: Final = 1000.0


def _by_table(sample_format: SampleFormat, full_scale: float) -> Converter:
    """Two bytes are one of 65,536 pairs, so each can be looked up."""
    pairs = np.arange(65_536, dtype="<u2").view(np.uint8).reshape(-1, 2)
    if sample_format is SampleFormat.CU8:
        parts = pairs.astype(np.float32) - 127.5
    else:
        parts = pairs.view(np.int8).astype(np.float32)
    table = (parts / np.float32(full_scale)).view(np.complex64).ravel()

    def convert(raw: Raw) -> Samples:
        samples: Samples = np.take(table, np.frombuffer(raw, dtype="<u2"))
        return samples

    return convert


def _by_scale(kind: str, full_scale: float) -> Converter:
    factor = np.float32(1 / full_scale)

    def convert(raw: Raw) -> Samples:
        parts = np.frombuffer(raw, dtype=kind).astype(np.float32)
        parts *= factor
        if kind == "<f4":
            np.clip(parts, -_LOUDEST, _LOUDEST, out=parts)
            # What is not a number would make the whole spectrum one that is none.
            np.nan_to_num(parts, copy=False)
        return parts.view(np.complex64)

    return convert


def converter(sample_format: SampleFormat, full_scale: float | None = None) -> Converter:
    """What makes samples out of the bytes of this format."""
    scale = FULL_SCALE[sample_format] if full_scale is None else full_scale
    if sample_format in (SampleFormat.CU8, SampleFormat.CS8):
        return _by_table(sample_format, scale)
    return _by_scale("<i2" if sample_format is SampleFormat.CS16 else "<f4", scale)
