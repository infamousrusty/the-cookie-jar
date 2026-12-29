"""Home Assistant entities for the upload receiver, over MQTT discovery.

The receiver is a separate process and has no broker connection of its own:
its only network face is the upload listener. The bridge already owns the
broker session and already talks to the receiver's admin socket for the admin
UI, so the bridge reads the receiver's counters there and publishes them.

What is published here is counts, sizes and one yes/no (whether the last
retention run finished). A device for each sender and events for new findings
are opt-in, and in ``receiver_senders.py``. Node names, tokens, addresses,
network names and positions never leave the receiver through this path: the
status call used here returns none of them, and the state is rebuilt field by
field from whole numbers, so nothing the receiver might add later is passed on
unseen. Home Assistant's
recorder keeps entity history, which is why the list is kept to values that
say nothing about a person.

Two retained topics under the node's own subtree (the existing per-node ACL
already covers them):

  ``<base>/receiver/status``   ``online`` / ``offline``: whether the receiver
                               answered the last poll.
  ``<base>/receiver/state``    one JSON object with the values below.

The entities are unavailable unless both the bridge and the receiver are up.

**First-seen device events** (opt-in, off by default; the receiver's
``[events] first_seen``, the app option ``receiver_first_seen_events``). While
the receiver reports them on, the bridge offers one Home Assistant ``event``
entity ("New device seen") and publishes each event the receiver hands over
to ``<base>/receiver/first_seen`` (QoS 1, not retained). An event carries a
pseudonymous device key, the technology, radio type, detection category,
vendor name, signal and time: never an address, network name, position or
the node that uploaded it. Each is rebuilt here field by field
(:func:`project_first_seen`). Home Assistant's recorder keeps them for its
own retention, outside the receiver's; that is the reason for the opt-in.
Events are taken only while the broker is connected; one taken just as the
connection drops is lost, and that is logged as a count.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from . import __version__
from .preflight import Finding
from .receiver_errors import (
    DATA_FROM_NEWER_RELEASE,
    INDEX_BEING_REBUILT,
    INDEX_DAMAGED,
    NOT_ENOUGH_DISK_SPACE,
    ReceiverError,
    ReceiverUnavailable,
)
from .receiver_senders import Senders
from .receiver_senders import project as project_details

log = logging.getLogger("biscuit_bridge.receiver_entities")

# The receiver's counters change with uploads and the hourly retention run. A
# minute is frequent enough for a dashboard or an automation and costs one
# local socket call.
POLL_SECONDS = 60.0
# While the receiver is not answering, ask more often: at start the bridge can
# be up a moment before the receiver's socket exists, and after a receiver
# restart the entities should come back within seconds, not a minute.
RETRY_SECONDS = 10.0
# A receiver that has not answered since the bridge started is reported as
# "not yet" for this many polls (about a minute), and as a warning after that.
STARTUP_GRACE_POLLS = 6

# Set-up findings: there is no room for uploads; a newer release of the app wrote what
# the receiver keeps; the index is damaged.
NO_ROOM = "STO-04"
NEWER_DATA = "STO-05"
DAMAGED_INDEX = "STO-06"
# Each part (``receiver_admin.STORED_PARTS``) in words, and what does not work
# while the receiver leaves it as it is.
_NEWER_PARTS = {
    "index": (
        "The index of the uploads",
        "every upload is refused, none can be looked at, and none past its period is deleted",
    ),
    "nodes": (
        "The file with the upload nodes",
        "the nodes are shown and cannot be changed, and every upload is refused, because "
        "the uploads of each node are counted there",
    ),
    "searches": ("The file with the saved searches", "they are shown and cannot be changed"),
    "lookups": ("The file with the lookup lists", "they are used and cannot be changed"),
}

# Why there can be no numbers in an answer: the receiver has no index to count in.
_WITHOUT_INDEX = (
    ("index_being_rebuilt", INDEX_BEING_REBUILT),
    ("index_damaged", INDEX_DAMAGED),
    ("index_version", DATA_FROM_NEWER_RELEASE),
    ("disk_full", NOT_ENOUGH_DISK_SPACE),
)
_GIB = 1024**3

ONLINE = "online"
OFFLINE = "offline"

# Status fields the state is computed from. A status answer without all of
# them is not published in part: it is treated as no answer.
_REQUIRED = (
    "uploads",
    "observations",
    "sources",
    "archive_bytes",
    "index_bytes",
    "max_archive_bytes",
    "quarantined",
    "integrity_warnings",
    "accepted_since_start",
)


@dataclass(frozen=True)
class SensorSpec:
    """One number shown as a Home Assistant sensor."""

    key: str  # JSON key in the state object, and the entity's object id suffix
    name: str
    state_class: str = "measurement"
    device_class: str | None = None
    unit: str | None = None
    diagnostic: bool = False


SENSORS: tuple[SensorSpec, ...] = (
    SensorSpec("uploads", "Stored uploads"),
    SensorSpec("observations", "Stored observations"),
    SensorSpec("nodes", "Upload nodes"),
    SensorSpec("archive_bytes", "Archive size", device_class="data_size", unit="B"),
    # Of what the archive and the index may take together.
    SensorSpec("archive_used_percent", "Storage used", unit="%"),
    SensorSpec("quarantined", "Quarantined uploads", diagnostic=True),
    SensorSpec("integrity_warnings", "Integrity warnings", diagnostic=True),
    # What the detection modules made of it, as far as nobody has settled it yet.
    SensorSpec("open_findings", "Open findings"),
    SensorSpec("open_findings_high", "Open findings of high severity"),
    # Counts from zero at every receiver start, which is what this state class
    # is for: Home Assistant treats a drop as a new cycle, not a negative.
    SensorSpec(
        "accepted_since_start",
        "Uploads accepted since start",
        state_class="total_increasing",
        diagnostic=True,
    ),
)

RUNNING_KEY = "running"
# On while the receiver's last retention run left an upload past its period
# undeleted: the one condition here that is an obligation, not a statistic.
PROBLEM_KEY = "retention_problem"


EVENT_KEY = "first_seen"
DEVICE_DETECTED = "device_detected"
# Sent instead of the events an upload or a backlog could not carry.
DEVICES_OMITTED = "devices_omitted"
EVENT_TYPES = (DEVICE_DETECTED, DEVICES_OMITTED)
# The receiver hands over at most this many per take (``first_seen.TAKE_LIMIT``)
# and the bridge asks at most this many times per poll.
TAKE_LIMIT = 50
MAX_TAKES_PER_POLL = 10

_DEVICE_KEY = re.compile(r"[0-9a-f]{20}")
# Technology, radio type and detection category: identifiers and short labels.
_LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .:/()+-]{0,39}")
_MAX_VENDOR = 120
_MAX_TIMESTAMP = 40
_RSSI_RANGE = range(-200, 51)


def _label(value: object) -> str | None:
    return value if isinstance(value, str) and _LABEL.fullmatch(value) else None


def _vendor(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= _MAX_VENDOR and value.isprintable():
        return value
    return None


def _observed_at(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > _MAX_TIMESTAMP:
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def _rssi(value: object) -> int | None:
    """Signal in whole dBm. The receiver stores it as a number, often a float."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value):
        return None
    whole = round(value)
    return whole if whole in _RSSI_RANGE else None


