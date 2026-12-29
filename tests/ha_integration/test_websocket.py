"""The app's WebSocket commands (ADR-0016), inside a real Home Assistant core.

Six subjects. The device list says what the app needs, nothing the Biscuit
observed, and whether the attack master switch is on. The command path runs
the full catalogue through the integration's own gated ``async_run_command``,
so a benign command is sent and an offensive one is let through only with all
three interlocks (terms accepted, master switch, confirm echo) and is audited.
Every refusal carries the shared core's own token, never exception text. And
only an administrator may use either command.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta
from unittest.mock import patch

import pytest
from fakes import ADDRESS, Scanner
from harness import (
    MockConfigEntry,
    async_fire_time_changed,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from on_record import on_record

from custom_components.the_cookie_jar.capture import RETENTION_SECONDS
from custom_components.the_cookie_jar.const import (
    CONF_ADDRESS,
    CONF_FIRMWARE,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_MIN_RSSI,
    OPT_REGION,
)
from custom_components.the_cookie_jar.core.heard import EXPIRE_EVERY_SECONDS, KEEP_SECONDS
from custom_components.the_cookie_jar.core.scans import TOPIC_IDS
from custom_components.the_cookie_jar.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

PROXY_MAC = "AA:BB:CC:00:11:22"
ATTACK = "atk_rickroll"  # a gated command that needs no arguments
REGION = "uk_eu"


async def add_entry(hass, *, options=None, data=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Cookie C5",
        data={CONF_ADDRESS: ADDRESS, CONF_FIRMWARE: "v1.7.52", **(data or {})},
        options=options or {},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def accept_terms(hass) -> None:
    ledger = AcceptanceLedger(hass.config.config_dir)
    await hass.async_add_executor_job(
        lambda: ledger.record(device_id=ADDRESS, region=REGION, accepted_by="test")
    )


@pytest.fixture
async def entry(hass, link):
    link.connectable_scanners = [Scanner(PROXY_MAC, f"cs-1 ({PROXY_MAC})")]
    entry = await add_entry(hass)
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def device_id(hass, entry) -> str:
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def call(client, **message):
    await client.send_json_auto_id(message)
    return await client.receive_json()


# -- the device list ------------------------------------------------------------


async def test_the_list_describes_each_loaded_biscuit(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(client, type="the_cookie_jar/devices")
    assert reply["success"], reply
    [device] = reply["result"]["devices"]
    assert device == {
        "device_id": device_id(hass, entry),
        "name": "Cookie C5",
        "address": ADDRESS,
        "firmware": "v1.7.52",
        "connected": True,
        "available": device["available"],
        "connection_path": "proxy",
        "proxy": "cs-1",
        "reachability": device["reachability"],
        "seconds_since_seen": device["seconds_since_seen"],
        "released_for": 0,
        "pending": False,
        "health": {},
        "scan_state": "idle",
        "scan_known": False,  # nobody has told it anything yet
        "scan_told": "",
        "problem": "",
        "counts": {"bt": 0, "ap": 0, "sta": 0},
        "attacks_enabled": False,
        "topics": sorted(TOPIC_IDS),
    }


async def test_the_list_reports_the_attack_master_switch(hass, hass_ws_client, link):
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True})
    client = await hass_ws_client(hass)
    reply = await call(client, type="the_cookie_jar/devices")
    assert reply["result"]["devices"][0]["attacks_enabled"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_list_holds_no_observation_and_no_proxy_address(
    hass, hass_ws_client, link, entry
):
    conn = entry.runtime_data
    conn.last_bt = {"mac": "11:22:33:44:55:66", "name": "Someone's phone"}
    conn.last_ap = {"bssid": "66:55:44:33:22:11", "ssid": "HomeNet"}
    conn.counts["bt"] = 3
    client = await hass_ws_client(hass)
    reply = await call(client, type="the_cookie_jar/devices")
    text = str(reply["result"])
    for leaked in ("11:22:33:44:55:66", "Someone", "66:55:44:33:22:11", "HomeNet", PROXY_MAC):
        assert leaked not in text
    assert reply["result"]["devices"][0]["counts"]["bt"] == 3


async def test_an_unloaded_biscuit_is_not_listed(hass, hass_ws_client, link, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    reply = await call(client, type="the_cookie_jar/devices")
    assert reply["result"]["devices"] == []


# -- the command path: benign commands ------------------------------------------


@pytest.mark.parametrize(
    ("key", "written", "state"),
    [
        ("stopscan", b"CMD:stopscan:", "idle"),
        ("scan_ap", b"CMD:scanap:", "scan_ap"),
        ("sniffbt_all", b"CMD:sniffbt:type=all", "sniffbt_all"),
        # These two listen to frames and keep none of them.
        ("sniff_pwn", b"CMD:sniffpwn:", "sniff_pwn"),
        ("packetcount", b"CMD:packetcount:", "packetcount"),
    ],
)
async def test_a_benign_command_is_sent(hass, hass_ws_client, link, entry, key, written, state):
    client = await hass_ws_client(hass)
    reply = await call(
        client, type="the_cookie_jar/command", device_id=device_id(hass, entry), key=key
    )
    assert reply["success"], reply
    assert reply["result"] == {"sent": key}
    assert link.client.writes == [written]
    assert (entry.runtime_data.scan.key, entry.runtime_data.scan.known) == (state, True)
    # A benign command is not audited.
    assert on_record(hass) == []


# -- the command path: the three interlocks -------------------------------------


async def test_an_attack_runs_only_with_every_interlock_and_is_audited(hass, hass_ws_client, link):
    """Master switch on, terms accepted, confirm echoes the key: it is sent."""
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION})
    await accept_terms(hass)
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="the_cookie_jar/command",
        device_id=device_id(hass, entry),
        key=ATTACK,
        confirm=ATTACK,
    )
    assert reply["success"], reply
    assert reply["result"] == {"sent": ATTACK}
    assert link.client.writes == [b"CMD:attack:type=rickroll"]
    assert [(record["event"], record["command"]) for record in on_record(hass)] == [
        ("attempt", ATTACK),
        ("sent", ATTACK),
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("options", "accept", "confirm", "token"),
    [
        # Master switch on and terms accepted, but no confirm echo.
        ({OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION}, True, "", "attack_requires_confirm"),
        # Confirm given and terms accepted, but the master switch is off.
        ({OPT_REGION: REGION}, True, ATTACK, "attacks_disabled"),
        # Master switch on and confirm given, but the terms were never accepted.
        ({OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION}, False, ATTACK, "terms_not_accepted"),
    ],
)
async def test_an_attack_is_refused_and_audited_when_an_interlock_is_open(
    hass, hass_ws_client, link, options, accept, confirm, token
):
    entry = await add_entry(hass, options=options)
    if accept:
        await accept_terms(hass)
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="the_cookie_jar/command",
        device_id=device_id(hass, entry),
        key=ATTACK,
        confirm=confirm,
    )
    assert reply["error"] == {"code": "command_refused", "message": token}
    assert link.client.writes == []
    # The refused attempt is on the audit record.
    [record] = on_record(hass)
    assert (record["event"], record["command"], record["detail"]) == ("refused", ATTACK, token)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_an_unknown_key_is_refused(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="the_cookie_jar/command",
        device_id=device_id(hass, entry),
        key="not_a_real_key",
    )
    assert reply["error"] == {"code": "command_refused", "message": "unknown_key"}
    assert link.client.writes == []
    # An unknown key names no catalogue entry, so there is nothing to audit.
    assert on_record(hass) == []


async def test_a_command_needing_arguments_is_refused_without_them(
    hass, hass_ws_client, link, entry
):
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="the_cookie_jar/command",
        device_id=device_id(hass, entry),
        key="portal_delete",  # requires args
    )
    assert reply["error"] == {"code": "command_refused", "message": "args_required"}
    assert link.client.writes == []


# -- the command path: failures -------------------------------------------------


async def test_an_unknown_device_is_not_found(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(client, type="the_cookie_jar/command", device_id="nope", key="stopscan")
    assert reply["error"] == {"code": "not_found", "message": "unknown_device"}


async def test_an_unreachable_biscuit_is_reported_without_the_exception_text(
    hass, hass_ws_client, link, entry
):
    link.write_error = OSError("secret internal detail")
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="the_cookie_jar/command",
        device_id=device_id(hass, entry),
        key="scan_ap",
    )
    assert reply["error"] == {"code": "unreachable", "message": "send_failed"}
    assert "secret internal detail" not in str(reply)
    assert entry.runtime_data.scan.known is False


async def test_a_command_the_biscuit_rejects_is_reported_with_the_device(
    hass, hass_ws_client, link, entry
):
    """Its answer comes after the one to the command, so it is in the next list."""
    client = await hass_ws_client(hass)
    device = device_id(hass, entry)
    await call(client, type="the_cookie_jar/command", device_id=device, key="scan_ap")
    seen = []
    for line in (b"RSP:scanap:OK\n", b"RSP:scanap:ERROR:wifi_busy\n"):
        link.client.send(line)
        await hass.async_block_till_done()
        [listed] = (await call(client, type="the_cookie_jar/devices"))["result"]["devices"]
        heard = (await observations(client, hass, entry))["result"]
        for said in (listed, heard):
            seen.append((said["scan_state"], said["scan_known"], said["problem"]))
    assert seen == [("scan_ap", True, "")] * 2 + [("idle", False, "wifi_busy")] * 2
    await call(client, type="the_cookie_jar/command", device_id=device, key="stopscan")
    [listed] = (await call(client, type="the_cookie_jar/devices"))["result"]["devices"]
    assert (listed["scan_known"], listed["problem"]) == (True, "")


# -- who may use them -----------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        {"type": "the_cookie_jar/devices"},
        {"type": "the_cookie_jar/command", "device_id": "x", "key": "stopscan"},
        {"type": "the_cookie_jar/observations", "device_id": "x"},
        {"type": "the_cookie_jar/observations/clear", "device_id": "x"},
        {"type": "the_cookie_jar/capture/start", "device_id": "x"},
        {"type": "the_cookie_jar/capture/status", "device_id": "x"},
        {"type": "the_cookie_jar/capture/fetch", "device_id": "x"},
        {"type": "the_cookie_jar/capture/stop", "device_id": "x"},
        {"type": "the_cookie_jar/capture/clear", "device_id": "x"},
    ],
)
async def test_a_user_who_is_not_an_administrator_is_refused(
    hass, hass_ws_client, hass_admin_user, link, entry, message
):
    hass_admin_user.groups = []
    client = await hass_ws_client(hass)
    reply = await call(client, **message)
    assert reply["error"]["code"] == "unauthorized"
    assert link.client.writes == []


# -- the diagnostic line capture (ADR-0027) -------------------------------------


async def start_capture(client, hass, entry, **extra):
    return await call(
        client,
        type="the_cookie_jar/capture/start",
        device_id=device_id(hass, entry),
        **extra,
    )


async def capture_cmd(client, hass, entry, verb, **extra):
    return await call(
        client,
        type=f"the_cookie_jar/capture/{verb}",
        device_id=device_id(hass, entry),
        **extra,
    )


async def test_capture_records_rx_lines_and_tx_commands(hass, hass_ws_client, link, entry):
    link.answers = None  # only the lines sent below
    client = await hass_ws_client(hass)
    started = await start_capture(client, hass, entry)
    assert started["success"], started
    assert started["result"]["running"] is True

    # A line the parser would reject is still captured (raw tap before parsing).
    link.client.send(b"NOT-A-RECORD gibberish\n")
    await hass.async_block_till_done()
    # A command written to the Biscuit is captured as tx, tying output to cause.
    sent = await call(
        client, type="the_cookie_jar/command", device_id=device_id(hass, entry), key="stopscan"
    )
    assert sent["success"], sent
    await hass.async_block_till_done()

    fetched = await capture_cmd(client, hass, entry, "fetch")
    items = fetched["result"]["items"]
    assert [(i["dir"], i["line"]) for i in items] == [
        ("rx", "NOT-A-RECORD gibberish"),
        ("tx", "CMD:stopscan:"),
    ]
    assert [i["seq"] for i in items] == [1, 2]
    assert all(isinstance(i["ms"], int) and i["ms"] >= 0 for i in items)
    assert fetched["result"]["done"] is True

    stopped = await capture_cmd(client, hass, entry, "stop")
    assert stopped["result"]["running"] is False
    assert stopped["result"]["reason"] == "stopped"
    assert stopped["result"]["lines"] == 2
    # Stopping an already-stopped window is a no-op that reports the same state.
    again = await capture_cmd(client, hass, entry, "stop")
    assert again["result"]["running"] is False
    assert again["result"]["lines"] == 2


async def test_capture_refuses_a_second_window(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    assert (await start_capture(client, hass, entry))["success"]
    again = await start_capture(client, hass, entry)
    assert again["error"] == {"code": "already_running", "message": "a capture is already running"}


async def test_capture_stops_at_the_line_cap(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    assert (await start_capture(client, hass, entry, lines=2))["success"]
    link.client.send(b"one\ntwo\nthree\n")
    await hass.async_block_till_done()

    status = await capture_cmd(client, hass, entry, "status")
    assert status["result"]["running"] is False
    assert status["result"]["reason"] == "cap_reached"
    assert status["result"]["truncated"] is True
    assert status["result"]["lines"] == 2
    fetched = await capture_cmd(client, hass, entry, "fetch")
    assert [i["line"] for i in fetched["result"]["items"]] == ["one", "two"]


async def test_capture_fetch_pages_by_cursor(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    assert (await start_capture(client, hass, entry))["success"]
    link.client.send(b"a\nb\nc\n")
    await hass.async_block_till_done()

    first = await capture_cmd(client, hass, entry, "fetch", limit=2)
    assert [i["line"] for i in first["result"]["items"]] == ["a", "b"]
    assert first["result"]["done"] is False
    cursor = first["result"]["next"]
    second = await capture_cmd(client, hass, entry, "fetch", since=cursor, limit=2)
    assert [i["line"] for i in second["result"]["items"]] == ["c"]
    assert second["result"]["done"] is True


async def test_capture_clear_drops_the_lines(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    assert (await start_capture(client, hass, entry))["success"]
    link.client.send(b"keep-me-until-clear\n")
    await hass.async_block_till_done()
    await capture_cmd(client, hass, entry, "stop")

    cleared = await capture_cmd(client, hass, entry, "clear")
    assert cleared["result"]["started"] is False
    fetched = await capture_cmd(client, hass, entry, "fetch")
    assert fetched["result"]["items"] == []
    assert fetched["result"]["done"] is True


async def test_capture_ends_at_the_time_limit_and_expires(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    assert (await start_capture(client, hass, entry, seconds=1))["success"]
    link.client.send(b"captured\n")
    await hass.async_block_till_done()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    status = await capture_cmd(client, hass, entry, "status")
    assert status["result"]["running"] is False
    assert status["result"]["reason"] == "time_limit"

    # Retention drops the lines automatically once the window has ended.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=RETENTION_SECONDS + 2))
    await hass.async_block_till_done()
    expired = await capture_cmd(client, hass, entry, "status")
    assert expired["result"]["started"] is False


@pytest.mark.parametrize("verb", ["start", "status", "fetch", "stop", "clear"])
async def test_capture_unknown_device_is_not_found(hass, hass_ws_client, link, entry, verb):
    client = await hass_ws_client(hass)
    reply = await call(client, type=f"the_cookie_jar/capture/{verb}", device_id="nope")
    assert reply["error"] == {"code": "not_found", "message": "unknown_device"}


async def test_every_step_of_a_capture_is_audited(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    await start_capture(client, hass, entry, lines=1)
    await start_capture(client, hass, entry)  # refused
    link.client.send(b"one\ntwo\n")
    await hass.async_block_till_done()
    for verb in ("fetch", "fetch", "stop", "clear", "fetch"):
        await capture_cmd(client, hass, entry, verb)
    # The next window's first read is on record again.
    await start_capture(client, hass, entry)
    await capture_cmd(client, hass, entry, "fetch")

    records = on_record(hass)
    assert [(r["command"], r["event"]) for r in records] == [
        ("capture.start", "done"),
        ("capture.start", "refused"),
        ("capture.read", "done"),
        ("capture.stop", "done"),
        ("capture.clear", "done"),
        ("capture.start", "done"),
        ("capture.read", "done"),
    ]
    assert records[1]["detail"] == "already_running"
    assert records[4]["detail"] == "dropped lines=1 reason=cap_reached"
    # Who did it is known for a person who signed in; the app names them (test_audit.py).
    assert {(r["class"], r["source"], r["device"], r["user"] is None) for r in records} == {
        ("capture", "proxied", ADDRESS, False)
    }


async def test_a_capture_is_on_record_before_it_opens(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    running = []

    async def audit(*_args, **_kwargs):
        running.append(entry.runtime_data.capture.running)

    with patch("custom_components.the_cookie_jar._async_audit", audit):
        assert (await start_capture(client, hass, entry))["success"]
    assert running == [False]


async def test_a_capture_does_not_open_on_an_unloaded_entry(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    conn = entry.runtime_data

    async def audit(*_args, **_kwargs):
        await hass.config_entries.async_unload(entry.entry_id)

    with patch("custom_components.the_cookie_jar._async_audit", audit):
        reply = await start_capture(client, hass, entry)
    assert reply["error"]["code"] == "not_found"
    assert conn.capture.running is False


# -- what a Biscuit has heard lately (ADR-0028) ---------------------------------

PHONE = "11:22:33:44:55:66"


async def observations(client, hass, entry, **extra):
    return await call(
        client,
        type="the_cookie_jar/observations",
        device_id=device_id(hass, entry),
        **extra,
    )


async def test_the_observations_list_each_device_heard(hass, hass_ws_client, link, entry):
    link.client.send(
        f"DATA:AP:Home,66:55:44:33:22:11,36,-50,[WPA2_PSK]\nDATA:BT:Speaker,{PHONE},-60,BLE\n"
        f"DATA:BT:Speaker,{PHONE},-55,BLE\nDATA:STA:{PHONE},66:55:44:33:22:11,36,2\n".encode()
    )
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    reply = await observations(client, hass, entry)
    assert reply["success"], reply
    result = reply["result"]
    assert (result["total"], result["connected"], result["scan_state"]) == (3, True, "idle")
    station, speaker, network = result["items"]
    assert (network["kind"], network["id"], network["name"]) == ("ap", "66:55:44:33:22:11", "Home")
    assert (network["channel"], network["band"], network["detail"]) == (36, "5GHz", "[WPA2_PSK]")
    assert (speaker["kind"], speaker["name"], speaker["seen"]) == ("bt", "Speaker", 2)
    assert (speaker["rssi"], speaker["best"]) == (-55, -55)
    assert (station["kind"], station["network"], station["rssi"]) == ("sta", network["id"], 2)
    assert (station["channel"], station["band"]) == (36, "5GHz")
    # The entry's MAC privacy (hashed by default) holds here as in the entities.
    assert PHONE not in str(result)
    assert speaker["id"] == entry.runtime_data.last_bt["id"] == station["id"]


async def test_the_observations_say_what_a_client_asks_for_and_what_was_found(
    hass, hass_ws_client, link, entry
):
    client_mac, network = "02:00:00:00:00:01", "02:00:00:00:00:AA"
    asked = ["First", "Second", "Second", "", "Third, Floor", "Fourth"]
    link.client.send(
        "".join(
            [
                f"DATA:DEAUTH:{network},FF:FF:FF:FF:FF:FF,{network},6,-60,deauth\n",
                f"DATA:DEAUTH:{network},{client_mac},{network},6,-61,disassoc\n",
                f"DATA:NYANBOX:{client_mac},Badge,-62,4,1.2,Novice,name,1\n",
                *(f"DATA:PROBE:{client_mac},{name},11,-63\n" for name in asked),
                "DATA:STATS:25,6,3,180,1,-91,-38\n",
            ]
        ).encode()
    )
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    result = (await observations(client, hass, entry))["result"]

    asking, badge, to_one, to_all = result["items"]
    assert (asking["kind"], asking["seen"], asking["channel"]) == ("sta", 6, 11)
    # The last three names, newest first, each once.
    assert asking["asks"] == ["Fourth", "Third, Floor", "Second"]
    assert (badge["kind"], badge["what"], badge["name"]) == ("find", "nyanbox", "Badge")
    assert badge["detail"] == "level 4, Novice, 1.2, jammer unlocked"
    assert badge["asks"] == []
    for item, detail in ((to_all, "deauth all"), (to_one, "disassoc one")):
        assert (item["kind"], item["what"], item["detail"]) == ("find", "disconnect", detail)
        assert item["network"] == item["id"] == network
    # Neither whose device it is nor which one a frame was for.
    assert client_mac not in str(result)

    frames = result["frames"]
    assert (frames["beacons"], frames["eapol"], frames["weakest"]) == (25, 1, -91)
    await call(client, type="the_cookie_jar/observations/clear", device_id=device_id(hass, entry))
    cleared = (await observations(client, hass, entry))["result"]
    assert (cleared["items"], cleared["frames"]) == ([], None)


async def test_the_observations_can_be_limited_and_cleared(hass, hass_ws_client, link, entry):
    link.client.send(
        b"".join(b"DATA:BT:n%d,00:00:00:00:00:%02X,-60,BLE\n" % (i, i) for i in range(5))
    )
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    reply = await observations(client, hass, entry, limit=2)
    assert [i["name"] for i in reply["result"]["items"]] == ["n4", "n3"]
    assert reply["result"]["total"] == 5
    for limit in (0, 301, "2"):
        assert (await observations(client, hass, entry, limit=limit))["error"]["code"] == (
            "invalid_format"
        )
    cleared = await call(
        client, type="the_cookie_jar/observations/clear", device_id=device_id(hass, entry)
    )
    assert cleared["result"] == {"cleared": True}
    assert (await observations(client, hass, entry))["result"]["items"] == []
    # The counts are of the scan, not of the list.
    assert entry.runtime_data.counts["bt"] == 5


async def test_the_observations_leave_out_what_is_too_weak(hass, hass_ws_client, link):
    entry = await add_entry(hass, options={OPT_MIN_RSSI: -70})
    link.client.send(f"DATA:BT:Far,{PHONE},-71,BLE\n".encode())
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    assert (await observations(client, hass, entry))["result"]["items"] == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_observations_of_a_biscuit_that_is_gone(hass, hass_ws_client, link, entry):
    link.client.send(f"DATA:BT:Speaker,{PHONE},-55,BLE\n".encode())
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    gone = device_id(hass, entry)
    for kind in ("observations", "observations/clear"):
        reply = await call(client, type=f"the_cookie_jar/{kind}", device_id="nope")
        assert reply["error"] == {"code": "not_found", "message": "unknown_device"}
    # Loaded again, it starts with nothing: the list was in memory only.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    reply = await call(client, type="the_cookie_jar/observations", device_id=gone)
    assert reply["result"]["items"] == []


async def test_a_channel_that_does_not_fit_in_json_does_not_break_the_list(
    hass, hass_ws_client, link, entry
):
    """Home Assistant's JSON takes 64-bit integers only; the text comes off the air."""
    link.client.send(b"DATA:AP:x,66:55:44:33:22:11," + b"9" * 30 + b",-50,[OPEN]\n")
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    reply = await observations(client, hass, entry)
    assert reply["success"], reply
    assert reply["result"]["items"] == []


