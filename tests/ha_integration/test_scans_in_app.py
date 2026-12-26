"""The app's scans, run against this integration in a real Home Assistant.

Like ``test_capture_in_app.py``: the app's own client and its scans that take
turns, joined to the real integration, because each relies on what the other
says. The app takes the scan state it reads as proof that a Biscuit still runs
the scan it was given, and shows no more of the live list than it knows.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

import pytest
from homeassistant.exceptions import HomeAssistantError
from test_capture_in_app import until
from test_websocket import REGION, accept_terms, add_entry, audit_lines, device_id

from biscuit_bridge.ha_devices import HEARD_LIMIT, HaDevicesError
from biscuit_bridge.scan_rota import (
    NOT_TAKEN,
    RESTARTED,
    TAKEN_OVER,
    HomeAssistantLine,
    ScanError,
    ScanRota,
)
from biscuit_bridge.scans import SCANS, TOPIC_IDS
from custom_components import the_cookie_jar
from custom_components.the_cookie_jar.const import DOMAIN, OPT_ATTACKS_ENABLED, OPT_REGION
from custom_components.the_cookie_jar.core.catalogue import INDEX
from custom_components.the_cookie_jar.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

DEVICE = "02:00:00:00:00:01"
NETWORK = "02:00:00:00:00:AA"


async def test_every_scan_the_app_starts_is_run_and_named_back(hass, link, app_client):
    entry = await add_entry(hass)
    [device] = await app_client.devices()
    assert device["topics"] == sorted(TOPIC_IDS)
    line = HomeAssistantLine(app_client, device["device_id"])
    for scan in SCANS:
        await line.send(scan)
        # The one entry that looks for several kinds of device says which.
        named = scan.key if scan.key != "sniffbt" else f"{scan.key} {scan.args}"
        assert await line.told() == named
        assert scan.args in link.client.writes[-1].decode()
    assert len(link.client.writes) == len(SCANS)
    # Not one of them is an attack or records a handshake.
    assert audit_lines(hass) == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_live_list_reaches_the_app_whole(hass, link, app_client):
    entry = await add_entry(hass)
    long = "n" * 64
    records = [
        f"DATA:BEACON:Example,{NETWORK},36,-60,[WPA2_PSK]",
        f"DATA:STA:{DEVICE},{NETWORK},36,-61",
        *(f"DATA:PROBE:{DEVICE},{name * 32},36,-62" for name in "abc"),
        f"DATA:DEAUTH:{NETWORK},FF:FF:FF:FF:FF:FF,{NETWORK},36,-63,deauth",
        f"DATA:PINE:Example,{NETWORK},36,-64,open network",
        f"DATA:PWN:{long},{DEVICE},6,-65,pwnagotchi,3",
        f"DATA:FLOCK:{DEVICE},Example,-66,TN1,name,BLE",
        f"DATA:META:{DEVICE},Example,-67,0x01AB,company",
        f"DATA:NYANBOX:{DEVICE},{long},-68,4,1.2,{long},name,1",
        f"DATA:BISCUIT:{DEVICE},Example,-69,name,C5",
        f"DATA:FINDMY:{DEVICE},-70,AIRTAG,1",
        "DATA:STATS:25,6,3,180,1,-91,-38",
    ]
    link.client.send("".join(f"{record}\n" for record in records).encode())
    await hass.async_block_till_done()

    def without_ages(heard: dict) -> tuple[list[dict], dict]:
        items = [
            {key: value for key, value in item.items() if not key.endswith("_age")}
            for item in heard["items"]
        ]
        return items, {**heard["frames"], "age": 0}

    shown = await app_client.heard(device_id(hass, entry))
    assert len(shown["items"]) == 10
    assert without_ages(shown) == without_ages(entry.runtime_data.heard.snapshot(HEARD_LIMIT))
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_scans_take_turns_until_one_is_stopped_in_home_assistant(hass, link, app_client):
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota()
    try:
        await rota.start(
            "it", HomeAssistantLine(app_client, device), ["networks", "trackers"], 0.03
        )
        await until(lambda: len(link.client.writes) >= 4)
        assert link.client.writes[:4] == [b"CMD:scanap:", b"CMD:sniffbt:type=findmy"] * 2

        # More than once, since a turn may be on its way as the first is pressed.
        async with asyncio.timeout(5):
            while not rota.status("it")["ended"]:
                await hass.services.async_call(
                    DOMAIN, "stop_scan", {"device_id": device}, blocking=True
                )
                await asyncio.sleep(0.01)
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert link.client.writes[-1] == b"CMD:stopscan:"
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_turns_go_on_when_the_link_to_the_biscuit_drops(hass, link, app_client):
    """The integration then calls the Biscuit idle, which here is not a Stop."""
    entry = await add_entry(hass)
    rota = ScanRota()
    line = HomeAssistantLine(app_client, device_id(hass, entry))
    try:
        await rota.start("it", line, ["networks", "trackers"], 0.03)
        link.drop()
        assert entry.runtime_data.scan.key == "idle"
        await until(lambda: len(link.clients) == 2 and len(link.client.writes) >= 2)
        assert link.client.writes[:2] == [b"CMD:sniffbt:type=findmy", b"CMD:scanap:"]
        assert rota.status("it")["ended"] == ""
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_in_home_assistant_holds_when_the_link_drops_after_it(hass, link, app_client):
    """Whoever stopped it carried it away, say. The app must not connect again and scan."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota()
    try:
        await rota.start(
            "it", HomeAssistantLine(app_client, device), ["networks", "trackers"], 0.05
        )
        await hass.services.async_call(DOMAIN, "stop_scan", {"device_id": device}, blocking=True)
        link.drop()
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert link.client.writes == [b"CMD:scanap:", b"CMD:stopscan:"]
        assert len(link.clients) == 1
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_in_home_assistant_that_does_not_reach_the_biscuit_holds(
    hass, link, app_client
):
    """It is out of range. Back in range it must not find itself scanning again."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.05)
        link.reachable = False
        link.drop()
        await until(lambda: rota.status("it")["waiting"])
        with pytest.raises(HomeAssistantError, match="could not send stop_scan"):
            await hass.services.async_call(
                DOMAIN, "stop_scan", {"device_id": device}, blocking=True
            )
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        link.reachable = True
        await asyncio.sleep(0.2)
        assert (len(link.clients), link.client.writes) == (1, [b"CMD:scanap:"])
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_in_home_assistant_that_waits_for_the_connection_holds(hass, link, app_client):
    """Connecting again can take longer than what is left of the turn."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    stopping = None
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.1)
        link.hold = asyncio.Event()
        link.drop()
        stopping = hass.async_create_task(
            hass.services.async_call(DOMAIN, "stop_scan", {"device_id": device}, blocking=True)
        )
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert not stopping.done()
        link.hold.set()
        await stopping
        await asyncio.sleep(0.2)
        assert link.client.writes == [b"CMD:stopscan:"]
    finally:
        link.hold.set()
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_in_home_assistant_holds_when_a_turn_waited_for_the_connection_before_it(
    hass, link, app_client
):
    """The app gives up on that turn after some seconds, and must not send it again."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.05)
        link.hold = asyncio.Event()
        app_client._timeout = 0.3
        link.drop()
        await until(lambda: link.establishing == 2)  # the turn, on its way
        stopping = hass.async_create_task(
            hass.services.async_call(DOMAIN, "stop_scan", {"device_id": device}, blocking=True)
        )
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        link.hold.set()
        await stopping
        await asyncio.sleep(0.2)
        assert link.client.writes == [b"CMD:sniffbt:type=findmy", b"CMD:stopscan:"]
    finally:
        link.hold.set()
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_restart_of_home_assistant_ends_the_turns(hass, link, app_client):
    """It has forgotten what the Biscuit was told last, which may have been a Stop."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.05)
        await hass.services.async_call(DOMAIN, "stop_scan", {"device_id": device}, blocking=True)
        assert await hass.config_entries.async_unload(entry.entry_id)
        hass.data.pop(f"{DOMAIN}_told")
        await until(lambda: rota.status("it")["waiting"])
        assert await hass.config_entries.async_setup(entry.entry_id)
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == RESTARTED
        assert link.client.writes == []
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_in_home_assistant_holds_when_the_options_are_saved_after_it(
    hass, link, app_client
):
    """Saving them loads the Biscuit's entry anew."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.3)
        await hass.services.async_call(DOMAIN, "stop_scan", {"device_id": device}, blocking=True)
        connection = entry.runtime_data
        hass.config_entries.async_update_entry(entry, options={"min_rssi": -90})
        await hass.async_block_till_done()
        assert entry.runtime_data is not connection
        assert rota.status("it")["ended"] == ""
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert link.client.writes == []
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_while_the_options_are_being_saved_holds_and_leaves_no_link_behind(
    hass, link, app_client
):
    """Closing the link through a proxy takes a while. The Biscuit takes one client at a time."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    link.hold_closing = asyncio.Event()
    try:
        await rota.start(
            "it", HomeAssistantLine(app_client, device), ["networks", "trackers"], 0.05
        )
        before = link.client
        hass.config_entries.async_update_entry(entry, options={"min_rssi": -90})
        await until(lambda: before.closed)
        stop = asyncio.create_task(
            hass.services.async_call(DOMAIN, "stop_scan", {"device_id": device}, blocking=True)
        )
        await asyncio.sleep(0.05)
        assert not stop.done()
        link.hold_closing.set()
        with pytest.raises(HomeAssistantError, match="being set up anew"):
            await stop
        await hass.async_block_till_done()
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert link.client is not before
        assert [client for client in link.clients if not client.closed] == [link.client]
        assert link.client.writes == []
    finally:
        link.hold_closing.set()
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert all(client.closed for client in link.clients)


