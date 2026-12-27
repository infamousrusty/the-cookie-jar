"""Biscuit reference adapter (contract v1; ADR-0021, ADR-P13).

The reference implementation of the platform :class:`Adapter` protocol: a
**pure** translator between the Biscuit firmware's documented line protocol and
the platform contracts. It reuses the proven :mod:`biscuit_bridge.parser`
(decode) and :mod:`biscuit_bridge.commands` / command catalogue (encode) so the
one firmware grammar keeps a single source of truth and the adapter re-performs
no framing, validation or frame composition of its own.

Scope: the documented, passive Wi-Fi/BLE scan surface the Biscuit's BLE control
protocol exposes (``scanap``, ``scansta``, ``scanall``, ``sniffbeacon``,
``sniffprobe``, ``sniffbt``). Offensive capabilities are deliberately *not*
declared by the reference adapter; they are gated by the dispatcher's
interlocks and are out of scope for the firmware-agnostic base.

Validation note (ADR-P13): the transcript corpus the tests decode is
**synthetic**, derived from the documented line formats in
``docs/biscuit-ble-protocol.md``. It is **not yet validated against a recorded
real-hardware capture** (spike S1); swap the synthetic lines for recorded
device output when one is available.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar

from .. import commands, parser
from ..platform import ids
from ..platform.adapter import DecodeContext, FirmwareInfo
from ..platform.envelope import Envelope
from ..platform.errors import ERROR_CODES, CommandError
from ..platform.observation import LiveObservation

ADAPTER_NAME = "biscuit"

# Platform capability id -> Biscuit catalogue key (run via commands.plan).
# ble.scan is handled separately (its ``type`` arg selects sniffbt/sniffbt_all).
_CAP_TO_KEY: dict[str, str] = {
    "wifi.scan.ap": "scan_ap",
    "wifi.scan.sta": "scan_sta",
    "wifi.scan.all": "scan_all",
    "wifi.sniff.beacon": "sniff_beacon",
    "wifi.sniff.probe": "sniff_probe",
}
CAPABILITY_BLE_SCAN = "ble.scan"
DECLARED: frozenset[str] = frozenset(_CAP_TO_KEY) | {CAPABILITY_BLE_SCAN}

# parser BT device-type that maps to the bt_classic observation kind; all other
# BT types are BLE-advertised (ble).
_BT_CLASSIC_TYPE = "CLASSIC"

_FALLBACK_CODE = "malformed_args"


def _args_to_str(args: Mapping[str, str]) -> str:
    return ",".join(f"{name}={value}" for name, value in args.items())


def _map_code(exc: commands.CommandError) -> str:
    code = exc.args[0] if exc.args else _FALLBACK_CODE
    return code if code in ERROR_CODES else _FALLBACK_CODE


class BiscuitAdapter:
    """Translate the Biscuit firmware to and from the platform contracts."""

    name: ClassVar[str] = ADAPTER_NAME

    # -- identity and capabilities ------------------------------------------

    def identify_request(self) -> bytes | None:
        # The documented BLE surface has no dedicated identity command; identity
        # is inferred from the STATUS / telemetry the device emits on connect.
        return None

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        # A STATUS or JSON telemetry frame is evidence the peer is a Biscuit.
        # The documented surface carries no firmware/version/board string, so
        # those are left unset rather than fabricated.
        for line in lines:
            result = parser.parse_line(line)
            if isinstance(result, (parser.StatusFrame, parser.Telemetry)):
                return FirmwareInfo(adapter=ADAPTER_NAME)
        return None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        return DECLARED

    def probe_request(self) -> bytes | None:
        return None

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        # No probe is defined; the documented surface is trusted as declared.
        return DECLARED

    # -- encode --------------------------------------------------------------

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        if capability not in DECLARED:
            raise CommandError("not_offered", capability)
        if capability == CAPABILITY_BLE_SCAN:
            bt_type = args.get("type")
            if bt_type:
                payload = {"command": "run", "key": "sniffbt", "args": f"type={bt_type}"}
            else:
                payload = {"command": "run", "key": "sniffbt_all"}
        else:
            payload = {"command": "run", "key": _CAP_TO_KEY[capability], "args": _args_to_str(args)}
        return self._frame(payload)

    def encode_stop(self) -> bytes:
        return self._frame({"command": "run", "key": "stopscan"})

    @staticmethod
    def _frame(payload: dict[str, str]) -> bytes:
        try:
            planned = commands.plan(payload)
        except commands.CommandError as exc:
            raise CommandError(_map_code(exc), str(exc)) from exc
        # plan() returns a device command with a composed CMD string; the BLE
        # transport writes it verbatim (no line terminator), as the shipped path
        # does today.
        ble_command = planned.ble_command
        if ble_command is None:  # pragma: no cover - a run key always composes a frame
            raise CommandError("internal", "no command composed")
        return ble_command.encode("utf-8")

    # -- decode --------------------------------------------------------------

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        result = parser.parse_line(line)

        if isinstance(result, parser.APObservation):
            return self._observation(
                ctx,
                "wifi_ap",
                result.bssid,
                ssid=result.ssid or None,
                rssi=result.rssi,
                channel=result.channel,
                security=result.security or None,
            )
        if isinstance(result, parser.STAObservation | parser.ProbeObservation):
            # The network names a client asks for are left out: they say where
            # its owner has been, and the contract has no field that says so.
            if result.mac is None:
                return []  # no stable identifier -> cannot form a valid observation
            return self._observation(
                ctx, "wifi_sta", result.mac, rssi=result.rssi, channel=result.channel
            )
        if isinstance(result, parser.BTObservation):
            kind = "bt_classic" if result.dev_type == _BT_CLASSIC_TYPE else "ble"
            return self._observation(
                ctx,
                kind,
                result.mac,
                name=result.name or None,
                rssi=result.rssi,
                ble_type=result.dev_type,
            )
        if isinstance(result, parser.RspFrame):
            return [
                self._event(
                    ctx,
                    "command_ack",
                    {"command": result.command, "result": result.result, "ok": result.ok},
                )
            ]
        if isinstance(result, parser.StatusFrame):
            return [self._event(ctx, "status", {"code": result.code, "text": result.text})]
        if isinstance(result, parser.ErrorFrame):
            return [self._event(ctx, "error", {"error": result.error})]
        if isinstance(result, parser.Telemetry):
            return [self._event(ctx, "telemetry", dict(result.raw))]
        if isinstance(result, parser.TimeRequest):
            return [self._event(ctx, "status", {"biscuit": "time_request"})]
        # Unknown: untrusted/unrecognised input is dropped. So is what the
        # contract has no kind for: detections, disconnect frames, frame counts.
        return []

    def _event(self, ctx: DecodeContext, event_type, payload) -> Envelope:
        return Envelope(
            event_id=ids.new_ulid(),
            type=event_type,
            ts=ctx.rx_ts,
            device_id=ctx.device_id,
            adapter=ctx.adapter,
            transport=ctx.transport,
            payload=payload,
        )

    def _observation(
        self, ctx: DecodeContext, kind: str, identifier: str, **fields
    ) -> list[Envelope]:
        try:
            obs = LiveObservation(
                kind=kind,  # type: ignore[arg-type]
                rx_ts=ctx.rx_ts,
                device_id=ctx.device_id,
                adapter=ctx.adapter,
                id=identifier,
                id_mode="raw",
                firmware=ctx.firmware,
                **fields,
            )
        except CommandError:
            # Untrusted radio data that fails the observation trust boundary
            # (bad range, over-long text) is dropped, not raised.
            return []
        return [self._event(ctx, "observation", obs.to_dict())]
