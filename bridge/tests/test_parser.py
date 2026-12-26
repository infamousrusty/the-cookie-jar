"""Unit tests for the Biscuit protocol parser and identity handling.

Run: cd bridge && python -m pytest -q
These tests require no hardware or network.
"""

from dataclasses import replace

import pytest

from biscuit_bridge.identity import (
    MacMode,
    is_locally_administered,
    oui,
    pseudonymise,
)
from biscuit_bridge.parser import (
    APObservation,
    BTObservation,
    Detection,
    DisconnectObservation,
    ErrorFrame,
    FrameCounts,
    ProbeObservation,
    RspFrame,
    STAObservation,
    StatusFrame,
    Telemetry,
    TimeRequest,
    Unknown,
    parse_line,
)

# -- BT observation records (DATA:BT:Name,MAC,RSSI,Type[,PayloadHex]) -------


def test_basic_ble_record():
    r = parse_line("DATA:BT:JBL Flip,AA:BB:CC:DD:EE:FF,-67,BLE")
    assert isinstance(r, BTObservation)
    assert r.mac == "AA:BB:CC:DD:EE:FF"
    assert r.rssi == -67
    assert r.dev_type == "BLE"
    assert r.name == "JBL Flip"
    assert r.payload_hex is None
    assert r.is_known_type


def test_bt_record_with_payload():
    r = parse_line("DATA:BT:Tag,11:22:33:44:55:66,-42,BLE,0201061aff4c00")
    assert isinstance(r, BTObservation)
    assert r.dev_type == "BLE"
    assert r.payload_hex == "0201061aff4c00"


def test_bt_classic_and_types():
    r = parse_line("DATA:BT:Speaker,11:22:33:44:55:66,-42,CLASSIC")
    assert isinstance(r, BTObservation)
    assert r.dev_type == "CLASSIC"


def test_empty_name_allowed():
    r = parse_line("DATA:BT:,00:11:22:33:44:55,-50,MESHTASTIC")
    assert isinstance(r, BTObservation)
    assert r.name == ""


def test_crlf_and_whitespace_tolerated():
    r = parse_line("  DATA:BT:X,00:11:22:33:44:55,-50,AXON  \r\n")
    assert isinstance(r, BTObservation)
    assert r.dev_type == "AXON"


@pytest.mark.parametrize(
    "line,reason",
    [
        ("DATA:BT:name,NOTAMAC,-50,BLE", "bad_mac"),
        ("DATA:BT:name,00:11:22:33:44:55,notanint,BLE", "bad_rssi"),
        ("DATA:BT:name,00:11:22:33:44:55,30,BLE", "rssi_out_of_range"),
        ("DATA:BT:name,00:11:22:33:44:55,-50,", "empty_type"),
        ("DATA:BT:onlyonefield", "too_few_fields"),
        # No name field at all, and a record that ends before its type.
        ("DATA:BT:00:11:22:33:44:55,-50,BLE,0201", "bad_mac"),
        ("DATA:BT:a,b,00:11:22:33:44:55,-50", "too_few_fields"),
    ],
)
def test_malformed_bt_records(line, reason):
    r = parse_line(line)
    assert isinstance(r, Unknown)
    assert r.reason == reason


@pytest.mark.parametrize(
    "name",
    [
        "Smith, kitchen",
        ",",
        "a,,b,",
        # A name made to look like a record of another device.
        "x,AA:BB:CC:DD:EE:FF,-10,BLE",
    ],
)
@pytest.mark.parametrize(
    ("tail", "payload_hex"), [("", None), (",0201", "0201"), (",,SF=01", None), (",02,SF=01", "02")]
)
def test_bt_name_with_commas_is_read_whole(name, tail, payload_hex):
    r = parse_line(f"DATA:BT:{name},00:11:22:33:44:55,-50,BLE{tail}")
    assert isinstance(r, BTObservation)
    assert (r.name, r.mac, r.rssi) == (name, "00:11:22:33:44:55", -50)
    assert (r.dev_type, r.payload_hex) == ("BLE", payload_hex)


# -- Wi-Fi AP records (DATA:AP:SSID,BSSID,Channel,RSSI,Security) ------------


