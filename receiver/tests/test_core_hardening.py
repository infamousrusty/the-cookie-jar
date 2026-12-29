"""Branch-coverage hardening for the security-sensitive core modules.

Targets the untrusted-input parser boundary (review P1), the credential/quota
registry and the remote lookup-list validator. These are the modules the
wardrive-manager review flagged as under-tested; the suite exercises their
validation and rejection paths directly.
"""

from __future__ import annotations

import pytest

from wardrive_receiver.lookup_lists import (
    default_lookup_lists,
    document_sha256,
    load_persisted_lists,
    normalise_expected_sha256,
    normalise_lookup_payload,
    normalise_lookup_url,
    public_lookup_list,
)
from wardrive_receiver.parser import (
    PayloadError,
    detect_format,
    extract_records,
    parse_payload,
)
from wardrive_receiver.security import SourceTokenRegistry, valid_token

# --- parser: format detection ---------------------------------------------


@pytest.mark.parametrize(
    "payload,ctype,expected",
    [
        (b'{"a":1}', "application/json", "json"),
        (b"[]", "application/json", "json"),
        (b"mac,ssid\naa,bb", "text/csv", "csv"),
        (b'{"x":1}', None, "json"),
        (b"a,b,c\n1,2,3", None, "csv"),
        (b"DATA:AP:S,aa:bb:cc:dd:ee:ff,6,-50,[WPA2]", None, "biscuit_stream"),
    ],
)
def test_detect_format_variants(payload, ctype, expected):
    assert detect_format(payload, ctype) == expected


def test_detect_format_rejections():
    with pytest.raises(PayloadError, match="empty_payload"):
        detect_format(b"   ", "text/plain")
    with pytest.raises(PayloadError, match="multipart"):
        detect_format(b"x", "multipart/form-data")
    with pytest.raises(PayloadError, match="invalid_text_encoding"):
        detect_format(b"\xff\xfe\x00bad", "text/plain")
    with pytest.raises(PayloadError, match="unable_to_detect_payload_format"):
        detect_format(b"RSP:OK,1\nhello\n", None)
    with pytest.raises(PayloadError, match="no_supported_records"):
        parse_payload(b"STATUS:ok\nRSP:done", "text/plain")


# --- parser: WiFi/AP frames -----------------------------------------------


def test_ap_and_nodeap_frames():
    ap = extract_records(b"DATA:AP:MyNet,aa:bb:cc:dd:ee:ff,36,-40,[WPA2-PSK]", "biscuit_stream")
    assert ap[0]["BSSID"] == "aa:bb:cc:dd:ee:ff" and ap[0]["Channel"] == 36
    nodeap = extract_records(
        b"DATA:NODEAP:N,aa:bb:cc:dd:ee:ff,6,-50,[OPEN],11:22:33:44:55:66", "biscuit_stream"
    )
    assert nodeap[0]["NodeMAC"] == "11:22:33:44:55:66"


@pytest.mark.parametrize(
    "line,err",
    [
        (b"DATA:AP:N,not-a-mac,6,-50,[WPA2]", "invalid_address"),
        (b"DATA:AP:N,aa:bb:cc:dd:ee:ff,6,-200,[WPA2]", "invalid_rssi"),
        (b"DATA:AP:N,aa:bb:cc:dd:ee:ff,256,-50,[WPA2]", "invalid_channel"),
        (b"DATA:AP:N,aa:bb:cc:dd:ee:ff,x,-50,[WPA2]", "invalid_channel"),
        (b"DATA:AP:too,few,fields", "invalid_field_count"),
        (b"DATA:NODEAP:N,aa:bb:cc:dd:ee:ff,6,-50,[WPA2],bad", "invalid_address"),
    ],
)
def test_ap_frame_rejections(line, err):
    with pytest.raises(PayloadError, match=f"^{err}$"):
        parse_payload(line, "text/plain")


# --- parser: Bluetooth frames ---------------------------------------------


def test_bt_and_nodebt_frames():
    bt = extract_records(b"DATA:BT:Watch,aa:bb:cc:dd:ee:ff,-55,BLE,SF=0a", "biscuit_stream")
    assert bt[0]["MAC"] == "aa:bb:cc:dd:ee:ff" and bt[0]["SF"] == "0a"
    nodebt = extract_records(
        b"DATA:NODEBT:Tag,aa:bb:cc:dd:ee:ff,-55,BLE,11:22:33:44:55:66", "biscuit_stream"
    )
    assert nodebt[0]["NodeMAC"] == "11:22:33:44:55:66"
    (untyped,) = extract_records(b"DATA:BT:N,aa:bb:cc:dd:ee:ff,-55,,SF=0a", "biscuit_stream")
    assert (untyped["MAC"], untyped["Type"], untyped["SF"]) == ("aa:bb:cc:dd:ee:ff", "", "0a")


