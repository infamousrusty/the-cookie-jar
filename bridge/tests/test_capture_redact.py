"""What a captured line may still say once it is redacted (``capture/redact.py``).

The rule under test is an allow-list: a word survives only when it belongs to
the protocol, so a name in a place nobody expected is masked like any other.
"""

from __future__ import annotations

import re

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from biscuit_bridge.capture.redact import _RECORD_PREFIX, _VOCABULARY, Redactor
from biscuit_bridge.parser import APObservation, BTObservation, parse_line

SALT = bytes(range(16))
MAC = "AA:BB:CC:11:22:33"
SYNTHETIC = r"[0-9a-f][26ae](?::[0-9a-f]{2}){5}"
NAME = r"name-[0-9a-f]{6}"


def redact(line: str):
    return Redactor(SALT).redact(line)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"DATA:AP:Smith home,{MAC},6,-50,[WPA2_PSK]", rf"DATA:AP:{NAME},MAC,6,-50,\[WPA2_PSK\]"),
        # A comma in a name is what trips a parser, so it is kept.
        (f"DATA:AP:Smith, home,{MAC},6,-50,OPEN", rf"DATA:AP:{NAME},{NAME},MAC,6,-50,OPEN"),
        # An address inside a name stays part of the name.
        (f"DATA:AP:x,{MAC},y,{MAC},6,-50,OPEN", rf"DATA:AP:({NAME},){{3}}MAC,6,-50,OPEN"),
        # A name of digits only, such as a telephone number or "123".
        (f"DATA:AP:123,{MAC},6,-50,OPEN", rf"DATA:AP:{NAME},MAC,6,-50,OPEN"),
        (f"DATA:AP:,{MAC},36,-50,OPEN", "DATA:AP:,MAC,36,-50,OPEN"),
        (f"DATA:BT:Ann's phone,{MAC},-70,BLE", rf"DATA:BT:{NAME},MAC,-70,BLE"),
        # "Ann" in hex: a payload carries the name again.
        (f"DATA:BT:Ann,{MAC},-70,BLE,0409416E6E", rf"DATA:BT:{NAME},MAC,-70,BLE,0000000000"),
        ("RSP:stopscan:OK", "RSP:stopscan:OK"),
        ("STATUS:1:Ready", "STATUS:1:Ready"),
        ("STATUS:2:Scan started: all", "STATUS:2:Scan started: all"),
        ("STATUS:1:Scan stopped", "STATUS:1:Scan stopped"),
        ("STATUS:1:EAPOL scan stopped", "STATUS:1:EAPOL scan stopped"),
        ("TIME:REQUEST:", "TIME:REQUEST:"),
        (f"DATA:STA:{MAC},{MAC},-60", "DATA:STA:MAC,MAC,-60"),
        (f"DATA:STA:{MAC},-60,11", "DATA:STA:MAC,-60,11"),
        ("STATUS:1:v1.7.52", "STATUS:1:v1.7.52"),
        ('{"v":1,"c5Connected":true}', '\\{"v":1,"c5Connected":true\\}'),
    ],
)
def test_a_recognised_line_keeps_its_format_and_is_not_flagged(line, expected):
    result = redact(line)
    assert re.fullmatch(expected.replace("MAC", SYNTHETIC), result.text), result.text
    assert MAC not in result.text
    assert (result.flagged, result.reasons) == (False, ())


