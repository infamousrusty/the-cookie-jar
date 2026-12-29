"""ESP32 Marauder adapter (contract v1; ADR-0021).

The first *managed serial* adapter (board track DEV-01): a **pure** translator
between the ESP32 Marauder firmware's line-oriented CLI and the platform
contracts. Design and research: ``docs/devices/marauder.md``.

Scope — **command side (encode) first.** The Marauder CLI commands are
documented in the firmware source (``CommandLine.{h,cpp}`` at ``v1.22.0``), so
``encode`` is deterministic and byte-exact and is fully tested here without
hardware. The Marauder's **scan output is unstructured human-readable CLI
text** with no stable machine grammar upstream, so a faithful observation
``decode`` requires a recorded real-hardware transcript corpus (the Marauder
instance of spike S1). Until that exists this adapter decodes only the boot
banner and **drops** everything else rather than fabricate observations from an
unconfirmed format.

**Identity.** From v1.17.0 on the firmware answers ``protocolinfo --machine <word>``
with one JSON record that repeats the word and names the version, and does nothing
else. Older versions are known by the banner that they print when they start.

The observation decoder lands with the capture corpus in a follow-up.

Capabilities offered (WP-A, passive): ``wifi.scan.all``,
``wifi.sniff.beacon``, ``wifi.sniff.probe``, ``ble.scan``, ``remoteid.scan``,
``gnss.read``. Deliberately **not** offered, with reasons recorded in the
design doc:

* ``net.port.scan`` — the Marauder ``portscan`` takes an index into the
  device's own discovered host list (or a service name), not an arbitrary
  ``(target, ports)``; it cannot honour the platform capability's contract.
* ``bt.classic.scan`` — the Marauder ``sniffbt`` scanner is BLE-oriented and
  exposes no distinct BR/EDR classic scan command.
* ``wifi.attack.deauth`` — intrusive (WP-B, a later gated PR); additionally the
  Marauder deauth is *interactive* (it requires a prior ``select`` of a scanned
  target), which the one-shot capability contract does not model, so it needs
  its own design before it is offered.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from ..platform import ids
from ..platform.adapter import DecodeContext, FirmwareInfo
from ..platform.envelope import Envelope
from ..platform.errors import CommandError
from .console import plain

ADAPTER_NAME = "marauder"

# Platform capability id -> fixed Marauder CLI command (no arguments).
# ble.scan is handled separately (its optional ``type`` selects the -t filter).
_CAP_TO_COMMAND: dict[str, str] = {
    "wifi.scan.all": "scanall",
    "wifi.sniff.beacon": "sniffbeacon",
    "wifi.sniff.probe": "sniffprobe",
    "remoteid.scan": "remoteid scan",
    "gnss.read": "gpsdata",
}
CAPABILITY_BLE_SCAN = "ble.scan"
DECLARED: frozenset[str] = frozenset(_CAP_TO_COMMAND) | {CAPABILITY_BLE_SCAN}

# ``sniffbt -t <type>`` filter values accepted by the firmware (lower-cased and
# matched in CommandLine.cpp at v1.22.0). An absent type runs the general scan.
BT_SCAN_TYPES: frozenset[str] = frozenset({"airtag", "ibeacon", "flipper", "flock", "meta"})

# The Marauder reads its CLI a line at a time; the serial transport writes bytes
# verbatim, so the adapter supplies the terminator.
_LINE_TERMINATOR = "\n"

# From v1.17.0 on there is one command for programs that only answers: it names the
# version, and repeats the word that it was asked with. Older ones say who they are
# when they start, in a banner with the name on one line and the version on a later one.
# Both are matched as whole lines: a network can be called "marauder" too.
_ASKED_WITH = "cookiejar"
_ANSWER_RE = re.compile(r"(?:> )*@MARAUDER:(\{.{1,600}\})")
_BANNER_RE = re.compile(r"ESP32 Marauder(?: v(\d+\.\d+\.\d+))?")
_BANNER_LINES = 6
_version = re.compile(r"v(\d+\.\d+\.\d+)(?:[-_.]\w{1,20})?").fullmatch


def _identity(version: str | None) -> FirmwareInfo:
    return FirmwareInfo(adapter=ADAPTER_NAME, firmware="ESP32 Marauder", version=version)


def _answer(line: str) -> str | None:
    """The version from the answer to ``protocolinfo``; ``None`` for any other line."""
    if (match := _ANSWER_RE.fullmatch(line)) is None:
        return None
    try:
        said = json.loads(match[1])
    except (ValueError, RecursionError):
        return None
    if not isinstance(said, dict) or said.get("tx") != _ASKED_WITH:
        return None
    version = _version(str(said.get("firmware")))
    return version[1] if version is not None and said.get("command") == "protocolinfo" else None


class MarauderAdapter:
    """Translate the ESP32 Marauder firmware to and from the platform contracts."""

    name: ClassVar[str] = ADAPTER_NAME

    # -- identity and capabilities ------------------------------------------

    def identify_request(self) -> bytes | None:
        # The empty line ends whatever half a command is waiting at the prompt.
        return f"\nprotocolinfo --machine {_ASKED_WITH}\n".encode()

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        said = [plain(line) for line in lines]
        for i, line in enumerate(said):
            if (answered := _answer(line)) is not None:
                return _identity(answered)
            if (banner := _BANNER_RE.fullmatch(line)) is not None:
                rest = said[i + 1 : i + 1 + _BANNER_LINES]
                found = banner if banner[1] else next(filter(None, map(_version, rest)), None)
                if found is not None:
                    return _identity(found[1])
                if len(rest) == _BANNER_LINES:  # the version would have come by now
                    return _identity(None)
        return None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        return DECLARED

    def probe_request(self) -> bytes | None:
        return None

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        # No non-intrusive probe is defined; the documented surface is trusted.
        return DECLARED

    # -- encode --------------------------------------------------------------

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        if capability not in DECLARED:
            raise CommandError("not_offered", capability)
        if capability == CAPABILITY_BLE_SCAN:
            command = self._encode_ble_scan(args)
        else:
            self._reject_unexpected_args(args, allowed=())
            command = _CAP_TO_COMMAND[capability]
        return f"{command}{_LINE_TERMINATOR}".encode()

    def _encode_ble_scan(self, args: Mapping[str, str]) -> str:
        self._reject_unexpected_args(args, allowed=("type",))
        bt_type = args.get("type")
        if bt_type is None or bt_type == "":
            return "sniffbt"
        if bt_type not in BT_SCAN_TYPES:
            raise CommandError("bad_value", f"unknown ble.scan type {bt_type!r}")
        return f"sniffbt -t {bt_type}"

    def encode_stop(self) -> bytes:
        return f"stopscan{_LINE_TERMINATOR}".encode()

    @staticmethod
    def _reject_unexpected_args(args: Mapping[str, str], *, allowed: tuple[str, ...]) -> None:
        for name in args:
            if name not in allowed:
                raise CommandError("unknown_param", name)

    # -- decode --------------------------------------------------------------

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        # Only the boot banner has a stable, documented format. Everything else
        # (scan output) is human-readable CLI text with no confirmed grammar, so
        # it is dropped rather than decoded into fabricated observations; the
        # observation decoder lands with the real-hardware transcript corpus.
        if (banner := _BANNER_RE.fullmatch(plain(line))) is not None:
            payload = {"marauder": "banner", "version": banner[1]}
            return [self._event(ctx, "status", payload)]
        return []

    def _event(
        self, ctx: DecodeContext, event_type: str, payload: Mapping[str, object]
    ) -> Envelope:
        return Envelope(
            event_id=ids.new_ulid(),
            type=event_type,  # type: ignore[arg-type]
            ts=ctx.rx_ts,
            device_id=ctx.device_id,
            adapter=ctx.adapter,
            transport=ctx.transport,
            payload=payload,
        )
