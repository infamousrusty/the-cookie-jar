"""Settings, limits, state files and the archive: the parts with no listener."""

from __future__ import annotations

import ipaddress
import json
import os
import stat
from datetime import UTC, datetime

import pytest

from wardrive_receiver.database import WardriveDatabase, normalise_record
from wardrive_receiver.enrichment import OfflineRegistry
from wardrive_receiver.parser import (
    ParserLimits,
    PayloadError,
    extract_records,
    extract_source_metadata,
    parse_payload,
    parse_upload,
)
from wardrive_receiver.security import (
    SourceTokenRegistry,
    generate_token,
    token_is_strong,
    valid_token,
)
from wardrive_receiver.service import state as state_module
from wardrive_receiver.service.archive import ArchiveStore
from wardrive_receiver.service.limits import FailureThrottle, WindowLimiter, peer_key
from wardrive_receiver.service.settings import MIB, ConfigError, from_mapping, load
from wardrive_receiver.service.state import StateError, read_json, write_json_atomic

TLS = {"tls_cert": "/ssl/fullchain.pem", "tls_key": "/ssl/privkey.pem"}

# -- settings -------------------------------------------------------------------


def test_defaults_are_the_safe_ones():
    config = from_mapping({"ingest": dict(TLS)})
    assert config.ingest.host == "127.0.0.1"
    assert config.ingest.require_https is True
    assert config.ingest.trusted_proxies == ()
    assert config.ingest.max_payload_bytes == 10 * MIB
    assert config.ingest.max_concurrent == 2
    assert config.storage.max_archive_bytes == 8192 * MIB
    assert config.storage.min_free_bytes == 2048 * MIB
    assert str(config.admin.socket) == "/run/wardrive-receiver/admin.sock"


def test_a_listener_that_could_never_accept_an_upload_does_not_start():
    with pytest.raises(ConfigError, match="no upload could ever be accepted"):
        from_mapping({})
    # Each of these makes the policy satisfiable, or is an explicit opt-out.
    from_mapping({"ingest": dict(TLS)})
    from_mapping({"ingest": {"trusted_proxies": ["172.30.33.0/24"]}})
    assert from_mapping({"ingest": {"require_https": False}}).ingest.require_https is False


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"ingset": {}}, "unknown section"),
        ({"ingest": {**TLS, "require_htps": False}}, "unknown key"),
        ({"ingest": []}, "must be a table"),
        ({"ingest": {**TLS, "host": "example.org"}}, "IP address"),
        ({"ingest": {**TLS, "host": ""}}, "non-empty string"),
        ({"ingest": {**TLS, "port": 0}}, "between 1 and 65535"),
        ({"ingest": {**TLS, "port": True}}, "whole number"),
        ({"ingest": {**TLS, "port": "8443"}}, "whole number"),
        ({"ingest": {**TLS, "require_https": "no"}}, "true or false"),
        ({"ingest": {"tls_cert": "/ssl/fullchain.pem"}}, "set together"),
        ({"ingest": {"tls_cert": "relative.pem", "tls_key": "/k"}}, "absolute path"),
        ({"ingest": {**TLS, "max_payload_mib": 101}}, "between 1 and 100"),
        ({"ingest": {**TLS, "max_concurrent": 9}}, "between 1 and 8"),
        ({"ingest": {**TLS, "aggregate_per_minute": 5}}, "between 10 and 600"),
        ({"ingest": {**TLS, "body_timeout": 1}}, "between 5 and 900"),
        ({"ingest": {**TLS, "body_timeout": "slow"}}, "must be a number"),
        ({"ingest": {**TLS, "trusted_proxies": "10.0.0.1"}}, "list of addresses"),
        ({"ingest": {**TLS, "trusted_proxies": ["not-an-ip"]}}, "not an address"),
        ({"ingest": {**TLS, "trusted_proxies": ["0.0.0.0/0"]}}, "trust every address"),
        ({"ingest": {**TLS, "trusted_proxies": ["::/0"]}}, "trust every address"),
        ({"ingest": dict(TLS), "storage": {"data_dir": "data"}}, "absolute path"),
        ({"ingest": dict(TLS), "storage": {"max_archive_mib": 1}}, "between 64 and 102400"),
        ({"ingest": dict(TLS), "admin": {"socket": "/" + "s" * 120}}, "longer than"),
        ({"ingest": dict(TLS), "admin": {"socket": 5}}, "non-empty path"),
    ],
)
def test_unsafe_or_mistyped_settings_are_refused(raw, message):
    with pytest.raises(ConfigError, match=message):
        from_mapping(raw)