def _whole(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def project_first_seen(raw: object) -> dict[str, Any]:
    """The receiver's take, rebuilt: known fields of the right kind only.

    An event without a device key or technology of the expected shape is
    dropped and counted as omitted; an optional field of the wrong kind
    becomes ``None``. Anything else in the answer is not passed on.
    """
    if not isinstance(raw, dict):
        raise ReceiverUnavailable("receiver_bad_response")
    items, omitted, pending = (
        raw.get("events"),
        _whole(raw.get("omitted")),
        _whole(raw.get("pending")),
    )
    if not isinstance(items, list) or omitted is None or pending is None:
        raise ReceiverUnavailable("receiver_bad_response")
    events: list[dict[str, Any]] = []
    for item in items[:TAKE_LIMIT]:
        key = item.get("device_key") if isinstance(item, dict) else None
        technology = _label(item.get("technology")) if isinstance(item, dict) else None
        if not isinstance(key, str) or not _DEVICE_KEY.fullmatch(key) or technology is None:
            omitted += 1
            continue
        events.append(
            {
                "event_type": DEVICE_DETECTED,
                "device_key": key,
                "technology": technology,
                "radio_type": _label(item.get("radio_type")),
                "detection_category": _label(item.get("detection_category")),
                "vendor_name": _vendor(item.get("vendor_name")),
                "rssi": _rssi(item.get("rssi")),
                "observed_at": _observed_at(item.get("timestamp")),
            }
        )
    omitted += max(0, len(items) - TAKE_LIMIT)
    return {"events": events, "omitted": omitted, "pending": pending}


def event_topic(base: str) -> str:
    return f"{base}/receiver/{EVENT_KEY}"


def event_config_topic(discovery_prefix: str, node_slug: str) -> str:
    return f"{discovery_prefix}/event/biscuit_{node_slug}/receiver_{EVENT_KEY}/config"


def status_topic(base: str) -> str:
    return f"{base}/receiver/status"


def state_topic(base: str) -> str:
    return f"{base}/receiver/state"


def state_from_status(status: Mapping[str, int]) -> dict[str, int | float | None] | None:
    """The published state, or ``None`` if the status is not complete.

    ``status`` is :func:`receiver_admin.project_status` output: known fields,
    non-negative whole numbers. Every published value is named here.
    """
    if any(field not in status for field in _REQUIRED):
        return None
    limit = status["max_archive_bytes"]
    if limit <= 0:
        return None
    used = status["archive_bytes"] + status["index_bytes"]
    return {
        "uploads": status["uploads"],
        "observations": status["observations"],
        "nodes": status["sources"],
        "archive_bytes": status["archive_bytes"],
        # One decimal: enough to see it move, and stable between polls.
        "archive_used_percent": round(min(used, limit) * 100 / limit, 1),
        "quarantined": status["quarantined"],
        "integrity_warnings": status["integrity_warnings"],
        "accepted_since_start": status["accepted_since_start"],
        "open_findings": status.get("open_findings"),
        "open_findings_high": status.get("open_findings_high"),
        # 1, 0, or null until the receiver has run retention once (Home
        # Assistant shows null as "unknown", which is what it is).
        PROBLEM_KEY: (
            None
            if "retention_incomplete" not in status
            else int(status["retention_incomplete"] != 0)
        ),
    }


def newer_data_findings(status: Mapping[str, int]) -> tuple[Finding, ...]:
    """What a newer release of the app wrote, one finding for each part."""
    return tuple(
        Finding(
            NEWER_DATA,
            f"{name} was written by a newer release of this app (version "
            f"{status[f'{part}_version']}, and this release knows "
            f"{status[f'{part}_version_known']}). It is left as it is: {effect}",
            "Update the app to that release or a later one, or restore a backup of the app "
            "from before it, which also removes every upload received since that backup",
            rechecked=True,
        )
        for part, (name, effect) in _NEWER_PARTS.items()
        if f"{part}_version" in status
    )


def storage_findings(status: Mapping[str, int]) -> tuple[Finding, ...]:
    """What stops uploads and an administrator can do something about.

    The texts hold no figure that changes from one answer to the next: a finding that
    differs from the last one is written to the log.
    """
    findings = []
    if status.get("disk_full"):
        floor = status.get("min_free_bytes", 0) / _GIB
        findings.append(
            Finding(
                NO_ROOM,
                "There is too little room on the disk, so the upload receiver refuses uploads. "
                + (
                    f"It leaves {floor:g} GiB free, which Home Assistant needs for its backups "
                    "and updates, and an upload needs room of its own"
                    if floor
                    else "An upload and its index would not fit any more"
                ),
                "Make room on the disk, for example by deleting old backups. Uploads are taken "
                "again by themselves then",
                rechecked=True,
            )
        )
    if status.get("quota_reached"):
        limit = status.get("max_archive_bytes", 0) / _GIB
        findings.append(
            Finding(
                NO_ROOM,
                f"The uploads and their index take all of the {limit:g} GiB that they may, so "
                "the upload receiver refuses uploads",
                "Delete uploads on this app's Uploads page, or set receiver_retention_days to "
                "fewer days",
                rechecked=True,
            )
        )
    if status.get("index_damaged"):
        findings.append(
            Finding(
                DAMAGED_INDEX,
                "The index of the uploads is damaged, so every upload is refused and none can "
                "be looked at. The uploads themselves are kept apart from it",
                "Open this app's Dashboard page and choose Make the index anew. The page says "
                "what may be lost",
                rechecked=True,
            )
        )
    return tuple(findings)


def _why_no_numbers(status: Mapping[str, int]) -> str:
    for field, reason in _WITHOUT_INDEX:
        if status.get(field):
            return reason
    return "receiver_bad_response"


def config_topics(discovery_prefix: str, node_slug: str) -> list[str]:
    """Every discovery topic this module owns, for publishing or clearing."""
    object_prefix = f"biscuit_{node_slug}"
    topics = [
        f"{discovery_prefix}/binary_sensor/{object_prefix}/receiver_{key}/config"
        for key in (RUNNING_KEY, PROBLEM_KEY)
    ]
    topics.extend(
        f"{discovery_prefix}/sensor/{object_prefix}/receiver_{spec.key}/config" for spec in SENSORS
    )
    return topics


def discovery(
    *,
    discovery_prefix: str,
    base: str,
    node_slug: str,
    node_name: str,
    bridge_status_topic: str,
) -> dict[str, dict[str, Any]]:
    """Discovery topic -> configuration, for the receiver's entities."""
    its_device = device(node_slug, node_name)
    topics = config_topics(discovery_prefix, node_slug)
    while_both = both(base, bridge_status_topic)
    configs: dict[str, dict[str, Any]] = {
        topics[0]: {
            # No name: Home Assistant then names it after its device class
            # ("Running"), translated, under the device's own name.
            "unique_id": f"biscuit_{node_slug}_receiver_{RUNNING_KEY}",
            "state_topic": status_topic(base),
            "payload_on": ONLINE,
            "payload_off": OFFLINE,
            "device_class": "running",
            # Known only while the bridge is there to ask.
            "availability_topic": bridge_status_topic,
            "device": its_device,
        },
        topics[1]: {
            "name": "Retention problem",
            "unique_id": f"biscuit_{node_slug}_receiver_{PROBLEM_KEY}",
            "state_topic": state_topic(base),
            "value_template": f"{{{{ value_json.{PROBLEM_KEY} }}}}",
            "payload_on": "1",
            "payload_off": "0",
            "device_class": "problem",
            "entity_category": "diagnostic",
            "availability": while_both,
            "availability_mode": "all",
            "device": its_device,
        },
    }
    for topic, spec in zip(topics[2:], SENSORS, strict=True):
        config: dict[str, Any] = {
            "name": spec.name,
            "unique_id": f"biscuit_{node_slug}_receiver_{spec.key}",
            "state_topic": state_topic(base),
            "value_template": f"{{{{ value_json.{spec.key} }}}}",
            "state_class": spec.state_class,
            "availability": while_both,
            "availability_mode": "all",
            "device": its_device,
        }
        if spec.device_class is not None:
            config["device_class"] = spec.device_class
        if spec.unit is not None:
            config["unit_of_measurement"] = spec.unit
        if spec.diagnostic:
            config["entity_category"] = "diagnostic"
        configs[topic] = config
    return configs


def event_discovery(
    *, base: str, node_slug: str, node_name: str, bridge_status_topic: str
) -> dict[str, Any]:
    """The configuration of the first-seen ``event`` entity."""
    return {
        "name": "New device seen",
        "unique_id": f"biscuit_{node_slug}_receiver_{EVENT_KEY}",
        "state_topic": event_topic(base),
        "event_types": list(EVENT_TYPES),
        "icon": "mdi:radar",
        "availability": both(base, bridge_status_topic),
        "availability_mode": "all",
        "device": device(node_slug, node_name),
    }


def device(node_slug: str, node_name: str) -> dict[str, Any]:
    return {
        "identifiers": [f"biscuit_{node_slug}_receiver"],
        "name": f"{node_name} upload receiver",
        "manufacturer": "The Cookie Jar",
        "model": "Wardrive upload receiver",
        "sw_version": __version__,
        "via_device": f"biscuit_{node_slug}",
    }


def both(base: str, bridge_status_topic: str) -> list[dict[str, str]]:
    """Available only while the bridge is there to ask and the receiver answers."""
    return [{"topic": bridge_status_topic}, {"topic": status_topic(base)}]


class StatusSource(Protocol):
    async def status(self) -> dict[str, int]: ...

    async def take_first_seen(self) -> dict[str, Any]: ...

    async def take_for_home_assistant(self) -> dict[str, Any]: ...


class StatePublisher(Protocol):
    @property
    def is_connected(self) -> bool: ...

    def publish_receiver_available(self, available: bool) -> None: ...

    def publish_receiver_state(self, state: Mapping[str, int | float | None]) -> None: ...

    def publish_receiver_events_entity(self, enabled: bool) -> None: ...

    def publish_receiver_event(self, event: Mapping[str, Any]) -> bool: ...

    def publish_finding(self, event: Mapping[str, Any]) -> bool: ...


def _hint(reason: str) -> str:
    """What the operator can do, for a cause that has one clear reading."""
    if reason.endswith("FileNotFoundError"):
        # No status socket: the receiver process is not running at all.
        return (
            "; the receiver is not running, and the receiver.sh lines earlier in this "
            "log say why. If you do not use it, switch receiver_enabled off"
        )
    return ""


class ReceiverMonitor:
    """Poll the receiver's status and publish it when it changes.

    Runs on the bridge's event loop. A receiver that is not there, or
    answers with something this module does not recognise, is published as
    ``offline``: the last numbers stay retained on the broker but the entities
    show unavailable, so a stale figure is never presented as current. One
    answer that is late says nothing yet, and the numbers stand until the
    receiver is asked again, a few seconds later.
    """

    def __init__(
        self,
        source: StatusSource,
        publisher: StatePublisher,
        *,
        interval: float = POLL_SECONDS,
        retry_interval: float = RETRY_SECONDS,
        senders: Senders | None = None,
    ) -> None:
        self._source = source
        self._publisher = publisher
        self._interval = interval
        self._retry_interval = retry_interval
        self._senders = senders
        self._available: bool | None = None  # None until the first poll
        self._state: dict[str, int | float | None] | None = None
        self._reason = ""
        self._misses = 0  # failed polls in the current outage
        self._from_start = False  # the current outage began with the process
        self._answered = False  # the last poll
        # Whether the receiver produces first-seen events; None until it says.
        self._events: bool | None = None
        # What the receiver says is wrong with its data, as of the last answer.
        self.findings: tuple[Finding, ...] = ()

    @property
    def available(self) -> bool | None:
        return self._available

    async def run(self) -> None:
        """Poll until cancelled."""
        while True:
            await self.poll_once()
            settled = self._available and self._answered
            await asyncio.sleep(self._interval if settled else self._retry_interval)

    async def poll_once(self) -> None:
        try:
            status = await self._source.status()
            findings = newer_data_findings(status) + storage_findings(status)
            state = state_from_status(status)
            status_events = status.get("first_seen_events")
            details = status.get("home_assistant_details")
        except ReceiverUnavailable as exc:
            answered, self._answered = self._answered, False
            if answered and exc.cause.endswith("TimeoutError"):
                # It is there and does not get round to answering, as on a small machine
                # that stores a large upload. One such poll says nothing yet.
                log.info("the upload receiver did not answer in time; it is asked again soon")
                return
            self.findings = ()
            self._went_offline(f"{exc.code}: {exc.cause}" if exc.cause else exc.code)
            return
        except ReceiverError as exc:
            self._answered = False
            self.findings = ()
            self._went_offline(exc.code)
            return
        except Exception:
            # A defect here must not end the poll loop, or the entities would
            # freeze on their last value with nothing in the log to say why.
            # (Cancellation is not an ``Exception`` and passes through.) The
            # traceback is logged when the defect first shows, not per poll.
            if self._available is not False or self._reason != "internal_error":
                log.exception("could not read the upload receiver's status")
            self._answered = False
            self.findings = ()
            self._went_offline("internal_error")
            return
        self._answered = True
        for finding in findings:
            if finding not in self.findings:
                log.warning("set-up needed %s", finding.line())
        self.findings = findings
        if state is None:
            self._went_offline(_why_no_numbers(status))
            return
        if self._available is not True:
            log.info("the upload receiver is answering; publishing its status to MQTT")
            self._available = True
            self._reason = ""
            self._publisher.publish_receiver_available(True)
            self._state = None  # state the numbers again after an outage
        if state != self._state:
            self._state = state
            self._publisher.publish_receiver_state(state)
        # Acted on only when the receiver says: one that predates the field
        # leaves whatever was announced as it was.
        if status_events in (0, 1):
            await self._first_seen(status_events == 1)
        if details in (0, 1) and self._senders is not None:
            await self._tell_details(self._senders, details == 1)

    async def _tell_details(self, senders: Senders, enabled: bool) -> None:
        """Each sender as a device, and the new findings (``receiver_senders.py``)."""
        if not enabled:
            senders.show_none()
            return
        for _ in range(MAX_TAKES_PER_POLL):
            # As with the events above: nothing is taken that cannot be handed on.
            if not self._publisher.is_connected:
                return
            try:
                taken = project_details(await self._source.take_for_home_assistant())
            except ReceiverError as exc:
                log.warning("the senders and new findings could not be read (%s)", exc.code)
                return
            except Exception:
                log.exception("could not read the senders and new findings")
                return
            senders.show(taken)
            lost = sum(not self._publisher.publish_finding(one) for one in taken.events)
            if lost:
                log.warning("%d message(s) about new findings lost: the broker went away", lost)
            if not taken.pending:
                return

    async def _first_seen(self, enabled: bool) -> None:
        """Offer or withdraw the event entity, then pass waiting events on."""
        if enabled != self._events:
            self._events = enabled
            self._publisher.publish_receiver_events_entity(enabled)
            if enabled:
                log.info("first-seen device events are on; publishing them to MQTT")
        if not enabled:
            return
        for _ in range(MAX_TAKES_PER_POLL):
            # Taken only while they can be handed to the broker at once:
            # nothing is queued here, and the receiver does not offer an
            # event twice.
            if not self._publisher.is_connected:
                return
            try:
                taken = project_first_seen(await self._source.take_first_seen())
            except ReceiverError as exc:
                log.warning("first-seen events could not be read (%s)", exc.code)
                return
            except Exception:
                # As in poll_once: a defect must not end the poll loop.
                log.exception("could not read the first-seen events")
                return
            messages = list(taken["events"])
            if taken["omitted"]:
                messages.append({"event_type": DEVICES_OMITTED, "count": taken["omitted"]})
            lost = sum(not self._publisher.publish_receiver_event(m) for m in messages)
            if lost:
                log.warning("%d first-seen event message(s) lost: the broker went away", lost)
            if not taken["pending"]:
                return

    def restate(self) -> None:
        """Publish what is known in full: called when the broker (re)connects.

        Nothing is queued while the broker is away, so a change made in the
        meantime would otherwise never be published. Before the first answer
        the receiver is stated as offline: the broker may still hold "online"
        and numbers retained by an earlier run, and those are not current.
        """
        self._publisher.publish_receiver_available(self._available is True)
        if self._available and self._state is not None:
            self._publisher.publish_receiver_state(self._state)
        if self._events is not None:
            self._publisher.publish_receiver_events_entity(self._events)
        if self._senders is not None:
            self._senders.restate()

    def _went_offline(self, reason: str) -> None:
        """Record a failed poll: publish on the change, log when it is news.

        ``reason`` is one of this package's own short codes, with the class
        name of a local error at most: never text from the receiver or a
        request.
        """
        new_outage = self._available is not False
        if new_outage:
            # One that says what is wrong has answered: there is nothing to wait for.
            says_why = reason in {code for _field, code in _WITHOUT_INDEX}
            self._from_start = self._available is None and not says_why
            self._misses = 0
            self._late = False
            self._available = False
            self._publisher.publish_receiver_available(False)
        self._misses += 1
        if self._from_start and self._misses < STARTUP_GRACE_POLLS:
            # Nothing has answered since this process started. That is usually
            # the receiver still opening its socket, so it is not a warning
            # yet; the entity shows "off" either way.
            if new_outage:
                log.info("the upload receiver is not answering yet (%s)", reason)
        elif (
            new_outage
            or reason != self._reason
            or (self._from_start and self._misses == STARTUP_GRACE_POLLS)
        ):
            # Said when it starts and when the cause changes, not on every
            # poll for as long as it lasts.
            log.warning(
                "the upload receiver's status is not available (%s)%s", reason, _hint(reason)
            )
        self._reason = reason
