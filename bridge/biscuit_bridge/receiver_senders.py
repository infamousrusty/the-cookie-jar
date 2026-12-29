"""A Home Assistant device for each sender of the upload receiver, and new findings.

Opt-in (the app option ``receiver_home_assistant_details``), because the broker carries it and
Home Assistant's recorder keeps it, outside the receiver's retention. What the receiver says
(``service/home.py`` there) is rebuilt here field by field. The sender's name is the only text
that somebody typed, and nothing of what was heard is in it: no address, no network name, no
position, and of a finding only which rule it is and how it is rated.

* Each sender is one MQTT *device discovery* message (``homeassistant/device/...``) and one
  retained state, ``<base>/receiver/senders/<id>/state``.
* A finding is one message on ``<base>/receiver/finding``, not retained, for an ``event`` entity.
* **What was announced is remembered in a file.** The rule files for the broker let a node write
  under discovery topics and not read there, so nobody else could tell it which retained
  messages to take back once a sender is gone or the option is off.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from . import __version__
from .files import write_json_atomic
from .receiver_errors import ReceiverUnavailable

log = logging.getLogger("biscuit_bridge.receiver_senders")

#: How a sender is (the receiver's ``home.STATES``).
STATES = (
    "connected",
    "connected, hears nothing",
    "sent within the hour",
    "quiet",
    "nothing sent yet",
    "switched off",
)
#: The groups of what is heard, as the app's pages call them.
GROUPS = {
    "trackers": ("Trackers", "mdi:map-marker-path"),
    "cameras": ("Cameras and surveillance", "mdi:cctv"),
    "tools": ("Security tools", "mdi:tools"),
    "trouble": ("Radio trouble", "mdi:signal-off"),
    "air_and_sea": ("Aircraft, drones and ships", "mdi:airplane"),
    "mesh": ("Mesh and amateur radio", "mdi:radio-tower"),
    "home": ("Smart home and sensors", "mdi:home-thermometer"),
    "personal": ("Bluetooth devices", "mdi:bluetooth"),
    "networks": ("Networks", "mdi:wifi"),
    "unknown": ("Unknown", "mdi:help-circle-outline"),
}
#: More senders than this are not announced. A receiver has a handful.
MAX_SENDERS = 100
#: One of the app's own devices is known to the receiver once it sent something after the
#: start. Until then it stays announced, for so long.
OWN_SECONDS = 30 * 24 * 3600.0

EVENT_KEY = "finding"
FOUND, OMITTED = "finding", "findings_omitted"
EVENT_TYPES = (FOUND, OMITTED)

_ID = re.compile(r"[0-9a-f]{16}")
_RULE = re.compile(r"[a-z]{1,20}\.[a-z-]{1,40}")
_WORD = re.compile(r"[a-z_]{1,30}")
_MAX_TEXT = 120
_MAX_EVENTS = 50


# -- what the receiver says --------------------------------------------------------------


def _text(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= _MAX_TEXT and value.isprintable():
        return value
    return None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _moment(value: object) -> str | None:
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    # Home Assistant refuses a time without a zone.
    return at.isoformat() if at is not None and at.tzinfo is not None else None


@dataclass(frozen=True, slots=True)
class Sender:
    id: str
    name: str
    is_own: bool
    state: Mapping[str, Any]


def _sender(raw: object) -> Sender | None:
    if not isinstance(raw, dict):
        return None
    source_id, name, heard = raw.get("source_id"), _text(raw.get("name")), raw.get("heard")
    if not isinstance(source_id, str) or not _ID.fullmatch(source_id) or name is None:
        return None
    if raw.get("state") not in STATES or not isinstance(heard, dict):
        return None
    return Sender(
        source_id,
        name,
        raw.get("is_own") is True,
        {
            "state": raw["state"],
            "last_data": _moment(raw.get("last_data")),
            "open_findings": _count(raw.get("open_findings")),
            **{group: _count(heard.get(group)) or 0 for group in GROUPS},
        },
    )


def _event(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    rule, title, sure = raw.get("rule"), _text(raw.get("title")), raw.get("confidence")
    if not isinstance(rule, str) or not _RULE.fullmatch(rule) or title is None:
        return None
    words = {}
    for name in ("verdict", "severity", "impact", "quality"):
        word = raw.get(name)
        words[name] = word if isinstance(word, str) and _WORD.fullmatch(word) else None
    if not isinstance(sure, int | float) or isinstance(sure, bool) or not 0 <= sure <= 1:
        sure = None
    return {
        "event_type": FOUND,
        "rule": rule,
        "title": title,
        **words,
        "confidence_percent": None if sure is None else round(sure * 100),
        "sender": _text(raw.get("sender")),
        "received_at": _moment(raw.get("received_at")),
    }


@dataclass(frozen=True, slots=True)
class Details:
    senders: tuple[Sender, ...]
    events: tuple[dict[str, Any], ...]
    pending: int


def project(raw: object) -> Details:
    """The receiver's answer, rebuilt. What is not as it should be is left out."""
    senders = raw.get("senders") if isinstance(raw, dict) else None
    found = raw.get("findings") if isinstance(raw, dict) else None
    events = found.get("events") if isinstance(found, dict) else None
    if not isinstance(found, dict) or not isinstance(senders, list) or not isinstance(events, list):
        raise ReceiverUnavailable("receiver_bad_response")
    known = [one for one in map(_event, events[:_MAX_EVENTS]) if one is not None]
    omitted = (_count(found.get("omitted")) or 0) + len(events) - len(known)
    if omitted:
        known.append({"event_type": OMITTED, "count": omitted})
    those = [one for one in map(_sender, senders[:MAX_SENDERS]) if one is not None]
    return Details(tuple(those), tuple(known), _count(found.get("pending")) or 0)


