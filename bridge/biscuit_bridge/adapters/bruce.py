"""Recognise Bruce (DEV-03). Design: ``docs/devices/bruce.md``.

Bruce has no command that lists networks with their signal and channel, so nothing is
offered. It is recognised so that the page can say what to do with it, which is to import
its files, and not only that the board is unknown. Read in the source of 1.17.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from ..platform.adapter import DecodeContext, FirmwareInfo
from ..platform.envelope import Envelope
from ..platform.errors import CommandError
from .console import plain

ADAPTER_NAME = "bruce"

_VERSION = re.compile(r"Bruce v(\d+(?:\.\d+){1,2}|dev)")
_BOARD = re.compile(r"Device: ([\w .+\-]{1,40})")
# The other lines of the same answer. Its fourth has the board's own address: not read.
_SDK = re.compile(r"SDK: \S{1,40}")


class BruceAdapter:
    """Says that a board runs Bruce, and that it can be asked for nothing."""

    name: ClassVar[str] = ADAPTER_NAME

    def identify_request(self) -> bytes | None:
        return b"\ninfo\n"

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        said = [plain(line) for line in lines]
        for i, line in enumerate(said):
            if (version := _VERSION.fullmatch(line)) is None:
                continue
            rest = said[i + 1 : i + 8]
            board = next(filter(None, map(_BOARD.fullmatch, rest)), None)
            if board is not None and any(map(_SDK.fullmatch, rest)):
                return FirmwareInfo(
                    adapter=ADAPTER_NAME, firmware="Bruce", version=version[1], board=board[1]
                )
        return None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        return frozenset()

    def probe_request(self) -> bytes | None:
        return None

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        return frozenset()

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        raise CommandError("not_offered", capability)

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        return []