@pytest.mark.parametrize(
    ("line", "text", "reason"),
    [
        ("HELLO Ann's phone 12", "XXXXX Xxx'x xxxxx 00", "text"),
        ("STATUS:1:Zoë", "STATUS:1:Xx?", "text"),
        # The reply to a scan is known as a whole and in its place only.
        ("STATUS:2:Scan started: Ann", "STATUS:2:Scan started: Xxx", "text"),
        ("STATUS:2:Scan started by Ann", "STATUS:2:Xxxx xxxxxxx xx Xxx", "text"),
        ("STATUS:1:Scan stopped Ann", "STATUS:1:Xxxx stopped Xxx", "text"),
        ("STATUS:1:Anna stopped", "STATUS:1:Xxxx stopped", "text"),
        ("ERROR:Scan started: all", "ERROR:Xxxx xxxxxxx: all", "text"),
        ("STATUS:1:\x1b[31m", "STATUS:1:?[00x", "text"),
        ("STATUS:07700900123", "STATUS:00000000000", "number"),
        ("DATA:51.5074,-0.1278", "DATA:00.0000,-0.0000", "number"),
        (
            "$GPGGA,123519,4807.038,N,01131.000,E",
            "$GPGGA,000000,0000.000,X,00000.000,X",
            "position",
        ),
        ("STATUS:fe80::1cc:2", "STATUS:0000::000:0", "address"),
        ("AABBCC112233", "XXXXXX000000", "text"),
        # Short numbers in a row are as good as a name: hex bytes, an address,
        # a telephone number, a position.
        ("DATA:JSON:44 61 76 65", "DATA:JSON:00 00 00 00", "number"),
        ("STA 12 34 56 78 90 12", "STA 00 00 00 00 00 00", "number"),
        ("STATUS:07 700 900 123", "STATUS:00 000 000 000", "number"),
        ("STATUS:51,507,351,-0,127,758", "STATUS:00,000,000,-0,000,000", "number"),
        ("STATUS:51.507.351", "STATUS:00.000.000", "number"),
        ("MAC12:34:56:78:90:12", "XXX00:00:00:00:00:00", "text"),
        # Only the numbers a format accounts for, in the place it gives them.
        ("STATUS:1:42", "STATUS:1:00", "number"),
        ("RSP:stopscan:7", "RSP:stopscan:0", "number"),
        ('{"v":1,"c5Connected":7}', '{"v":1,"c5Connected":0}', "number"),
    ],
)
def test_what_is_not_recognised_is_masked_and_flagged(line, text, reason):
    result = redact(line)
    assert result.text == text
    assert result.flagged
    assert reason in result.reasons


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"DATA:AP:x,{MAC},6,-50,51,507,351", rf"DATA:AP:{NAME},{SYNTHETIC},6,-50,00,000,000"),
        (f"DATA:AP:x,{MAC},51", rf"DATA:AP:{NAME},{SYNTHETIC},00"),
        (f"DATA:BT:x,{MAC},-70,44 61 76,0409", rf"DATA:BT:{NAME},{SYNTHETIC},-70,00 00 00,0000"),
        (f"DATA:STA:{MAC},44,61,76", rf"DATA:STA:{SYNTHETIC},00,00,00"),
    ],
)
def test_a_record_keeps_only_the_numbers_its_format_has(line, expected):
    result = redact(line)
    assert re.fullmatch(expected, result.text), result.text
    assert result.reasons == ("number",)


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        ("BLE,,SF=01", "BLE,,SF=01"),
        ("BLE,4C000F05A1,SF=2f", "BLE,0000000000,SF=2f"),
    ],
)
def test_a_bluetooth_record_with_a_family_hint_is_recognised(tail, expected):
    result = redact(f"DATA:BT:x,{MAC},-62,{tail}")
    assert re.fullmatch(rf"DATA:BT:{NAME},{SYNTHETIC},-62,{expected}", result.text), result.text
    assert not result.flagged


EVERYONE = "FF:FF:FF:FF:FF:FF"
UUID = "0123ABCD-0123-ABCD-0123-0123456789AB"
# The records of the other scans, and what is left of each. The name is Ann's
# van, the serial number AB-123, in every one that has them.
RECORDS = [
    (f"BEACON:Ann's van,{MAC},6,-50,[WPA2_PSK]", r"BEACON:NAME,MAC,6,-50,\[WPA2_PSK\]"),
    (f"PROBE:{MAC},Ann's van,6,-60", "PROBE:MAC,NAME,6,-60"),
    (f"PROBE:{MAC},Ann, van,44,-60", "PROBE:MAC,NAME,NAME,44,-60"),
    (f"PROBE:{MAC},,6,", "PROBE:MAC,,6,"),
    (
        f"DEAUTH:{MAC},{EVERYONE},{MAC},6,-60,deauth",
        f"DEAUTH:MAC,{EVERYONE.lower()},MAC,6,-60,deauth",
    ),
    (f"DEAUTH:{MAC},{MAC},{MAC},,,disassoc", "DEAUTH:MAC,MAC,MAC,,,disassoc"),
    (f"PWN:Ann's van,{MAC},6,-60,pwnagotchi,12", "PWN:NAME,MAC,6,-60,pwnagotchi,12"),
    (f"PWN:Ann's van,{MAC},6,-60,ab12cd34,12", "PWN:NAME,MAC,6,-60,00000000,12"),
    (f"PINE:Ann, van,{MAC},11,-60,TAG+SUSP_CAP", r"PINE:NAME,NAME,MAC,11,-60,TAG\+SUSP_CAP"),
    (f"FLOCK:{MAC},Ann's van,-60,AB-123,MFR", "FLOCK:MAC,NAME,-60,00-000,MFR"),
    (f"FLOCK:{MAC},Ann, 5,-60,AB-123,WADDR1,WIFI", "FLOCK:MAC,NAME,NAME,-60,00-000,WADDR1,WIFI"),
    # Not a signal of 5 and a serial number of -60.
    (f"FLOCK:{MAC},Ann,5,-60,AB-123,MFR", "FLOCK:MAC,NAME,NAME,-60,00-000,MFR"),
    (f"FLOCKSIG:{MAC},-60,6,WIE4,FY1", "FLOCKSIG:MAC,-60,6,WIE4,FY1"),
    (f"META:{MAC},Ann's van,-60,01AB,MFR", "META:MAC,NAME,-60,0000,000"),
    (f"NYANBOX:{MAC},Ann's van,-60,7,1.2,Novice,1,0", "NYANBOX:MAC,NAME,-60,0,0.0,000000,0,0"),
    (f"BISCUIT:{MAC},Ann's van,-60,name,Mini", "BISCUIT:MAC,NAME,-60,0000,0000"),
    (f"FINDMY:{MAC},-60,AIRTAG,1", "FINDMY:MAC,-60,AIRTAG,1"),
    (
        f"IBEACON:{MAC},-60,{UUID},517,42,-59,3",
        f"IBEACON:MAC,-60,{re.sub('[^-]', '0', UUID)},000,00,-59,3",
    ),
    ("STATS:1200,30,4,5000,2,-95,-20", "STATS:1200,30,4,5000,2,-95,-20"),
]


