"""The senders of the receiver and its new findings, as Home Assistant is told of them."""

from __future__ import annotations

import asyncio
import json

import pytest

from biscuit_bridge import receiver_entities, receiver_senders
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.mqtt_publisher import MqttPublisher
from biscuit_bridge.receiver_entities import ReceiverMonitor
from biscuit_bridge.receiver_errors import ReceiverUnavailable
from biscuit_bridge.receiver_senders import GROUPS, OWN_SECONDS, Senders, project

VAN, SHED = "0" * 15 + "1", "0" * 15 + "2"
STATUS = {
    **{"uploads": 1, "observations": 2, "sources": 2, "archive_bytes": 3, "index_bytes": 4},
    **{"max_archive_bytes": 500, "quarantined": 0, "integrity_warnings": 0},
    **{"accepted_since_start": 1, "first_seen_events": 0, "home_assistant_details": 1},
    **{"open_findings": 3, "open_findings_high": 1},
}
EVENT = {
    **{"rule": "wifi.open-twin", "title": "An open network", "verdict": "suspicious"},
    **{"severity": "high", "impact": "high", "quality": "scan", "confidence": 0.55},
    **{"sender": "Van", "received_at": "2026-10-01T10:00:00+00:00"},
}


def _raw(source_id=VAN, name="Van", state="quiet", **more):
    return {
        **{"source_id": source_id, "name": name, "is_own": False, "state": state},
        **{"last_data": "2026-10-01T10:00:00+00:00", "open_findings": 0, "heard": {}},
        **more,
    }


def _take(*senders, events=(), omitted=0, pending=0):
    found = {"events": list(events), "omitted": omitted, "pending": pending}
    return {"senders": list(senders), "findings": found}


def _publisher(tmp_path=None, *, receiver=True):
    cfg = BridgeConfig()
    cfg.mqtt.tls = False
    cfg.receiver.admin_socket = "/run/admin.sock" if receiver else None
    publisher = MqttPublisher(cfg)
    sent = []

    def record(topic, payload, qos=0, retain=False):
        if publisher.is_connected:
            sent.append((topic, payload, qos, retain))
        return publisher.is_connected

    publisher._publish = record
    publisher._connected.set()
    return publisher, sent


def _config(source_id):
    return f"homeassistant/device/biscuit_node-01/sender_{source_id}/config"


def _state(source_id):
    return f"biscuit/node-01/receiver/senders/{source_id}/state"


EVENT_CONFIG = "homeassistant/event/biscuit_node-01/receiver_finding/config"


# -- what the receiver says --------------------------------------------------------------


def test_the_answer_is_rebuilt_and_anything_else_stays_behind():
    said = project(
        _take(
            _raw(heard={"trackers": 2, "gold": 9}, address="02:00:00:00:00:01"),
            events=[{**EVENT, "said": "02:00:00:00:00:01 in Example", "key": "k"}],
        )
    )
    (one,), (event,) = said.senders, said.events
    assert one.state == {
        **{"state": "quiet", "last_data": "2026-10-01T10:00:00+00:00", "open_findings": 0},
        **dict.fromkeys(GROUPS, 0),
        "trackers": 2,
    }
    assert event == {
        **{name: value for name, value in EVENT.items() if name != "confidence"},
        **{"event_type": "finding", "confidence_percent": 55},
    }


@pytest.mark.parametrize(
    "change",
    [
        *({"source_id": one} for one in (None, "x", "../../config", VAN + "/+")),
        *({"name": one} for one in (None, "", "a\nb", "n" * 200)),
        *({"state": "gone"}, {"heard": None}),
    ],
)
def test_a_sender_that_is_not_one_is_left_out(change):
    assert [one.id for one in project(_take({**_raw(), **change}, _raw(SHED))).senders] == [SHED]
    assert project(_take("Van")).senders == ()


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"last_data": "yesterday"}, "last_data"),
        ({"last_data": "2026-10-01T10:00:00"}, "last_data"),
        ({"open_findings": -1}, "open_findings"),
        ({"open_findings": True}, "open_findings"),
    ],
)
def test_a_value_of_the_wrong_kind_is_not_known(change, field):
    (one,) = project(_take(_raw(**change))).senders
    assert one.state[field] is None


