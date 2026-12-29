"""The upload receiver's Home Assistant entities: what is published, and when.

Three things are pinned here. What leaves the receiver through this path
(named whole numbers, nothing else, whatever the receiver answers). When it is
published (on change, and in full after a broker reconnect or a receiver
outage). And what a receiver that is down, wrong or slow looks like to Home
Assistant (unavailable, never a stale figure shown as current).

That Home Assistant accepts these discovery messages and builds the entities
described is tested against a real core in
``tests/ha_integration/test_mqtt_discovery.py``; that the real receiver's
status satisfies this module is in ``receiver/tests/test_admin_ui_contract.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from biscuit_bridge import __version__, receiver_entities
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.mqtt_publisher import MqttPublisher
from biscuit_bridge.receiver_admin import STORED_PARTS
from biscuit_bridge.receiver_entities import (
    MAX_TAKES_PER_POLL,
    NEWER_DATA,
    OFFLINE,
    ONLINE,
    POLL_SECONDS,
    PROBLEM_KEY,
    RETRY_SECONDS,
    SENSORS,
    STARTUP_GRACE_POLLS,
    TAKE_LIMIT,
    ReceiverMonitor,
    config_topics,
    discovery,
    event_config_topic,
    event_discovery,
    event_topic,
    newer_data_findings,
    project_first_seen,
    state_from_status,
    state_topic,
    status_topic,
    storage_findings,
)
from biscuit_bridge.receiver_errors import ReceiverError, ReceiverUnavailable
from biscuit_bridge.runner import Runner

STATUS = {
    "uptime_seconds": 90,
    "sources": 2,
    "accepted_since_start": 7,
    "replayed_since_start": 1,
    "archive_bytes": 900,
    "index_bytes": 100,
    "max_archive_bytes": 4096,
    "uploads": 41,
    "observations": 123456,
    "integrity_warnings": 0,
    "retention_days": 14,
    "quarantine_days": 30,
    "quarantined": 3,
    "open_findings": 4,
    "open_findings_high": 1,
}
STATE = {
    "uploads": 41,
    "observations": 123456,
    "nodes": 2,
    "archive_bytes": 900,
    # With the index: 1,000 of 4,096.
    "archive_used_percent": 24.4,
    "quarantined": 3,
    "integrity_warnings": 0,
    "accepted_since_start": 7,
    "open_findings": 4,
    "open_findings_high": 1,
    # The receiver has not run retention yet, so nothing is claimed either way.
    "retention_problem": None,
}
REQUIRED = (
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


# -- the published state ------------------------------------------------------


def test_the_state_is_the_named_numbers_and_nothing_else():
    assert state_from_status(STATUS) == STATE


def test_the_state_has_exactly_one_value_per_sensor():
    # A sensor without a value would sit at "unknown" for ever; a value
    # without a sensor would be published for nobody to have reviewed.
    assert set(STATE) == {spec.key for spec in SENSORS} | {PROBLEM_KEY}
    assert len(SENSORS) == len({spec.key for spec in SENSORS})


def test_a_field_the_receiver_adds_later_is_not_passed_on():
    answer = {**STATUS, "last_source_name": "North gate", "state_dir": "/data/receiver"}
    assert state_from_status(answer) == STATE


@pytest.mark.parametrize("field", REQUIRED)
def test_a_status_missing_a_needed_number_gives_no_state_at_all(field):
    answer = {key: value for key, value in STATUS.items() if key != field}
    assert state_from_status(answer) is None


def test_the_test_list_of_needed_numbers_is_the_modules_own():
    assert set(REQUIRED) == set(receiver_entities._REQUIRED)


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_that_is_not_positive_gives_no_state(limit):
    assert state_from_status({**STATUS, "max_archive_bytes": limit}) is None


@pytest.mark.parametrize(
    ("archive", "index", "limit", "percent"),
    [
        (0, 0, 4096, 0.0),
        (1, 0, 3, 33.3),
        (1, 1, 3, 66.7),
        (0, 1, 3, 33.3),
        (96, 4000, 4096, 100.0),
        # Retention runs hourly, so the archive can sit above its limit for a
        # while. The share is of the limit and stops at all of it.
        (5000, 9000, 4096, 100.0),
    ],
)
def test_the_share_used_is_one_decimal_and_never_more_than_all(archive, index, limit, percent):
    sizes = {"archive_bytes": archive, "index_bytes": index, "max_archive_bytes": limit}
    state = state_from_status({**STATUS, **sizes})
    assert state is not None
    assert state["archive_used_percent"] == percent
    # The size itself is reported as it is, over the limit or not.
    assert state["archive_bytes"] == archive


@pytest.mark.parametrize(
    ("reported", "problem"),
    [({}, None), ({"retention_incomplete": 0}, 0), ({"retention_incomplete": 1}, 1)],
)
def test_a_retention_run_that_did_not_finish_is_a_problem_and_no_run_is_unknown(reported, problem):
    state = state_from_status({**STATUS, **reported})
    assert state is not None
    assert state[PROBLEM_KEY] == problem
    # 1, 0 or null on the wire: what the entity's payloads are matched against.
    assert json.dumps(state[PROBLEM_KEY]) == {None: "null", 0: "0", 1: "1"}[problem]


# -- topics and discovery -----------------------------------------------------


def test_both_topics_are_inside_the_nodes_own_subtree():
    assert status_topic("biscuit/node-01") == "biscuit/node-01/receiver/status"
    assert state_topic("biscuit/node-01") == "biscuit/node-01/receiver/state"


def _discovery() -> dict[str, dict]:
    return discovery(
        discovery_prefix="homeassistant",
        base="biscuit/node-01",
        node_slug="node-01",
        node_name="Attic node",
        bridge_status_topic="biscuit/node-01/status",
    )


def test_every_discovery_topic_is_under_the_nodes_own_discovery_prefix():
    topics = config_topics("homeassistant", "node-01")
    assert topics[:2] == [
        "homeassistant/binary_sensor/biscuit_node-01/receiver_running/config",
        "homeassistant/binary_sensor/biscuit_node-01/receiver_retention_problem/config",
    ]
    assert topics[2:] == [
        f"homeassistant/sensor/biscuit_node-01/receiver_{spec.key}/config" for spec in SENSORS
    ]
    # The broker's per-node rule is "homeassistant/+/biscuit_<node>/#".
    assert all(topic.split("/")[2] == "biscuit_node-01" for topic in topics)
    assert len(set(topics)) == len(topics) == len(SENSORS) + 2


def test_discovery_covers_exactly_the_topics_that_would_be_cleared():
    assert list(_discovery()) == config_topics("homeassistant", "node-01")


def test_the_receiver_is_a_device_of_its_own_behind_the_bridge():
    for config in _discovery().values():
        assert config["device"] == {
            "identifiers": ["biscuit_node-01_receiver"],
            "name": "Attic node upload receiver",
            "manufacturer": "The Cookie Jar",
            "model": "Wardrive upload receiver",
            "sw_version": __version__,
            "via_device": "biscuit_node-01",
        }


def test_unique_ids_are_distinct_and_carry_the_node():
    ids = [config["unique_id"] for config in _discovery().values()]
    assert len(set(ids)) == len(ids)
    assert all(unique_id.startswith("biscuit_node-01_receiver_") for unique_id in ids)


def test_the_running_sensor_follows_the_poll_and_needs_only_the_bridge():
    config = _discovery()["homeassistant/binary_sensor/biscuit_node-01/receiver_running/config"]
    assert config == {
        "unique_id": "biscuit_node-01_receiver_running",
        "state_topic": "biscuit/node-01/receiver/status",
        "payload_on": ONLINE,
        "payload_off": OFFLINE,
        "device_class": "running",
        "availability_topic": "biscuit/node-01/status",
        "device": config["device"],
    }
    # No name: Home Assistant supplies the device-class name, translated.
    assert "name" not in config


def test_the_retention_problem_sensor_reads_the_state_and_needs_both_up():
    topic = "homeassistant/binary_sensor/biscuit_node-01/receiver_retention_problem/config"
    config = _discovery()[topic]
    assert config == {
        "name": "Retention problem",
        "unique_id": "biscuit_node-01_receiver_retention_problem",
        "state_topic": "biscuit/node-01/receiver/state",
        "value_template": "{{ value_json.retention_problem }}",
        "payload_on": "1",
        "payload_off": "0",
        "device_class": "problem",
        "entity_category": "diagnostic",
        "availability": [
            {"topic": "biscuit/node-01/status"},
            {"topic": "biscuit/node-01/receiver/status"},
        ],
        "availability_mode": "all",
        "device": config["device"],
    }


def test_a_number_is_shown_only_while_bridge_and_receiver_are_both_up():
    configs = _discovery()
    for spec in SENSORS:
        config = configs[f"homeassistant/sensor/biscuit_node-01/receiver_{spec.key}/config"]
        assert config["availability"] == [
            {"topic": "biscuit/node-01/status"},
            {"topic": "biscuit/node-01/receiver/status"},
        ]
        assert config["availability_mode"] == "all"
        assert config["state_topic"] == "biscuit/node-01/receiver/state"
        assert config["value_template"] == "{{ value_json." + spec.key + " }}"
        assert config["name"] == spec.name
        assert config["state_class"] == spec.state_class
        assert config.get("device_class") == spec.device_class
        assert config.get("unit_of_measurement") == spec.unit
        assert config.get("entity_category") == ("diagnostic" if spec.diagnostic else None)


def test_the_sensor_list_says_what_each_number_is():
    by_key = {spec.key: spec for spec in SENSORS}
    assert (by_key["archive_bytes"].device_class, by_key["archive_bytes"].unit) == (
        "data_size",
        "B",
    )
    assert by_key["archive_used_percent"].unit == "%"
    # Starts from zero with the receiver: a drop is a restart, not a loss.
    assert by_key["accepted_since_start"].state_class == "total_increasing"
    assert {key for key, spec in by_key.items() if spec.diagnostic} == {
        "quarantined",
        "integrity_warnings",
        "accepted_since_start",
    }
    assert {spec.state_class for key, spec in by_key.items() if key != "accepted_since_start"} == {
        "measurement"
    }


# -- the monitor --------------------------------------------------------------


class Source:
    """A scripted receiver: each poll takes the next answer, the last one repeats."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.polls = 0

    async def status(self) -> dict[str, int]:
        self.polls += 1
        answer = self.answers[0] if len(self.answers) == 1 else self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return dict(answer)