async def test_a_stop_for_a_biscuit_that_is_not_loaded_fails_and_holds(hass, link, app_client):
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    try:
        await rota.start(
            "it", HomeAssistantLine(app_client, device), ["networks", "trackers"], 0.05
        )
        assert await hass.config_entries.async_unload(entry.entry_id)
        with pytest.raises(HomeAssistantError, match="not loaded"):
            await hass.services.async_call(
                DOMAIN, "stop_scan", {"device_id": device}, blocking=True
            )
        assert await hass.config_entries.async_setup(entry.entry_id)
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert link.client.writes == []
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("open_interlocks", [False, True])
async def test_an_attack_on_a_biscuit_that_is_not_loaded_is_on_record(
    hass, link, app_client, open_interlocks
):
    """Refused by the checks, it is nothing that somebody else did, and the turns go on."""
    if open_interlocks:
        await accept_terms(hass)
    options = {OPT_ATTACKS_ENABLED: open_interlocks, OPT_REGION: REGION}
    entry = await add_entry(hass, options=options)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    key = "atk_rickroll"
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.05)
        assert await hass.config_entries.async_unload(entry.entry_id)
        with pytest.raises(
            HomeAssistantError, match="not loaded" if open_interlocks else "refused"
        ):
            await hass.services.async_call(
                DOMAIN,
                "run_command",
                {"device_id": device, "key": key, "confirm": key},
                blocking=True,
            )
        [noted] = audit_lines(hass)
        assert (noted["command"], noted["attack"], noted["ok"]) == (key, True, False)
        assert noted["ble"] == ("(not sent)" if open_interlocks else "(refused)")

        assert await hass.config_entries.async_setup(entry.entry_id)
        if open_interlocks:
            await until(lambda: rota.status("it")["ended"])
            assert rota.status("it")["ended"] == TAKEN_OVER
            assert link.client.writes == []
        else:
            await until(lambda: len(link.client.writes) >= 2)
            assert rota.status("it")["ended"] == ""
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_that_is_checked_while_the_biscuit_is_loaded_anew_is_carried_out(
    hass, link, app_client, monkeypatch
):
    """``run_command`` reads the accepted terms from a file first."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    reading, read = threading.Event(), threading.Event()

    def slowly(*_args) -> bool:
        reading.set()
        return read.wait(5)

    try:
        await rota.start("it", HomeAssistantLine(app_client, device), ["networks", "trackers"], 0.3)
        monkeypatch.setattr(AcceptanceLedger, "is_accepted", slowly)
        stop = hass.async_create_task(
            hass.services.async_call(
                DOMAIN, "run_command", {"device_id": device, "key": "stopscan"}, blocking=True
            )
        )
        await until(reading.is_set)
        monkeypatch.undo()
        before = link.client
        assert await hass.config_entries.async_reload(entry.entry_id)
        read.set()
        await stop
        assert link.client is not before
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert link.client.writes == [b"CMD:stopscan:"]
    finally:
        read.set()
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("held", ["terms", "record"])
async def test_an_attack_does_not_outlive_the_options_it_was_checked_against(
    hass, link, monkeypatch, held
):
    """The master switch is turned off while a file is being read, or written."""
    await accept_terms(hass)
    options = {OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION}
    entry = await add_entry(hass, options=options)
    waiting, go_on = threading.Event(), threading.Event()
    owner, name = {
        "terms": (AcceptanceLedger, "is_accepted"),
        "record": (the_cookie_jar, "_append_audit_line"),
    }[held]
    does = getattr(owner, name)

    def slowly(*args):
        waiting.set()
        assert go_on.wait(5)
        return does(*args)

    monkeypatch.setattr(owner, name, slowly)
    key = "atk_rickroll"
    try:
        attack = hass.async_create_task(
            hass.services.async_call(
                DOMAIN,
                "run_command",
                {"device_id": device_id(hass, entry), "key": key, "confirm": key},
                blocking=True,
            )
        )
        await until(waiting.is_set)
        before = link.client
        hass.config_entries.async_update_entry(
            entry, options={**options, OPT_ATTACKS_ENABLED: False}
        )
        await until(lambda: link.client is not before)
        go_on.set()
        with pytest.raises(HomeAssistantError, match="loaded anew"):
            await attack
        assert [client.writes for client in link.clients] == [[], []]
        *_, last = audit_lines(hass)
        assert (last["ble"], last["ok"], last["detail"]) == ("(not sent)", False, "loaded anew")
    finally:
        go_on.set()
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_an_attack_that_is_on_record_as_not_sent_is_not_sent(hass, link, monkeypatch):
    """The Biscuit is being loaded while that is written."""
    await accept_terms(hass)
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION})
    device, key = device_id(hass, entry), "atk_rickroll"
    assert await hass.config_entries.async_unload(entry.entry_id)
    waiting, go_on = threading.Event(), threading.Event()
    append = the_cookie_jar._append_audit_line

    def slowly(*args) -> None:
        waiting.set()
        assert go_on.wait(5)
        append(*args)

    monkeypatch.setattr(the_cookie_jar, "_append_audit_line", slowly)
    try:
        call = {"device_id": device, "key": key, "confirm": key}
        attack = hass.async_create_task(
            hass.services.async_call(DOMAIN, "run_command", call, blocking=True)
        )
        await until(waiting.is_set)
        assert await hass.config_entries.async_setup(entry.entry_id)
        go_on.set()
        with pytest.raises(HomeAssistantError, match="loaded anew"):
            await attack
        assert link.client.writes == []
        assert [(line["ble"], line["ok"]) for line in audit_lines(hass)] == [("(not sent)", False)]
    finally:
        go_on.set()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_biscuit_that_home_assistant_failed_to_unload_can_still_be_stopped(
    hass, link, monkeypatch
):
    """It stays as it is until Home Assistant is restarted."""
    entry = await add_entry(hass)

    async def fails(*_args) -> bool:
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", fails)
    assert not await hass.config_entries.async_unload(entry.entry_id)
    link.drop()
    await hass.services.async_call(
        DOMAIN, "stop_scan", {"device_id": device_id(hass, entry)}, blocking=True
    )
    assert link.client.writes == [b"CMD:stopscan:"]
    await entry.runtime_data.async_close()


async def test_the_same_scan_started_in_home_assistant_ends_the_turns(hass, link, app_client):
    """Whoever pressed the button wants that scan, and not the next one in a minute."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota()
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.05)
        await hass.services.async_call(
            DOMAIN, "run_command", {"device_id": device, "key": "scan_ap"}, blocking=True
        )
        await until(lambda: rota.status("it")["ended"])
        assert rota.status("it")["ended"] == TAKEN_OVER
        assert link.client.writes == [b"CMD:scanap:"] * 2
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_is_written_at_once_and_is_the_last_thing_written(hass, link, app_client):
    """Wherever in a turn it comes, and in the middle of a change of turn too."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(answer_seconds=0.01)
    loop = asyncio.get_running_loop()
    try:
        line = HomeAssistantLine(app_client, device)
        for step in range(30):
            await rota.start("it", line, ["networks", "trackers"], 0.02)
            await asyncio.sleep(0.002 * step)
            pressed = loop.time()
            async with rota.handover("it"):
                await app_client.command(device, "stopscan")
            assert loop.time() - pressed < 1
            assert link.client.writes[-1] == b"CMD:stopscan:"
            before = len(link.client.writes)
            await asyncio.sleep(0.05)
            assert len(link.client.writes) == before
            assert rota.status("it") is None
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_turn_is_checked_and_noted_as_the_same_scan_started_by_hand(
    hass, link, app_client, monkeypatch
):
    """There is one way in. No scan offered is audited, so for this test one is."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    monkeypatch.setitem(INDEX, "scan_ap", replace(INDEX["scan_ap"], audit=True))
    rota = ScanRota(retry_seconds=0.01)
    try:
        await hass.services.async_call(
            DOMAIN, "run_command", {"device_id": device, "key": "scan_ap"}, blocking=True
        )
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.03)
        by_hand, by_turn = ({**entry, "ts": ""} for entry in audit_lines(hass))
        assert by_turn == by_hand
        assert (by_turn["command"], by_turn["ok"]) == ("scan_ap", True)
        # And what the checks refuse is refused: the turn does not go out.
        monkeypatch.setitem(INDEX, "scan_ap", replace(INDEX["scan_ap"], attack=True))
        before = link.client.writes.count(b"CMD:scanap:")
        await until(lambda: rota.status("it")["refused"])
        assert link.client.writes.count(b"CMD:scanap:") == before
        assert (audit_lines(hass)[-1]["ok"], audit_lines(hass)[-1]["attack"]) == (False, True)
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_stop_that_home_assistant_cannot_deliver_ends_the_turns(hass, link, app_client):
    """It is starting. The scans would else begin again by themselves, minutes after the Stop."""
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(retry_seconds=0.01)
    try:
        line = HomeAssistantLine(app_client, device)
        await rota.start("it", line, ["networks", "trackers"], 0.05)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await until(lambda: rota.status("it")["waiting"])
        with pytest.raises(HaDevicesError):
            async with rota.handover("it"):
                await app_client.command(device, "stopscan")
        assert rota.status("it") is None

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await asyncio.sleep(0.2)
        assert link.client.writes == []
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_turns_go_on_when_home_assistant_loads_the_biscuit_anew(hass, link, app_client):
    """Changing its options does that."""
    entry = await add_entry(hass)
    rota = ScanRota(retry_seconds=0.01)
    line = HomeAssistantLine(app_client, device_id(hass, entry))
    try:
        await rota.start("it", line, ["networks", "trackers"], 0.05)
        assert await hass.config_entries.async_unload(entry.entry_id)
        with pytest.raises(ScanError):  # there is nobody to ask
            await line.told()
        await until(lambda: rota.status("it")["waiting"])
        assert rota.status("it")["waiting"] in ("ha_device_not_found", "integration_missing")

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        before = len(link.client.writes)
        await until(lambda: len(link.client.writes) >= before + 2)
        assert (rota.status("it")["waiting"], rota.status("it")["ended"]) == ("", "")
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_scan_that_the_biscuit_rejects_is_passed_over(hass, link, app_client):
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    rota = ScanRota(answer_seconds=0.02, retry_seconds=0.01)
    try:
        await rota.start("it", HomeAssistantLine(app_client, device), ["networks", "trackers"], 60)
        link.client.send(b"RSP:scanap:ERROR:wifi_busy\n")
        await until(lambda: len(link.client.writes) >= 2)
        assert link.client.writes[:2] == [b"CMD:scanap:", b"CMD:sniffbt:type=findmy"]
        link.client.send(b"RSP:sniffbt:OK\n")
        await asyncio.sleep(0.1)
        status = rota.status("it")
        assert (status["now"], status["waiting"], status["ended"]) == (1, "", "")
        assert len(link.client.writes) == 2
        [listed] = await app_client.devices()
        assert listed["scan_told"] == "sniffbt type=findmy"
        assert status["refused"] == [{"turn": 0, "why": NOT_TAKEN}]
    finally:
        await rota.aclose()
        assert await hass.config_entries.async_unload(entry.entry_id)