def test_an_event_that_is_none_is_counted():
    odd = [{**EVENT, "rule": "No rule"}, {**EVENT, "title": "\x00"}, 7]
    said = project(_take(events=[*odd, {**EVENT, "confidence": True, "severity": "02:00"}]))
    good, omitted = said.events
    assert good["confidence_percent"] is None and good["severity"] is None
    assert omitted == {"event_type": "findings_omitted", "count": 3}


@pytest.mark.parametrize("raw", [None, [], {}, {"senders": []}, {"senders": 1, "findings": {}}])
def test_an_answer_of_another_shape_is_none(raw):
    with pytest.raises(ReceiverUnavailable):
        project(raw)


# -- what Home Assistant is told ---------------------------------------------------------


def test_a_sender_is_announced_once_and_its_state_when_it_changes(tmp_path):
    publisher, sent = _publisher()
    senders = Senders(tmp_path / "announced.json", publisher)
    for _ in range(2):
        senders.show(project(_take(_raw())))
    assert [topic for topic, *_ in sent] == [EVENT_CONFIG, _config(VAN), _state(VAN)]
    assert all(qos == 1 and retain for _, _, qos, retain in sent)
    config = json.loads(sent[1][1])
    assert config["device"]["name"] == "Van"
    assert config["device"]["via_device"] == "biscuit_node-01_receiver"
    assert set(config["components"]) == {"state", "last_data", "open_findings", *GROUPS}
    assert set(json.loads(sent[2][1])) == set(config["components"])
    sent.clear()
    senders.show(project(_take(_raw(state="connected"))))
    assert [topic for topic, *_ in sent] == [_state(VAN)]
    sent.clear()
    senders.show(project(_take(_raw(name="Lorry", state="connected"))))
    assert [topic for topic, *_ in sent] == [_config(VAN), _state(VAN)]
    assert json.loads(sent[0][1])["device"]["name"] == "Lorry"


def test_a_sender_that_is_gone_is_taken_back_also_after_a_restart(tmp_path):
    publisher, sent = _publisher()
    path = tmp_path / "announced.json"
    Senders(path, publisher).show(project(_take(_raw(), _raw(SHED, "Shed"))))
    sent.clear()
    after = Senders(path, publisher)
    after.show(project(_take(_raw())))
    assert (_state(SHED), "", 1, True) in sent and (_config(SHED), "", 1, True) in sent
    assert set(json.loads(path.read_text())["senders"]) == {VAN}
    sent.clear()
    after.show_none()
    assert [one[:2] for one in sent] == [(_state(VAN), ""), (_config(VAN), ""), (EVENT_CONFIG, "")]
    sent.clear()
    after.show_none()
    assert sent == []


def test_a_device_of_the_app_itself_stays_until_it_was_not_heard_for_long(tmp_path):
    publisher, sent = _publisher()
    now = [1_000_000.0]
    path = tmp_path / "announced.json"
    Senders(path, publisher, clock=lambda: now[0]).show(project(_take(_raw(is_own=True))))
    sent.clear()
    after = Senders(path, publisher, clock=lambda: now[0])
    after.show(project(_take()))
    assert [topic for topic, *_ in sent] == [EVENT_CONFIG]
    now[0] += OWN_SECONDS
    after.show(project(_take()))
    assert (_config(VAN), "", 1, True) in sent