class Recorder:
    def __init__(self) -> None:
        self.published: list[tuple[str, object]] = []

    def publish_receiver_available(self, available: bool) -> None:
        self.published.append(("available", available))

    def publish_receiver_state(self, state) -> None:
        self.published.append(("state", dict(state)))


def _poll(monitor: ReceiverMonitor, times: int = 1) -> None:
    async def polls():
        for _ in range(times):
            await monitor.poll_once()

    asyncio.run(polls())


def test_the_first_answer_is_published_as_available_then_the_numbers(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS), recorder)
    assert monitor.available is None
    _poll(monitor)
    assert recorder.published == [("available", True), ("state", STATE)]
    assert monitor.available is True
    assert "the upload receiver is answering" in caplog.text


def test_nothing_is_published_while_nothing_changes(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS), recorder)
    _poll(monitor, 4)
    assert recorder.published == [("available", True), ("state", STATE)]
    assert caplog.text.count("the upload receiver is answering") == 1


def test_a_change_publishes_the_numbers_alone():
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS, {**STATUS, "uploads": 42}), recorder)
    _poll(monitor, 2)
    assert recorder.published[2:] == [("state", {**STATE, "uploads": 42})]


def test_a_change_only_in_a_number_that_is_not_published_publishes_nothing():
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS, {**STATUS, "uptime_seconds": 150}), recorder)
    _poll(monitor, 2)
    assert len(recorder.published) == 2