def test_ap_record_2ghz_and_5ghz():
    r = parse_line("DATA:AP:ExampleNet,AA:BB:CC:00:11:22,149,-43,[WPA2_WPA3_PSK]")
    assert isinstance(r, APObservation)
    assert r.ssid == "ExampleNet"
    assert r.bssid == "AA:BB:CC:00:11:22"
    assert r.channel == 149
    assert r.rssi == -43
    assert r.band == "5GHz"

    r2 = parse_line("DATA:AP:ExampleNet,AA:BB:CC:00:11:23,6,-41,[WPA2_PSK]")
    assert isinstance(r2, APObservation)
    assert r2.band == "2.4GHz"


def test_ap_ssid_with_comma_preserved():
    # SSID may contain commas; fixed trailing fields are split from the right.
    r = parse_line("DATA:AP:Cafe, The,AA:BB:CC:00:11:22,36,-55,[WPA2_PSK]")
    assert isinstance(r, APObservation)
    assert r.ssid == "Cafe, The"
    assert r.channel == 36


def test_ap_hidden_ssid_empty():
    r = parse_line("DATA:AP:,AA:BB:CC:00:11:24,11,-72,[WPA2_PSK]")
    assert isinstance(r, APObservation)
    assert r.ssid == ""


def test_ap_bad_bssid():
    r = parse_line("DATA:AP:x,NOTAMAC,6,-50,[OPEN]")
    assert isinstance(r, Unknown)
    assert r.reason == "bad_bssid"


# -- Station records (DATA:STA:) -------------------------------------------


STATION = "02:00:00:00:00:0a"
NETWORK = "02:00:00:00:01:0b"


def station(line: str) -> tuple:
    r = parse_line("DATA:STA:" + line)
    assert isinstance(r, STAObservation), r
    return r.mac, r.bssid, r.channel, r.rssi


def test_sta_record_is_station_network_channel_signal():
    assert station(f"{STATION},{NETWORK},6,-60") == (STATION.upper(), NETWORK.upper(), 6, -60)


@pytest.mark.parametrize(
    ("channel", "band"), [(1, "2.4GHz"), (14, "2.4GHz"), (36, "5GHz"), (124, "5GHz")]
)
def test_sta_band_follows_the_channel(channel, band):
    r = parse_line(f"DATA:STA:{STATION},{NETWORK},{channel},-60")
    assert (r.channel, r.band) == (channel, band)


@pytest.mark.parametrize(
    "bssid", ["", "none", "00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF", "01:00:5E:00:00:01"]
)
def test_sta_without_one_network_has_none(bssid):
    assert station(f"{STATION},{bssid},6,-60") == (STATION.upper(), None, 6, -60)


@pytest.mark.parametrize(
    ("numbers", "expected"),
    [
        ("6,2", (6, 2)),
        ("6,20", (6, 20)),
        ("6,21", (6, None)),
        ("6,-121", (6, None)),
        ("256,-60", (None, -60)),
        ("x,-60", (None, -60)),
        ("6,x", (6, None)),
        ("6,-60,later", (6, -60)),
    ],
)
def test_a_field_that_cannot_be_read_does_not_lose_the_station(numbers, expected):
    assert station(f"{STATION},{NETWORK},{numbers}") == (
        STATION.upper(),
        NETWORK.upper(),
        *expected,
    )


@pytest.mark.parametrize(
    ("record", "mac", "rssi"),
    [
        (f"{STATION},-60", STATION.upper(), -60),
        (f"{STATION},{NETWORK},-60", STATION.upper(), -60),
        (f"{STATION},{NETWORK},6", STATION.upper(), None),  # a channel is no signal
        (f"x,{STATION},6,-60", STATION.upper(), -60),
        ("x,y", None, None),
    ],
)
def test_a_sta_record_in_another_layout_keeps_what_is_certain(record, mac, rssi):
    r = parse_line("DATA:STA:" + record)
    assert (r.mac, r.bssid, r.channel, r.band, r.rssi) == (mac, None, None, "", rssi)


def test_a_transmitter_beside_the_device_reads_above_zero():
    assert parse_line(f"DATA:AP:x,{NETWORK},6,2,[OPEN]").rssi == 2
    assert parse_line(f"DATA:BT:x,{STATION},20,BLE").rssi == 20
    assert parse_line(f"DATA:AP:x,{NETWORK},6,21,[OPEN]").reason == "rssi_out_of_range"


# -- What the listening scans report ----------------------------------------

EVERYONE = "ff:ff:ff:ff:ff:ff"
UUID = "0a0b0c0d-0000-4000-8000-00000000000f"