def test_settings_load_from_a_file(tmp_path):
    path = tmp_path / "receiver.toml"
    path.write_text(
        '[ingest]\nhost = "0.0.0.0"\nport = 8443\nrequire_https = true\n'
        'trusted_proxies = ["172.30.33.0/24", "fd00::1"]\nmax_payload_mib = 20\n'
        f'[storage]\ndata_dir = "{tmp_path}"\nmax_archive_mib = 64\n'
    )
    config = load(path)
    assert config.ingest.host == "0.0.0.0"
    assert config.ingest.max_payload_bytes == 20 * MIB
    assert config.ingest.trusted_proxies == (
        ipaddress.ip_network("172.30.33.0/24"),
        ipaddress.ip_network("fd00::1/128"),
    )
    assert config.storage.data_dir == tmp_path
    path.write_text("[ingest\n")
    with pytest.raises(ConfigError, match="cannot read configuration"):
        load(path)
    with pytest.raises(ConfigError, match="not found"):
        load(tmp_path / "absent.toml")


# -- limits ---------------------------------------------------------------------


def test_failed_attempts_lock_a_peer_out_for_the_window():
    throttle = FailureThrottle(limit=3, window=60)
    assert throttle.retry_after("p", 0) is None
    assert throttle.record_failure("p", 0) is False
    assert throttle.record_failure("p", 10) is False
    assert throttle.retry_after("p", 11) is None
    # The failure that crosses the limit is reported once, for the log line.
    assert throttle.record_failure("p", 20) is True
    assert throttle.retry_after("p", 21) == 39
    assert throttle.retry_after("other", 21) is None
    # The oldest failure ages out; one more attempt is allowed, then it re-locks.
    assert throttle.retry_after("p", 60) is None
    assert throttle.record_failure("p", 60) is True
    assert throttle.retry_after("p", 61) == 9
    # Left alone, the peer is forgotten entirely.
    assert throttle.retry_after("p", 500) is None and len(throttle) == 0


def test_the_table_of_peers_is_bounded():
    throttle = FailureThrottle(limit=2, window=60, max_peers=3)
    for index in range(10):
        throttle.record_failure(f"peer-{index}", float(index))
    assert len(throttle) == 3
    # The most recent offenders are the ones still tracked.
    throttle.record_failure("peer-9", 10.0)
    assert throttle.retry_after("peer-9", 10.5) is not None


@pytest.mark.parametrize(
    ("address", "key"),
    [
        ("192.0.2.10", "192.0.2.10"),
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("::ffff:192.0.2.10", "192.0.2.10"),
        ("fe80::1%eth0", "fe80::/64"),
        (None, "unknown"),
        ("", "unknown"),
        ("not an address", "unknown"),
    ],
)
def test_failures_are_counted_per_address_or_per_ipv6_network(address, key):
    assert peer_key(address) == key


def test_window_limiter_refuses_at_the_limit_and_recovers():
    limiter = WindowLimiter(limit=2, window=60)
    assert limiter.consume(0) is None
    assert limiter.consume(30) is None
    assert limiter.consume(31) == 29
    assert limiter.consume(60) is None
    assert limiter.consume(61) == 29


# -- state files ------------------------------------------------------------------


def test_state_is_written_owner_only_and_replaced_whole(tmp_path):
    path = tmp_path / "state.json"
    assert read_json(path) is None
    write_json_atomic(path, {"a": 1})
    write_json_atomic(path, {"a": 2})
    assert read_json(path) == {"a": 2}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [entry.name for entry in tmp_path.iterdir()] == ["state.json"]