def test_a_receiver_that_stops_answering_is_published_offline_and_warned_of_once(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS, ReceiverUnavailable()), recorder)
    _poll(monitor, 10)
    assert recorder.published[2:] == [("available", False)]
    assert monitor.available is False
    # Said once, not once a poll for as long as it lasts.
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        "the upload receiver's status is not available (receiver_unavailable)"
    ]


def test_one_poll_that_is_not_answered_in_time_is_no_outage(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    late = ReceiverUnavailable(cause="TimeoutError")
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS, late, STATUS, late, STATUS, late, late), recorder)
    _poll(monitor, 6)
    assert recorder.published == [("available", True), ("state", STATE)]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    _poll(monitor)
    assert recorder.published[2:] == [("available", False)]
    assert "is not available (receiver_unavailable: TimeoutError)" in caplog.text


def test_one_late_answer_does_not_take_back_what_is_wrong_with_the_data(caplog):
    late = ReceiverUnavailable(cause="TimeoutError")
    newer = {**STATUS, **_newer("index")}
    monitor = ReceiverMonitor(Source(newer, late, newer, late, late), Recorder())
    for expected in (1, 1, 1, 1, 0):
        _poll(monitor)
        assert len(monitor.findings) == expected
    assert caplog.text.count("set-up needed") == 1


@pytest.mark.parametrize("cause", ["FileNotFoundError", "ConnectionRefusedError", ""])
def test_a_receiver_that_is_not_there_is_offline_at_once(cause):
    recorder = Recorder()
    _poll(ReceiverMonitor(Source(STATUS, ReceiverUnavailable(cause=cause)), recorder), 2)
    assert recorder.published[2:] == [("available", False)]


def test_a_receiver_that_was_never_there_is_not_waited_for():
    recorder = Recorder()
    _poll(ReceiverMonitor(Source(ReceiverUnavailable(cause="TimeoutError")), recorder))
    assert recorder.published == [("available", False)]