# One of each, without the fields that may be missing.
RECORDS = {
    "BEACON": f"Net,{STATION},6,-60,[OPEN]",
    "PROBE": f"{STATION},Net,6,-60",
    "DEAUTH": f"{STATION},{EVERYONE},{NETWORK},6,-60,deauth",
    "PWN": f"Rex,{STATION},6,-60,pwnagotchi,12",
    "PINE": f"Net,{STATION},6,-60,oui",
    "FLOCK": f"{STATION},Camera,-60,SN1,name",
    "FLOCKSIG": f"{STATION},-60,6,WIE4,FY1",
    "META": f"{STATION},Glasses,-60,01AB,company",
    "NYANBOX": f"{STATION},Badge,-60,7,1.2,Novice,1,0",
    "BISCUIT": f"{STATION},Kitchen,-60,name,Mini",
    "FINDMY": f"{STATION},-60,AIRTAG",
    "IBEACON": f"{STATION},-60,{UUID},1,2",
    "STATS": "1,2,3,4,5,-90,-30",
}


def is_unknown(line: str) -> bool:
    """Not understood, and kept as it came for the log."""
    r = parse_line(line)
    return isinstance(r, Unknown) and r.line == line and bool(r.reason)


@pytest.mark.parametrize("kind", RECORDS)
def test_a_record_cut_short_is_unknown(kind):
    assert not is_unknown(f"DATA:{kind}:{RECORDS[kind]}")
    fields = RECORDS[kind].split(",")
    for n in range(len(fields)):
        assert is_unknown(f"DATA:{kind}:" + ",".join(fields[:n])), n


@pytest.mark.parametrize("kind", sorted(RECORDS.keys() - {"STATS"}))
@pytest.mark.parametrize("address", ["", "Net", STATION[:-3], STATION + ":00", "0g" + STATION[2:]])
def test_a_record_without_an_address_is_unknown(kind, address):
    assert is_unknown(f"DATA:{kind}:" + RECORDS[kind].replace(STATION, address))


@pytest.mark.parametrize("kind", sorted(RECORDS.keys() - {"PROBE", "DEAUTH", "STATS"}))
@pytest.mark.parametrize("rssi", ["", "x", "-60 dBm", "-121", "21"])
def test_a_device_without_a_possible_signal_is_unknown(kind, rssi):
    assert is_unknown(f"DATA:{kind}:" + RECORDS[kind].replace("-60", rssi))


@pytest.mark.parametrize(
    "record",
    [
        "DEAUTH:" + RECORDS["DEAUTH"] + ",more",
        "DEAUTH:" + RECORDS["DEAUTH"].replace(EVERYONE, "all"),
        "DEAUTH:" + RECORDS["DEAUTH"].replace(NETWORK, ""),
        "DEAUTH:" + RECORDS["DEAUTH"].replace("deauth", "auth"),
        "FLOCK:" + RECORDS["FLOCK"] + ",BLE,more",
        "FLOCKSIG:" + RECORDS["FLOCKSIG"] + ",more",
        "FINDMY:" + RECORDS["FINDMY"].replace("AIRTAG", "OTHER"),
        "IBEACON:" + RECORDS["IBEACON"].replace(UUID, UUID[:-1]),
        "IBEACON:" + RECORDS["IBEACON"].replace(",1,2", ",65536,2"),
        "IBEACON:" + RECORDS["IBEACON"].replace(",1,2", ",1,-2"),
        "STATS:" + RECORDS["STATS"] + ",0",
        "STATS:-1,2,3,4,5,-90,-30",
        "STATS:4294967296,2,3,4,5,-90,-30",
        "STATS:1,2,,4,5,-90,-30",
        "LATER:" + RECORDS["PROBE"],
        "probe:" + RECORDS["PROBE"],
    ],
)
def test_a_record_that_makes_no_sense_is_unknown(record):
    assert is_unknown("DATA:" + record)