def test_nothing_is_forgotten_while_the_broker_is_away(tmp_path):
    publisher, sent = _publisher()
    path = tmp_path / "announced.json"
    senders = Senders(path, publisher)
    senders.show(project(_take(_raw())))
    publisher._connected.clear()
    sent.clear()
    senders.show(project(_take()))
    senders.show_none()
    assert set(json.loads(path.read_text())["senders"]) == {VAN}
    publisher._connected.set()
    senders.restate()
    senders.show(project(_take(_raw())))
    assert [topic for topic, *_ in sent] == [EVENT_CONFIG, _config(VAN), _state(VAN)]


@pytest.mark.parametrize("text", ["{", "[]", '{"senders": {"../x": 1}}', '{"senders": 3}'])
def test_a_file_that_cannot_be_read_stops_nothing(tmp_path, text):
    publisher, sent = _publisher()
    path = tmp_path / "announced.json"
    path.write_text(text)
    Senders(path, publisher).show(project(_take(_raw())))
    assert _config(VAN) in [topic for topic, *_ in sent]


def test_a_file_that_cannot_be_written_stops_nothing(tmp_path, caplog):
    publisher, sent = _publisher()
    (tmp_path / "file").write_text("")
    Senders(tmp_path / "file" / "announced.json", publisher).show(project(_take(_raw())))
    assert _state(VAN) in [topic for topic, *_ in sent]
    assert "cannot be written" in caplog.text


# -- with the poll of the receiver -------------------------------------------------------


class _Receiver:
    def __init__(self, status, *takes):
        self.said, self.takes, self.asked = dict(status), list(takes), 0

    async def status(self):
        return self.said

    async def take_first_seen(self):
        raise AssertionError("it is off")

    async def take_for_home_assistant(self):
        self.asked += 1
        answer = self.takes.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_findings_are_handed_on_until_none_waits(tmp_path):
    publisher, sent = _publisher()
    source = _Receiver(
        STATUS, _take(_raw(), events=[EVENT], pending=1), _take(_raw(), events=[EVENT], omitted=2)
    )
    senders = Senders(tmp_path / "announced.json", publisher)
    asyncio.run(ReceiverMonitor(source, publisher, senders=senders).poll_once())
    told = [one for one in sent if one[0] == receiver_senders.event_topic("biscuit/node-01")]
    assert [json.loads(one[1])["event_type"] for one in told] == [
        *("finding", "finding", "findings_omitted")
    ]
    assert all((qos, retain) == (1, False) for _, _, qos, retain in told)
    (numbers,) = [
        json.loads(one[1])
        for one in sent
        if one[0] == receiver_entities.state_topic("biscuit/node-01")
    ]
    assert (numbers["open_findings"], numbers["open_findings_high"]) == (3, 1)


@pytest.mark.parametrize("answer", [ReceiverUnavailable("receiver_unavailable"), {"odd": 1}, "x"])
def test_an_answer_that_fails_leaves_everything_as_it_was(tmp_path, answer):
    publisher, sent = _publisher()
    source = _Receiver(STATUS, _take(_raw()), answer, _take(_raw(state="connected")))
    monitor = ReceiverMonitor(
        source, publisher, senders=Senders(tmp_path / "announced.json", publisher)
    )
    asyncio.run(monitor.poll_once())
    sent.clear()
    asyncio.run(monitor.poll_once())
    assert sent == [] and monitor.available
    asyncio.run(monitor.poll_once())
    assert [topic for topic, *_ in sent] == [_state(VAN)]


def test_nothing_is_taken_while_it_is_off_or_the_broker_is_away(tmp_path):
    publisher, sent = _publisher()
    source = _Receiver({**STATUS, "home_assistant_details": 0})
    senders = Senders(tmp_path / "announced.json", publisher)
    monitor = ReceiverMonitor(source, publisher, senders=senders)
    asyncio.run(monitor.poll_once())
    assert not [one for one in sent if "/senders/" in one[0] or "/device/" in one[0]]
    source.said["home_assistant_details"] = 1
    publisher._connected.clear()
    asyncio.run(monitor.poll_once())
    assert source.asked == 0