def test_the_log_names_the_local_cause_of_an_outage(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    down = ReceiverUnavailable(cause="ConnectionRefusedError")
    monitor = ReceiverMonitor(Source(STATUS, down), Recorder())
    _poll(monitor, 2)
    assert "is not available (receiver_unavailable: ConnectionRefusedError)" in caplog.text
    assert "receiver.sh" not in caplog.text


def test_a_new_reason_while_offline_is_logged_but_not_published_again(caplog):
    caplog.set_level(logging.WARNING, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    source = Source(
        STATUS,
        ReceiverUnavailable(cause="FileNotFoundError"),
        ReceiverUnavailable(cause="FileNotFoundError"),
        ReceiverUnavailable(cause="TimeoutError"),
        ReceiverError(502, "receiver_error"),
    )
    monitor = ReceiverMonitor(source, recorder)
    _poll(monitor, 7)
    assert recorder.published[2:] == [("available", False)]
    assert [r.getMessage().split("(")[1].split(";")[0] for r in caplog.records] == [
        "receiver_unavailable: FileNotFoundError)",
        "receiver_unavailable: TimeoutError)",
        "receiver_error)",
    ]


def test_a_receiver_not_up_yet_at_start_is_not_a_warning(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    answers = [ReceiverUnavailable(cause="FileNotFoundError")] * (STARTUP_GRACE_POLLS - 1)
    monitor = ReceiverMonitor(Source(*answers, STATUS), recorder)
    _poll(monitor, STARTUP_GRACE_POLLS)
    # Home Assistant is told straight away; the log is not alarmed.
    assert recorder.published == [("available", False), ("available", True), ("state", STATE)]
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (
            logging.INFO,
            "the upload receiver is not answering yet (receiver_unavailable: FileNotFoundError)",
        ),
        (logging.INFO, "the upload receiver is answering; publishing its status to MQTT"),
    ]


def test_a_receiver_that_never_comes_up_is_warned_of_after_the_grace_and_once(caplog):
    caplog.set_level(logging.WARNING, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(ReceiverUnavailable(cause="FileNotFoundError")), recorder)
    _poll(monitor, STARTUP_GRACE_POLLS - 1)
    assert caplog.records == []
    _poll(monitor, 1)
    assert len(caplog.records) == 1
    assert "is not available (receiver_unavailable: FileNotFoundError)" in caplog.text
    # No status socket means no receiver process: the log says where to look.
    assert "the receiver.sh lines earlier in this log say why" in caplog.text
    _poll(monitor, STARTUP_GRACE_POLLS * 3)
    assert len(caplog.records) == 1
    assert recorder.published == [("available", False)]


def test_the_grace_is_for_the_start_only(caplog):
    caplog.set_level(logging.WARNING, logger="biscuit_bridge.receiver_entities")
    answers = [ReceiverUnavailable(), STATUS, ReceiverUnavailable()]
    monitor = ReceiverMonitor(Source(*answers), Recorder())
    _poll(monitor, 2)
    assert caplog.records == []
    # It has answered since: the next outage is a warning at once.
    _poll(monitor, 1)
    assert len(caplog.records) == 1


def test_an_outage_takes_the_numbers_away_and_recovery_states_them_again():
    recorder = Recorder()
    # The numbers are the same before and after: they must still be published
    # again, because a broker restart in between may have dropped them.
    monitor = ReceiverMonitor(Source(STATUS, ReceiverUnavailable(), STATUS, STATUS), recorder)
    _poll(monitor, 4)
    assert recorder.published == [
        ("available", True),
        ("state", STATE),
        ("available", False),
        ("available", True),
        ("state", STATE),
    ]


def test_an_incomplete_answer_is_offline_not_a_partial_state(caplog):
    caplog.set_level(logging.WARNING, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    partial = {key: value for key, value in STATUS.items() if key != "quarantined"}
    monitor = ReceiverMonitor(Source(STATUS, partial), recorder)
    _poll(monitor, 2)
    assert recorder.published[2:] == [("available", False)]
    assert "receiver_bad_response" in caplog.text


def _newer(part: str) -> dict[str, int]:
    return {f"{part}_version": 99, f"{part}_version_known": 9}


# A receiver without its index has no totals to give.
WITHOUT_AN_INDEX = {
    **{k: v for k, v in STATUS.items() if k not in ("uploads", "observations", "quarantined")},
    **_newer("index"),
}


@pytest.mark.parametrize("part", STORED_PARTS)
def test_data_of_a_newer_release_is_a_finding_for_each_part(part):
    (finding,) = newer_data_findings({**STATUS, **_newer(part)})
    assert finding.code == NEWER_DATA == "STO-05"
    assert "version 99" in finding.problem and "knows 9" in finding.problem
    assert "is left as it is" in finding.problem
    # Whether an upload can be stored is the first thing to know about it.
    assert ("every upload is refused" in finding.problem) is (part in ("index", "nodes"))
    assert finding.fix.startswith("Update the app") and "backup" in finding.fix
    assert "also removes every upload received since" in finding.fix
    # The page then adds no "restart the app", which would change nothing.
    assert finding.rechecked is True


def test_every_part_has_its_own_finding_and_the_uploads_come_first():
    status = {**STATUS, **_newer("lookups"), **_newer("index")}
    first, second = newer_data_findings(status)
    assert "index" in first.problem and "lookup" in second.problem
    assert newer_data_findings(STATUS) == ()


def test_a_receiver_without_its_index_is_offline_and_the_page_says_why(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    source = Source(STATUS, WITHOUT_AN_INDEX, WITHOUT_AN_INDEX, STATUS)
    publisher = StubPublisher()
    publisher.findings = ()
    runner = Runner(BridgeConfig(), publisher, receiver_status=source)
    assert runner._receiver is not None
    runner._receiver._publisher = recorder
    _poll(runner._receiver)
    assert runner.state_snapshot()["setup"] == []
    _poll(runner._receiver, 2)
    assert recorder.published[2:] == [("available", False)]
    assert caplog.text.count("is not available (data_from_newer_release)") == 1
    (finding,) = runner.state_snapshot()["setup"]
    assert finding["code"] == NEWER_DATA
    _poll(runner._receiver)
    assert recorder.published[3:] == [("available", True), ("state", STATE)]
    assert runner.state_snapshot()["setup"] == []


@pytest.mark.parametrize("part", [part for part in STORED_PARTS if part != "index"])
def test_a_receiver_with_its_index_is_there_and_the_page_says_what_is_wrong(part, caplog):
    source = Source({**STATUS, **_newer(part)})
    publisher = StubPublisher()
    publisher.findings = ()
    runner = Runner(BridgeConfig(), publisher, receiver_status=source)
    assert runner._receiver is not None
    runner._receiver._publisher = Recorder()
    _poll(runner._receiver, 3)
    assert runner._receiver.available is True
    assert [finding["code"] for finding in runner.state_snapshot()["setup"]] == [NEWER_DATA]
    # The README sends people to the log for these too: once for each, not at every poll.
    assert caplog.text.count(f"set-up needed [{NEWER_DATA}]") == 1


@pytest.mark.parametrize(
    ("field", "reason", "code"),
    [
        ("index_version", "data_from_newer_release", NEWER_DATA),
        ("index_damaged", "index_damaged", "STO-06"),
        ("disk_full", "not_enough_disk_space", "STO-04"),
        # That is what an administrator asked for, so there is nothing to do.
        ("index_being_rebuilt", "index_being_rebuilt", None),
    ],
)
def test_one_that_answers_from_the_start_is_not_awaited(field, reason, code, caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    answer = {k: v for k, v in WITHOUT_AN_INDEX.items() if not k.startswith("index_")}
    answer |= _newer("index") if field == "index_version" else {field: 1}
    monitor = ReceiverMonitor(Source(answer), Recorder())
    _poll(monitor, STARTUP_GRACE_POLLS * 2)
    assert monitor.available is False
    assert "not answering yet" not in caplog.text
    assert caplog.text.count(f"is not available ({reason})") == 1
    assert [finding.code for finding in monitor.findings] == ([code] if code else [])


STORAGE = {"min_free_bytes": 2 * 1024**3, "max_archive_bytes": 8 * 1024**3}


@pytest.mark.parametrize(
    ("answer", "code", "says", "fix"),
    [
        ({"disk_full": 1}, "STO-04", "It leaves 2 GiB free", "backups"),
        ({"disk_full": 1, "min_free_bytes": 0}, "STO-04", "would not fit any more", "backups"),
        ({"quota_reached": 1}, "STO-04", "all of the 8 GiB", "receiver_retention_days"),
        ({"index_damaged": 1}, "STO-06", "every upload is refused", "Make the index anew"),
    ],
)
def test_what_stops_uploads_is_a_finding_with_the_way_out(answer, code, says, fix):
    (finding,) = storage_findings({**STATUS, **STORAGE, **answer})
    assert finding.code == code
    assert says in finding.problem and "refuse" in finding.problem
    assert fix in finding.fix
    assert finding.rechecked is True
    for figures in ({"free_bytes": 5, "archive_bytes": 7}, {"free_bytes": 6, "index_bytes": 8}):
        # Said in the log once, not each time that a figure changes.
        assert storage_findings({**STATUS, **STORAGE, **answer, **figures}) == (finding,)


def test_a_receiver_that_takes_uploads_or_is_busy_needs_nothing():
    nothing = dict.fromkeys(("disk_full", "quota_reached", "index_damaged"), 0)
    assert storage_findings({**STATUS, **STORAGE, **nothing, "backup_running": 1}) == ()
    assert storage_findings(STATUS) == ()


def test_a_receiver_that_has_no_room_still_gives_its_numbers():
    recorder = Recorder()
    monitor = ReceiverMonitor(Source({**STATUS, **STORAGE, "disk_full": 1}), recorder)
    _poll(monitor)
    assert monitor.available is True
    assert [finding.code for finding in monitor.findings] == ["STO-04"]


def test_a_finding_stands_while_the_receiver_is_asked_again():
    """An upload that is being indexed can keep the answer waiting for seconds."""
    seen = []

    class Slow(Source):
        async def status(self):
            seen.append([finding.code for finding in monitor.findings])
            return await super().status()

    monitor = ReceiverMonitor(Slow({**STATUS, **_newer("lookups")}), Recorder())
    _poll(monitor, 2)
    assert seen == [[], [NEWER_DATA]]


def test_what_the_receiver_said_does_not_outlive_its_answers():
    monitor = ReceiverMonitor(Source(WITHOUT_AN_INDEX, ReceiverUnavailable()), Recorder())
    _poll(monitor)
    assert monitor.findings
    _poll(monitor)
    assert monitor.findings == ()


def test_a_defect_while_reading_is_logged_and_the_polling_goes_on(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    recorder = Recorder()
    defect = RuntimeError("boom")
    monitor = ReceiverMonitor(Source(STATUS, defect, defect, defect, STATUS), recorder)
    _poll(monitor, 5)
    assert recorder.published == [
        ("available", True),
        ("state", STATE),
        ("available", False),
        ("available", True),
        ("state", STATE),
    ]
    # One traceback for the defect, not one a poll.
    tracebacks = [r for r in caplog.records if r.exc_info]
    assert len(tracebacks) == 1
    assert tracebacks[0].getMessage() == "could not read the upload receiver's status"
    assert caplog.text.count("is not available (internal_error)") == 1


def test_a_defect_that_follows_another_outage_still_gets_its_traceback(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    monitor = ReceiverMonitor(
        Source(STATUS, ReceiverUnavailable(), RuntimeError("boom")), Recorder()
    )
    _poll(monitor, 4)
    assert len([r for r in caplog.records if r.exc_info]) == 1


def test_cancellation_is_not_swallowed_as_a_failure():
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(asyncio.CancelledError()), recorder)
    with pytest.raises(asyncio.CancelledError):
        _poll(monitor)
    assert recorder.published == []
    assert monitor.available is None


def test_restating_before_the_first_answer_says_offline_not_an_earlier_runs_numbers():
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS), recorder)
    monitor.restate()
    # What the broker retained from the last run is not known to be current.
    assert recorder.published == [("available", False)]
    assert monitor.available is None
    _poll(monitor)
    assert recorder.published[1:] == [("available", True), ("state", STATE)]


def test_restating_repeats_availability_and_numbers_for_a_broker_that_forgot():
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS), recorder)
    _poll(monitor)
    monitor.restate()
    assert recorder.published[2:] == [("available", True), ("state", STATE)]


def test_restating_while_offline_repeats_offline_and_no_numbers():
    recorder = Recorder()
    monitor = ReceiverMonitor(Source(STATUS, ReceiverUnavailable()), recorder)
    _poll(monitor, 2)
    monitor.restate()
    assert recorder.published[3:] == [("available", False)]


def test_the_loop_polls_at_its_interval_until_cancelled():
    recorder = Recorder()
    source = Source(STATUS)
    monitor = ReceiverMonitor(source, recorder, interval=0.01)

    async def scenario():
        task = asyncio.create_task(monitor.run())
        while source.polls < 3:
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(scenario(), 5))
    assert source.polls >= 3
    assert recorder.published == [("available", True), ("state", STATE)]


def _polls_in_time(source: Source, **intervals: float) -> None:
    monitor = ReceiverMonitor(source, Recorder(), **intervals)

    async def scenario():
        task = asyncio.create_task(monitor.run())
        while source.polls < 3:
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_a_receiver_that_is_down_is_asked_again_sooner():
    # The long interval would time this test out: the short one is in use.
    _polls_in_time(Source(ReceiverUnavailable()), interval=30, retry_interval=0.01)


def test_a_receiver_that_did_not_answer_in_time_is_asked_again_sooner():
    late = ReceiverUnavailable(cause="TimeoutError")
    monitor = ReceiverMonitor(Source(STATUS, late, STATUS), Recorder(), interval=30)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 3:
            raise asyncio.CancelledError

    with pytest.MonkeyPatch.context() as patch, pytest.raises(asyncio.CancelledError):
        patch.setattr("biscuit_bridge.receiver_entities.asyncio.sleep", sleep)
        asyncio.run(monitor.run())
    assert slept == [30, RETRY_SECONDS, 30]


def test_a_receiver_that_is_up_is_asked_at_the_ordinary_interval():
    _polls_in_time(Source(STATUS), interval=0.01, retry_interval=30)


def test_the_default_intervals():
    monitor = ReceiverMonitor(Source(STATUS), Recorder())
    assert (monitor._interval, monitor._retry_interval) == (POLL_SECONDS, RETRY_SECONDS)
    assert (POLL_SECONDS, RETRY_SECONDS) == (60.0, 10.0)
    # The grace is about a minute of retries.
    assert STARTUP_GRACE_POLLS * RETRY_SECONDS == 60.0


# -- the publisher ------------------------------------------------------------


def _publisher(receiver: bool) -> tuple[MqttPublisher, list[tuple[str, str, int, bool]]]:
    cfg = BridgeConfig()
    cfg.mqtt.tls = False
    cfg.receiver.admin_socket = "/run/wardrive-receiver/admin.sock" if receiver else None
    publisher = MqttPublisher(cfg)
    sent: list[tuple[str, str, int, bool]] = []

    def record(topic: str, payload: str, qos: int = 0, retain: bool = False) -> bool:
        sent.append((topic, payload, qos, retain))
        return True

    publisher._publish = record  # type: ignore[method-assign]
    return publisher, sent


def test_availability_and_numbers_are_retained_at_qos_1():
    publisher, sent = _publisher(receiver=True)
    publisher.publish_receiver_available(True)
    publisher.publish_receiver_available(False)
    publisher.publish_receiver_state(STATE)
    assert sent[0] == ("biscuit/node-01/receiver/status", "online", 1, True)
    assert sent[1] == ("biscuit/node-01/receiver/status", "offline", 1, True)
    topic, payload, qos, retain = sent[2]
    assert (topic, qos, retain) == ("biscuit/node-01/receiver/state", 1, True)
    assert json.loads(payload) == STATE


def test_with_a_receiver_its_entities_are_announced_with_the_bridges_own():
    publisher, sent = _publisher(receiver=True)
    publisher._publish_discovery()
    expected = discovery(
        discovery_prefix="homeassistant",
        base="biscuit/node-01",
        node_slug="node-01",
        node_name=publisher.cfg.node.name,
        bridge_status_topic=publisher.status_topic,
    )
    announced = {
        topic: (json.loads(payload), qos, retain)
        for topic, payload, qos, retain in sent
        if "/receiver_" in topic
    }
    # Each says which program announced it, in which version, and which id it asks for.
    origin = {
        "name": "The Cookie Jar",
        "sw_version": __version__,
        "support_url": "https://github.com/infamousrusty/the-cookie-jar",
    }
    for config, _qos, _retain in announced.values():
        assert config.pop("default_entity_id").endswith(config["unique_id"].replace("-", "_"))
    assert announced == {
        topic: ({**config, "origin": origin}, 1, True) for topic, config in expected.items()
    }
    assert all(
        json.loads(payload)["origin"] == origin
        and json.loads(payload)["device"]["sw_version"] == __version__
        for topic, payload, _, _ in sent
        if payload
    )
    # The bridge's own seven are still there, and nothing of the receiver's is cleared.
    assert len([payload for _, payload, _, _ in sent if payload]) == 7 + len(expected)
    assert not [topic for topic, payload, _, _ in sent if not payload and "/receiver" in topic]


def test_without_a_receiver_its_entities_and_topics_are_withdrawn():
    publisher, sent = _publisher(receiver=False)
    publisher._publish_discovery()
    cleared = [
        (topic, qos, retain)
        for topic, payload, qos, retain in sent
        if payload == "" and "/receiver" in topic
    ]
    assert cleared == [
        (topic, 1, True)
        for topic in (
            *config_topics("homeassistant", "node-01"),
            event_config_topic("homeassistant", "node-01"),
            "biscuit/node-01/receiver/state",
            "biscuit/node-01/receiver/status",
        )
    ]
    # The bridge's seven are announced.
    assert len([payload for _, payload, _, _ in sent if payload]) == 7


# -- the runner ---------------------------------------------------------------


class StubPublisher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name):
        def call(*_args, **_kwargs):
            self.calls.append(name)

        return call