def test_a_failed_write_keeps_the_previous_state_and_leaves_no_debris(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    write_json_atomic(path, {"generation": 1})

    def fail(source, destination):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(state_module.os, "replace", fail)
    with pytest.raises(StateError, match="No space left"):
        write_json_atomic(path, {"generation": 2})
    assert read_json(path) == {"generation": 1}
    assert [entry.name for entry in tmp_path.iterdir()] == ["state.json"]


def test_unreadable_state_is_an_error_not_an_empty_state(tmp_path):
    path = tmp_path / "state.json"
    path.write_bytes(b"\xff\xfe{")
    with pytest.raises(StateError, match="not valid JSON"):
        read_json(path)
    for text in ('{"half":', "9" * 5000, "[" * 100_000):
        path.write_text(text)
        with pytest.raises(StateError, match="not valid JSON"):
            read_json(path)
    with pytest.raises(StateError, match="cannot read"):
        read_json(tmp_path)  # a directory


def test_a_directory_that_cannot_be_written_is_a_state_error(tmp_path):
    with pytest.raises(StateError, match="cannot write"):
        write_json_atomic(tmp_path / "absent" / "state.json", {})


# -- the archive ------------------------------------------------------------------


def _write(archive, upload_id="a" * 32, payload=b"MAC,SSID\n", fmt="csv"):
    return archive.write_sync(
        upload_id, datetime(2026, 10, 12, tzinfo=UTC), fmt, payload, {"submission_id": upload_id}
    )


def test_archive_layout_is_what_recovery_reads(tmp_path):
    archive = ArchiveStore(tmp_path / "archive")
    archive.prepare_sync()
    relative, written = _write(archive)
    assert relative == f"incoming/2026-10-12/{'a' * 32}"
    upload = tmp_path / "archive" / relative
    assert (upload / "payload.csv").read_bytes() == b"MAC,SSID\n"
    assert json.loads((upload / "metadata.json").read_text()) == {"submission_id": "a" * 32}
    assert written == archive.size_bytes_sync()
    # Exactly the glob WardriveDatabase.restore_archive_sync uses.
    assert [p.parent.name for p in (tmp_path / "archive").glob("incoming/*/*/metadata.json")] == [
        "a" * 32
    ]
    assert _write(archive, "b" * 32, b"DATA:AP:x\n", "biscuit_stream")[0].endswith("b" * 32)
    assert (tmp_path / "archive" / "incoming" / "2026-10-12" / ("b" * 32) / "payload.txt").exists()


def test_an_upload_id_can_never_replace_an_archived_upload(tmp_path):
    archive = ArchiveStore(tmp_path / "archive")
    archive.prepare_sync()
    relative, _ = _write(archive, payload=b"original\n")
    with pytest.raises(OSError):
        _write(archive, payload=b"replacement\n")
    assert (tmp_path / "archive" / relative / "payload.csv").read_bytes() == b"original\n"
    # The failed attempt left nothing in staging to be mistaken for an upload.
    assert list((tmp_path / "archive" / "staging").iterdir()) == []


def test_work_left_by_a_crash_is_discarded_and_never_indexed(tmp_path):
    archive = ArchiveStore(tmp_path / "archive")
    archive.prepare_sync()
    torn = tmp_path / "archive" / "staging" / ("c" * 32)
    torn.mkdir()
    (torn / "payload.csv").write_bytes(b"half an upl")
    (torn / "metadata.json").write_text(json.dumps({"submission_id": "c" * 32, "format": "csv"}))

    database = WardriveDatabase(tmp_path / "wardrive.sqlite3")
    database.initialize_sync()
    assert database.restore_archive_sync(archive.root)["indexed"] == 0
    archive.prepare_sync()
    assert not torn.exists()


def test_removal_is_confined_to_the_archive(tmp_path):
    archive = ArchiveStore(tmp_path / "archive")
    archive.prepare_sync()
    relative, _ = _write(archive)
    outside = tmp_path / "keep"
    outside.mkdir()
    for escape in ("../keep", "incoming/../../keep", "/etc", "staging", "incoming"):
        with pytest.raises(ValueError, match="not an archived upload"):
            archive.remove_sync(escape)
    assert outside.exists()
    archive.remove_sync(relative)
    assert not (tmp_path / "archive" / relative).exists()
    assert archive.size_bytes_sync() == 0


# -- core changes that the service relies on -----------------------------------------


@pytest.mark.parametrize(
    "token",
    [
        "a" * 32,
        "ab" * 20,
        "abcdefgh" * 5,
        "password" * 6,
        "node-token-" + "A" * 32,
        # A varied alphabet does not rescue a token that is mostly one character.
        "a" * 30 + "bcdefghijk",
        "0" * 500,
        "short",
        "",
    ],
)
def test_weak_tokens_are_refused_by_the_registry(token):
    """Review finding S6: length and character set alone admitted ``aaaa…``."""
    assert not token_is_strong(token)
    registry = SourceTokenRegistry()
    with pytest.raises(ValueError, match=r"weak_token|invalid_token"):
        registry.add_source("weak", token)
    source_id = registry.add_source("strong", generate_token())
    with pytest.raises(ValueError, match=r"weak_token|invalid_token"):
        registry.rotate_source(source_id, token)


def test_generated_tokens_are_valid_strong_and_distinct():
    tokens = {generate_token() for _ in range(200)}
    assert len(tokens) == 200
    assert all(len(t) == 43 and valid_token(t) and token_is_strong(t) for t in tokens)
    # Operator-generated secrets of the usual kinds pass too.
    assert token_is_strong(os.urandom(32).hex())


def test_a_suspended_source_does_not_authenticate_and_the_last_can_be_revoked():
    registry = SourceTokenRegistry()
    token = generate_token()
    source_id = registry.add_source("only", token)
    registry.set_source_enabled(source_id, False)
    assert registry.authenticate(token) is None
    # Suspension survives a save and a load.
    assert SourceTokenRegistry(registry.as_store_data()).authenticate(token) is None
    registry.set_source_enabled(source_id, True)
    assert registry.authenticate(token)["source_id"] == source_id
    with pytest.raises(ValueError, match="source_not_found"):
        registry.set_source_enabled("missing", True)
    # The default still protects callers that need one credential to exist.
    with pytest.raises(ValueError, match="last_source"):
        registry.remove_source(source_id)
    registry.remove_source(source_id, allow_last=True)
    assert registry.authenticate(token) is None and registry.list_sources() == []


ENVELOPE = json.dumps(
    {
        "format": "biscuit-observations",
        "version": 1,
        "drive": {"id": "d1"},
        "includes": ["wifi"],
        "wifi": [{"MAC": "aa:bb:cc:dd:ee:ff", "SSID": "n"}, {"MAC": "11:22:33:44:55:66"}],
    }
).encode()


@pytest.mark.parametrize(
    ("payload", "content_type"),
    [
        (ENVELOPE, "application/json"),
        (b'[{"MAC": "aa:bb:cc:dd:ee:ff"}]', "application/json"),
        (b"MAC,SSID\naa:bb:cc:dd:ee:ff,n\n", "text/csv"),
        (b"DATA:AP:MyNet,aa:bb:cc:dd:ee:ff,36,-40,[WPA2-PSK]\n", None),
    ],
)
def test_a_checked_upload_agrees_with_the_separate_parsers(payload, content_type):
    parsed = parse_upload(payload, content_type)
    fmt, count = parse_payload(payload, content_type)
    assert parsed.format == fmt and parsed.count == count
    for _ in range(2):  # they can be gone through again
        assert list(parsed.records) == extract_records(payload, fmt)
    assert parsed.source_metadata == extract_source_metadata(payload, fmt)


def test_a_checked_upload_is_under_the_same_limits():
    limits = ParserLimits(max_records=1, max_line_bytes=65_536, max_json_depth=4)
    with pytest.raises(PayloadError, match="too_many_records"):
        parse_upload(b'[{"a": 1}, {"a": 2}]', "application/json", limits)
    with pytest.raises(PayloadError, match="json_nesting_too_deep"):
        parse_upload(b"[[[[[1]]]]]", "application/json", limits)
    with pytest.raises(PayloadError, match="empty_payload"):
        parse_upload(b"", "application/json", limits)


@pytest.mark.parametrize("value", [10**40, -(10**40), 2**63, "9" * 30, 1e300])
def test_integers_sqlite_cannot_hold_are_dropped_not_fatal(tmp_path, value):
    """Found by the hostile-shape ingest test: one field failed the whole insert."""
    row = {
        "MAC": "aa:bb:cc:dd:ee:ff",
        "Channel": value,
        "Frequency": value,
        "spamHint": value,
        "SF": value,
        "PCI": value,
    }
    record = normalise_record(row, "a" * 32, 1, OfflineRegistry.load(), [])
    for field in ("channel", "frequency", "spam_hint", "sf_flags", "pci"):
        assert record[field] is None
    # The value is not lost: the source record is kept verbatim.
    assert json.loads(record["raw_json"])["Channel"] == value

    database = WardriveDatabase(tmp_path / "wardrive.sqlite3")
    database.initialize_sync()
    payload = json.dumps([row]).encode()
    metadata = {"submission_id": "a" * 32, "format": "json"}
    assert database.ingest_upload_sync(payload, metadata, "incoming/x/y") == 1