@pytest.mark.parametrize(("record", "expected"), RECORDS)
def test_a_record_of_another_scan_is_recognised_field_by_field(record, expected):
    result = redact("DATA:" + record)
    pattern = "DATA:" + expected.replace("NAME", NAME).replace("MAC", SYNTHETIC)
    assert re.fullmatch(pattern, result.text), result.text
    assert (result.flagged, result.reasons) == (False, ())
    for secret in ("Ann", "van", "123", MAC, "ab12", "517", "Novice"):
        assert secret.lower() not in re.sub(rf"{NAME}|{SYNTHETIC}", "", result.text).lower()


@pytest.mark.parametrize("record", [record for record, _ in RECORDS])
def test_a_redacted_record_of_another_scan_still_parses_as_the_same(record):
    before = parse_line("DATA:" + record)
    after = parse_line(redact("DATA:" + record).text)
    assert type(after) is type(before)
    for same in ("what", "rssi", "channel", "dev_type", "frame", "to_all", "eapol"):
        assert getattr(after, same, None) == getattr(before, same, None)


@pytest.mark.parametrize(
    "record",
    [
        f"PROBE:{MAC},Ann's van,6",
        f"DEAUTH:{MAC},{MAC},{MAC},6,-60,Ann",
        f"PWN:Ann's van,{MAC},6,-60,pwnagotchi",
        f"PINE:x,{MAC},6,-60,Ann",
        f"FLOCK:{MAC},x,-60,AB-123,Ann",
        f"FLOCK:{MAC},x,-60,AB-123,MFR,WIFI,7",
        f"FINDMY:{MAC},-60,Ann,1",
        f"META:{MAC},Ann",
        "STATS:1,2,3",
        "STATS:1,2,3,4,5,-90,-30,51507",
        # Part of a name or a serial number where a signal or a channel belongs.
        f"FLOCK:{MAC},Ann,123,456,MFR",
        f"PROBE:{MAC},Ann,518,",
        f"PINE:Ann,{MAC},6,-517,OTHER",
        # Too long for a count: it could tell one device from all others.
        f"PWN:Ann,{MAC},6,-60,pwnagotchi,1234567890",
        f"FINDMY:{MAC},-60,AIRTAG,123456",
        f"IBEACON:{MAC},-60,{UUID},517,42,-59,123456",
    ],
)
def test_a_record_in_another_format_is_flagged_and_says_only_which_it_was(record):
    result = redact("DATA:" + record)
    kind = record.partition(":")[0]
    assert result.flagged
    assert result.text.startswith(f"DATA:{kind}:")
    rest = re.sub(SYNTHETIC, "", result.text.removeprefix(f"DATA:{kind}:"))
    assert not re.search("[1-9]", rest)
    assert "ann" not in rest.lower()


@pytest.mark.parametrize("kind", ["CRED", "NODEAP", "NODEBT", "PORTALLIST", "ATTACK"])
def test_a_record_nobody_decodes_stays_unknown(kind):
    result = redact(f"DATA:{kind}:Ann,hunter2,{MAC}")
    assert result.flagged
    assert re.fullmatch(rf"DATA:[A-Za-z]+:Xxx,xxxxxx0,{SYNTHETIC}", result.text), result.text