def test_a_runner_without_a_receiver_publishes_nothing_about_one():
    publisher = StubPublisher()
    runner = Runner(BridgeConfig(), publisher)
    assert runner._receiver is None
    runner._publish_state()
    assert not [call for call in publisher.calls if "receiver" in call]


def test_a_broker_reconnect_restates_the_receiver_with_the_rest():
    publisher = StubPublisher()
    runner = Runner(BridgeConfig(), publisher, receiver_status=Source(STATUS))
    assert runner._receiver is not None
    _poll(runner._receiver)
    publisher.calls.clear()
    runner._publish_state()
    assert publisher.calls[-2:] == ["publish_receiver_available", "publish_receiver_state"]
    assert "publish_scan_state" in publisher.calls


# -- first-seen device events (opt-in) ------------------------------------------

KEY = "ab" * 10  # 20 hex digits, as the receiver makes
RAW_EVENT = {
    "action": "device_detected",
    "device_key": KEY,
    "technology": "WIFI",
    "radio_type": "WIFI",
    "detection_category": "WIFI_ACCESS_POINT",
    "vendor_name": "Example Vendor",
    "timestamp": "2026-10-12T00:01:00",
    "rssi": -58.0,
    "source_name": None,
}
EVENT = {
    "event_type": "device_detected",
    "device_key": KEY,
    "technology": "WIFI",
    "radio_type": "WIFI",
    "detection_category": "WIFI_ACCESS_POINT",
    "vendor_name": "Example Vendor",
    "rssi": -58,
    "observed_at": "2026-10-12T00:01:00",
}
ON = {**STATUS, "first_seen_events": 1}
OFF = {**STATUS, "first_seen_events": 0}


