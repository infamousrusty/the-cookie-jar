"""The administration socket, the command line, and the service as a whole.

The admin API has no authentication of its own: its protection is that it is a
Unix socket in a private directory. So these tests check both halves: what the
API does, and that the socket really is created that way.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import (  # noqa: E402
    CSV_UPLOAD,
    INGEST_PATH,
    bearer,
    cleanup,
    kernel_filters_system_calls,
    make_config,
    run,
    short_directory,
)

from wardrive_receiver.security import (  # noqa: E402
    MAX_SOURCE_COUNT,
    token_digest,
    token_is_strong,
)
from wardrive_receiver.service import cli  # noqa: E402
from wardrive_receiver.service import receiver as receiver_module  # noqa: E402
from wardrive_receiver.service import server as server_module  # noqa: E402
from wardrive_receiver.service.admin import build_admin_app  # noqa: E402
from wardrive_receiver.service.receiver import Receiver  # noqa: E402
from wardrive_receiver.service.server import (  # noqa: E402
    Service,
    build_tls_context,
    prepare_socket_path,
)
from wardrive_receiver.service.settings import AdminConfig, ConfigError  # noqa: E402
from wardrive_receiver.service.state import StateError  # noqa: E402

RECEIVER_ROOT = Path(__file__).resolve().parents[1]


async def with_admin(config, body):
    receiver = Receiver(config)
    await receiver.start()
    client = TestClient(TestServer(build_admin_app(receiver)))
    await client.start_server()
    try:
        return await body(client, receiver)
    finally:
        await client.close()
        await receiver.stop()


# -- the API ------------------------------------------------------------------


def test_adding_a_node_returns_its_token_once_and_stores_only_a_digest(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        response = await client.post(
            "/v1/sources", json={"name": "  Node   North ", "quota_per_hour": 5}
        )
        assert response.status == 201
        assert response.headers["Cache-Control"] == "no-store"
        created = await response.json()
        token = created["token"]
        # Server-generated: 256 bits, URL-safe, and past the entropy floor.
        assert len(token) == 43 and token_is_strong(token)
        assert receiver.authenticate(token).source_id == created["source_id"]

        listing = await (await client.get("/v1/sources")).json()
        assert listing == {
            "sources": [
                {
                    "source_id": created["source_id"],
                    "name": "Node North",
                    "enabled": True,
                    "quota_per_hour": 5,
                }
            ]
        }
        # Nothing the API can be asked for returns the token or its digest again.
        for path in ("/v1/sources", "/v1/status"):
            text = await (await client.get(path)).text()
            assert token not in text and token_digest(token) not in text
        state = (config.storage.data_dir / "sources.json").read_text()
        assert token not in state and token_digest(token) in state

        audit = receiver.database.audit_log_sync()["items"]
        assert [row["action"] for row in audit] == ["source_added"]
        assert token not in json.dumps(audit) and token_digest(token) not in json.dumps(audit)

    run(with_admin(config, body))


def test_two_nodes_never_get_the_same_token(tmp_path):
    async def body(client, receiver):
        tokens = {
            (await (await client.post("/v1/sources", json={"name": f"n{i}"})).json())["token"]
            for i in range(10)
        }
        assert len(tokens) == 10

    run(with_admin(make_config(tmp_path), body))


def test_rotation_retires_the_old_token_immediately(tmp_path):
    async def body(client, receiver):
        created = await (await client.post("/v1/sources", json={"name": "n"})).json()
        rotated = await client.post(f"/v1/sources/{created['source_id']}/rotate")
        assert rotated.status == 200
        new_token = (await rotated.json())["token"]
        assert new_token != created["token"]
        assert receiver.authenticate(created["token"]) is None
        assert receiver.authenticate(new_token).source_id == created["source_id"]
        assert (await client.post("/v1/sources/0000000000000000/rotate")).status == 404
        assert (await client.post("/v1/sources/..%2f..%2fetc/rotate")).status == 404

    run(with_admin(make_config(tmp_path), body))


def test_suspend_resume_quota_and_revoke(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        created = await (await client.post("/v1/sources", json={"name": "n"})).json()
        path = f"/v1/sources/{created['source_id']}"
        token = created["token"]

        assert (await client.patch(path, json={"enabled": False})).status == 200
        assert receiver.authenticate(token) is None
        assert (await client.patch(path, json={"enabled": True, "quota_per_hour": 7})).status == 200
        assert receiver.authenticate(token).quota_per_hour == 7

        # The only node can be revoked: an empty registry refuses everyone.
        assert (await client.delete(path)).status == 200
        assert receiver.authenticate(token) is None
        assert (await (await client.get("/v1/sources")).json()) == {"sources": []}
        assert (await client.delete(path)).status == 404
        assert (await client.patch(path, json={"enabled": True})).status == 404

        # The revocation is on disk, not only in memory.
        assert token_digest(token) not in (config.storage.data_dir / "sources.json").read_text()

    run(with_admin(config, body))


@pytest.mark.parametrize(
    ("method", "payload", "code"),
    [
        ("post", {}, "invalid_name"),
        ("post", {"name": ""}, "invalid_name"),
        ("post", {"name": "   "}, "invalid_name"),
        ("post", {"name": 7}, "invalid_name"),
        ("post", {"name": "x" * 65}, "invalid_name"),
        ("post", {"name": "bell\u0007"}, "invalid_name"),
        ("post", {"name": "n", "quota_per_hour": 0}, "invalid_quota"),
        ("post", {"name": "n", "quota_per_hour": 10001}, "invalid_quota"),
        ("post", {"name": "n", "quota_per_hour": True}, "invalid_quota"),
        ("post", {"name": "n", "quota_per_hour": "60"}, "invalid_quota"),
        ("post", {"name": "n", "token": "operator-chosen"}, "unknown_field"),
        ("patch", {}, "no_changes"),
        ("patch", {"enabled": "yes"}, "invalid_enabled"),
        ("patch", {"quota_per_hour": -1}, "invalid_quota"),
        ("patch", {"name": "renamed"}, "unknown_field"),
    ],
)
def test_invalid_requests_are_refused_and_change_nothing(tmp_path, method, payload, code):
    async def body(client, receiver):
        existing = await (await client.post("/v1/sources", json={"name": "keep"})).json()
        before = receiver.list_sources()
        target = "/v1/sources" if method == "post" else f"/v1/sources/{existing['source_id']}"
        response = await getattr(client, method)(target, json=payload)
        assert response.status == 400
        assert (await response.json()) == {"error": code}
        assert receiver.list_sources() == before

    run(with_admin(make_config(tmp_path), body))


def test_malformed_and_oversized_bodies_are_refused(tmp_path):
    async def body(client, receiver):
        headers = {"Content-Type": "application/json"}
        too_long, too_deep = b'{"quota_per_hour": ' + b"9" * 5000 + b"}", b"[" * 15_000
        for raw in (b"{", b"[]", b'"name"', b"\xff\xfe", too_long, too_deep):
            response = await client.post("/v1/sources", data=raw, headers=headers)
            assert response.status == 400 and (await response.json()) == {"error": "invalid_json"}
        huge = json.dumps({"name": "n", "pad": "x" * 20_000}).encode()
        assert (await client.post("/v1/sources", data=huge, headers=headers)).status == 413
        assert receiver.list_sources() == []

    run(with_admin(make_config(tmp_path), body))


def test_a_change_that_cannot_be_written_is_not_applied(tmp_path, monkeypatch):
    """Memory and disk must never disagree about which credentials work."""

    async def body(client, receiver):
        existing = await (await client.post("/v1/sources", json={"name": "keep"})).json()
        before = receiver.list_sources()
        tokens = []
        real_generate = receiver_module.generate_token

        def remember():
            tokens.append(real_generate())
            return tokens[-1]

        def refuse(path, data):
            raise StateError("cannot write sources.json: read-only file system")

        monkeypatch.setattr(receiver_module, "generate_token", remember)
        monkeypatch.setattr(receiver_module, "write_json_atomic", refuse)
        path = f"/v1/sources/{existing['source_id']}"
        for response in (
            await client.post("/v1/sources", json={"name": "new"}),
            await client.post(f"{path}/rotate"),
            await client.patch(path, json={"enabled": False}),
            await client.delete(path),
        ):
            assert response.status == 500
            assert (await response.json()) == {"error": "state_not_written"}
        assert receiver.list_sources() == before
        assert receiver.authenticate(existing["token"]) is not None
        assert len(tokens) == 2 and all(receiver.authenticate(t) is None for t in tokens)

    run(with_admin(make_config(tmp_path), body))


def test_the_number_of_nodes_is_bounded(tmp_path):
    async def body(client, receiver):
        for index in range(MAX_SOURCE_COUNT):
            assert (await client.post("/v1/sources", json={"name": f"n{index}"})).status == 201
        over = await client.post("/v1/sources", json={"name": "one too many"})
        assert over.status == 409 and (await over.json()) == {"error": "maximum_sources"}

    run(with_admin(make_config(tmp_path), body))


# -- the socket ---------------------------------------------------------------


def test_socket_directory_must_be_private():
    root = short_directory()
    try:
        # Deliberately too open: this is the condition the service must refuse.
        # The directory is new, empty and removed below. Static analysis flags
        # the mode (CodeQL py/overly-permissive-file); no narrower mode can
        # express "not private", so the finding is expected here.
        os.chmod(root, 0o755)
        with pytest.raises(ConfigError, match="mode 0700"):
            prepare_socket_path(root / "admin.sock")
        os.chmod(root, 0o700)
        prepare_socket_path(root / "admin.sock")

        # A created directory is created private.
        prepare_socket_path(root / "new" / "admin.sock")
        assert stat.S_IMODE((root / "new").stat().st_mode) == 0o700

        # A stale socket is replaced; anything else in its place is refused.
        stale = root / "admin.sock"
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(stale))
        prepare_socket_path(stale)
        assert not stale.exists()
        stale.write_text("not a socket")
        with pytest.raises(ConfigError, match="not a socket"):
            prepare_socket_path(stale)
        assert stale.read_text() == "not a socket"
    finally:
        cleanup(root)


# -- the whole service, over TLS, driven through the command line -----------------


def _certificate(directory: Path, name: str) -> tuple[Path, Path]:
    certificate, key = directory / f"{name}.crt", directory / f"{name}.key"
    subprocess.run(
        [
            shutil.which("openssl") or "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            f"/CN={name}",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
    )
    return certificate, key


def _served_certificate(port: int) -> bytes:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Never offer TLS 1.0/1.1, whatever this interpreter's defaults are.
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection(("127.0.0.1", port), timeout=5) as raw,
        context.wrap_socket(raw) as tls,
    ):
        assert tls.version() in {"TLSv1.2", "TLSv1.3"}
        return tls.getpeercert(binary_form=True)


def _cli(capsys, *arguments: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(list(arguments))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl command")
def test_service_over_tls_administered_through_the_command_line(tmp_path, capsys):
    root = short_directory()
    certificate, key = _certificate(tmp_path, "first")
    live_certificate, live_key = tmp_path / "live.crt", tmp_path / "live.key"
    shutil.copy(certificate, live_certificate)
    shutil.copy(key, live_key)
    base = make_config(tmp_path, require_https=True, tls_cert=live_certificate, tls_key=live_key)
    config = replace(base, admin=AdminConfig(socket=root / "run" / "admin.sock"))
    sock = str(config.admin.socket)

    async def scenario():
        service = Service(config)
        await service.start()
        try:
            port = service.ingest_port
            # The admin socket is owner-only, in an owner-only directory.
            assert stat.S_IMODE(config.admin.socket.stat().st_mode) == 0o600
            assert stat.S_IMODE(config.admin.socket.parent.stat().st_mode) == 0o700

            code, out, err = await asyncio.to_thread(
                _cli, capsys, "add", "Node North", "--quota", "3", "--socket", sock
            )
            assert code == 0
            token = out.strip()
            # The token alone on stdout; the warning and the id on stderr.
            assert token_is_strong(token) and "\n" not in token
            assert "shown once" in err and "source_id:" in err
            source_id = err.split("source_id:")[1].split()[0]

            code, out, _ = await asyncio.to_thread(_cli, capsys, "list", "--socket", sock)
            listed = json.loads(out)["sources"]
            assert code == 0 and listed[0]["quota_per_hour"] == 3 and token not in out

            trust = ssl.create_default_context(cafile=str(certificate))
            async with aiohttp.ClientSession() as session:
                url = f"https://127.0.0.1:{port}{INGEST_PATH}"
                response = await session.post(
                    url,
                    data=CSV_UPLOAD,
                    ssl=trust,
                    headers={**bearer(token), "Content-Type": "text/csv"},
                )
                assert response.status == 200 and (await response.json())["records"] == 2
                # The listener speaks TLS only: plain HTTP gets no HTTP answer.
                with pytest.raises(aiohttp.ClientError):
                    await session.post(f"http://127.0.0.1:{port}{INGEST_PATH}", data=b"x")

            code, out, _ = await asyncio.to_thread(_cli, capsys, "status", "--socket", sock)
            assert code == 0 and json.loads(out)["uploads"] == 1

            for arguments in (
                ("quota", source_id, "9"),
                ("disable", source_id),
                ("enable", source_id),
            ):
                code, _, _ = await asyncio.to_thread(_cli, capsys, *arguments, "--socket", sock)
                assert code == 0
            assert service.receiver.authenticate(token).quota_per_hour == 9

            code, out, _ = await asyncio.to_thread(
                _cli, capsys, "rotate", source_id, "--socket", sock
            )
            assert code == 0 and service.receiver.authenticate(out.strip()) is not None
            assert service.receiver.authenticate(token) is None

            # An API refusal is a non-zero exit with the reason, not a traceback.
            code, out, err = await asyncio.to_thread(
                _cli, capsys, "quota", source_id, "0", "--socket", sock
            )
            assert code == 1 and out == "" and "invalid_quota" in err
            code, _, _ = await asyncio.to_thread(
                _cli, capsys, "revoke", source_id, "--socket", sock
            )
            assert code == 0 and service.receiver.list_sources() == []

            # Certificate renewal: picked up without a restart; a torn file is not.
            before = await asyncio.to_thread(_served_certificate, port)
            assert service.reload_certificate_if_changed() is False
            renewed, renewed_key = _certificate(tmp_path, "renewed")
            live_certificate.write_text("-----BEGIN CERTIFICATE-----\ntorn")
            os.utime(live_certificate, ns=(time.time_ns(), time.time_ns() + 1_000_000))
            assert service.reload_certificate_if_changed() is False
            assert await asyncio.to_thread(_served_certificate, port) == before
            shutil.copy(renewed, live_certificate)
            shutil.copy(renewed_key, live_key)
            assert service.reload_certificate_if_changed() is True
            after = await asyncio.to_thread(_served_certificate, port)
            assert after != before and after == ssl.PEM_cert_to_DER_cert(renewed.read_text())
        finally:
            await service.stop()
        assert not config.admin.socket.exists()

    try:
        run(scenario())
    finally:
        cleanup(root)


def test_idle_and_half_sent_connections_are_closed(tmp_path, monkeypatch):
    """A client must not be able to hold sockets open by sending nothing.

    This is a property of the HTTP library as much as of this code: aiohttp
    before 3.14.4 leaves such connections open for ever. The test pins the
    behaviour, so a dependency that loses it fails here.
    """
    monkeypatch.setattr(server_module, "IDLE_TIMEOUT", 1.0)
    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def closed_by_server(port, opening):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        if opening:
            writer.write(opening)
            await writer.drain()
        try:
            return await asyncio.wait_for(reader.read(), 10) == b""
        finally:
            writer.close()

    async def scenario():
        service = Service(config)
        await service.start()
        try:
            results = await asyncio.gather(
                closed_by_server(service.ingest_port, b""),
                closed_by_server(service.ingest_port, f"POST {INGEST_PATH} HT".encode()),
                closed_by_server(
                    service.ingest_port, f"POST {INGEST_PATH} HTTP/1.1\r\nHost: x\r\n".encode()
                ),
            )
        finally:
            await service.stop()
        return results

    try:
        assert run(scenario()) == [True, True, True]
    finally:
        cleanup(root)


def test_command_line_reports_an_unreachable_service(tmp_path, capsys):
    code, out, err = _cli(capsys, "list", "--socket", str(tmp_path / "absent.sock"))
    assert code == 1 and out == "" and "cannot reach the receiver" in err


def test_serve_refuses_a_bad_configuration(tmp_path, capsys, monkeypatch):
    async def must_not_start(config):
        raise AssertionError("the service started from a configuration it should refuse")

    # If validation ever lets these through, fail here instead of serving forever.
    monkeypatch.setattr(server_module, "run", must_not_start)
    config = tmp_path / "receiver.toml"
    config.write_text("[ingest]\nrequire_https = true\n")
    code, _, err = _cli(capsys, "serve", "--config", str(config))
    assert code == 2 and "no upload could ever be accepted" in err
    code, _, err = _cli(capsys, "serve", "--config", str(tmp_path / "missing.toml"))
    assert code == 2 and "not found" in err


def test_serve_reports_unusable_state_and_a_taken_port_without_a_traceback(
    tmp_path, capsys, monkeypatch, caplog
):
    caplog.set_level("INFO", logger="wardrive_receiver.service.server")
    root = short_directory()
    # Called for good, so not in this process; and before the port, which is taken here.
    confined: list[bool] = []
    monkeypatch.setattr(
        server_module,
        "network_sockets_only",
        lambda: confined.append((root / "run" / "admin.sock").exists()) or False,
    )
    try:
        data = tmp_path / "data"
        data.mkdir()
        config = tmp_path / "receiver.toml"

        def write(port):
            config.write_text(
                f"[ingest]\nport = {port}\nrequire_https = false\n"
                f'[storage]\ndata_dir = "{data}"\n'
                f'[admin]\nsocket = "{root / "run" / "admin.sock"}"\n'
            )

        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen(1)
            write(taken.getsockname()[1])
            code, _, err = _cli(capsys, "serve", "--config", str(config))
            assert code == 1 and err.startswith("error: cannot start:")
            assert "Traceback" not in err
            assert confined == [True]
            # It was told that the kernel does not see to it, and says so.
            assert "does not keep the receiver from opening other sockets" in caplog.text
            assert "from here on" not in caplog.text

            (data / "sources.json").write_text("{ torn")
            code, _, err = _cli(capsys, "serve", "--config", str(config))
            assert code == 2 and "sources.json is not valid JSON" in err
        assert (data / "sources.json").read_text() == "{ torn"
        assert not (root / "run" / "admin.sock").exists()
    finally:
        cleanup(root)


def test_tls_context_refuses_old_protocols_and_bad_files(tmp_path):
    with pytest.raises(ConfigError, match="cannot load the TLS certificate"):
        build_tls_context(tmp_path / "absent.crt", tmp_path / "absent.key")
    if shutil.which("openssl") is None:
        pytest.skip("needs the openssl command")
    context = build_tls_context(*_certificate(tmp_path, "t"))
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.verify_mode == ssl.CERT_NONE  # nodes present a bearer token, not a certificate


def test_service_process_starts_serves_and_stops_cleanly_on_sigterm(tmp_path):
    """The real entry point, as a process: start, upload, SIGTERM, exit 0."""
    root = short_directory()
    sock = root / "run" / "admin.sock"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = tmp_path / "receiver.toml"
    config.write_text(
        f"[ingest]\nport = {port}\nrequire_https = false\n"
        f'[storage]\ndata_dir = "{tmp_path / "data"}"\n'
        f'[admin]\nsocket = "{sock}"\n'
    )
    environment = {**os.environ, "PYTHONPATH": str(RECEIVER_ROOT)}
    process = subprocess.Popen(
        [sys.executable, "-m", "wardrive_receiver", "serve", "--config", str(config)],
        env=environment,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not sock.exists():
            assert process.poll() is None, process.stderr.read()
            assert time.monotonic() < deadline, "service did not start"
            time.sleep(0.05)
        added = subprocess.run(
            [sys.executable, "-m", "wardrive_receiver", "add", "node", "--socket", str(sock)],
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )
        token = added.stdout.strip()

        async def upload():
            async with aiohttp.ClientSession() as session:
                response = await session.post(
                    f"http://127.0.0.1:{port}{INGEST_PATH}",
                    data=CSV_UPLOAD,
                    headers={**bearer(token), "Content-Type": "text/csv"},
                )
                return response.status, await response.json()

        status, result = run(upload())
        assert status == 200 and result["records"] == 2
        if filters := kernel_filters_system_calls():
            # Each of its threads, those of the worker pool included (2: a filter).
            for thread in Path(f"/proc/{process.pid}/task").iterdir():
                assert "\nNoNewPrivs:\t1\nSeccomp:\t2\n" in (thread / "status").read_text()
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 0
        log = process.stderr.read()
        assert "shutting down" in log and token not in log
        assert "TLS not required" in log and "require_https is off" in log
        assert ("from here on the receiver can open sockets to the network only" in log) is filters
        assert not sock.exists()
    finally:
        if process.poll() is None:
            process.kill()
        process.stderr.close()
        cleanup(root)