def test_a_beacon_is_an_access_point_marked_as_a_beacon():
    beacon = parse_line(f"DATA:BEACON:Cafe, The,{NETWORK},36,-55,[WPA2_PSK]")
    scanned = parse_line(f"DATA:AP:Cafe, The,{NETWORK},36,-55,[WPA2_PSK]")
    assert isinstance(beacon, APObservation)
    assert (beacon.beacon, scanned.beacon) == (True, False)
    assert replace(beacon, beacon=False, observed_at=scanned.observed_at) == scanned


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        ("Net,6,-60", ("Net", 6, -60)),
        ("Cafe, The,6,-60", ("Cafe, The", 6, -60)),
        (",6,-60", ("", 6, -60)),  # any network
        ("Net,,", ("Net", None, None)),
        ("Net,256,21", ("Net", None, None)),
        ("Net,x,2", ("Net", None, 2)),
    ],
)
def test_a_probe_says_who_asks_for_which_network(asked, expected):
    r = parse_line(f"DATA:PROBE:{STATION},{asked}")
    assert isinstance(r, ProbeObservation)
    assert (r.mac, r.ssid, r.channel, r.rssi) == (STATION.upper(), *expected)


@pytest.mark.parametrize(
    ("to", "rest", "expected"),
    [
        (EVERYONE, "6,-60,deauth", ("deauth", True, 6, -60)),
        (STATION, "6,-60,disassoc", ("disassoc", False, 6, -60)),
        (STATION, ",,DEAUTH", ("deauth", False, None, None)),
        (EVERYONE, "256,21,deauth", ("deauth", True, None, None)),
    ],
)
def test_a_disconnect_says_who_sent_it_and_whether_it_is_for_everyone(to, rest, expected):
    r = parse_line(f"DATA:DEAUTH:{NETWORK},{to},{NETWORK},{rest}")
    assert isinstance(r, DisconnectObservation)
    assert (r.source, r.bssid) == (NETWORK.upper(), NETWORK.upper())
    assert (r.frame, r.to_all, r.channel, r.rssi) == expected
    assert to.upper() not in repr(r)  # one device's address is not passed on


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (f"PWN:Rex,{STATION},6,-60,pwnagotchi,12", ("pwnagotchi", "Rex", "12", 6)),
        (f"PWN:Rex, the 2nd,{STATION},6,-60,pwnagotchi,0", ("pwnagotchi", "Rex, the 2nd", "0", 6)),
        (f"PWN:,{STATION},,-60,,-1", ("pwnagotchi", "", "", None)),
        (f"PINE:Free, here,{STATION},11,-60,oui", ("pineapple", "Free, here", "oui", 11)),
        (f"PINE:,{STATION},,-60,", ("pineapple", "", "", None)),
        (f"FLOCK:{STATION},Camera,-60,SN1,name", ("flock", "Camera", "name", None)),
        (f"FLOCK:{STATION},Camera,-60,SN1,name,BLE", ("flock", "Camera", "name", None)),
        (f"FLOCK:{STATION}, ,-60,SN1,oui", ("flock", "SN1", "oui", None)),
        (f"FLOCK:{STATION},,-60,,", ("flock", "", "", None)),
        (f"FLOCKSIG:{STATION},-60,6,WIE4,FY1", ("flock", "", "WIE4", 6)),
        (f"FLOCKSIG:{STATION},-60,,WIEC,", ("flock", "", "WIEC", None)),
        (f"META:{STATION},Glasses,-60,01AB,company", ("meta", "Glasses", "company", None)),
        (f"META:{STATION},,-60,,", ("meta", "", "", None)),
        (
            f"NYANBOX:{STATION},Badge,-60,7,1.2,Novice,1,1",
            ("nyanbox", "Badge", "level 7, Novice, 1.2, jammer unlocked", None),
        ),
        (f"NYANBOX:{STATION},Badge,-60,0,1.2,,1,0", ("nyanbox", "Badge", "level 0, 1.2", None)),
        (f"NYANBOX:{STATION},,-60,-1,,,-1,-1", ("nyanbox", "", "", None)),
        (f"BISCUIT:{STATION},Kitchen,-60,MODEL,Mini", ("biscuit", "Kitchen", "Mini", None)),
        (f"NYANBOX:{STATION},,-60,-1,-1,-1,1,-1", ("nyanbox", "", "", None)),
        (f"BISCUIT:{STATION},,-60,name,", ("biscuit", "", "NAME", None)),
        # Without the model it is a guess, whatever board it is said to have.
        (f"BISCUIT:{STATION},Kitchen,-60,NAME,Mini", ("biscuit", "Kitchen", "NAME", None)),
        (f"BISCUIT:{STATION},Kitchen,-60,MODEL,", ("biscuit", "Kitchen", "MODEL", None)),
        # A comma in the name must not be a way to stay out of the results.
        (f"FLOCK:{STATION},A, b,-60,SN1,name", ("flock", "A, b", "name", None)),
        (f"FLOCK:{STATION},A, b,-60,SN1,name,BLE", ("flock", "A, b", "name", None)),
        (f"FLOCK:{STATION},A,5,-60,SN1,name", ("flock", "A,5", "name", None)),
        (f"FLOCK:{STATION},A,-60,SN1,name,LORA", ("flock", "A", "name", None)),
        (
            f"META:{STATION},Sam, glasses,-60,01AB,company",
            ("meta", "Sam, glasses", "company", None),
        ),
        (
            f"NYANBOX:{STATION},A, b,-60,7,1.2,Novice,1,0",
            ("nyanbox", "A, b", "level 7, Novice, 1.2", None),
        ),
        (f"BISCUIT:{STATION},Hall, north,-60,MODEL,Mini", ("biscuit", "Hall, north", "Mini", None)),
    ],
)
def test_a_detection_says_what_it_is_and_what_gave_it_away(record, expected):
    r = parse_line("DATA:" + record)
    assert isinstance(r, Detection)
    assert (r.mac, r.rssi) == (STATION.upper(), -60)
    assert (r.what, r.name, r.detail, r.channel) == expected