def _take(*events, omitted: int = 0, pending: int = 0) -> dict:
    return {"events": list(events), "omitted": omitted, "pending": pending}


def test_an_event_is_rebuilt_from_known_fields_only():
    taken = project_first_seen(
        _take({**RAW_EVENT, "mac": "AA:BB:CC:DD:EE:FF", "ssid": "home", "latitude": 54.5})
    )
    assert taken == {"events": [EVENT], "omitted": 0, "pending": 0}


@pytest.mark.parametrize(
    "change",
    [
        {"device_key": "AA:BB:CC:DD:EE:FF"},
        {"device_key": KEY.upper()},
        {"device_key": KEY + "0"},
        {"device_key": None},
        {"technology": ""},
        {"technology": "WIFI\nX"},
        {"technology": 5},
    ],
)
def test_an_event_without_a_usable_key_or_technology_is_dropped_and_counted(change):
    taken = project_first_seen(_take({**RAW_EVENT, **change}, RAW_EVENT, omitted=2))
    assert taken["events"] == [EVENT]
    assert taken["omitted"] == 3


@pytest.mark.parametrize(
    ("field", "value", "out", "expected"),
    [
        ("vendor_name", "x" * 121, "vendor_name", None),
        ("vendor_name", "bell\x07", "vendor_name", None),
        ("vendor_name", "", "vendor_name", None),
        ("vendor_name", 7, "vendor_name", None),
        ("timestamp", "yesterday", "observed_at", None),
        ("timestamp", "2026-10-12T00:01:00" + " " * 30, "observed_at", None),
        ("timestamp", 1700000000, "observed_at", None),
        ("rssi", True, "rssi", None),
        ("rssi", float("nan"), "rssi", None),
        ("rssi", float("inf"), "rssi", None),
        ("rssi", -201, "rssi", None),
        ("rssi", 51, "rssi", None),
        ("rssi", "-58", "rssi", None),
        ("rssi", -57.6, "rssi", -58),
        ("rssi", -40, "rssi", -40),
        ("radio_type", "<script>", "radio_type", None),
        ("detection_category", "Test Network", "detection_category", "Test Network"),
        ("detection_category", "x" * 41, "detection_category", None),
    ],
)
def test_an_optional_value_of_the_wrong_kind_becomes_null(field, value, out, expected):
    (event,) = project_first_seen(_take({**RAW_EVENT, field: value}))["events"]
    assert event[out] == expected
    assert {k: v for k, v in event.items() if k != out} == {
        k: v for k, v in EVENT.items() if k != out
    }