@pytest.mark.parametrize(
    ("line", "attribute", "limits"),
    [
        (f"DATA:AP:x,{MAC},%d,-50,OPEN", "channel", (0, 255)),
        (f"DATA:AP:x,{MAC},6,%d,OPEN", "rssi", (-120, 20)),
        (f"DATA:BEACON:x,{MAC},6,%d,OPEN", "rssi", (-120, 20)),
        (f"DATA:BT:x,{MAC},%d,BLE", "rssi", (-120, 20)),
        (f"DATA:PROBE:{MAC},x,%d,-50", "channel", (0, 255)),
        (f"DATA:PROBE:{MAC},x,6,%d", "rssi", (-120, 20)),
    ],
)
def test_a_channel_and_a_signal_are_kept_within_the_limits_of_the_parser(line, attribute, limits):
    kept = [n for n in range(-1100, 1100) if not redact(line % n).flagged]
    assert (kept[0], kept[-1], len(kept)) == (*limits, limits[1] - limits[0] + 1)
    assert kept == [
        n for n in range(-1100, 1100) if getattr(parse_line(line % n), attribute, None) is not None
    ]


def test_the_numbers_of_a_station_are_each_a_channel_or_a_signal():
    line = f"DATA:STA:{MAC},{MAC},%d,-50"
    kept = [n for n in range(-1100, 1100) if not redact(line % n).flagged]
    assert kept == list(range(-120, 256))


def test_only_a_family_hint_in_its_own_form_is_kept():
    for tail in ("BLE,SF=0123", "BLE,SF=01,SF=Ann", "BLE,XX=01"):
        assert redact(f"DATA:BT:x,{MAC},-62,{tail}").flagged


@pytest.mark.parametrize("name", ["\t", "\u2028", "\x85", " \t "])
def test_a_name_of_white_space_is_a_name(name):
    text = redact(f"DATA:AP:{name},{MAC},6,-50,OPEN").text
    assert re.fullmatch(rf"DATA:AP:{NAME},{SYNTHETIC},6,-50,OPEN", text), text


@given(
    st.sampled_from(["", "STA ", "DATA:JSON:", "RSP:", "STATUS:", "ERROR:", "MAC"]),
    st.lists(st.integers(1, 999), min_size=2, max_size=8),
    st.sampled_from([" ", ",", "-", "_", "/", ";", ", "]),
)
@example("", [10] * 6, "-")
def test_no_run_of_numbers_survives(prefix, numbers, separator):
    result = redact(prefix + separator.join(map(str, numbers)))
    # Six pairs of digits are an address, and its stand-in is written the same way.
    stand_in = SYNTHETIC.replace(":[", "[:-][")
    assert not re.search("[1-9]", re.sub(stand_in, "", result.text)), result.text


def test_an_ip_address_becomes_a_documentation_address():
    result = redact("STATUS:10.20.30.40")
    assert re.fullmatch(r"STATUS:192\.0\.2\.\d{1,3}", result.text)
    assert result.reasons == ("address",)


@pytest.mark.parametrize(
    "line",
    [
        f"DATA:STA:{MAC}",
        f"DATA:STA:{MAC.lower()}",
        f"STATUS:{MAC.replace(':', '-')}",
        # Hex on either side of an address must not hide it.
        f"ad:{MAC}",
        f"{MAC}:ad:be",
        '{"v":1,"mac":"' + MAC + '"}',
    ],
)
def test_an_address_is_found_wherever_it_stands(line):
    text = redact(line).text.upper().replace("-", ":")
    assert "AA:BB" not in text
    assert "11:22:33" not in text


def test_the_same_address_has_one_stand_in_within_a_capture_and_another_in_the_next():
    first, second = Redactor(), Redactor()
    line = f"DATA:STA:{MAC}"
    assert first.redact(line) == first.redact(line)
    assert first.redact(line) != second.redact(line)
    # Case and separator do not make it a different device.
    dashed = first.redact(f"DATA:STA:{MAC.lower().replace(':', '-')}").text
    assert dashed.replace("-", ":") == first.redact(line).text


@pytest.mark.parametrize("address", [MAC, MAC.lower(), "00:11:22:33:44:55"])
def test_a_stand_in_does_not_tell_whether_the_address_had_letters(address):
    for _ in range(20):
        text = redact(f"DATA:STA:{address},{address},6,-50").text.removeprefix("DATA:STA:")
        assert text == text.lower()


