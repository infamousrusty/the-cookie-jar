"""The upload endpoint: every refusal, in order, and what an accepted upload leaves.

These are tests of a trust boundary. Each one states the property it holds the
listener to, and drives a real aiohttp server to check it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import stat
import threading
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("aiohttp")

from service_helpers import (
    CSV_UPLOAD,
    INGEST_PATH,
    STREAM_UPLOAD,
    bearer,
    make_config,
    run,
    with_ingest,
)

from wardrive_receiver import database as database_module
from wardrive_receiver.security import token_digest
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service.archive import ArchiveStore
from wardrive_receiver.service.ingest import GATE
from wardrive_receiver.service.receiver import (
    IngestRejected,
    Receiver,
    idempotent_upload_id,
)
from wardrive_receiver.service.state import StateError

CSV = {"Content-Type": "text/csv"}


async def _node(receiver: Receiver, name: str = "Node North", quota: int = 60):
    source_id, token = await receiver.add_source(name, quota)
    return source_id, token


async def _post(client, token, payload=CSV_UPLOAD, **headers):
    return await client.post(INGEST_PATH, data=payload, headers={**bearer(token), **CSV, **headers})


def _archived(config):
    return sorted((config.storage.data_dir / "archive" / "incoming").glob("*/*"))


# -- an accepted upload ------------------------------------------------------


def test_accepted_upload_is_archived_indexed_and_private(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        source_id, token = await _node(receiver)
        response = await _post(client, token)
        assert response.status == 200
        result = await response.json()
        assert result["status"] == "accepted"
        assert result["records"] == 2
        assert result["format"] == "csv"
        assert result["sha256"] == hashlib.sha256(CSV_UPLOAD).hexdigest()
        # Hardened response headers, and no version disclosure.
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Server"] == "wardrive-receiver"

        (upload,) = _archived(config)
        assert upload.name == result["upload_id"]
        assert (upload / "payload.csv").read_bytes() == CSV_UPLOAD
        metadata = json.loads((upload / "metadata.json").read_text())
        assert metadata["source_id"] == source_id
        assert metadata["payload_sha256"] == result["sha256"]
        # Owner-only on disk: captures are personal data.
        for path in (upload / "payload.csv", upload / "metadata.json"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        for directory in (upload, upload.parent, config.storage.data_dir):
            assert stat.S_IMODE(directory.stat().st_mode) == 0o700

        stored = receiver.database.get_upload_sync(result["upload_id"])
        assert stored["record_count"] == 2 and stored["source_id"] == source_id
        status = await receiver.status()
        assert status["uploads"] == 1 and status["observations"] == 2
        assert status["archive_bytes"] > len(CSV_UPLOAD)

        # The credential is nowhere on disk; only its digest is.
        state = (config.storage.data_dir / "sources.json").read_text()
        assert token not in state and token_digest(token) in state
        assert stat.S_IMODE((config.storage.data_dir / "sources.json").stat().st_mode) == 0o600

    run(with_ingest(config, body))


def test_stream_and_json_uploads_are_detected(tmp_path):
    envelope = json.dumps(
        {
            "format": "biscuit-observations",
            "version": 1,
            "drive": {"name": "evening"},
            "wifi": [{"MAC": "aa:bb:cc:dd:ee:ff", "SSID": "x", "RSSI": -50}],
        }
    ).encode()

    async def body(client, receiver):
        _, token = await _node(receiver)
        stream = await client.post(INGEST_PATH, data=STREAM_UPLOAD, headers=bearer(token))
        assert stream.status == 200 and (await stream.json())["format"] == "biscuit_stream"
        as_json = await client.post(
            INGEST_PATH,
            data=envelope,
            headers={**bearer(token), "Content-Type": "application/json"},
        )
        result = await as_json.json()
        assert as_json.status == 200 and result["format"] == "json" and result["records"] == 1
        # Envelope metadata survives the single parse.
        stored = receiver.database.get_upload_sync(result["upload_id"])
        assert stored["source_metadata"]["drive"] == {"name": "evening"}

    run(with_ingest(make_config(tmp_path), body))


def test_reachability_check_needs_a_token_and_spends_no_quota(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver, quota=1)
        assert (await client.get(INGEST_PATH)).status == 401
        for _ in range(3):
            response = await client.get(INGEST_PATH, headers=bearer(token))
            assert response.status == 200
            assert (await response.json())["status"] == "ok"
        assert (await _post(client, token)).status == 200

    run(with_ingest(make_config(tmp_path), body))


def test_only_the_endpoint_and_its_methods_exist(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        assert (await client.put(INGEST_PATH, data=b"x", headers=bearer(token))).status == 405
        assert (await client.delete(INGEST_PATH, headers=bearer(token))).status == 405
        assert (await client.get("/", headers=bearer(token))).status == 404
        assert (await client.get("/v1/sources", headers=bearer(token))).status == 404

    run(with_ingest(make_config(tmp_path), body))


# -- step 1: TLS policy --------------------------------------------------------


def test_plain_http_is_refused_before_the_credential_is_read(tmp_path):
    config = make_config(tmp_path, require_https=True)

    async def body(client, receiver):
        _, token = await _node(receiver)
        response = await _post(client, token)
        assert response.status == 403
        assert (await response.json())["error"] == "https_required"
        # A client cannot talk its way past the policy with a header.
        spoofed = await _post(client, token, **{"X-Forwarded-Proto": "https"})
        assert spoofed.status == 403
        assert _archived(config) == []

    run(with_ingest(config, body))


def test_a_trusted_proxy_vouches_for_tls_and_only_its_own_header_counts(tmp_path):
    import ipaddress

    config = make_config(
        tmp_path, require_https=True, trusted_proxies=(ipaddress.ip_network("127.0.0.0/8"),)
    )

    async def body(client, receiver):
        _, token = await _node(receiver)
        assert (await _post(client, token, **{"X-Forwarded-Proto": "https"})).status == 200
        assert (await _post(client, token, **{"X-Forwarded-Proto": "http"})).status == 403
        # The value the nearest proxy appended is the last one.
        assert (await _post(client, token, **{"X-Forwarded-Proto": "https, http"})).status == 403
        assert (await _post(client, token)).status == 403

    run(with_ingest(config, body))


# -- steps 2 and 3: lock-out and authentication ---------------------------------


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Basic dXNlcjpwYXNz",
        "Bearer short",
        "Bearer has spaces in it but is long enough to pass a length check",
        "Token " + "a" * 43,
    ],
)
def test_missing_or_malformed_credentials_are_unauthorized(tmp_path, authorization):
    config = make_config(tmp_path)

    async def body(client, receiver):
        await _node(receiver)
        headers = dict(CSV)
        if authorization is not None:
            headers["Authorization"] = authorization
        response = await client.post(INGEST_PATH, data=CSV_UPLOAD, headers=headers)
        assert response.status == 401
        assert response.headers["WWW-Authenticate"].startswith("Bearer")
        assert (await response.json()) == {"error": "unauthorized"}
        assert _archived(config) == []

    run(with_ingest(config, body))


def test_a_valid_looking_but_unknown_token_is_unauthorized(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        wrong = token[:-4] + ("abcd" if not token.endswith("abcd") else "dcba")
        assert (await _post(client, wrong)).status == 401
        # Two Authorization headers are ambiguous, so neither is believed.
        raw = await client.post(
            INGEST_PATH,
            data=CSV_UPLOAD,
            headers=[("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {wrong}")],
        )
        assert raw.status == 401

    run(with_ingest(make_config(tmp_path), body))


def test_lock_out_blocks_even_the_correct_token(tmp_path, caplog):
    """Review finding S6: the throttle must block, not just change the error."""
    config = make_config(tmp_path)

    async def body(client, receiver):
        _, token = await _node(receiver)
        for _ in range(20):
            assert (await client.post(INGEST_PATH, data=b"x")).status == 401
        blocked = await client.post(INGEST_PATH, data=b"x")
        assert blocked.status == 429
        assert (await blocked.json())["error"] == "too_many_failed_attempts"
        assert 1 <= int(blocked.headers["Retry-After"]) <= 60
        # The right credential does not get through while the peer is locked out.
        assert (await _post(client, token)).status == 429
        assert (await client.get(INGEST_PATH, headers=bearer(token))).status == 429
        assert _archived(config) == []

    with caplog.at_level(logging.WARNING):
        run(with_ingest(config, body))
    # One line for the lock-out, not one per attempt.
    assert caplog.text.count("locked out") == 1


def test_lock_out_is_per_client_behind_a_trusted_proxy(tmp_path):
    """Review finding S6: peers behind one proxy must not share one counter."""
    import ipaddress

    config = make_config(tmp_path, trusted_proxies=(ipaddress.ip_network("127.0.0.1"),))

    async def body(client, receiver):
        _, token = await _node(receiver)
        attacker = {"X-Forwarded-For": "198.51.100.7"}
        for _ in range(20):
            assert (await client.post(INGEST_PATH, data=b"x", headers=attacker)).status == 401
        assert (await client.post(INGEST_PATH, data=b"x", headers=attacker)).status == 429
        # A different client through the same proxy is unaffected.
        assert (await _post(client, token, **{"X-Forwarded-For": "203.0.113.9"})).status == 200
        # A forged left-most entry does not move the attacker to a new counter.
        forged = {"X-Forwarded-For": "203.0.113.9, 198.51.100.7"}
        assert (await client.post(INGEST_PATH, data=b"x", headers=forged)).status == 429

    run(with_ingest(config, body))


def test_forwarding_headers_from_an_untrusted_peer_are_ignored(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        _, token = await _node(receiver)
        for index in range(20):
            headers = {"X-Forwarded-For": f"198.51.100.{index}"}
            assert (await client.post(INGEST_PATH, data=b"x", headers=headers)).status == 401
        # Rotating the header did not rotate the counter.
        assert (await _post(client, token, **{"X-Forwarded-For": "203.0.113.9"})).status == 429

    run(with_ingest(config, body))


# -- steps 4 and 5: budgets ----------------------------------------------------------


def test_node_quota_is_enforced_persisted_and_spent_on_bad_bodies(tmp_path):
    config = make_config(tmp_path)
    tokens = {}

    async def first_run(client, receiver):
        _, tokens["node"] = await _node(receiver, quota=2)
        assert (await _post(client, tokens["node"])).status == 200
        # A malformed body still spends the budget: the budget bounds work.
        assert (await _post(client, tokens["node"], payload=b"\xff\xfe")).status == 400
        limited = await _post(client, tokens["node"])
        assert limited.status == 429
        assert (await limited.json())["error"] == "source_quota_exceeded"
        assert 1 <= int(limited.headers["Retry-After"]) <= 3600

    async def after_restart(client, receiver):
        # The window survives a restart; it is not reset by one.
        assert (await _post(client, tokens["node"])).status == 429

    run(with_ingest(config, first_run))
    run(with_ingest(config, after_restart))


def test_quota_that_cannot_be_written_refuses_the_upload(tmp_path, monkeypatch):
    """Fail closed: an upload that cannot be counted is not accepted."""
    config = make_config(tmp_path)

    async def body(client, receiver):
        _, token = await _node(receiver)

        def refuse(path, data):
            raise StateError("cannot write sources.json: disk full")

        monkeypatch.setattr(receiver_module, "write_json_atomic", refuse)
        response = await _post(client, token)
        assert response.status == 503
        assert (await response.json())["error"] == "quota_state_unavailable"
        assert "Retry-After" in response.headers
        assert _archived(config) == []

    run(with_ingest(config, body))


def test_receiver_wide_ceiling_applies_across_nodes(tmp_path):
    config = make_config(tmp_path, aggregate_per_minute=10)

    async def body(client, receiver):
        _, first = await _node(receiver, "A")
        _, second = await _node(receiver, "B")
        for index in range(10):
            assert (await _post(client, first if index % 2 else second)).status == 200
        limited = await _post(client, first)
        assert limited.status == 429
        assert (await limited.json())["error"] == "receiver_rate_limited"
        assert "Retry-After" in limited.headers

    run(with_ingest(config, body))


def test_uploads_in_memory_are_bounded_and_excess_is_refused_not_queued(tmp_path):
    config = make_config(tmp_path, max_concurrent=1)

    async def body(client, receiver):
        _, token = await _node(receiver)
        release = asyncio.Event()

        async def slow_body():
            yield CSV_UPLOAD[:10]
            await release.wait()
            yield CSV_UPLOAD[10:]

        first = asyncio.create_task(
            client.post(INGEST_PATH, data=slow_body(), headers={**bearer(token), **CSV})
        )
        for _ in range(200):
            if client.app[GATE].in_flight:
                break
            await asyncio.sleep(0.01)
        second = await _post(client, token)
        assert second.status == 503
        assert (await second.json())["error"] == "busy"
        assert "Retry-After" in second.headers
        release.set()
        assert (await first).status == 200
        # The slot is released: the next upload is admitted.
        assert (await _post(client, token)).status == 200

    run(with_ingest(config, body))


# -- step 6: headers and body ---------------------------------------------------


def test_declared_oversize_body_is_refused_without_being_read(tmp_path):
    config = make_config(tmp_path, max_payload_bytes=1024)

    async def body(client, receiver):
        _, token = await _node(receiver)
        response = await _post(client, token, payload=b"a" * 1025)
        assert response.status == 413
        assert (await response.json())["error"] == "payload_too_large"
        assert (await _post(client, token, payload=CSV_UPLOAD)).status == 200

    run(with_ingest(config, body))


def test_declared_oversize_body_is_refused_before_any_of_it_arrives(tmp_path):
    """The refusal must not wait for a body the client has only announced."""
    config = make_config(tmp_path, max_payload_bytes=1024, body_timeout=30.0)

    async def body(client, receiver):
        _, token = await _node(receiver)
        reader, writer = await asyncio.open_connection("127.0.0.1", client.port)
        writer.write(
            (
                f"POST {INGEST_PATH} HTTP/1.1\r\nHost: receiver\r\n"
                f"Authorization: Bearer {token}\r\nContent-Type: text/csv\r\n"
                "Content-Length: 104857600\r\n\r\n"
            ).encode()
        )
        await writer.drain()
        status_line = await asyncio.wait_for(reader.readline(), 5)
        writer.close()
        assert status_line.startswith(b"HTTP/1.1 413")

    run(with_ingest(config, body))


def test_streamed_oversize_body_is_cut_off_at_the_cap(tmp_path):
    """No Content-Length to trust: the cap is enforced on the bytes themselves."""
    config = make_config(tmp_path, max_payload_bytes=1024)

    async def body(client, receiver):
        _, token = await _node(receiver)

        async def endless():
            for _ in range(64):
                yield b"a" * 512

        response = await client.post(INGEST_PATH, data=endless(), headers={**bearer(token), **CSV})
        assert response.status == 413
        assert _archived(config) == []

    run(with_ingest(config, body))


def test_a_stalled_body_times_out(tmp_path):
    config = make_config(tmp_path, body_timeout=0.3)

    async def body(client, receiver):
        _, token = await _node(receiver)
        stall = asyncio.Event()

        async def stalled():
            yield b"WigleWifi"
            await stall.wait()

        response = await client.post(INGEST_PATH, data=stalled(), headers={**bearer(token), **CSV})
        assert response.status == 408
        assert (await response.json())["error"] == "body_timeout"
        stall.set()

    run(with_ingest(config, body))


@pytest.mark.parametrize(
    ("payload", "headers", "status", "code"),
    [
        (b"", {}, 400, "empty_payload"),
        (b"   \n", {}, 400, "empty_payload"),
        (b"\xff\xfe\x00binary", {"Content-Type": "application/octet-stream"}, 400, None),
        (b"plain words with no structure", {"Content-Type": "text/plain"}, 400, None),
        (b"{not json", {"Content-Type": "application/json"}, 400, "invalid_json"),
        (b"--b\r\n\r\nx\r\n--b--", {"Content-Type": "multipart/form-data; boundary=b"}, 415, None),
        (CSV_UPLOAD, {"Content-Type": "text/csv", "Content-Encoding": "gzip"}, 415, None),
        (CSV_UPLOAD, {"Content-Type": "text/csv", "Idempotency-Key": "has space"}, 400, None),
        (CSV_UPLOAD, {"Content-Type": "text/csv", "Idempotency-Key": "k" * 201}, 400, None),
        (CSV_UPLOAD, {"Content-Type": "text/csv", "Expect": "200-ok"}, 417, None),
    ],
)
def test_bad_requests_are_refused_and_leave_nothing(tmp_path, payload, headers, status, code):
    config = make_config(tmp_path)

    async def body(client, receiver):
        _, token = await _node(receiver)
        response = await client.post(
            INGEST_PATH, data=payload, headers={**bearer(token), **headers}
        )
        assert response.status == status
        error = (await response.json())["error"]
        assert error.replace("_", "").isalnum()
        if code is not None:
            assert error == code
        assert _archived(config) == []
        assert (await receiver.status())["uploads"] == 0

    run(with_ingest(config, body))


def test_error_codes_never_echo_payload_text(tmp_path):
    hostile = b"DATA:<script>alert(1)</script>:x\n"

    async def body(client, receiver):
        _, token = await _node(receiver)
        response = await client.post(INGEST_PATH, data=hostile, headers=bearer(token))
        assert response.status == 400
        text = await response.text()
        assert "script" not in text
        assert json.loads(text)["error"].replace("_", "").isalnum()

    run(with_ingest(make_config(tmp_path), body))


def test_expect_continue_is_only_answered_after_admission(tmp_path):
    """An unauthenticated client is never invited to send its body."""

    async def exchange(port, token, send_body):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            (
                f"POST {INGEST_PATH} HTTP/1.1\r\nHost: receiver\r\n"
                f"Authorization: Bearer {token}\r\nContent-Type: text/csv\r\n"
                f"Content-Length: {len(CSV_UPLOAD)}\r\nExpect: 100-continue\r\n\r\n"
            ).encode()
        )
        await writer.drain()
        first = await asyncio.wait_for(reader.readline(), 5)
        if send_body and first.startswith(b"HTTP/1.1 100"):
            await reader.readline()
            writer.write(CSV_UPLOAD)
            await writer.drain()
            final = await asyncio.wait_for(reader.readline(), 5)
        else:
            final = first
        writer.close()
        return first, final

    async def body(client, receiver):
        _, token = await _node(receiver)
        first, final = await exchange(client.port, "x" * 43, send_body=True)
        assert first.startswith(b"HTTP/1.1 401") and final == first
        first, final = await exchange(client.port, token, send_body=True)
        assert first.startswith(b"HTTP/1.1 100 Continue")
        assert final.startswith(b"HTTP/1.1 200")

    run(with_ingest(make_config(tmp_path), body))


# -- step 7: parse once, archive, index -------------------------------------------


def test_a_payload_is_checked_once_and_never_on_the_event_loop(tmp_path, monkeypatch):
    """Review finding S1."""
    seen = []
    real_parse = receiver_module.parse_upload

    def spy(payload, content_type, limits):
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        seen.append((threading.current_thread().name, on_loop))
        return real_parse(payload, content_type, limits)

    def second_parse(*args, **kwargs):
        raise AssertionError("the index read a payload that the listener had already checked")

    async def body(client, receiver):
        _, token = await _node(receiver)
        monkeypatch.setattr(receiver_module, "parse_upload", spy)
        monkeypatch.setattr(database_module, "iter_records", second_parse)
        assert (await _post(client, token)).status == 200

    run(with_ingest(make_config(tmp_path), body))
    assert len(seen) == 1
    thread_name, on_loop = seen[0]
    assert thread_name.startswith("receiver") and not on_loop


def test_replay_with_the_same_key_is_idempotent(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        source_id, token = await _node(receiver)
        key = {"Idempotency-Key": "drive-2026-10-12-0001"}
        first = await (await _post(client, token, **key)).json()
        replay = await _post(client, token, **key)
        assert replay.status == 200
        second = await replay.json()
        assert first["status"] == "accepted" and second["status"] == "duplicate"
        assert second["upload_id"] == first["upload_id"]
        assert second["upload_id"] == idempotent_upload_id(source_id, "drive-2026-10-12-0001")
        assert second["records"] == 2
        assert len(_archived(config)) == 1 and (await receiver.status())["uploads"] == 1

        # Same key, different bytes: a client bug or a tampered retry.
        conflict = await _post(client, token, payload=STREAM_UPLOAD, **key)
        assert conflict.status == 409
        assert (await conflict.json())["error"] == "idempotency_key_reused"
        assert len(_archived(config)) == 1

    run(with_ingest(config, body))


def test_keys_are_scoped_to_the_node_and_absent_keys_do_not_deduplicate(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        _, first = await _node(receiver, "A")
        _, second = await _node(receiver, "B")
        key = {"Idempotency-Key": "same-key"}
        one = await (await _post(client, first, **key)).json()
        two = await (await _post(client, second, payload=STREAM_UPLOAD, **key)).json()
        assert one["status"] == two["status"] == "accepted"
        assert one["upload_id"] != two["upload_id"]
        assert (await (await _post(client, first)).json())["status"] == "accepted"
        assert (await (await _post(client, first)).json())["status"] == "accepted"
        assert len(_archived(config)) == 4

    run(with_ingest(config, body))


def test_replay_after_a_crash_between_archive_and_index_is_still_idempotent(tmp_path):
    """The archive is recovered at start-up, so the replay finds its upload."""
    config = make_config(tmp_path)
    saved = {}

    async def register(client, receiver):
        saved["source_id"], saved["token"] = await _node(receiver)

    run(with_ingest(config, register))

    # What a crash leaves: the upload on disk, nothing in the index.
    upload_id = idempotent_upload_id(saved["source_id"], "k-1")
    archive = ArchiveStore(config.storage.data_dir / "archive")
    archive.write_sync(
        upload_id,
        datetime.now(UTC),
        "csv",
        CSV_UPLOAD,
        {
            "submission_id": upload_id,
            "received_at": datetime.now(UTC).isoformat(),
            "format": "csv",
            "content_type": "text/csv",
            "payload_sha256": hashlib.sha256(CSV_UPLOAD).hexdigest(),
            "source_id": saved["source_id"],
            "source_name": "Node North",
        },
    )

    async def replay(client, receiver):
        assert (await receiver.status())["uploads"] == 1
        response = await _post(client, saved["token"], **{"Idempotency-Key": "k-1"})
        result = await response.json()
        assert response.status == 200 and result["status"] == "duplicate"
        assert result["upload_id"] == upload_id and result["records"] == 2
        assert len(_archived(config)) == 1

    run(with_ingest(config, replay))


def test_a_full_archive_refuses_uploads(tmp_path):
    """Full is what the uploads and their index take together."""
    empty = run(with_ingest(make_config(tmp_path / "empty"), _index_bytes))
    config = make_config(tmp_path, max_archive_bytes=empty + len(CSV_UPLOAD) + 10)

    async def body(client, receiver):
        await _looked_over(receiver)
        _, token = await _node(receiver)
        assert (await _post(client, token)).status == 200
        assert receiver.archive_bytes < empty
        full = await _post(client, token)
        assert full.status == 507
        assert (await full.json())["error"] == "archive_quota_exceeded"
        assert len(_archived(config)) == 1
        assert (await receiver.status())["quota_reached"] == 1
        document = await receiver.diagnostics()
        assert document["process"]["refusing_uploads"] == "archive_quota_exceeded"
        await receiver.purge_expired(datetime.now(UTC) + timedelta(days=365))
        assert (await receiver.status())["quota_reached"] == 0

    run(with_ingest(config, body))


async def _looked_over(receiver):
    """The index is read once after the start. Until then a write cannot empty its log, which
    counts as well."""
    await receiver._looking


async def _index_bytes(_client, receiver):
    await _looked_over(receiver)
    return receiver.database.size_sync()


def test_archive_size_is_measured_once_at_start_not_per_upload(tmp_path, monkeypatch):
    """Review finding S2: no walk of the whole archive on every POST."""
    config = make_config(tmp_path)
    walks = []
    real = ArchiveStore.size_bytes_sync

    def counting(self):
        walks.append(1)
        return real(self)

    monkeypatch.setattr(ArchiveStore, "size_bytes_sync", counting)

    async def body(client, receiver):
        _, token = await _node(receiver)
        for _ in range(3):
            assert (await _post(client, token)).status == 200
        return (await receiver.status())["archive_bytes"]

    first_total = run(with_ingest(config, body))
    assert len(walks) == 1

    async def restarted(client, receiver):
        return (await receiver.status())["archive_bytes"]

    # The running total and a fresh measurement agree.
    assert run(with_ingest(config, restarted)) == first_total


def test_a_failed_index_leaves_nothing_behind_and_a_retry_succeeds(tmp_path, monkeypatch):
    """A 5xx must mean "not stored", or a retry stores the upload twice."""
    config = make_config(tmp_path)

    async def body(client, receiver):
        _, token = await _node(receiver)
        database = receiver.database
        real = database.ingest_upload_sync

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr(database, "ingest_upload_sync", broken)
        failed = await _post(client, token, **{"Idempotency-Key": "k"})
        assert failed.status == 500
        assert (await failed.json()) == {"error": "storage_error"}
        assert _archived(config) == []
        assert (await receiver.status())["archive_bytes"] == 0

        monkeypatch.setattr(database, "ingest_upload_sync", real)
        retried = await _post(client, token, **{"Idempotency-Key": "k"})
        assert retried.status == 200 and (await retried.json())["status"] == "accepted"
        assert len(_archived(config)) == 1

    run(with_ingest(config, body))


def test_a_credential_revoked_while_the_body_arrives_stores_nothing(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        source_id, token = await _node(receiver)
        source = receiver.authenticate(token)
        await receiver.rotate_source(source_id)
        with pytest.raises(IngestRejected) as rejected:
            await receiver.accept(
                token=token,
                source=source,
                payload=CSV_UPLOAD,
                content_type="text/csv",
                idempotency_key=None,
            )
        assert rejected.value.status == 401
        assert _archived(config) == []

    run(with_ingest(config, body))


@pytest.mark.parametrize(
    "records",
    [
        [{"MAC": ["aa:bb:cc:dd:ee:ff"], "SSID": {"nested": True}, "RSSI": "loud"}],
        [{"MAC": None, "SSID": None, "RSSI": None, "Channel": 10**40}],
        [1, "two", None, [3], {"lat": "north", "lon": float(10**30)}],
        [{"timestamp": {"a": 1}, "latitude": [], "frequency": "x" * 5000}],
        [{"\u0000": "\u0000", "MAC": "😀" * 100}],
    ],
)
def test_hostile_record_shapes_are_stored_or_refused_never_a_server_error(tmp_path, records):
    async def body(client, receiver):
        _, token = await _node(receiver)
        response = await client.post(
            INGEST_PATH,
            data=json.dumps(records).encode(),
            headers={**bearer(token), "Content-Type": "application/json"},
        )
        assert response.status in {200, 400}

    run(with_ingest(make_config(tmp_path), body))


def test_logs_carry_no_credential_and_no_captured_data(tmp_path, caplog):
    async def body(client, receiver):
        _, token = await _node(receiver)
        assert (await _post(client, token)).status == 200
        broken = await client.post(
            INGEST_PATH,
            data=b'{"SSID": "leaky-network", broken',
            headers={**bearer(token), "Content-Type": "application/json"},
        )
        assert broken.status == 400
        assert (await client.post(INGEST_PATH, data=b"x")).status == 401
        return token

    with caplog.at_level(logging.DEBUG):
        token = run(with_ingest(make_config(tmp_path), body))
    assert "upload accepted" in caplog.text
    assert token not in caplog.text and token_digest(token) not in caplog.text
    for captured in ("test-network", "leaky-network", "AA:BB:CC:DD:EE:FF", "aa:bb:cc:dd:ee:ff"):
        assert captured not in caplog.text


def test_corrupt_credential_state_stops_the_service_and_is_left_untouched(tmp_path):
    """Starting empty would discard every digest and overwrite the evidence."""
    config = make_config(tmp_path)
    config.storage.data_dir.mkdir(parents=True)
    state = config.storage.data_dir / "sources.json"
    state.write_text("{ torn")

    async def start():
        receiver = Receiver(config)
        with pytest.raises(StateError):
            await receiver.start()

    run(start())
    assert state.read_text() == "{ torn"


# -- who the client is ----------------------------------------------------------


def _request(remote, headers=()):
    from aiohttp.test_utils import make_mocked_request
    from multidict import CIMultiDict

    class _Transport:
        def get_extra_info(self, name, default=None):
            return (remote, 40000) if name == "peername" and remote else default

    return make_mocked_request(
        "POST", INGEST_PATH, headers=CIMultiDict(headers), transport=_Transport()
    )


@pytest.mark.parametrize(
    ("remote", "headers", "expected"),
    [
        # Not from a proxy: headers are the client's own claims, and ignored.
        (
            "203.0.113.5",
            [("X-Forwarded-For", "10.9.9.9"), ("X-Forwarded-Proto", "https")],
            ("203.0.113.5", False),
        ),
        # From the proxy: the right-most address that is not itself a proxy.
        ("10.0.0.1", [("X-Forwarded-For", "198.51.100.7")], ("198.51.100.7", False)),
        (
            "10.0.0.1",
            [("X-Forwarded-For", "1.2.3.4, 198.51.100.7, 10.0.0.2")],
            ("198.51.100.7", False),
        ),
        (
            "10.0.0.1",
            [("X-Forwarded-For", "1.2.3.4"), ("X-Forwarded-For", "198.51.100.7")],
            ("198.51.100.7", False),
        ),
        # The proxy's address as IPv4-mapped IPv6 (a dual-stack listener).
        (
            "::ffff:10.0.0.1",
            [("X-Forwarded-For", "198.51.100.7"), ("X-Forwarded-Proto", "https")],
            ("198.51.100.7", True),
        ),
        # Garbage ends the walk; it never becomes the client.
        ("10.0.0.1", [("X-Forwarded-For", "198.51.100.7, not-an-address")], ("10.0.0.1", False)),
        ("10.0.0.1", [("X-Forwarded-For", "<script>, 10.0.0.2")], ("10.0.0.2", False)),
        # Every hop is a proxy: the outermost one is the best that is known.
        ("10.0.0.1", [("X-Forwarded-For", "10.0.0.3, 10.0.0.2")], ("10.0.0.3", False)),
        ("10.0.0.1", [], ("10.0.0.1", False)),
        ("10.0.0.1", [("X-Forwarded-Proto", "HTTPS")], ("10.0.0.1", True)),
        (None, [("X-Forwarded-Proto", "https")], (None, False)),
    ],
)
def test_client_address_and_transport_resolution(remote, headers, expected):
    import ipaddress

    from wardrive_receiver.service.ingest import resolve_client

    trusted = (ipaddress.ip_network("10.0.0.0/24"),)
    assert resolve_client(_request(remote, headers), trusted) == expected


def test_reachability_check_counts_towards_the_receiver_wide_ceiling(tmp_path):
    async def body(client, receiver):
        _, token = await _node(receiver)
        for _ in range(10):
            assert (await client.get(INGEST_PATH, headers=bearer(token))).status == 200
        limited = await client.get(INGEST_PATH, headers=bearer(token))
        assert limited.status == 429 and "Retry-After" in limited.headers

    run(with_ingest(make_config(tmp_path, aggregate_per_minute=10), body))


def test_a_body_cut_short_is_refused(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        _, token = await _node(receiver)
        reader, writer = await asyncio.open_connection("127.0.0.1", client.port)
        writer.write(
            (
                f"POST {INGEST_PATH} HTTP/1.1\r\nHost: receiver\r\n"
                f"Authorization: Bearer {token}\r\nContent-Type: text/csv\r\n"
                "Content-Length: 5000\r\n\r\n"
            ).encode()
            + CSV_UPLOAD[:40]
        )
        await writer.drain()
        writer.write_eof()
        await asyncio.wait_for(reader.read(), 5)
        writer.close()
        assert _archived(config) == []
        assert (await receiver.status())["uploads"] == 0

    run(with_ingest(config, body))