def test_more_events_than_one_take_holds_are_cut_and_counted():
    taken = project_first_seen(_take(*[RAW_EVENT] * (TAKE_LIMIT + 3)))
    assert len(taken["events"]) == TAKE_LIMIT
    assert taken["omitted"] == 3


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"events": {}, "omitted": 0, "pending": 0},
        {"events": [], "omitted": -1, "pending": 0},
        {"events": [], "omitted": True, "pending": 0},
        {"events": [], "omitted": 0},
        {"events": [], "pending": 0},
    ],
)
def test_a_malformed_take_is_a_bad_response(raw):
    with pytest.raises(ReceiverUnavailable) as caught:
        project_first_seen(raw)
    assert caught.value.code == "receiver_bad_response"


def test_the_event_entity_is_an_mqtt_event_with_both_availabilities():
    config = event_discovery(
        base="biscuit/node-01",
        node_slug="node-01",
        node_name="Node",
        bridge_status_topic="biscuit/node-01/status",
    )
    assert config["state_topic"] == event_topic("biscuit/node-01")
    assert config["event_types"] == ["device_detected", "devices_omitted"]
    assert config["availability"] == [
        {"topic": "biscuit/node-01/status"},
        {"topic": "biscuit/node-01/receiver/status"},
    ]
    assert config["availability_mode"] == "all"
    assert config["device"]["identifiers"] == ["biscuit_node-01_receiver"]
    assert event_config_topic("homeassistant", "node-01") == (
        "homeassistant/event/biscuit_node-01/receiver_first_seen/config"
    )


