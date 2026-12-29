"""What of an observation leaves, whatever a radio sends (``sighting.py``, docs/security.md).

Three things are held here:

* made-up records of every kind go through the runner with random addresses, names
  and signals, and nothing that leaves by any way has the address of a Bluetooth
  device or of a Wi-Fi client in it, a field that is not documented, or a signal
  below the floor;
* the live list and MQTT take a ``Sighting`` and nothing else;
* the table in docs/security.md is what the code does.
"""

import inspect
import json
import logging
import pathlib
import re
import typing
from collections.abc import Iterator

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.heard import HeardTable
from biscuit_bridge.identity import MacMode, pseudonymise
from biscuit_bridge.mqtt_publisher import MqttPublisher
from biscuit_bridge.parser import (
    DETECTIONS,
    PINEAPPLE,
    BTObservation,
    Detection,
    Telemetry,
    parse_line,
)
from biscuit_bridge.recorder import as_line
from biscuit_bridge.runner import Runner
from biscuit_bridge.sighting import (
    OBSERVATIONS,
    Observation,
    Policy,
    Sighting,
    sighting,
    telemetry,
)

REPO = pathlib.Path(__file__).resolve().parents[2]
SAMPLES = json.loads(
    (REPO / "bridge" / "tests" / "fixtures" / "observations.v1.json").read_text(encoding="utf-8")
)
DEVICE, NETWORK = SAMPLES["device"], SAMPLES["network"]
KEY = b"k" * 32
FIELDS = {
    "bt": {"id", "name", "rssi", "type", "ts"},
    "ap": {"ssid", "bssid", "channel", "band", "rssi", "security", "ts"},
    "sta": {"id", "bssid", "channel", "band", "rssi", "ts"},
}


def policy(mode: MacMode = MacMode.HASHED, **choices) -> Policy:
    return Policy(mode, KEY, **{"min_rssi": -90, "ref_key": b"r" * 16, **choices})


class Leaving:
    """A bridge, and everything that leaves it after a line of its Biscuit."""

    def __init__(self, mode: MacMode, *, floor: int = -90) -> None:
        cfg = BridgeConfig()
        cfg.privacy.mac_mode, cfg.privacy.mac_hash_key = mode, KEY
        cfg.privacy.min_rssi = floor
        self.sent: dict[str, list] = {}
        publisher = MqttPublisher(cfg)
        publisher._publish = self._keep  # type: ignore[method-assign]
        self.runner = Runner(cfg, publisher)

    def _keep(self, topic: str, payload: str, **_how) -> None:
        self.sent.setdefault(topic.split("/", 2)[2], []).append(json.loads(payload))

    def hears(self, line: str) -> None:
        self.runner._on_line(line)

    @property
    def listed(self) -> list[dict]:
        return self.runner.heard.snapshot(100)["items"]


#: The number of the beacon in the samples. It is mostly zeros, as an address may be too.
BEACON = "00000000-0000-4000-8000-0000000000FF"

# -- any record, any name, any address ---------------------------------------------

octet = st.integers(0, 255).map(lambda n: f"{n:02X}")
address = st.lists(octet, min_size=6, max_size=6).map(":".join)
text = st.text(st.characters(exclude_characters=",\r\n", exclude_categories=["Cs"]), max_size=40)


@st.composite
def names(draw, mac: str) -> str:
    """What a device may call itself: any text, often with its own address in it."""
    octets = mac.split(":")
    own = draw(
        st.sampled_from(
            [
                mac,
                mac.lower(),
                "".join(octets),
                "".join(octets).lower(),
                "-".join(octets),
                "_".join(octets),
                " ".join(octets),
                ".".join("".join(octets)[i : i + 4] for i in (0, 4, 8)),
                "ESP_" + "".join(octets[3:]),
                "tag " + ":".join(octets[4:]).lower(),
                "",
            ]
        )
    )
    return draw(text) + own + draw(text)


@st.composite
def records(draw) -> tuple[str, str, str]:
    """A line, the address that must not leave, and one that may (an access point's)."""
    device, network = draw(address), draw(address)
    template = draw(st.sampled_from(sorted(SAMPLES["records"].values())))
    line = template.replace(DEVICE, device).replace(NETWORK, network)
    line = line.replace("NAME", draw(names(device)))
    return line.replace("-60", str(draw(st.integers(-120, 20)))), device, network


def texts(value: object) -> Iterator[str]:
    """Every text and number in there, the names of the fields too."""
    if isinstance(value, dict):
        value = list(value.items())
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from texts(item)
    else:
        yield str(value)


def digits(value: object) -> str:
    """All that was said, as hexadecimal digits: an address stays one, however it is written.

    Each text by itself: the end of a field's name and what the field holds are no address.
    """
    return "|".join(re.sub(r"[\W_]", "", text.replace(BEACON, "")) for text in texts(value)).upper()