# -- topics and messages -----------------------------------------------------------------


def state_topic(base: str, source_id: str) -> str:
    return f"{base}/receiver/senders/{source_id}/state"


def config_topic(discovery_prefix: str, node_slug: str, source_id: str) -> str:
    return f"{discovery_prefix}/device/biscuit_{node_slug}/sender_{source_id}/config"


def event_topic(base: str) -> str:
    return f"{base}/receiver/{EVENT_KEY}"


def event_config_topic(discovery_prefix: str, node_slug: str) -> str:
    return f"{discovery_prefix}/event/biscuit_{node_slug}/receiver_{EVENT_KEY}/config"


def discovery(
    sender_id: str,
    name: str,
    *,
    base: str,
    node_slug: str,
    availability: list[dict[str, str]],
) -> dict[str, Any]:
    """A sender and all its entities, in one message."""
    prefix = f"biscuit_{node_slug}_sender_{sender_id}"
    components: dict[str, dict[str, Any]] = {
        "state": {
            "name": "State",
            "device_class": "enum",
            "options": list(STATES),
            "icon": "mdi:access-point",
        },
        "last_data": {"name": "Last data", "device_class": "timestamp"},
        "open_findings": {
            "name": "Open findings",
            "state_class": "measurement",
            "icon": "mdi:magnify-scan",
        },
        **{
            group: {"name": title, "state_class": "measurement", "icon": icon}
            for group, (title, icon) in GROUPS.items()
        },
    }
    for key, component in components.items():
        component |= {
            "platform": "sensor",
            "unique_id": f"{prefix}_{key}",
            "value_template": f"{{{{ value_json.{key} }}}}",
        }
    return {
        "device": {
            "identifiers": [prefix],
            "name": name,
            "manufacturer": "The Cookie Jar",
            "model": "Sender of the upload receiver",
            "sw_version": __version__,
            "via_device": f"biscuit_{node_slug}_receiver",
        },
        "components": components,
        "state_topic": state_topic(base, sender_id),
        "availability": availability,
        "availability_mode": "all",
        "qos": 1,
    }


def event_discovery(
    *, base: str, node_slug: str, availability: list[dict[str, str]], device: Mapping[str, Any]
) -> dict[str, Any]:
    """The ``event`` entity of new findings, at the receiver's own device."""
    return {
        "name": "New finding",
        "unique_id": f"biscuit_{node_slug}_receiver_{EVENT_KEY}",
        "state_topic": event_topic(base),
        "event_types": list(EVENT_TYPES),
        "icon": "mdi:magnify-scan",
        "availability": availability,
        "availability_mode": "all",
        "device": dict(device),
    }