class EventSource(Source):
    """A scripted receiver that also hands over first-seen events."""

    def __init__(self, status, *takes) -> None:
        super().__init__(status)
        self.takes = list(takes)
        self.taken = 0

    async def take_first_seen(self) -> dict:
        self.taken += 1
        answer = self.takes.pop(0) if self.takes else _take()
        if isinstance(answer, BaseException):
            raise answer
        return answer


class EventRecorder(Recorder):
    def __init__(self, *, connected: bool = True, delivers: bool = True) -> None:
        super().__init__()
        self.is_connected = connected
        self.delivers = delivers

    def publish_receiver_events_entity(self, enabled: bool) -> None:
        self.published.append(("events_entity", enabled))

    def publish_receiver_event(self, event) -> bool:
        self.published.append(("event", dict(event)))
        return self.delivers


def _events(recorder: Recorder) -> list:
    return [value for kind, value in recorder.published if kind == "event"]


def test_switched_on_the_entity_is_offered_once_and_events_are_published(caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.receiver_entities")
    recorder = EventRecorder()
    source = EventSource(ON, _take(RAW_EVENT, omitted=4))
    _poll(ReceiverMonitor(source, recorder), 3)
    assert [p for p in recorder.published if p[0] == "events_entity"] == [("events_entity", True)]
    assert _events(recorder) == [EVENT, {"event_type": "devices_omitted", "count": 4}]
    assert source.taken == 3  # asked every poll
    assert "first-seen device events are on" in caplog.text


def test_a_backlog_is_taken_while_more_wait_but_not_forever():
    recorder = EventRecorder()
    takes = [_take(RAW_EVENT, pending=1)] * (MAX_TAKES_PER_POLL + 5)
    source = EventSource(ON, *takes)
    _poll(ReceiverMonitor(source, recorder))
    assert source.taken == MAX_TAKES_PER_POLL
    assert len(_events(recorder)) == MAX_TAKES_PER_POLL


def test_nothing_is_taken_while_the_broker_is_away():
    recorder = EventRecorder(connected=False)
    source = EventSource(ON, _take(RAW_EVENT))
    _poll(ReceiverMonitor(source, recorder))
    assert source.taken == 0
    assert _events(recorder) == []


def test_switched_off_the_entity_is_withdrawn_and_nothing_is_taken():
    recorder = EventRecorder()
    source = EventSource(OFF, _take(RAW_EVENT))
    _poll(ReceiverMonitor(source, recorder), 2)
    assert [p for p in recorder.published if p[0] == "events_entity"] == [("events_entity", False)]
    assert source.taken == 0


def test_switching_off_while_running_withdraws_the_entity():
    recorder = EventRecorder()
    source = EventSource(ON)
    source.answers = [ON, OFF]
    _poll(ReceiverMonitor(source, recorder), 2)
    assert [v for k, v in recorder.published if k == "events_entity"] == [True, False]


def test_a_receiver_that_does_not_report_the_switch_leaves_the_entity_alone():
    recorder = EventRecorder()
    source = EventSource(STATUS, _take(RAW_EVENT))
    _poll(ReceiverMonitor(source, recorder))
    assert not [p for p in recorder.published if p[0] in ("events_entity", "event")]
    assert source.taken == 0


def test_a_failed_take_is_logged_and_polling_goes_on(caplog):
    recorder = EventRecorder()
    source = EventSource(
        ON, ReceiverUnavailable(cause="TimeoutError"), RuntimeError("boom"), _take(RAW_EVENT)
    )
    monitor = ReceiverMonitor(source, recorder)
    _poll(monitor, 3)
    assert monitor.available is True
    assert _events(recorder) == [EVENT]
    assert "first-seen events could not be read (receiver_unavailable)" in caplog.text
    assert "could not read the first-seen events" in caplog.text
    assert "boom" in caplog.text  # the traceback of a defect


def test_messages_the_broker_did_not_take_are_counted_in_the_log(caplog):
    recorder = EventRecorder(delivers=False)
    source = EventSource(ON, _take(RAW_EVENT, RAW_EVENT, omitted=1))
    _poll(ReceiverMonitor(source, recorder))
    assert "3 first-seen event message(s) lost" in caplog.text


def test_restating_repeats_the_event_entity_once_known():
    recorder = EventRecorder()
    monitor = ReceiverMonitor(EventSource(ON), recorder)
    monitor.restate()
    assert ("events_entity", True) not in recorder.published
    _poll(monitor)
    recorder.published.clear()
    monitor.restate()
    assert ("events_entity", True) in recorder.published


def test_the_event_entity_is_announced_and_withdrawn_retained_and_events_are_not():
    publisher, sent = _publisher(receiver=True)
    publisher.publish_receiver_events_entity(True)
    publisher.publish_receiver_events_entity(False)
    assert publisher.publish_receiver_event(EVENT) is True
    config_topic = event_config_topic("homeassistant", "node-01")
    topic, payload, qos, retain = sent[0]
    assert (topic, qos, retain) == (config_topic, 1, True)
    assert json.loads(payload)["unique_id"] == "biscuit_node-01_receiver_first_seen"
    assert sent[1] == (config_topic, "", 1, True)
    topic, payload, qos, retain = sent[2]
    assert (topic, qos, retain) == ("biscuit/node-01/receiver/first_seen", 1, False)
    assert json.loads(payload) == EVENT