@pytest.mark.parametrize(
    "line,err",
    [
        (b"DATA:BT:N,bad-mac,-55,BLE", "invalid_address"),
        (b"DATA:BT:N,aa:bb:cc:dd:ee:ff,x,BLE", "invalid_rssi"),
        (b"DATA:BT:N,aa:bb:cc:dd:ee:ff,-55", "invalid_field_count"),
        (b"DATA:NODEBT:N,aa:bb:cc:dd:ee:ff,-55,BLE", "invalid_address"),
    ],
)
def test_bt_frame_rejections(line, err):
    with pytest.raises(PayloadError, match=f"^{err}$"):
        parse_payload(line, "text/plain")


# --- parser: Flock frames --------------------------------------------------


def test_flock_and_flocksig_frames():
    flock = extract_records(
        b"DATA:FLOCK:aa:bb:cc:dd:ee:ff,Cam,-60,SN123,beacon,WIFI", "biscuit_stream"
    )
    assert flock[0]["Type"] == "FLOCK" and flock[0]["Radio"] == "WIFI"
    sig = extract_records(
        b"DATA:FLOCKSIG:aa:bb:cc:dd:ee:ff,-60,6,CODE_1,PROFILE_A", "biscuit_stream"
    )
    assert sig[0]["detectionCategory"] == "FLOCK_SIGNATURE"


def test_flock_rejections():
    with pytest.raises(PayloadError, match=r"^invalid_field_count$"):
        parse_payload(b"DATA:FLOCKSIG:aa:bb:cc:dd:ee:ff,-60,6", "text/plain")
    with pytest.raises(PayloadError, match=r"^unsupported_biscuit_frame$"):
        parse_payload(b"DATA:MYSTERY:a,b,c", "text/plain")
    with pytest.raises(PayloadError, match=r"^invalid_stream_line$"):
        parse_payload(b"not a data line\nDATA:AP:x", "text/plain")


# --- parser: CSV + JSON shapes --------------------------------------------


def test_csv_with_wigle_preamble_and_plain():
    wigle = b"WigleWifi-1.4,appRelease\nMAC,SSID,RSSI\naa:bb:cc:dd:ee:ff,Net,-50\n"
    rows = extract_records(wigle, "csv")
    assert rows[0]["MAC"] == "aa:bb:cc:dd:ee:ff"
    with pytest.raises(PayloadError, match="csv_duplicate_headers"):
        extract_records(b"mac,MAC\n1,2", "csv")


def test_json_shapes():
    v1 = (
        b'{"format":"biscuit-observations","version":1,'
        b'"wifi":[{"mac":"aa:bb:cc:dd:ee:ff"}],"includes":["wifi"]}'
    )
    rows = extract_records(v1, "json")
    assert rows[0]["_source_collection"] == "wifi"
    assert parse_payload(b'{"observations":[{"mac":"x"},{"mac":"y"}]}', "application/json") == (
        "json",
        2,
    )
    # single-object envelope
    assert len(extract_records(b'{"mac":"aa:bb:cc:dd:ee:ff"}', "json")) == 1
    with pytest.raises(PayloadError, match="unsupported_biscuit_observations_version"):
        extract_records(b'{"format":"biscuit-observations","version":2}', "json")
    with pytest.raises(PayloadError, match="json_root_must_be_object_or_array"):
        extract_records(b"42", "json")


# --- security: registry lifecycle -----------------------------------------


def _tok(seed: str) -> str:
    return (seed + "0123456789abcdef0123456789abcdef")[:40]


def test_registry_rotate_quota_remove_and_persistence_roundtrip():
    reg = SourceTokenRegistry()
    a = reg.add_source("A", _tok("a"), quota_per_hour=10)
    b = reg.add_source("B", _tok("b"))
    # rotate A to a new token; old token no longer authenticates
    reg.rotate_source(a, _tok("c"))
    assert reg.authenticate(_tok("a")) is None
    assert reg.authenticate(_tok("c"))["source_id"] == a
    # quota update is clamped into range
    reg.set_source_quota(a, 10_000_000)
    assert reg.list_sources()[0]["quota_per_hour"] <= 10_000
    # persistence round-trip preserves sources (hashes only)
    restored = SourceTokenRegistry(reg.as_store_data())
    assert restored.authenticate(_tok("c"))["source_id"] == a
    # remove B; cannot remove the last source
    reg.remove_source(b)
    with pytest.raises(ValueError, match="last_source"):
        reg.remove_source(a)


