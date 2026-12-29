"""The boards of the app (``boards.py``): from a look around to what they heard."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from boards.firmwares import Bruce, EvilM5, GhostEsp, Marauder, Sniffer802154
from boards.house import House, at_home

from biscuit_bridge import boards as boards_module
from biscuit_bridge.boards import MAX_BOARDS, BoardError
from biscuit_bridge.ha_devices import HaDevicesError
from biscuit_bridge.heard import HeardTable
from biscuit_bridge.platform.registry import Endpoint, Registry
from biscuit_bridge.transports import link

AP, CLIENT, PHONE = "02:AA:00:00:00:01", "02:AA:00:00:00:02", "02:AA:00:00:00:03"
# A data frame, PAN 1A62, from 0x4F3C to 0x0000.
ZIGBEE = bytes.fromhex("618801621a00003c4f") + b"\x48\x02"


@pytest.fixture(autouse=True)
def _in_a_hurry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(link, "INITIAL_BACKOFF_S", 0.02)


def refused(code: str) -> Any:
    return pytest.raises(BoardError, match=f"^{code}$")


# -- finding and adding ---------------------------------------------------------


def test_a_board_is_found_asked_and_added_and_is_there_after_a_restart(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        board = house.plug("/dev/ttyACM0", GhostEsp())
        (place,) = (await house.service.look())["places"]
        assert (place["route"], place["title"], place["can_ask"]) == ("serial", "A stick", True)
        assert board.received == []  # looking opens nothing
        said = await house.service.ask(place["place"])
        assert said == {
            "outcome": "found",
            "why": "",
            "firmware": "GhostESP",
            "version": "2.2.2",
            "board": "esp32c5",
            "can_add": True,
            "hears": ["networks", "clients", "bluetooth"],
        }
        added = await house.service.add(place["place"], "  Attic\x00 ")
        assert added["name"] == "Attic"
        await house.until(lambda: house.service.state(added["device_id"]) == "ready")
        (shown,) = house.service.overview()["devices"]
        assert (shown["firmware"], shown["version"]) == ("GhostESP", "2.2.2")
        assert shown["topics"] == ["networks", "clients", "bluetooth"]
        # Now it is the app's own, so nobody can ask or add it again.
        (place,) = (await house.service.look())["places"]
        assert (place["can_ask"], place["why_not"]) == (False, "ours")
        with refused("place_not_usable"):
            await house.service.ask(place["place"])

    at_home(tmp_path, check)
    assert [d["name"] for d in House(tmp_path).service.overview()["devices"]] == ["Attic"]


def test_only_a_place_of_the_last_look_can_be_used(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        old = await house.place("/dev/ttyACM0")
        await house.service.look()
        for word in (old, "/dev/ttyACM0", ""):
            with refused("place_not_found"):
                await house.service.ask(word)

    at_home(tmp_path, check)


def test_a_place_is_added_only_after_it_said_who_it_is(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        word = await house.place("/dev/ttyACM0")
        with refused("not_identified"):
            await house.service.add(word, "Attic")
        await house.service.ask(word)
        for name in ("", " \n", "x" * 200):
            with refused("bad_board_name"):
                await house.service.add(word, name)

    at_home(tmp_path, check)


def test_a_board_that_can_only_be_recognised_is_not_added(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", Bruce())
        word = await house.place("/dev/ttyACM0")
        said = await house.service.ask(word)
        assert (said["outcome"], said["firmware"]) == ("found", "Bruce")
        assert (said["can_add"], said["hears"]) == (False, [])
        with refused("not_identified"):
            await house.service.add(word, "Bruce")

    at_home(tmp_path, check)


def test_a_place_that_cannot_be_opened_says_why(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp()).present = False
        said = await house.service.ask(await house.place("/dev/ttyACM0"))
        assert (said["outcome"], said["can_add"]) == ("unavailable", False)

    at_home(tmp_path, check)


def test_places_that_cannot_be_used_are_listed_with_the_reason(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        other = {"title": "Zigbee Home Automation"}
        us = {"title": "The Cookie Jar", "slug": "local_the_cookie_jar"}
        house.listed = [
            {"device": "/dev/ttyACM0", "description": "a", "consumers": [other]},
            {"device": "/dev/ttyACM1", "description": "b", "consumers": [us]},
            {"device": "/dev/ttyUSB7", "description": "c", "consumers": []},
            {"device": "/dev/ttyUSB8", "description": "d", "present": False},
        ]
        nordic = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
        house.air = [
            {"address": AP, "name": "Bruce", "service_uuids": [nordic], "connectable": True},
            {"address": CLIENT, "name": "MeshCore-1", "service_uuids": [nordic], "rssi": -50},
            {"address": PHONE, "name": "Phone", "service_uuids": []},
        ]
        places = {p["title"]: p for p in (await house.service.look())["places"]}
        assert {title: (p["can_ask"], p["why_not"]) for title, p in places.items()} == {
            "a": (False, "in_use"),
            "b": (True, ""),  # this app's own option is not somebody else's use
            "c": (False, "not_allowed"),
            "Bruce": (True, ""),
            "MeshCore-1": (False, "needs_pin"),
        }
        assert places["a"]["used_by"] == ["Zigbee Home Automation"]
        assert places["Bruce"]["hint"] == "Bruce"

    at_home(tmp_path, check)


def test_home_assistant_loads_the_integration_when_a_board_behind_it_is_asked(
    tmp_path: Path,
) -> None:
    """Not before, and not for a board on a cable."""

    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        nordic = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
        house.air = [{"address": AP, "name": "x", "service_uuids": [nordic], "connectable": True}]
        await house.service.ask(await house.place("/dev/ttyACM0"))
        word = await house.place("x")
        assert house.wanted == 0
        said = await house.service.ask(word)  # this one is not there, which is what is said
        assert (house.wanted, said["outcome"]) == (1, "unavailable")

    at_home(tmp_path, check)


def test_without_home_assistants_list_the_allowed_ports_are_offered(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.listed = HaDevicesError("ha_unavailable")
        house.air = HaDevicesError("ha_unauthorized")
        found = await house.service.look()
        assert [p["address"] for p in found["places"]] == [f"/dev/ttyACM{i}" for i in range(3)]
        assert found["ports_error"] == "ha_unavailable"
        assert found["bluetooth_error"] == "ha_unauthorized"

    at_home(tmp_path, check)


def test_there_is_a_most_of_boards(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        word = await house.place("/dev/ttyACM0")
        await house.service.ask(word)
        for i in range(MAX_BOARDS):
            house.service._remember(
                house.service._registry.add(
                    label=f"{i}", adapter="ghostesp", endpoint=Endpoint("serial", f"/dev/x{i}")
                )
            )
        with refused("too_many_boards"):
            await house.service.add(word, "One more")

    at_home(tmp_path, check)


# -- changing -------------------------------------------------------------------


def test_a_board_is_renamed_switched_off_and_removed(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        board = house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        assert (await house.service.rename(one, "Shed"))["name"] == "Shed"
        await house.service.listen(one, ["networks"], 60)
        off = await house.service.switch(one, False)
        assert (off["state"], off["enabled"], off["scanning"]) == ("off", False, False)
        assert board.running is None  # it was told to stop first
        with refused("board_off"):
            await house.service.listen(one, ["networks"], 60)
        await house.service.switch(one, True)
        await house.until(lambda: house.service.state(one) == "ready")
        await house.service.remove(one)
        assert house.service.ids() == []
        with refused("board_not_found"):
            await house.service.rename(one, "Shed")

    at_home(tmp_path, check)
    assert House(tmp_path).service.ids() == []


def test_a_change_that_is_not_saved_is_not_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")

        def full(*_: object) -> None:
            raise OSError("No space left on device")

        for method in ("rename", "remove", "set_enabled", "add"):
            monkeypatch.setattr(Registry, method, full)
        with refused("boards_not_saved"):
            await house.service.rename(one, "Shed")
        with refused("boards_not_saved"):
            await house.service.remove(one)
        await house.until(lambda: house.service.state(one) == "ready")
        assert house.service.describe(one)["name"] == "Attic"

    at_home(tmp_path, check)


def test_a_list_of_a_newer_version_is_shown_and_left_alone(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        house.service._registry.mode = "read_only"
        assert house.service.overview()["read_only"]
        with refused("boards_read_only"):
            await house.service.rename(one, "Shed")

    at_home(tmp_path, check)


# -- listening ------------------------------------------------------------------


def test_each_boards_words_become_the_same_list(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        ghost = house.plug("/dev/ttyACM0", GhostEsp())
        evil = house.plug("/dev/ttyACM1", EvilM5([(CLIENT, "Workshop", -61, 11)]))
        sniffer = house.plug("/dev/ttyACM2", Sniffer802154())
        ids = [
            await house.add(f"/dev/ttyACM{i}", name)
            for i, name in enumerate(("Ghost", "Evil", "Sniffer"))
        ]
        service = house.service
        await service.listen(ids[0], ["networks"], 60)
        await service.listen(ids[1], ["networks"], 60)
        await service.listen(ids[2], ["zigbee"], 60)
        ghost.hears_network(AP, b"Home", -48, 6)
        await house.until(lambda: sniffer.receiving)
        sniffer.hears(ZIGBEE, -70)
        await house.until(lambda: len(service.heard) == 3)
        kinds = [
            [(one["kind"], one["name"]) for one in service.snapshot(i, 50)["items"]] for i in ids
        ]
        assert kinds[0] == [("ap", "Home")]
        assert kinds[1] == [("ap", "Workshop")]
        assert [kind for kind, _ in kinds[2]] == ["zigbee"]
        assert len(service.snapshot_together(50)["items"]) == 3
        assert evil.received.count("scan_wifi") == 1

    at_home(tmp_path, check)


def test_the_operators_choices_hold_for_boards_too(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        ghost = house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        house.min_rssi = -60
        await house.service.listen(one, ["networks"], 60)
        ghost.hears_network(CLIENT, b"Too weak", -61, 6)
        ghost.hears_network(AP, b"Strong", -40, 6)
        await house.until(lambda: len(house.service.heard))
        (seen,) = house.service.snapshot(one, 50)["items"]
        assert seen["name"] == "Strong"

    at_home(tmp_path, check)


def test_what_a_board_is_doing_is_said_as_of_a_biscuit(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        board = house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        service = house.service
        idle = service.doing(one)
        assert idle == {
            "connected": True,
            "scan_state": "idle",
            "scan_known": True,
            "rota": None,
            "problem": "",
        }
        await service.listen(one, ["networks", "bluetooth"], 60)
        doing = service.doing(one)
        rota = doing["rota"]
        assert doing["scan_state"] == "listening"
        assert rota["turns"] == [["networks"], ["bluetooth"]]
        assert (rota["now"], rota["next"], rota["seconds"], rota["left"]) == (0, 1, 60, 60)
        assert service.describe(one)["scanning"]
        await service.stop(one)
        assert board.running is None
        assert service.doing(one) == idle

    at_home(tmp_path, check)


def test_what_a_board_cannot_do_is_refused_before_anything_is_sent(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        board = house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        before = list(board.received)
        for topics in ([], ["zigbee"], ["networks", "nonsense"]):
            with refused("bad_request"):
                await house.service.listen(one, topics, 60)
        with refused("board_not_found"):
            await house.service.stop("dev_0")
        assert board.received == before

    at_home(tmp_path, check)


def test_a_board_that_goes_away_scans_again_when_it_is_back(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        board = house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        await house.service.listen(one, ["networks"], 60)
        board.unplug()
        await house.until(lambda: house.service.state(one) == "away")
        await house.until(lambda: (house.service.doing(one)["rota"] or {}).get("waiting"))
        assert not house.service.describe(one)["scanning"]
        board.plug_in()
        await house.until(lambda: board.running == "wifi")

    at_home(tmp_path, check)


def test_a_board_that_was_not_there_at_the_start_is_tried_again(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        board = house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        await house.service.switch(one, False)
        board.present = False
        await house.service.switch(one, True)
        await house.until(lambda: house.service.describe(one)["state"] == "away")
        await asyncio.sleep(0.05)
        with refused("device_not_ready"):
            await house.service.listen(one, ["networks"], 60)
        board.plug_in()
        await house.until(lambda: house.service.state(one) == "ready")

    at_home(tmp_path, check)


def test_another_firmware_on_the_same_port_is_not_given_commands(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        one = await house.add("/dev/ttyACM0", "Attic")
        await house.service.switch(one, False)
        house.ports["/dev/ttyACM0"] = other = Bruce()
        await house.service.switch(one, True)
        await house.until(lambda: other.received)
        with refused("device_not_ready"):
            await house.service.listen(one, ["networks"], 60)
        assert set(other.received) == {"version"}

    at_home(tmp_path, check)


# -- together -------------------------------------------------------------------


def test_two_boards_share_the_work_and_stop_together(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        first = house.plug("/dev/ttyACM0", GhostEsp())
        second = house.plug("/dev/ttyACM1", GhostEsp())
        ids = [await house.add("/dev/ttyACM0", "A"), await house.add("/dev/ttyACM1", "B")]
        service = house.service
        await service.listen(ids[0], ["bluetooth"], 60)
        await service.listen_together(ids, ["networks", "bluetooth", "zigbee"], 60)
        assert {first.running, second.running} == {"wifi", "ble"}
        now = service.snapshot_together(50)
        assert now["unheard"] == ["zigbee"]
        assert sorted(part["turns"] for part in now["parts"]) == [[["bluetooth"]], [["networks"]]]
        assert (now["scan_state"], now["rota"]["chosen"]) == (
            "listening",
            ["bluetooth", "networks", "zigbee"],
        )
        assert service.doing(ids[0])["scan_state"] == "listening"
        # One is stopped by itself: the other goes on, and the page says who left.
        await service.stop(ids[0])
        parts = {part["name"]: part for part in service.snapshot_together(50)["parts"]}
        assert (parts["A"]["left_out"], parts["B"]["left_out"]) == (True, False)
        assert service.doing(ids[0])["rota"] is None
        await service.stop_together()
        assert (first.running, second.running) == (None, None)
        assert service.snapshot_together(50)["rota"] is None

    at_home(tmp_path, check)


def test_a_board_that_is_away_is_named_and_the_rest_start(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        board = house.plug("/dev/ttyACM0", GhostEsp())
        gone = house.plug("/dev/ttyACM1", GhostEsp())
        ids = [await house.add("/dev/ttyACM0", "A"), await house.add("/dev/ttyACM1", "B")]
        gone.unplug()
        await house.until(lambda: house.service.state(ids[1]) == "away")
        await house.service.listen_together(ids, ["networks", "bluetooth"], 60)
        assert board.running == "wifi"
        parts = {p["name"]: p["waiting"] for p in house.service.snapshot_together(50)["parts"]}
        assert parts == {"A": "", "B": "device_not_ready"}
        with refused("device_not_ready"):
            await house.service.listen_together(ids[1:], ["networks"], 60)
        with refused("bad_request"):
            await house.service.listen_together([], ["networks"], 60)

    at_home(tmp_path, check)


def test_the_plan_is_shown_before_anything_starts(tmp_path: Path) -> None:
    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", GhostEsp())
        house.plug("/dev/ttyACM1", Sniffer802154())
        ids = [await house.add("/dev/ttyACM0", "A"), await house.add("/dev/ttyACM1", "B")]
        plan = house.service.share_out(ids, ["networks", "zigbee", "probes"])
        assert [[s.key for s in plan.turns[i]] for i in ids] == [
            ["wifi.scan.ap"],
            ["ieee802154.scan"],
        ]
        assert plan.unheard == ("probes",)
        with refused("bad_request"):
            house.service.share_out(ids, ["nonsense"])
        assert house.service.snapshot_together(50)["parts"] == []

    at_home(tmp_path, check)


# -- the end --------------------------------------------------------------------


def test_boards_are_told_to_stop_when_the_app_ends(tmp_path: Path) -> None:
    board = GhostEsp()

    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", board)
        one = await house.add("/dev/ttyACM0", "Attic")
        await house.service.listen(one, ["networks"], 60)
        assert board.running == "wifi"

    at_home(tmp_path, check)
    assert board.running is None


def test_the_lists_forget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(boards_module, "EXPIRE_EVERY_SECONDS", 0.02)
    expired: list[HeardTable] = []
    monkeypatch.setattr(HeardTable, "expire", lambda self: expired.append(self))

    async def check(house: House) -> None:
        house.plug("/dev/ttyACM0", Marauder())
        await house.until(lambda: house.service.heard in expired)

    at_home(tmp_path, check)
