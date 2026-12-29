"""Adapter for the project's own listener (``firmware/listener``) on an ESP32-C5, C6 or S3.

It prints device lines, the format in which every sender of this project says what it
heard (``docs/ingest/device-lines.md``): one JSON object a line, every field named, names
as the hexadecimal digits of their bytes. The same board can hand the same lines to the
receiver over Wi-Fi by itself. This is for one on a cable.

**It listens to everything all the time.** A scan here only says which of the lines are
wanted, so asking for one kind takes nothing from another. A field that is not as the
format says takes its line with it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from ..platform.adapter import DecodeContext, FirmwareInfo
from ..platform.details import Ieee802154Detail
from ..platform.envelope import Envelope
from ..platform.errors import CommandError
from .console import address, name, plain
from .events import event, observation

ADAPTER_NAME = "listener"

_WIFI, _BLE, _802154 = "wifi", "ble", "zigbee"
_KINDS: Mapping[str, frozenset[str]] = {
    "wifi.scan.ap": frozenset({_WIFI}),
    "ble.scan": frozenset({_BLE}),
    "ieee802154.scan": frozenset({_802154}),
    "wifi.ble.scan": frozenset({_WIFI, _BLE}),
    "radio.scan.all": frozenset({_WIFI, _BLE, _802154}),
}
_WITH_802154 = frozenset({"esp32c5", "esp32c6"})

_FIRMWARE = "cookiejar-listener"
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+/-]{0,39}")
_LONG_ADDRESS = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){7}")
_SHORT_ADDRESS = re.compile(r"[0-9A-F]{4}/[0-9A-F]{4}")
_HEX = re.compile(r"(?:[0-9A-F]{2}){1,64}")
_FIRST_CHANNEL_802154 = 11


class ListenerAdapter:
    """Translate device lines from a cable. Remembers what was asked for."""

    name: ClassVar[str] = ADAPTER_NAME

    def __init__(self) -> None:
        self._wanted: frozenset[str] = frozenset()

    # -- identity and capabilities --------------------------------------------

    def identify_request(self) -> bytes | None:
        # The empty line ends whatever half a command is waiting.
        return b"\nversion\n"

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        for line in lines:
            said = _load(line)
            if said.get("t") == "hello" and said.get("fw") == _FIRMWARE and said.get("v") == 1:
                return FirmwareInfo(
                    adapter=ADAPTER_NAME,
                    firmware="Cookie Jar listener",
                    version=_word(said.get("ver")),
                    board=_word(said.get("board")),
                )
        return None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        has_802154 = fw.board in _WITH_802154
        return frozenset(key for key, kinds in _KINDS.items() if has_802154 or _802154 not in kinds)

    def probe_request(self) -> bytes | None:
        return None

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        return self.declared_capabilities(fw)

    # -- encode ----------------------------------------------------------------

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        if (kinds := _KINDS.get(capability)) is None:
            raise CommandError("not_offered", capability)
        for param in args:
            raise CommandError("unknown_param", param)
        self._wanted = kinds
        # Said again while it runs, it tells once more of everything that is there.
        return b"lines on\n"

    def encode_stop(self) -> bytes:
        self._wanted = frozenset()
        return b"lines off\n"

    # -- decode ----------------------------------------------------------------

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        if plain(line) == "ok" and self._wanted:
            return [event(ctx, "status", {"scan": "running"})]
        said = _load(line)
        kind = said.get("t")
        if not isinstance(kind, str) or kind not in self._wanted:
            return []
        try:
            return _DECODERS[kind](said, ctx)
        except (CommandError, AttributeError, KeyError, TypeError, ValueError):
            return []


def _load(line: str) -> dict[str, Any]:
    """The object on a line; an empty one for anything else."""
    try:
        said = json.loads(plain(line))
    except (ValueError, RecursionError):
        return {}
    return said if isinstance(said, dict) else {}


def _word(value: Any) -> str | None:
    return value if isinstance(value, str) and _WORD.fullmatch(value) else None


def _whole(said: Mapping[str, Any], field: str) -> int | None:
    value = said.get(field)
    if value is not None and type(value) is not int:
        raise ValueError(field)
    return value


def _name(said: Mapping[str, Any], field: str) -> str | None:
    digits = said.get(field)
    if digits is None:
        return None
    if _HEX.fullmatch(digits) is None:
        raise ValueError(field)
    return name(bytes.fromhex(digits).decode("utf-8", "replace"))


def _common(said: Mapping[str, Any]) -> dict[str, Any]:
    """The signal, and where the board was if it has a GPS receiver."""
    common: dict[str, Any] = {"rssi": _whole(said, "rssi"), "channel": _whole(said, "ch")}
    if "lat" in said:
        common |= {
            "lat": float(said["lat"]),
            "lon": float(said["lon"]),
            "accuracy_m": float(said["acc"]),
            "location_source": "device_gnss",
        }
    return common


def _network(said: Mapping[str, Any], ctx: DecodeContext) -> Sequence[Envelope]:
    if (bssid := address(said["mac"])) is None:
        return []
    return observation(
        ctx,
        "wifi_ap",
        bssid,
        ssid=_name(said, "ssid_hex"),
        security="Open" if said.get("auth") == "OPEN" else _word(said.get("auth")),
        **_common(said),
    )


def _bluetooth(said: Mapping[str, Any], ctx: DecodeContext) -> Sequence[Envelope]:
    if (mac := address(said["mac"])) is None:
        return []
    company = _whole(said, "company")
    if company is not None and not 0 <= company <= 0xFFFF:
        return []
    return observation(
        ctx,
        "ble",
        mac,
        name=_name(said, "name_hex"),
        raw=None if company is None else f"company={company:04X}",
        **_common(said),
    )


def _ieee802154(said: Mapping[str, Any], ctx: DecodeContext) -> Sequence[Envelope]:
    if "mac" in said:
        sender, scope, form = said["mac"], "global", _LONG_ADDRESS
    else:
        sender, scope, form = said["id"], "network", _SHORT_ADDRESS
    channel = said["ch"]
    if form.fullmatch(sender) is None or type(channel) is not int:
        return []
    return observation(
        ctx,
        "ieee802154",
        sender,
        frequency_mhz=2405 + 5 * (channel - _FIRST_CHANNEL_802154),
        detail=Ieee802154Detail(
            scope=scope,  # type: ignore[arg-type]  # one of the two words above
            frame_type=said["frame"],
            pan_id=said.get("net"),
            secured=said["encrypted"],
        ),
        **_common(said),
    )


_DECODERS = {_WIFI: _network, _BLE: _bluetooth, _802154: _ieee802154}