@pytest.mark.parametrize(("channel", "band"), [("", ""), ("6", "2.4GHz"), ("36", "5GHz")])
def test_the_band_of_what_was_overheard_follows_its_channel(channel, band):
    for record in (
        f"PROBE:{STATION},Net,{channel},-60",
        f"DEAUTH:{STATION},{EVERYONE},{NETWORK},{channel},-60,deauth",
        f"PINE:Net,{STATION},{channel},-60,oui",
    ):
        assert parse_line("DATA:" + record).band == band


def hide(address: str) -> str:
    return "hidden " + address[-2:]


def test_a_disconnect_shows_a_network_and_hides_a_device():
    """A frame from a network has the network's own address as its sender."""
    from_network = parse_line(f"DATA:DEAUTH:{NETWORK},{STATION},{NETWORK},6,-60,deauth")
    from_device = parse_line(f"DATA:DEAUTH:{STATION},{NETWORK},{NETWORK},6,-60,disassoc")
    assert from_network.shown_id(hide) == NETWORK.upper()
    assert from_device.shown_id(hide) == "hidden 0A"


@pytest.mark.parametrize("kind", ["PWN", "PINE", "FLOCK", "FLOCKSIG", "META", "NYANBOX", "BISCUIT"])
def test_a_detection_is_hidden_unless_it_is_an_access_point(kind):
    shown = parse_line(f"DATA:{kind}:{RECORDS[kind]}").shown_id(hide)
    assert shown == (STATION.upper() if kind == "PINE" else "hidden 0A")


@pytest.mark.parametrize("family", ["AIRTAG", "FMNA", "DULT", "airtag"])
@pytest.mark.parametrize("rest", ["", ",1"])
def test_a_find_my_tracker_is_a_bluetooth_device_of_its_family(family, rest):
    r = parse_line(f"DATA:FINDMY:{STATION},-60,{family}{rest}")
    assert isinstance(r, BTObservation) and r.is_known_type
    assert (r.mac, r.rssi, r.dev_type, r.name) == (STATION.upper(), -60, family.upper(), "")


@pytest.mark.parametrize("rest", ["", ",-59", ",-59,3"])
def test_an_ibeacon_is_a_bluetooth_device_with_three_numbers(rest):
    r = parse_line(f"DATA:IBEACON:{STATION},-60,{UUID},1,65535{rest}")
    assert isinstance(r, BTObservation) and r.is_known_type
    assert (r.mac, r.rssi, r.dev_type) == (STATION.upper(), -60, "IBEACON")
    # They are not a name: they go where a Bluetooth name must not (MQTT, history).
    assert (r.name, r.identifier) == ("", f"{UUID.upper()} 1/65535")