async def test_the_observations_are_forgotten_in_time_with_nobody_asking(hass, link, entry):
    """The scan is over and no page is open: the names leave the memory all the same."""
    link.client.send(f"DATA:BT:Speaker,{PHONE},-55,BLE\n".encode())
    await hass.async_block_till_done()
    table = entry.runtime_data.heard
    assert len(table._entries) == 1
    start = time.monotonic()
    with patch.object(table, "_clock", lambda: start + KEEP_SECONDS + 1):
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(seconds=EXPIRE_EVERY_SECONDS + 1)
        )
        await hass.async_block_till_done()
        assert not table._entries


async def test_nothing_is_left_running_for_an_entry_that_is_unloaded(hass, link, entry):
    calls = []
    entry.runtime_data.heard.expire = lambda: calls.append(1)
    minute = timedelta(seconds=EXPIRE_EVERY_SECONDS + 1)
    async_fire_time_changed(hass, dt_util.utcnow() + minute)
    await hass.async_block_till_done()
    assert calls == [1]
    assert await hass.config_entries.async_unload(entry.entry_id)
    async_fire_time_changed(hass, dt_util.utcnow() + 3 * minute)
    await hass.async_block_till_done()
    assert calls == [1]


async def test_the_observations_say_why_a_command_came_to_nothing(
    hass, hass_ws_client, link, entry
):
    client = await hass_ws_client(hass)
    # Without the address a Biscuit may put in it.
    for said, shown in (
        (f"busy with {PHONE}", "busy with (address)"),
        (f"deauth:{PHONE}", "deauth:(address)"),
        (f"{PHONE}: timeout", "(address): timeout"),
    ):
        link.client.send(f"ERROR:{said}\n".encode())
        await hass.async_block_till_done()
        assert (await observations(client, hass, entry))["result"]["problem"] == shown
        # What an entity shows is kept by the recorder, and anybody can read it.
        states = json.dumps([state.as_dict() for state in hass.states.async_all()], default=str)
        assert "biscuit_error" in states
        assert "busy with" not in states and "deauth" not in states
    # A new command starts afresh.
    sent = await call(
        client, type="the_cookie_jar/command", device_id=device_id(hass, entry), key="scan_all"
    )
    assert sent["success"], sent
    assert (await observations(client, hass, entry))["result"]["problem"] == ""
