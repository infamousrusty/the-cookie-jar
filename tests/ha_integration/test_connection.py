"""The connection to one Biscuit, exercised inside a real Home Assistant core.

Two subjects: the notify path does a bounded amount of work for whatever a
Biscuit sends, and the connection's life cycle never leaves a client behind
(the Biscuit accepts a single central, so a leaked client locks it out).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from unittest.mock import patch

import pytest
from fakes import ADDRESS, Scanner, ScannerDevice
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.the_cookie_jar import coordinator
from custom_components.the_cookie_jar.const import (
    STALE_AFTER_SECONDS,
    UPDATE_COOLDOWN_SECONDS,
)
from custom_components.the_cookie_jar.coordinator import (
    BiscuitConnection,
    BiscuitUnreachableError,
    Reachability,
)
from custom_components.the_cookie_jar.core.identity import MacMode
from custom_components.the_cookie_jar.core.stream import MAX_LINE_BYTES, TIME_SYNC_MIN_INTERVAL

KEY = bytes(range(32))
BT_LINE = b"DATA:BT:Tag,11:22:33:44:55:66,-60,BLE\n"
AP_LINE = b"DATA:AP:Home,10:20:30:40:50:60,6,-50,WPA2\n"


_made: list[BiscuitConnection] = []


@pytest.fixture(autouse=True)
async def _close_connections(hass):
    """Disconnect what a test left connected, as unloading the entry would.

    The harness fails a test that leaves a timer behind, which is also how
    these tests show that a disconnect cancels the update cool-down.
    """
    yield
    while _made:
        await _made.pop().async_disconnect()


def make(hass, **kwargs) -> BiscuitConnection:
    kwargs.setdefault("mac_hash_key", KEY)
    conn = BiscuitConnection(hass, ADDRESS, **kwargs)
    _made.append(conn)
    return conn


async def connected(hass, link, **kwargs) -> BiscuitConnection:
    conn = make(hass, **kwargs)
    await conn.async_connect()
    return conn


async def cooldown(hass) -> None:
    """Let the entity-update cool-down elapse."""
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=UPDATE_COOLDOWN_SECONDS + 0.1)
    )
    await hass.async_block_till_done()


# -- construction -------------------------------------------------------------


@pytest.mark.parametrize("key", [b"", b"x" * 15])
def test_hashed_mode_without_a_usable_key_is_refused_at_set_up(hass, key):
    with pytest.raises(ValueError, match="secret key"):
        BiscuitConnection(hass, ADDRESS, mac_mode=MacMode.HASHED, mac_hash_key=key)


@pytest.mark.parametrize("mode", [MacMode.RAW, MacMode.TRUNCATED])
def test_modes_that_do_not_hash_need_no_key(hass, mode):
    assert BiscuitConnection(hass, ADDRESS, mac_mode=mode).mac_mode is mode


# -- notify path: content -----------------------------------------------------


async def test_a_bluetooth_observation_is_counted_and_pseudonymised(hass, link):
    conn = await connected(hass, link)
    link.client.send(BT_LINE)
    assert conn.counts["bt"] == 1
    assert conn.line_errors == 0
    shown = conn.last_bt["id"]
    assert len(shown) == 24
    assert "11:22:33" not in shown
    assert int(shown, 16) >= 0  # hex digest, not the address


async def test_a_line_split_across_notifications_is_joined(hass, link):
    conn = await connected(hass, link)
    link.client.send(BT_LINE[:17])
    assert conn.counts["bt"] == 0
    link.client.send(BT_LINE[17:])
    assert conn.counts["bt"] == 1


async def test_a_character_split_across_notifications_survives(hass, link):
    conn = await connected(hass, link)
    line = "DATA:AP:Zoë,10:20:30:40:50:60,6,-50,WPA2\n".encode()
    cut = line.index("ë".encode()) + 1
    link.client.send(line[:cut])
    link.client.send(line[cut:])
    assert conn.last_ap["ssid"] == "Zoë"


async def test_several_lines_in_one_notification_are_all_handled(hass, link):
    conn = await connected(hass, link)
    link.client.send(BT_LINE + AP_LINE + b"ERROR:low battery\n")
    assert (conn.counts["bt"], conn.counts["ap"]) == (1, 1)
    assert conn.last_error == "low battery"


async def test_weak_bluetooth_observations_are_filtered_and_stations_counted(hass, link):
    conn = await connected(hass, link, min_rssi=-70)
    link.client.send(b"DATA:BT:Far,11:22:33:44:55:66,-71,BLE\n")
    link.client.send(b"DATA:BT:Near,11:22:33:44:55:67,-70,BLE\n")
    link.client.send(b"DATA:STA:AA:AA:AA:AA:AA:01,-50\n")
    assert conn.counts["bt"] == 1
    assert conn.last_bt["name"] == "Near"
    assert conn.counts["sta"] == 1


# -- notify path: bounds ------------------------------------------------------


async def test_a_newline_free_flood_is_dropped_and_the_stream_recovers(hass, link):
    conn = await connected(hass, link)
    for _ in range(200):
        link.client.send(b"A" * 240)
    assert conn._lines.pending <= MAX_LINE_BYTES
    link.client.send(b"DATA:BT:Forged,11:22:33:44:55:66,-60,BLE\n")  # tail of the flood
    assert conn.counts["bt"] == 0
    link.client.send(BT_LINE)
    assert conn.counts["bt"] == 1
    assert conn.health_snapshot()["dropped_lines"] == 1


async def test_a_line_that_cannot_be_processed_does_not_abort_the_batch(hass, link, caplog):
    conn = await connected(hass, link)
    real = coordinator.pseudonymise

    def faulty(mac, mode, key):
        if mac.startswith("DE:AD"):
            raise RuntimeError("boom")
        return real(mac, mode, key)

    coordinator.pseudonymise, restore = faulty, coordinator.pseudonymise
    try:
        with caplog.at_level(logging.WARNING, logger=coordinator.__name__):
            link.client.send(b"DATA:BT:Bad,DE:AD:00:00:00:01,-60,BLE\n" + BT_LINE + AP_LINE)
    finally:
        coordinator.pseudonymise = restore
    assert conn.line_errors == 1
    assert (conn.counts["bt"], conn.counts["ap"]) == (1, 1)  # the rest of the batch
    [record] = [r for r in caplog.records if "could not process" in r.message]
    assert "RuntimeError" in record.message
    assert "DE:AD" not in record.message  # the untrusted line is never logged


async def test_processing_failures_are_logged_at_a_bounded_rate(hass, link, clock, caplog):
    conn = await connected(hass, link)

    def always_fails(*_args):
        raise RuntimeError("boom")

    coordinator.pseudonymise, restore = always_fails, coordinator.pseudonymise
    try:
        with caplog.at_level(logging.WARNING, logger=coordinator.__name__):
            for _ in range(500):
                link.client.send(BT_LINE)
            assert conn.line_errors == 500
            assert sum("could not process" in r.message for r in caplog.records) == 1
            clock.advance(61)
            link.client.send(BT_LINE)
            assert sum("could not process" in r.message for r in caplog.records) == 2
    finally:
        coordinator.pseudonymise = restore


async def test_entity_updates_are_coalesced_while_notifications_stream_in(hass, link):
    conn = await connected(hass, link)
    updates = []
    conn.add_listener(lambda: updates.append(conn.counts["bt"]))

    for _ in range(300):
        link.client.send(BT_LINE)
    assert updates == [1]  # the first notification is shown at once

    await cooldown(hass)
    assert updates == [1, 300]  # everything else in one update, with final values

    await cooldown(hass)
    assert updates == [1, 300]  # nothing owed once the stream stops


async def test_after_a_quiet_spell_the_next_update_is_immediate_again(hass, link):
    conn = await connected(hass, link)
    updates = []
    conn.add_listener(lambda: updates.append(conn.counts["bt"]))
    link.client.send(BT_LINE)
    await cooldown(hass)
    link.client.send(BT_LINE)
    assert updates == [1, 2]


async def test_one_faulty_listener_does_not_starve_the_others(hass, link, caplog):
    conn = await connected(hass, link)
    seen = []

    def faulty():
        raise RuntimeError("entity fault")

    conn.add_listener(faulty)
    conn.add_listener(lambda: seen.append(True))
    with caplog.at_level(logging.ERROR, logger=coordinator.__name__):
        conn.set_scan_state("wifi")
    assert seen == [True]
    assert any("entity update" in r.message for r in caplog.records)


async def test_a_removed_listener_is_no_longer_called(hass, link):
    conn = await connected(hass, link)
    seen = []
    remove = conn.add_listener(lambda: seen.append(True))
    remove()
    remove()  # idempotent
    conn.set_scan_state("wifi")
    assert seen == []


# -- time requests ------------------------------------------------------------


async def test_repeated_time_requests_get_one_reply_per_interval(hass, link, clock):
    conn = await connected(hass, link)
    for _ in range(200):
        link.client.send(b"TIME:REQUEST:\n")
    await hass.async_block_till_done()
    assert len(link.client.writes) == 1
    assert link.client.writes[0].startswith(b"TIME:SYNC:")
    assert conn._time_sync_gate.suppressed == 199

    clock.advance(TIME_SYNC_MIN_INTERVAL)
    link.client.send(b"TIME:REQUEST:\n")
    await hass.async_block_till_done()
    assert len(link.client.writes) == 2


async def test_a_new_connection_gets_its_time_request_answered_at_once(hass, link, clock):
    conn = await connected(hass, link)
    link.client.send(b"TIME:REQUEST:\n")
    await hass.async_block_till_done()
    link.drop()
    await conn.async_connect()  # a rebooted Biscuit has lost its clock
    link.client.send(b"TIME:REQUEST:\n")
    await hass.async_block_till_done()
    assert len(link.clients[1].writes) == 1


async def test_a_time_reply_never_reopens_a_closed_connection(hass, link):
    conn = await connected(hass, link)
    await conn.async_disconnect()
    await conn._send_time_sync()  # a reply that was still queued at unload
    assert len(link.clients) == 1
    assert link.clients[0].writes == []
    assert conn.connected is False


async def test_a_failed_time_reply_is_not_fatal(hass, link):
    conn = await connected(hass, link)
    link.write_error = OSError("link busy")
    link.client.send(b"TIME:REQUEST:\n" + BT_LINE)
    await hass.async_block_till_done()
    assert conn.counts["bt"] == 1
    assert conn.connected is True


# -- connection life cycle ----------------------------------------------------


async def test_concurrent_connects_open_one_client(hass, link):
    conn = make(hass)
    link.hold = asyncio.Event()
    first = asyncio.create_task(conn.async_connect())
    second = asyncio.create_task(conn.async_connect())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert link.establishing == 1  # the second waits for the first
    link.hold.set()
    await asyncio.gather(first, second)
    assert len(link.clients) == 1
    assert conn.connected is True


async def test_an_unreachable_device_is_counted_and_reported(hass, link):
    conn = make(hass)
    assert conn.health_snapshot()["reachability"] == "unknown"
    link.reachable = False
    with pytest.raises(RuntimeError, match="not reachable") as raised:
        await conn.async_connect()
    assert isinstance(raised.value, BiscuitUnreachableError)
    assert raised.value.reachability is Reachability.NOT_SEEN
    assert "no Bluetooth adapter or proxy currently hears it" in str(raised.value)
    assert conn.connect_failures == 1
    assert conn.health_snapshot()["reachability"] == "not_seen"
    assert link.clients == []


async def test_a_device_only_a_passive_proxy_hears_is_reported_as_such(hass, link):
    """A proxy without active connections forwards advertisements and offers
    no connection: the failure must name that cause and the scanner."""
    conn = make(hass)
    link.reachable = False
    link.passive_scanners = [Scanner("AA:BB:CC:00:00:09", "passive-proxy")]
    with pytest.raises(BiscuitUnreachableError, match="not reachable") as raised:
        await conn.async_connect()
    assert raised.value.reachability is Reachability.PASSIVE_ONLY
    assert raised.value.scanners == ("passive-proxy",)
    assert "passive-proxy" in str(raised.value)
    assert "active: true" in str(raised.value)
    assert conn.connect_failures == 1
    assert conn.health_snapshot()["reachability"] == "passive_only"
    assert link.establishing == 0  # no connection was attempted

    link.reachable = True  # the proxy now offers active connections
    await conn.async_connect()
    assert conn.health_snapshot()["reachability"] == "connectable"


async def test_a_passive_scanner_that_cannot_be_named_is_still_reported(hass, link):
    conn = make(hass)
    link.reachable = False
    link.passive_scanners = [Scanner("AA:BB:CC:00:00:09")]
    with (
        patch.object(
            coordinator.bluetooth, "async_scanner_devices_by_address", side_effect=RuntimeError
        ),
        pytest.raises(BiscuitUnreachableError) as raised,
    ):
        await conn.async_connect()
    assert raised.value.reachability is Reachability.PASSIVE_ONLY
    assert raised.value.scanners == ()
    assert "a passive scanner" in str(raised.value)


async def test_a_failed_connection_attempt_is_counted_and_can_be_retried(hass, link):
    conn = make(hass)
    link.establish_error = TimeoutError("no response")
    with pytest.raises(TimeoutError):
        await conn.async_connect()
    assert (conn.connected, conn.connect_failures, link.clients) == (False, 1, [])

    link.establish_error = None
    await conn.async_connect()
    assert conn.connected is True


async def test_a_failed_subscribe_releases_the_client(hass, link):
    conn = make(hass)
    link.subscribe_error = OSError("characteristic not found")
    with pytest.raises(OSError, match="characteristic"):
        await conn.async_connect()
    assert link.client.closed is True  # the single central slot is given back
    assert conn.connected is False
    assert conn.connect_failures == 1

    link.subscribe_error = None
    await conn.async_connect()
    assert conn.connected is True
    assert len(link.clients) == 2


async def test_a_drop_while_subscribing_is_a_failed_connect(hass, link):
    conn = make(hass)
    link.drop_while_subscribing = True
    with pytest.raises(RuntimeError, match="disconnected while subscribing"):
        await conn.async_connect()
    assert conn.connected is False
    assert conn.connect_failures == 1


async def test_a_dropped_link_is_noticed_and_the_next_command_reconnects(hass, link):
    conn = await connected(hass, link)
    conn.set_scan_state("wifi")
    updates = []
    conn.add_listener(lambda: updates.append(conn.connected))

    link.drop()
    assert conn.connected is False
    assert conn.is_available() is False
    assert conn.scan_state == "idle"
    assert updates == [False]

    await conn.async_send("CMD:stopscan:")
    assert len(link.clients) == 2
    assert link.clients[1].writes == [b"CMD:stopscan:"]
    assert link.clients[0].writes == []
    assert conn.connected is True


async def test_a_drop_reported_for_an_old_client_is_ignored(hass, link):
    conn = await connected(hass, link)
    await conn.async_disconnect()
    await conn.async_connect()
    link.drop(link.clients[0])  # late callback for the client we already closed
    assert conn.connected is True
    assert conn._client is link.clients[1]


async def test_disconnect_closes_the_client_and_tells_the_entities(hass, link):
    conn = await connected(hass, link)
    updates = []
    conn.add_listener(lambda: updates.append(conn.connected))
    await conn.async_disconnect()
    assert (link.client.unsubscribed, link.client.closed) == (True, True)
    assert conn.connected is False
    assert updates == [False]


async def test_disconnect_completes_when_the_link_is_already_gone(hass, link):
    conn = await connected(hass, link)
    link.close_error = OSError("not connected")
    await conn.async_disconnect()  # best-effort teardown must not raise
    assert conn.connected is False
    assert conn._client is None


async def test_an_unload_during_a_connect_leaves_nothing_connected(hass, link):
    conn = make(hass)
    link.hold = asyncio.Event()
    connecting = asyncio.create_task(conn.async_connect())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    unloading = asyncio.create_task(conn.async_disconnect())
    await asyncio.sleep(0)
    link.hold.set()
    await asyncio.gather(connecting, unloading)
    assert conn.connected is False
    assert link.client.closed is True


async def test_a_pending_update_is_not_delivered_after_disconnect(hass, link):
    conn = await connected(hass, link)
    updates = []
    conn.add_listener(lambda: updates.append(conn.connected))
    link.client.send(BT_LINE)
    link.client.send(BT_LINE)  # owes a merged update
    await conn.async_disconnect()
    await cooldown(hass)
    assert updates == [True, False]  # nothing after the disconnect itself


async def test_a_late_notification_from_a_closed_client_is_ignored(hass, link):
    conn = await connected(hass, link)
    old = link.client
    await conn.async_disconnect()
    old.send(BT_LINE)
    assert conn.counts["bt"] == 0


async def test_a_partial_line_is_not_carried_into_the_next_connection(hass, link):
    conn = await connected(hass, link)
    link.client.send(b"ERROR:from the old li")
    link.drop()
    await conn.async_connect()
    link.client.send(b"ERROR:fresh\n")
    assert conn.last_error == "fresh"


async def test_sending_without_a_reachable_device_fails_cleanly(hass, link):
    conn = make(hass)
    link.reachable = False
    with pytest.raises(RuntimeError, match="not reachable"):
        await conn.async_send("CMD:stopscan:")


# -- health -------------------------------------------------------------------


async def test_staleness_follows_the_monotonic_clock_not_the_wall_clock(hass, link, clock):
    conn = await connected(hass, link)
    link.client.send(BT_LINE)
    clock.wall += 86_400  # wall clock stepped forward a day
    assert conn.seconds_since_seen() == 0.0
    assert conn.is_available() is True
    clock.wall -= 2 * 86_400  # and back
    assert conn.seconds_since_seen() == 0.0

    clock.mono += STALE_AFTER_SECONDS - 1
    assert conn.is_available() is True
    clock.mono += 1
    assert conn.is_available() is False
    link.client.send(BT_LINE)
    assert conn.is_available() is True


@pytest.mark.parametrize(
    ("scanner", "path", "source"),
    [
        (Scanner("hci0", "hci0 (00:00:00:00:00:01)"), "local", "hci0 (00:00:00:00:00:01)"),
        (Scanner("AA:BB:CC:00:00:09", "esphome-proxy"), "proxy", "esphome-proxy"),
        (Scanner("AA:BB:CC:00:00:09"), "proxy", "AA:BB:CC:00:00:09"),
        (Scanner(""), "unknown", "unknown"),
    ],
)
async def test_the_connection_path_names_the_scanner_that_reaches_the_biscuit(
    hass, link, scanner, path, source
):
    with patch.object(
        coordinator.bluetooth,
        "async_scanner_devices_by_address",
        return_value=[ScannerDevice(scanner)],
    ):
        conn = await connected(hass, link)
    assert (conn.connection_path, conn.connection_source) == (path, source)


async def test_a_failing_scanner_lookup_does_not_break_the_connection(hass, link):
    with patch.object(
        coordinator.bluetooth, "async_scanner_devices_by_address", side_effect=RuntimeError
    ):
        conn = await connected(hass, link)
    assert conn.connected is True
    assert conn.connection_path == "unknown"


async def test_never_connected_reports_no_last_seen(hass, link):
    conn = make(hass)
    assert conn.seconds_since_seen() is None
    assert conn.is_available() is False
    assert conn.health_snapshot()["seconds_since_seen"] is None


async def test_health_snapshot_reports_the_stream_counters(hass, link):
    conn = await connected(hass, link)
    link.client.send(b"A" * (MAX_LINE_BYTES + 1) + b"\n" + BT_LINE)
    snapshot = conn.health_snapshot()
    assert snapshot["dropped_lines"] == 1
    assert snapshot["line_errors"] == 0
    assert snapshot["counts"] == {"bt": 1}
    assert snapshot["connected"] is True