@pytest.mark.parametrize(
    ("line", "counts", "signals"),
    [
        ("1,2,3,4,5,-90,-30", (1, 2, 3, 4, 5), (-90, -30)),
        ("4294967295,0,0,0,0,-60,-60", (4294967295, 0, 0, 0, 0), (-60, -60)),
        # What they are before the first frame is no signal.
        ("0,0,0,0,0,0,-128", (0, 0, 0, 0, 0), (None, None)),
        ("0,0,0,0,0,0,-100", (0, 0, 0, 0, 0), (None, None)),
        ("0,0,0,0,0,0,0", (0, 0, 0, 0, 0), (None, None)),
        ("1,2,3,4,5,,-30", (1, 2, 3, 4, 5), (None, None)),
    ],
)
def test_frame_counts_are_the_five_kinds_and_the_signals_they_came_with(line, counts, signals):
    r = parse_line("DATA:STATS:" + line)
    assert isinstance(r, FrameCounts)
    assert (r.beacons, r.probes, r.deauths, r.data, r.eapol) == counts
    assert (r.weakest, r.strongest) == signals


# -- Control frames --------------------------------------------------------


def test_rsp_frame_ok():
    r = parse_line("RSP:stopscan:OK")
    assert isinstance(r, RspFrame)
    assert r.command == "stopscan"
    assert r.ok


def test_status_frame():
    r = parse_line("STATUS:1:Ready")
    assert isinstance(r, StatusFrame)
    assert r.code == "1"
    assert r.text == "Ready"


def test_error_text_frame():
    r = parse_line("ERROR:unknown command")
    assert isinstance(r, ErrorFrame)
    assert r.error == "unknown command"


def test_time_request():
    assert isinstance(parse_line("TIME:REQUEST:"), TimeRequest)


# -- JSON telemetry (inter-MCU UART) ---------------------------------------


def test_telemetry_frame():
    r = parse_line('{"v":1,"c5Connected":true,"wroomHeap":12345,"temperatureC":41}')
    assert isinstance(r, Telemetry)
    assert r.c5_connected is True
    assert r.raw["wroomHeap"] == 12345


def test_json_error_frame():
    r = parse_line('{"v":1,"event":"error","error":"invalid_frame"}')
    assert isinstance(r, ErrorFrame)
    assert r.error == "invalid_frame"


def test_bad_json():
    r = parse_line('{"v":1,')
    assert isinstance(r, Unknown)
    assert r.reason == "bad_json"


# -- robustness ------------------------------------------------------------


def test_none_and_empty():
    assert isinstance(parse_line(None), Unknown)
    assert isinstance(parse_line(""), Unknown)
    assert isinstance(parse_line("   "), Unknown)


def test_oversize_line_rejected():
    r = parse_line("DATA:BT:" + "A" * 600)
    assert isinstance(r, Unknown)
    assert r.reason == "oversize"


def test_unrecognised_prefix():
    r = parse_line("[WD-HEALTH] some health counter line")
    assert isinstance(r, Unknown)
    assert r.reason == "unrecognised_prefix"


# -- identity / data minimisation -----------------------------------------


def test_locally_administered_detection():
    assert is_locally_administered("02:00:00:00:00:00")
    assert is_locally_administered("AA:BB:CC:DD:EE:FF")
    assert not is_locally_administered("00:11:22:33:44:55")


def test_oui():
    assert oui("aa:bb:cc:dd:ee:ff") == "AA:BB:CC"


def test_pseudonymise_raw_and_truncated():
    mac = "AA:BB:CC:DD:EE:FF"
    assert pseudonymise(mac, MacMode.RAW, b"") == mac
    assert pseudonymise(mac, MacMode.TRUNCATED, b"") == "AA:BB:CC:XX:XX:XX"


def test_pseudonymise_hashed_is_stable_and_keyed():
    mac = "AA:BB:CC:DD:EE:FF"
    key1 = b"0123456789abcdef"
    key2 = b"fedcba9876543210"
    h1 = pseudonymise(mac, MacMode.HASHED, key1)
    assert h1 == pseudonymise(mac, MacMode.HASHED, key1)
    assert h1 != pseudonymise(mac, MacMode.HASHED, key2)
    assert h1 != mac


def test_pseudonymise_hashed_requires_key():
    with pytest.raises(ValueError):
        pseudonymise("AA:BB:CC:DD:EE:FF", MacMode.HASHED, b"short")


@pytest.mark.parametrize("channel", ["-1", "256", "9" * 30, "six"])
def test_ap_record_with_a_channel_that_cannot_be_is_unknown(channel):
    """A Wi-Fi channel is one octet; a larger number would not even fit in JSON everywhere."""
    r = parse_line(f"DATA:AP:Net,AA:BB:CC:00:00:01,{channel},-50,[WPA2_PSK]")
    assert isinstance(r, Unknown)
    assert r.reason == "bad_channel"