def test_a_redacted_record_still_parses_as_the_same_kind():
    ap = parse_line(redact(f"DATA:AP:Smith, home,{MAC},6,-50,[WPA2_PSK]").text)
    assert isinstance(ap, APObservation)
    assert (ap.channel, ap.rssi, ap.security) == (6, -50, "[WPA2_PSK]")
    bt = parse_line(redact(f"DATA:BT:Ann,{MAC},-70,BLE,0409416E6E").text)
    assert isinstance(bt, BTObservation)
    assert (bt.rssi, bt.dev_type, bt.payload_hex) == (-70, "BLE", "0000000000")


@pytest.mark.parametrize(
    ("line", "text", "reasons"),
    [
        ("CMD:stopscan:", "CMD:stopscan:", ()),
        ("CMD:sniffbt:type=all", "CMD:sniffbt:type=all", ()),
        ("CMD:sniffbt:type=airtag", "CMD:sniffbt:type=airtag", ()),
        # Typed by the operator: masked, a short number too.
        (
            "CMD:portalstart:ssid=Smith 5,password=123",
            "CMD:portalstart:ssid=Xxxxx 0,password=000",
            ("arguments",),
        ),
        ("CMD:portalstart:ssid=a,b=c", "CMD:portalstart:ssid=x,x=x", ("arguments",)),
        ("CMD:join:Smith", "XXX:xxxx:Xxxxx", ("text",)),
        ("hello 12", "xxxxx 00", ("text",)),
    ],
)
def test_a_sent_command_keeps_only_what_the_catalogue_lists(line, text, reasons):
    result = Redactor(SALT).redact_command(line)
    assert (result.text, result.reasons, result.flagged) == (text, reasons, bool(reasons))


def _survivors(text: str) -> list[str]:
    """The words of a redacted line that are neither protocol nor a stand-in."""
    text = re.sub(rf"{NAME}|{SYNTHETIC}|{SYNTHETIC.lower()}|192\.0\.2\.\d+", " ", text, flags=re.I)
    words = re.findall(r"[^\W_]+", text)
    return [w for w in words if w.upper() not in _VOCABULARY and not re.fullmatch(r"[Xx0]+", w)]


@given(st.text(max_size=60))
@example("DATA:PWN:")
@example("DATA:PWNED:")
def test_no_free_text_survives_whatever_the_line(line):
    text = redact(line).text
    assert text.isascii()
    # The kind of a known record, a version, or the one number a known line starts with, is
    # all that is left.
    text = re.sub(f"^{_RECORD_PREFIX.pattern}", " ", text)
    text = re.sub(r"v\d{1,3}\.\d{1,3}\.\d{1,3}|^STATUS:\d{1,3}:|^\{\"v\":\d{1,3}", " ", text)
    assert _survivors(text) == []


@given(st.text(max_size=40), st.sampled_from(["AP", "BT"]))
def test_no_part_of_a_name_survives_in_a_record(name, kind):
    tail = "6,-50,OPEN" if kind == "AP" else "-50,BLE"
    text = redact(f"DATA:{kind}:{name},{MAC},{tail}").text
    named = re.fullmatch(rf"DATA:{kind}:(.*),{SYNTHETIC},{tail}", text, re.DOTALL)
    assert named, text
    assert all(re.fullmatch(rf"{NAME}|\s*", part) for part in named[1].split(","))


@given(
    st.text(max_size=40),
    st.sampled_from(
        [
            ("BEACON:%s,MAC,6,-50,OPEN", ",6,-50,OPEN"),
            ("PROBE:MAC,%s,6,-60", ",6,-60"),
            ("PWN:%s,MAC,6,-60,pwnagotchi,3", ",6,-60,pwnagotchi,3"),
            ("PINE:%s,MAC,6,-60,OTHER", ",6,-60,OTHER"),
            ("FLOCK:MAC,%s,-60,,MFR", ",-60,,MFR"),
            ("FLOCK:MAC,%s,-60,,MFR,BLE", ",-60,,MFR,BLE"),
            ("META:MAC,%s,-60,,", ",-60,,"),
            ("NYANBOX:MAC,%s,-60,,,,,", ",-60,,,,,"),
            ("BISCUIT:MAC,%s,-60,,", ",-60,,"),
        ]
    ),
)
def test_no_part_of_a_name_survives_in_a_record_of_another_scan(name, record):
    line, end = record
    result = redact("DATA:" + line.replace("MAC", MAC).replace("%s", name))
    assert not result.flagged
    rest = result.text.removeprefix("DATA:" + line.partition(":")[0] + ":")
    assert rest.endswith(end)
    middle = re.sub(rf",?{SYNTHETIC},?", "", rest.removesuffix(end), count=1)
    assert all(re.fullmatch(rf"{NAME}|\s*", part) for part in middle.split(","))