def not_its_end(said: str, device: str) -> bool:
    """Whether the last two octets of its address stand nowhere in what a device says."""
    end = r"[\W_]*".join(device[-5:].replace(":", ""))
    return re.search(end, said.replace(BEACON, ""), re.IGNORECASE) is None


@settings(max_examples=400, deadline=None)
@given(record=records(), mode=st.sampled_from([MacMode.HASHED, MacMode.TRUNCATED]))
def test_no_address_of_a_device_leaves_by_any_way(record, mode):
    line, device, network = record
    if device == network or pseudonymise(device, MacMode.TRUNCATED, b"")[:8] == "FF:FF:FF":
        return
    bridge = Leaving(mode)
    logged: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda entry: logged.append(entry.getMessage())  # type: ignore[method-assign]
    logger = logging.getLogger("biscuit_bridge")
    before = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        bridge.hears(line)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(before)
    leaving = [bridge.sent, bridge.listed, bridge.runner.state_snapshot(), logged]
    assert device.replace(":", "") not in digits(leaving), line
    for said in (said for item in bridge.listed for said in (item["name"], item["detail"])):
        assert not_its_end(said, device), line
    for topic, payloads in bridge.sent.items():
        for payload in payloads:
            assert set(payload) == FIELDS[topic.removeprefix("observation/")]
            assert payload["rssi"] is None or payload["rssi"] >= -90
    assert all(item["rssi"] is None or item["rssi"] >= -90 for item in bridge.listed)


@pytest.mark.parametrize(
    "line",
    [
        f"DATA:BT:Kitchen,{DEVICE},far,BLE",
        f"DATA:NEW:Kitchen,{DEVICE},-60",
        f"Kitchen {DEVICE}",
        f"STATUS:1:joined Kitchen {DEVICE}",
        f"RSP:sniffbt:Kitchen {DEVICE}",
    ],
)
def test_the_log_does_not_say_what_was_in_a_line(caplog, line):
    caplog.set_level(logging.DEBUG)
    Leaving(MacMode.RAW).hears(line)
    assert caplog.text and "Kitchen" not in caplog.text and DEVICE not in caplog.text


@given(st.dictionaries(st.text(max_size=12), st.text(max_size=20) | st.integers() | st.booleans()))
def test_only_known_fields_of_a_biscuits_own_state_leave(more):
    known = {"v": 1, "c5Connected": True, "c5State": "ready", "temperatureC": 41.5}
    assert telemetry(Telemetry(raw={**more, **known})).items() >= known.items()
    unknown = {name: value for name, value in more.items() if name not in SAMPLES["telemetry"]}
    assert telemetry(Telemetry(raw=unknown)) == {}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("c5State", DEVICE),
        ("c5State", "near Example"),
        ("c5State", "x" * 33),
        ("c5State", {"near": DEVICE}),
        ("c5Connected", "yes"),
        ("temperatureC", DEVICE),
        ("temperatureC", True),
        ("wroomHeap", 10**400),
        ("wroomHeap", float("nan")),
        ("wroomHeap", float("inf")),
        ("v", [1]),
    ],
)
def test_a_known_field_that_holds_something_else_is_left_out(name, value):
    bridge = Leaving(MacMode.HASHED)
    bridge.hears(json.dumps({"v": 1, "c5Heap": 5, name: value}))
    expected = {"v": 1, "c5Heap": 5}
    if name == "v":
        del expected["v"]
    assert bridge.sent["telemetry"] == [expected]


def test_a_frame_with_nothing_known_in_it_is_not_sent():
    bridge = Leaving(MacMode.HASHED)
    bridge.hears(json.dumps({"near": DEVICE}))
    assert bridge.sent == {}


# -- names -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("Speaker", "Speaker"),
        (DEVICE, "(address)"),
        (f"Tag {DEVICE.lower()}!", "Tag (address)!"),
        ("Tag-" + DEVICE.replace(":", "-"), "Tag-(address)"),
        ("Beacon" + DEVICE.replace(":", ""), "Beacon(address)"),
        ("CAFE" + DEVICE.replace(":", "") + "01", "CAFE(address)01"),
        ("of 02:00:00:00:00:99", "of (address)"),  # somebody else's
        ("x" * 60 + DEVICE, "x" * 60 + "(add"),
        # The end of it alone, which is what many devices are called after.
        ("ESP_" + DEVICE[-8:].replace(":", ""), "ESP_(address)"),
        ("Home" + DEVICE[-8:].replace(":", "").lower(), "Home(address)"),
        (f"Tag {DEVICE[-5:]}, {DEVICE[-5:]}", "Tag (address), (address)"),
        (f"{DEVICE[-8:-6]}x{DEVICE[-5:]}", f"{DEVICE[-8:-6]}x(address)"),
        (f"{DEVICE[-5:-3]}x{DEVICE[-2:]}", f"{DEVICE[-5:-3]}x{DEVICE[-2:]}"),
        (f"{DEVICE.replace(':', '::')}", "(address)"),
        (f"Tag {DEVICE[-2:]}", f"Tag {DEVICE[-2:]}"),
        ("Kitchen 4B:2C", "Kitchen 4B:2C"),
        ("serial 0123456", "serial 0123456"),
    ],
)
def test_an_address_in_the_name_a_device_gives_itself_is_taken_out(said, shown):
    seen = sighting(BTObservation(DEVICE, -60, "BLE", said), policy())
    assert seen.name == shown
    raw = sighting(BTObservation(DEVICE, -60, "BLE", said), policy(MacMode.RAW))
    assert raw.name == said[:64]
    for what in DETECTIONS:
        seen = sighting(Detection(what, DEVICE, -60, said, said), policy())
        # What is an access point is shown like one.
        assert (seen.name, seen.detail) == ((said[:64],) * 2 if what == PINEAPPLE else (shown,) * 2)