# -- keeping Home Assistant up to date ---------------------------------------------------


class Publisher(Protocol):
    @property
    def is_connected(self) -> bool: ...

    def publish_sender(self, sender_id: str, name: str | None) -> bool: ...

    def publish_sender_state(self, sender_id: str, state: Mapping[str, Any]) -> bool: ...

    def publish_findings_entity(self, enabled: bool) -> bool: ...

    def publish_finding(self, event: Mapping[str, Any]) -> bool: ...


@dataclass(slots=True)
class _Announced:
    name: str
    #: Whether it is one of the app's own devices, and when the receiver last named it.
    is_own: bool
    named_at: float


class Senders:
    """Which senders Home Assistant was told of, and what it was told last."""

    def __init__(
        self, path: Path, publisher: Publisher, *, clock: Callable[[], float] = time.time
    ) -> None:
        self._path = path
        self._publisher = publisher
        self._clock = clock
        self._announced = self._load()
        self._states: dict[str, Mapping[str, Any]] = {}
        # Those that Home Assistant was told of since the connection began.
        self._told: set[str] = set()
        self._entity: bool | None = None

    def _load(self) -> dict[str, _Announced]:
        try:
            said = json.loads(self._path.read_text("utf-8"))
            return {
                sender_id: _Announced(str(one["name"]), one["own"] is True, float(one["named_at"]))
                for sender_id, one in said["senders"].items()
                if _ID.fullmatch(sender_id)
            }
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.error(
                "which senders Home Assistant has cannot be read: one that is gone may stay "
                "there, until its MQTT device is deleted by hand"
            )
            return {}

    def _save(self) -> None:
        senders = {
            sender_id: {"name": one.name, "own": one.is_own, "named_at": round(one.named_at)}
            for sender_id, one in self._announced.items()
        }
        try:
            write_json_atomic(self._path, {"version": 1, "senders": senders})
        except OSError as err:
            log.error("which senders Home Assistant has cannot be written: %s", type(err).__name__)

    def show(self, details: Details) -> None:
        """Announce who is new, take back who is gone, and publish what has changed."""
        if not self._publisher.is_connected:
            return
        now = self._clock()
        there = {one.id: one for one in details.senders}
        is_changed = False
        for one in details.senders:
            before = self._announced.get(one.id)
            # Written down first: what was announced and is not in the file stays for ever.
            if before is None or before.name != one.name or now - before.named_at > 86400:
                self._announced[one.id] = _Announced(one.name, one.is_own, now)
                is_changed = True
                if before is None or before.name != one.name:
                    self._told.discard(one.id)
        if is_changed:
            self._save()
        gone = [
            sender_id
            for sender_id, one in self._announced.items()
            if sender_id not in there and not (one.is_own and now - one.named_at < OWN_SECONDS)
        ]
        self._take_back(gone)
        self._offer_events(True)
        for one in details.senders:
            if one.id not in self._told:
                if not self._publisher.publish_sender(one.id, one.name):
                    return
                self._told.add(one.id)
                self._states.pop(one.id, None)
            if self._states.get(one.id) != one.state and self._publisher.publish_sender_state(
                one.id, one.state
            ):
                self._states[one.id] = one.state

    def _offer_events(self, is_on: bool) -> None:
        if self._entity is not is_on and self._publisher.publish_findings_entity(is_on):
            self._entity = is_on

    def _take_back(self, those: list[str]) -> None:
        gone = [one for one in those if self._publisher.publish_sender(one, None)]
        for sender_id in gone:
            del self._announced[sender_id]
            self._states.pop(sender_id, None)
            self._told.discard(sender_id)
        if gone:
            self._save()

    def show_none(self) -> None:
        """The option is off, or there is no receiver: Home Assistant forgets all of them."""
        if self._publisher.is_connected:
            self._take_back(list(self._announced))
            self._offer_events(False)

    def restate(self) -> None:
        """The broker is there again, and may have forgotten everything."""
        self._told.clear()
        self._states.clear()
        self._entity = None