def test_registry_quota_window_enforced_and_retry_after():
    reg = SourceTokenRegistry()
    sid = reg.add_source("A", _tok("a"), quota_per_hour=2)
    now = 1_000_000.0
    assert reg.consume_quota(sid, now) is None
    assert reg.consume_quota(sid, now + 1) is None
    # third within the hour is throttled with a positive Retry-After
    retry = reg.consume_quota(sid, now + 2)
    assert isinstance(retry, int) and retry > 0
    # unknown source is refused
    assert reg.quota_retry_after("nope") == 3600


def test_registry_rejects_bad_tokens_and_overflow():
    reg = SourceTokenRegistry()
    with pytest.raises(ValueError, match="invalid_token"):
        reg.add_source("bad", "short")
    with pytest.raises(ValueError, match="source_not_found"):
        reg.rotate_source("missing", _tok("z"))
    assert valid_token(_tok("a")) and not valid_token("")


# --- lookup lists: URL + payload validation --------------------------------


def test_lookup_url_normalisation_and_rejection():
    direct = "https://raw.githubusercontent.com/o/r/main/list.json"
    assert normalise_lookup_url(direct) == direct
    # github.com/.../raw/... is rewritten to raw.githubusercontent.com. The
    # whole result is compared: a check that the host name appears somewhere
    # in it would also pass for a URL that only mentions the host.
    assert normalise_lookup_url("https://github.com/o/r/raw/main/list.json") == direct
    assert normalise_lookup_url("https://github.com/o/r/raw/refs/heads/main/list.json") == direct
    for bad in [
        "http://raw.githubusercontent.com/o/r/m/x.json",  # not https
        "https://evil.example/x.json",  # untrusted host
        "https://raw.githubusercontent.com.evil.example/o/r/m/x.json",  # trusted name as a prefix
        "https://evil.example/raw.githubusercontent.com/o/r/m/x.json",  # trusted name in the path
        "https://evil.example/?raw.githubusercontent.com/o/r/m/x.json",  # ... or in the query
        "https://user:pw@raw.githubusercontent.com/o/r/m/x.json",  # credentials
        "https://raw.githubusercontent.com/o/r/m/x.json#frag",  # fragment
    ]:
        with pytest.raises(ValueError, match="invalid_lookup_url"):
            normalise_lookup_url(bad)


def test_expected_sha256_and_document_sha256():
    assert normalise_expected_sha256("") == ""
    digest = "a" * 64
    assert normalise_expected_sha256(digest.upper()) == digest
    with pytest.raises(ValueError, match="invalid_lookup_sha256"):
        normalise_expected_sha256("xyz")
    assert len(document_sha256(b"payload")) == 64


def test_lookup_payload_validation_per_kind():
    companies = normalise_lookup_payload(
        "bluetooth_company_ids",
        {
            "schema_version": 1,
            "kind": "bluetooth_company_ids",
            "items": [{"company_id": "0x004C", "name": "Example"}],
        },
    )
    assert companies[0]["company_id"] == "004C"
    oui = normalise_lookup_payload("ieee_oui", ["AABBCC", "24", "Vendor"])
    assert oui[0]["vendor"] == "Vendor"
    with pytest.raises(ValueError, match="invalid_lookup_payload"):
        normalise_lookup_payload("unknown_kind", {})
    with pytest.raises(ValueError, match="invalid_lookup_payload"):
        normalise_lookup_payload(
            "bluetooth_company_ids",
            {"schema_version": 2, "kind": "bluetooth_company_ids", "items": []},
        )


def test_default_lists_and_public_projection():
    assert len(default_lookup_lists()) == 4
    pub = public_lookup_list(
        {
            "id": "a" * 32,
            "name": "Remote",
            "kind": "ieee_oui",
            "url": "https://raw.githubusercontent.com/o/r/m/x.json",
            "entries": [{"prefix": "AABBCC"}],
        }
    )
    assert pub["origin"] == "remote" and pub["entry_count"] == 1 and pub["status"] == "ready"
    # malformed persisted entries fail closed (dropped), not raised
    assert load_persisted_lists({"items": [{"garbage": True}]}) == []