# -- one way in to every place that shows something ---------------------------------


def test_the_live_list_and_mqtt_take_a_sighting_and_nothing_else():
    """mypy holds every caller to these; here, that nobody adds another way in."""
    for owner, method in ((HeardTable, "note"), (MqttPublisher, "publish_sighting")):
        hints = typing.get_type_hints(getattr(owner, method))
        assert hints["seen"] is Sighting, method
    raw = {kind.__name__ for kind in OBSERVATIONS}
    for owner in (HeardTable, MqttPublisher):
        for name, method in inspect.getmembers(owner, inspect.isfunction):
            told = {
                getattr(hint, "__name__", str(hint))
                for hint in typing.get_type_hints(method).values()
            }
            assert not told & raw, f"{owner.__name__}.{name} takes what the parser says"


def test_what_the_type_lists_is_what_is_checked():
    assert set(typing.get_args(Observation)) == set(OBSERVATIONS)


def test_what_is_for_the_live_list_alone_cannot_be_published():
    for name in ("probe", "flock", "disconnect"):
        seen = sighting(parse_line(SAMPLES["records"][name]), policy())
        assert seen.live_only
        with pytest.raises(ValueError, match="not for publishing"):
            seen.published()
    with pytest.raises(ValueError, match="not for publishing"):
        Sighting(kind="sta").published()


def test_a_sighting_says_nothing_of_its_key_or_its_references():
    choices = policy(ref_key=b"secret-reference")
    seen = sighting(parse_line(SAMPLES["records"]["disconnect"]), choices)
    assert "secret" not in repr(choices) and "kkk" not in repr(choices)
    assert seen.ref and seen.sender
    assert seen.ref not in repr(seen) and seen.sender not in repr(seen)


# -- the table in the documentation -------------------------------------------------

BEGIN = "| What a Biscuit hears |"
MODES = (MacMode.RAW, MacMode.HASHED, MacMode.TRUNCATED)


def _shown_as(line: str, mode: MacMode) -> str:
    bridge = Leaving(mode)
    bridge.hears(line)
    [item] = bridge.listed
    return {
        DEVICE: "its address",
        NETWORK: "its address",
        pseudonymise(DEVICE, MacMode.HASHED, KEY): "a pseudonym",
        pseudonymise(DEVICE, MacMode.TRUNCATED, b""): "the vendor's part",
    }[item["id"]]


def _published(line: str) -> bool:
    bridge = Leaving(MacMode.HASHED)
    bridge.hears(line)
    return bool(bridge.sent)


def _kept(line: str) -> str:
    bridge = Leaving(MacMode.HASHED)
    bridge.hears(line)
    [item] = bridge.listed
    return "yes" if as_line(item, 1, 0) is not None else "no"


def table() -> list[str]:
    """The table of docs/security.md, worked out from the code."""
    rows = [
        f"{BEGIN} `raw` | `hashed` | `truncated` | Live results | MQTT | Entity | Can be kept |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, line in SAMPLES["records"].items():
        shown = " | ".join(_shown_as(line, mode) for mode in MODES)
        # Entities are the integration's: tests/ha_integration/test_connection.py.
        entity = "yes" if name in SAMPLES["entities"] else "no"
        mqtt = "yes" if _published(line) else "no"
        rows.append(
            f"| {SAMPLES['titles'][name]} | {shown} | yes | {mqtt} | {entity} | {_kept(line)} |"
        )
    return rows


def test_the_table_in_the_documentation_is_what_the_code_does():
    lines = (REPO / "docs" / "security.md").read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(BEGIN)), None)
    expected = table()
    assert start is not None, "\n".join(["no table in docs/security.md; it is:", *expected])
    assert lines[start : start + len(expected)] == expected
    assert not lines[start + len(expected)].startswith("|")


def test_every_kind_of_record_is_in_the_table():
    kinds = {type(parse_line(line)) for line in SAMPLES["records"].values()}
    assert kinds == set(OBSERVATIONS)
    found = {
        obs.what
        for line in SAMPLES["records"].values()
        if isinstance(obs := parse_line(line), Detection)
    }
    assert found == set(DETECTIONS)
