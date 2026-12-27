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
instance of spike S1). Until that exists this adapter decodes only the one
stable, documented line — the boot banner, for identity — and **drops**
everything else rather than fabricate observations from an unconfirmed format.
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

import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from ..platform import ids
from ..platform.adapter import DecodeContext, FirmwareInfo
from ..platform.envelope import Envelope
from ..platform.errors import CommandError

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

# Identity is read from the boot banner only (there is no side-effect-free
# identity command). Match a line that names the firmware and, if present, a
# semantic version; the version is left unset rather than guessed if absent.
_BANNER_RE = re.compile(r"marauder", re.IGNORECASE)
_VERSION_RE = re.compile(r"\bv(\d+\.\d+\.\d+)\b")


class MarauderAdapter:
    """Translate the ESP32 Marauder firmware to and from the platform contracts."""

    name: ClassVar[str] = ADAPTER_NAME

    # -- identity and capabilities ------------------------------------------

    def identify_request(self) -> bytes | None:
        # Every Marauder command produces side effects (a scan) or unstructured
        # help text; there is no safe read-only identity query. Identity is read
        # from the boot banner the device emits on reset (see parse_identity).
        return None

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        for line in lines:
            if _BANNER_RE.search(line) is None:
                continue
            match = _VERSION_RE.search(line)
            version = match.group(1) if match else None
            return FirmwareInfo(
                adapter=ADAPTER_NAME,
                firmware="ESP32 Marauder",
                version=version,
            )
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
        if _BANNER_RE.search(line) is not None:
            match = _VERSION_RE.search(line)
            payload = {"marauder": "banner", "version": match.group(1) if match else None}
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
