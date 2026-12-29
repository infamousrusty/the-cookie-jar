"""The detection modules find what they are for, leave out what is ordinary, and say why."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta

import pytest

from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.detection import engine, store
from wardrive_receiver.detection.decisions import (
    MAX_NOTES,
    Decision,
    Decisions,
    TooMany,
    Unreadable,
)
from wardrive_receiver.detection.model import Module, busiest
from wardrive_receiver.detection.wifi import FLOOD_NETWORKS, MANY_FRAMES, is_protected

BEGIN = datetime(2026, 10, 1, 10, tzinfo=UTC)
HOME, OTHER = "0C:00:00:00:00:01", "0C:00:00:00:00:02"
FAR = float("inf")


def _at(second: float) -> str:
    return (BEGIN + timedelta(seconds=second)).isoformat()


def _net(mac=HOME, name="Home", auth="WPA2_PSK", second=0.0, rssi=-60, **more):
    said = {"Type": "WIFI", "MAC": mac, "SSID": name, "AuthMode": auth, "RSSI": rssi}
    return {**said, "FirstSeen": _at(second), **more}


def _made_up(n: int) -> str:
    return f"02:00:00:00:{n >> 8:02X}:{n & 255:02X}"


class Rig:
    def __init__(self, folder) -> None:
        self.folder = folder
        self.db = WardriveDatabase(folder / "wardrive.sqlite3")
        self.db.initialize_sync()
        self.decisions = Decisions(folder / "finding_decisions.json")
        self.decisions.load_sync()
        self.uploads = 0

    def store(self, rows, source="Van") -> str:
        self.uploads += 1
        upload = f"{self.uploads:032x}"
        received = BEGIN + timedelta(days=1, minutes=self.uploads)
        metadata = {
            "submission_id": upload,
            "format": "json",
            "received_at": received.isoformat(),
            "source_id": source.lower(),
            "source_name": source,
        }
        self.db.ingest_upload_sync(json.dumps(rows).encode(), metadata, f"incoming/{upload}")
        return upload

    def look(self) -> dict[str, tuple[int, str]]:
        modules = {}
        while (looked := self.db.look_for_findings_sync()) is not None:
            modules = looked.modules
            self.db.store_findings_sync(looked.upload, looked.found, self.decisions)
        return modules

    def found(self, status="all") -> dict[str, dict]:
        """By rule. What is asked for here has one finding of each."""
        self.look()
        items = self.db.findings_sync(status=status)["items"]
        assert len({item["rule"] for item in items}) == len(items)
        return {item["rule"]: self.db.finding_sync(item["key"]) for item in items}


@pytest.fixture
def rig(tmp_path) -> Rig:
    return Rig(tmp_path)


@pytest.mark.parametrize(
    ("auth", "state"),
    [
        *[(word, True) for word in ("WPA2_PSK", "[WPA3-SAE-CCMP][ESS]", "WEP", "OWE", "802.1X")],
        *[(word, False) for word in ("OPEN", "[ESS]", "none", "Open")],
        *[(word, None) for word in ("", None, "unknown", "7")],
    ],
)
def test_what_a_list_says_of_the_password(auth, state):
    assert is_protected(auth) is state


def test_an_open_network_with_the_name_of_a_protected_one(rig):
    rig.store([_net(), _net(OTHER, auth="OPEN", rssi=-40, second=30)])
    found = rig.found()
    assert set(found) == {"wifi.open-twin"}
    twin = found["wifi.open-twin"]
    assert (twin["verdict"], twin["severity"], twin["impact"]) == ("suspicious", "medium", "high")
    said = twin["said_by"][0]
    assert HOME in said["said"] and OTHER in said["said"]
    assert twin["confidence"] == pytest.approx(
        said["begins"] + sum(reason["effect"] for reason in said["reasons"])
    )
    assert twin["could_be"] and twin["missing"] and said["observations"]
    assert (twin["senders"], twin["uploads"], said["source_name"]) == (1, 1, "Van")


@pytest.mark.parametrize(
    "rows",
    [
        [_net(), _net(OTHER, second=5)],
        [_net(auth="OPEN"), _net(OTHER, auth="OPEN", second=5)],
        [_net(), _net(OTHER, name="Elsewhere", auth="OPEN")],
        [_net(), _net(OTHER, auth="OPEN", second=3600)],
        [_net(), _net(OTHER, auth="", second=5)],
        [_net(name=""), _net(OTHER, name="", auth="OPEN")],
        [
            _net(Latitude=54.0, Longitude=-31.0),
            _net(OTHER, auth="OPEN", second=60, Latitude=54.01, Longitude=-31.0),
        ],
    ],
    ids=[
        *("both-protected", "both-open", "other-name", "hours-apart", "no-telling", "no-name"),
        "a-kilometre-apart",
    ],
)
def test_ordinary_networks_are_no_finding(rig, rows):
    rig.store(rows)
    assert rig.found() == {}


def test_a_name_that_a_whole_chain_uses_is_a_weaker_sign(rig):
    shops = [_net(_made_up(n), auth="OPEN", rssi=-50 - n) for n in range(9)]
    rig.store([_net(), *shops])
    rig.look()
    twins = [rig.db.finding_sync(one["key"]) for one in rig.db.findings_sync()["items"]]
    assert len(twins) == 3 and {one["confidence"] for one in twins} == {0.4}
    assert all(one["said_by"][0]["reasons"][-1]["effect"] == -0.2 for one in twins)


def test_a_network_that_lost_its_password(rig):
    for day in range(6):
        rig.store([_net(second=day * 60)])
    rig.store([_net(auth="OPEN", second=7200)])
    changed = rig.found()["wifi.protection-lost"]
    assert changed["verdict"] == "anomalous" and changed["confidence"] == 0.65
    assert changed["said_by"][0]["facts"]["protected_until"] == _at(300)
    # It has been open since, which is nothing new.
    rig.store([_net(auth="OPEN", second=7300)])
    assert rig.found()["wifi.protection-lost"]["uploads"] == 1


def test_one_address_with_many_names(rig):
    rig.store([_net(name=f"Net {n}", second=n) for n in range(3)])
    assert rig.found() == {}
    rig.store([_net(name=f"Net {n}", second=n) for n in range(8)])
    names = rig.found()["wifi.many-names"]
    assert names["said_by"][0]["facts"]["count"] == 8 and names["confidence"] == 0.65


def test_a_flood_of_networks_that_nobody_knows(rig):
    many = 2 * FLOOD_NETWORKS
    rig.store([_net(_made_up(n), f"Net {n}", second=n / 4) for n in range(many)])
    flood = rig.found()["wifi.flood"]
    assert flood["said_by"][0]["facts"] == {"networks": many, "made_up": many}
    # Heard again they are not new, and a street of ordinary ones is no flood.
    rig.store([_net(_made_up(n), f"Net {n}", second=600 + n / 4) for n in range(many)])
    rig.store([_net(f"0C:00:00:01:00:{n:02X}", f"Street {n}", second=n / 9) for n in range(200)])
    assert rig.found()["wifi.flood"]["uploads"] == 1


def test_frames_that_throw_devices_out(rig):
    def frames(count, start):
        return [
            {
                "Type": "WIFI",
                "MAC": HOME,
                "detectionCategory": "DISCONNECT_FRAMES",
                "FirstSeen": _at(start + n),
                "timesHeard": 5,
            }
            for n in range(count)
        ]

    rig.store(frames(MANY_FRAMES // 5 - 1, 0))
    assert rig.found() == {}
    rig.store(frames(60, 100))
    thrown_out = rig.found()["wifi.disconnects"]
    assert (thrown_out["quality"], thrown_out["times"]) == ("frames", 300)
    assert thrown_out["confidence"] == 0.7


def _tag(second, north, mac=OTHER, **more):
    return {
        "Type": "BLE",
        "MAC": mac,
        "detectionCategory": "AIRTAG",
        "FirstSeen": _at(second),
        "Latitude": 54.0 + north / 111_320,
        "Longitude": -31.0,
        **more,
    }


def test_a_tracker_that_comes_along(rig):
    """Also when each upload has only five minutes of the way, as live data has."""
    for part in range(8):
        rig.store([_tag(part * 300 + n * 60, part * 800 + n * 100) for n in range(5)])
    along = rig.found()["bluetooth.tracker-along"]
    assert along["verdict"] == "suspicious" and along["severity"] == "high"
    last = along["said_by"][0]["facts"]
    assert last["kind"] == "AIRTAG" and last["places"] >= 8 and last["metres"] == 6000
    assert last["minutes"] == 39


@pytest.mark.parametrize(
    "rows",
    [
        [_tag(n * 60, 0) for n in range(60)],
        [_tag(n, n * 100) for n in range(30)],
        [_tag(n * 60, n * 100, mac=_made_up(n)) for n in range(60)],
        [_tag(n * 60, n * 100, detectionCategory="BLE_DEVICE") for n in range(60)],
    ],
    ids=["at-one-place", "for-a-moment", "each-another-address", "no-tracker"],
)
def test_a_tracker_that_does_not_come_along(rig, rows):
    rig.store(rows)
    assert rig.found() == {}


def test_a_flood_of_bluetooth_devices_that_are_alike(rig):
    def crowd(company, first):
        return [
            {
                "Type": "BLE",
                "MAC": f"5E:00:00:{first:02X}:00:{n:02X}",
                "addressType": "random",
                "companyId": company(n),
                "FirstSeen": _at(first * 600 + n / 5),
            }
            for n in range(200)
        ]

    # Half of the people at a station have a phone of another maker.
    rig.store(crowd(lambda n: "0x004C" if n % 2 else "0x0075", 1))
    assert rig.found() == {}
    rig.store(crowd(lambda n: "0x004C", 2))
    flood = rig.found()["bluetooth.flood"]
    assert flood["said_by"][0]["facts"]["alike"] == 200 and flood["severity"] == "low"


def test_the_word_of_another_program_is_weak(rig):
    rig.store([{"Type": "WIFI", "MAC": HOME, "detectionCategory": "CCTV_CAMERA"}])
    camera = rig.found()["report.camera"]
    assert (camera["quality"], camera["verdict"]) == ("report", "informational")
    assert camera["confidence"] <= 0.5
    assert "cctv camera" in camera["said"]


# -- many uploads, one finding ------------------------------------------------------------------


def _pair(second=0.0):
    return [_net(second=second), _net(OTHER, auth="OPEN", second=second)]


def test_a_finding_is_all_that_the_uploads_say(rig):
    first, second = rig.store(_pair()), rig.store(_pair(900), source="Garage")
    twin = rig.found()["wifi.open-twin"]
    assert (twin["uploads"], twin["senders"]) == (2, 2)
    assert (twin["first_at"], twin["last_at"]) == (_at(0), _at(900))
    rig.db.delete_rows_sync(first, FAR)
    rig.db.delete_upload_sync(first)
    left = rig.found()["wifi.open-twin"]
    assert (left["uploads"], left["senders"], left["first_at"]) == (1, 1, _at(900))
    rig.db.delete_rows_sync(second, FAR)
    rig.db.delete_upload_sync(second)
    assert rig.found() == {}
    with rig.db._read() as db:
        assert not db.execute("SELECT count(*) FROM finding_said").fetchone()[0]
        assert not db.execute("SELECT count(*) FROM examined").fetchone()[0]


def test_other_rules_look_at_everything_again(rig, monkeypatch):
    rig.store(_pair())
    before = rig.found()["wifi.open-twin"]
    monkeypatch.setattr(store, "RELEASE", store.RELEASE + 1)
    assert rig.db.count_waiting_sync() == 1
    assert rig.found()["wifi.open-twin"] == before
    assert rig.db.count_waiting_sync() == 0


def test_a_module_that_fails_costs_only_its_own_findings(rig, monkeypatch):
    class Broken:
        name = "wifi"

        def look(self, view):
            yield from ()
            raise ValueError("whatever was in it")

    broken: tuple[Module, ...] = (Broken(), *store.MODULES[1:])  # type: ignore[assignment]
    monkeypatch.setattr(engine, "MODULES", broken)
    rig.store([*_pair(), {"Type": "WIFI", "MAC": HOME, "detectionCategory": "CCTV_CAMERA"}])
    modules = rig.look()
    assert modules["wifi"] == (0, "ValueError") and modules["reports"] == (1, "")
    assert rig.db.look_for_findings_sync() is None


def test_an_upload_that_is_deleted_while_it_is_looked_at_leaves_nothing(rig):
    upload = rig.store(_pair())
    looked = rig.db.look_for_findings_sync()
    rig.db.delete_rows_sync(upload, FAR)
    rig.db.delete_upload_sync(upload)
    assert not rig.db.store_findings_sync(looked.upload, looked.found, rig.decisions)
    assert rig.found() == {}


# -- what people decide ----------------------------------------------------------------------------


def _decide(rig, key, status=None, note=""):
    return rig.db.decide_sync(key, rig.decisions, status=status, note=note, actor="a" * 32)


def test_a_decision_is_kept_for_the_next_index(rig, tmp_path):
    rig.store(_pair())
    key = rig.found()["wifi.open-twin"]["key"]
    assert _decide(rig, key, "trusted", "It is our guest network.")
    assert rig.found(status="open") == {}
    assert not _decide(rig, "0" * 32, "trusted")
    (tmp_path / "new").mkdir()
    again = Rig(tmp_path / "new")
    again.decisions = Decisions(rig.folder / "finding_decisions.json")
    again.decisions.load_sync()
    again.store(_pair())
    assert again.found()["wifi.open-twin"]["status"] == "trusted"
    assert again.decisions.of(key).notes[0].text == "It is our guest network."


def test_what_was_dismissed_is_new_again_when_it_goes_on(rig):
    decided = Decision("dismissed", at="2026-10-02T00:00:00+00:00")
    assert decided.status_for("2026-10-01T00:00:00+00:00") == "dismissed"
    assert decided.status_for("2026-10-03T00:00:00+00:00") == "new"
    trusted = Decision("trusted", at="2026-10-02T00:00:00+00:00")
    assert trusted.status_for("2026-10-03T00:00:00+00:00") == "trusted"


def test_the_uploads_of_an_escalated_finding_are_not_deleted_by_age(rig):
    first = rig.store(_pair())
    other = rig.store([_net(name="Elsewhere")])
    key = rig.found()["wifi.open-twin"]["key"]
    _decide(rig, key, "escalated")
    more = rig.store(_pair(60))
    rig.look()
    held = rig.decisions.held()
    assert held == {first, more}
    late = datetime(2027, 1, 1, tzinfo=UTC)
    old = rig.db.uploads_received_before_sync(late, held=held)
    assert [row["upload_id"] for row in old] == [other]
    assert rig.db.oldest_upload_sync("json", "nobody", held) == other
    _decide(rig, key, "dismissed")
    assert not rig.decisions.held()


def test_what_was_decided_goes_with_the_finding_unless_it_is_to_last(rig):
    decisions = rig.decisions
    for key, status in (("a", "acknowledged"), ("b", "false_positive"), ("c", "escalated")):
        decisions.decide_sync(key, at="2026", actor="", status=status, note="about somebody")
    assert decisions.tidy_sync({"c"}) == 1
    again = Decisions(rig.folder / "finding_decisions.json")
    again.load_sync()
    assert again.of("a") == Decision()
    assert again.of("b").status == "false_positive" and not again.of("b").notes
    assert again.of("c").notes[0].text == "about somebody"


def test_a_file_that_cannot_be_read_is_left_as_it_is(rig):
    path = rig.folder / "finding_decisions.json"
    path.write_text('{"version": 2, "items": {}}', encoding="utf-8")
    rig.decisions.load_sync()
    assert not rig.decisions.is_readable
    with pytest.raises(Unreadable):
        rig.decisions.decide_sync("a", at="", actor="", status="trusted")
    assert path.read_text(encoding="utf-8") == '{"version": 2, "items": {}}'


def test_there_is_an_end_to_notes(rig):
    for _ in range(MAX_NOTES):
        rig.decisions.decide_sync("a", at="", actor="", note="x")
    with pytest.raises(TooMany):
        rig.decisions.decide_sync("a", at="", actor="", note="x")


@pytest.mark.parametrize("seed", range(5))
def test_no_row_makes_a_module_fail(rig, seed):
    """Whatever a sender puts into its rows, each module gets through and its text stays short."""
    dice = random.Random(seed)
    values = {
        "Type": ["WIFI", "BLE", "BT", "GSM", "LTE", "", None, "x" * 50],
        "MAC": [HOME, OTHER, _made_up(3), "", None, "not an address", "\u202e" * 9],
        "SSID": ["Home", "\x00\n<b>", "\ud83d\ude00" * 90, None, "", "'; DROP TABLE findings"],
        "AuthMode": ["OPEN", "WPA2_PSK", None, "[ESS]", 7, "\u0130" * 5],
        "RSSI": [-40, None, "loud", 1e308, -1e308, True],
        "FirstSeen": [_at(1), _at(9e6), None, "yesterday", "0001-01-01T00:00:00Z", 0, -1e12],
        "Latitude": [54.0, 89.999, -90, None, "north", 1e9],
        "Longitude": [-31.0, 180, -180, None, ""],
        "detectionCategory": ["AIRTAG", "DISCONNECT_FRAMES", "CCTV_CAMERA", "WHATEVER", None, 5],
        "timesHeard": [1, 10**18, "many", None, -5, 2.5],
        "companyId": ["0x004C", 76, "", None],
        "addressType": ["random", "public", None, 1],
    }
    for source in ("Van", "", "\x1b[31m" * 40):
        rows = [{name: dice.choice(those) for name, those in values.items()} for _ in range(400)]
        rig.store(rows, source=source)
    assert {name: error for name, (_, error) in rig.look().items() if error} == {}
    for item in rig.db.findings_sync(status="all", page_size=100)["items"]:
        whole = rig.db.finding_sync(item["key"])
        assert 0.05 <= whole["confidence"] <= 0.95
        for said in whole["said_by"]:
            assert len(said["said"]) < 500 and said["said"].isprintable()


# -- the rules themselves ---------------------------------------------------------------------


def test_every_rule_says_what_else_it_could_be_and_what_is_missing():
    assert len(store.RULES) == sum(len(module.rules) for module in store.MODULES)
    for name, rule in store.RULES.items():
        assert rule.could_be and rule.missing and 0 < rule.sure < 0.7, name
        assert rule.verdict not in ("potentially_malicious", "policy_violation"), name


def test_the_busiest_time():
    assert busiest([(0, "a"), (50, "b"), (100, "c"), (105, "d")], 60) == (["b", "c", "d"], 50)
    assert busiest([], 60) == ([], 0.0)
