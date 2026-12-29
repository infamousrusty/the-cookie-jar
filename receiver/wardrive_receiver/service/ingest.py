"""The upload endpoint nodes post captures to.

This is the trust boundary of the receiver (ADR-0007). It is a listener of its
own, never part of the administration UI, and every request is refused as early
and as cheaply as it can be. The order of the checks is the design:

1. TLS policy, before any credential is read.
2. Per-peer lock-out after repeated failures, before the credential is read.
3. Bearer token, against stored digests, in constant time.
4. Whether anything can be stored at all (not when a newer release wrote the data;
   when that is the file with the nodes, a token it seems not to hold proves nothing),
   the node's hourly budget (peeked), the receiver-wide ceiling, a free slot.
5. The node's budget is spent and written to disk; a failed write refuses.
6. Request headers, then the body, streamed against a hard cap and a deadline.
7. One parse, the archive, the index: all off the event loop.

Nothing before step 6 reads the body, and a client that asks first
(``Expect: 100-continue``) is only told to send it once it has been admitted.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from .. import lines, phone
from .errors import NEWER_DATA, NOT_ENOUGH_DISK_SPACE, Refusal, Unavailable
from .limits import FailureThrottle, WindowLimiter, peer_key
from .receiver import IngestRejected, Receiver, Source
from .settings import IngestConfig, IpNetwork
from .state import StateError

_LOGGER = logging.getLogger(__name__)

# The path nodes are already configured with (it is the endpoint of the
# integration this receiver replaces); only the host and port change.
INGEST_PATH = "/api/biscuit_wardrive/v1/ingest"

_BEARER = re.compile(r"[Bb][Ee][Aa][Rr][Ee][Rr] ([A-Za-z0-9._~+/-]{1,512}=*)")
# Visible ASCII only: no whitespace, no control characters.
_IDEMPOTENCY_KEY = re.compile(r"[\x21-\x7e]{1,200}")
_CHUNK_BYTES = 64 * 1024
_BUSY_RETRY_AFTER = 5


@dataclass(slots=True)
class IngestGate:
    """Per-listener admission state. Lives on the event loop; no locking needed."""

    config: IngestConfig
    failures: FailureThrottle = field(default_factory=FailureThrottle)
    aggregate: WindowLimiter = field(init=False)
    in_flight: int = 0
    #: Live links that are open (``live_port.py``).
    links: int = 0

    def __post_init__(self) -> None:
        self.aggregate = WindowLimiter(limit=self.config.aggregate_per_minute)


RECEIVER: web.AppKey[Receiver] = web.AppKey("receiver", Receiver)
GATE: web.AppKey[IngestGate] = web.AppKey("gate", IngestGate)


def refused(
    status: int,
    code: str,
    *,
    retry_after: int | None = None,
    headers: dict[str, str] | None = None,
) -> web.Response:
    response = web.json_response({"error": code}, status=status, headers=headers)
    if retry_after is not None:
        response.headers["Retry-After"] = str(retry_after)
    # A refusal usually leaves the request body unread. Close the connection
    # rather than keep it alive with an unknown amount of data still in flight.
    response.force_close()
    return response


def because(refusal: Refusal) -> web.Response:
    return refused(refusal.status, refusal.code, retry_after=refusal.retry_after)


def _parse_address(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not value:
        return None
    try:
        return ipaddress.ip_address(value.strip().split("%", 1)[0])
    except ValueError:
        return None


def _trusted(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address, networks: tuple[IpNetwork, ...]
) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address.version == network.version and address in network for network in networks)


def resolve_client(request: web.Request, trusted: tuple[IpNetwork, ...]) -> tuple[str | None, bool]:
    """Return (client address, arrived over TLS) for a request.

    Forwarding headers are attacker-controlled unless the connection itself
    comes from a configured proxy, so they are ignored for everyone else. From
    a trusted proxy, the client is the right-most address in
    ``X-Forwarded-For`` that is not itself a trusted proxy, and the transport
    is the last ``X-Forwarded-Proto`` value: the entries the nearest proxy
    wrote, not the ones a client could have sent ahead of them.
    """
    remote = request.remote
    secure = request.secure
    connection = _parse_address(remote)
    if connection is None or not _trusted(connection, trusted):
        return remote, secure

    client = remote
    hops = [
        hop for value in request.headers.getall("X-Forwarded-For", []) for hop in value.split(",")
    ]
    for hop in reversed(hops):
        address = _parse_address(hop)
        if address is None:
            break
        client = str(address)
        if not _trusted(address, trusted):
            break
    protocols = [
        item.strip().lower()
        for value in request.headers.getall("X-Forwarded-Proto", [])
        for item in value.split(",")
    ]
    return client, secure or (bool(protocols) and protocols[-1] == "https")


def _bearer_token(request: web.Request) -> str | None:
    values = request.headers.getall("Authorization", [])
    if len(values) != 1:
        return None
    match = _BEARER.fullmatch(values[0].strip())
    return match.group(1) if match else None


async def authenticate(request: web.Request) -> tuple[Source, str] | web.Response:
    """Steps 1 to 3 and the start of 4, shared by every method on the endpoint.

    Returns the node and the token it presented. The token is needed once
    more, to re-check the credential after the body has arrived.
    """
    gate = request.app[GATE]
    receiver = request.app[RECEIVER]
    address, secure = resolve_client(request, gate.config.trusted_proxies)
    if gate.config.require_https and not secure:
        return refused(403, "https_required")

    now = time.monotonic()
    peer = peer_key(address)
    blocked_for = gate.failures.retry_after(peer, now)
    if blocked_for is not None:
        return refused(429, "too_many_failed_attempts", retry_after=blocked_for)

    token = _bearer_token(request)
    source = receiver.authenticate(token) if token is not None else None
    if source is None and token is not None and receiver.nodes_are_newer:
        # The file may hold this node in a way that this release cannot read.
        return because(NEWER_DATA)
    if source is None or token is None:
        if gate.failures.record_failure(peer, now):
            # One line per lock-out, not one per attempt: a guessing run must
            # not be able to fill the log.
            _LOGGER.warning("peer locked out after repeated failed attempts: peer=%s", peer)
        return refused(
            401, "unauthorized", headers={"WWW-Authenticate": 'Bearer realm="wardrive-ingest"'}
        )
    if receiver.refusal is not None:
        return because(receiver.refusal)
    # What the request says of its size is not believed here: a body that is larger than
    # the cap is refused later, and one without a size is measured when it is stored.
    if not await receiver.has_room(min(request.content_length or 0, gate.config.max_payload_bytes)):
        return because(NOT_ENOUGH_DISK_SPACE)
    return source, token


def too_many(request: web.Request) -> web.Response | None:
    """Counts a request against the ceiling for all nodes together."""
    retry_after = request.app[GATE].aggregate.consume(time.monotonic())
    if retry_after is None:
        return None
    return refused(429, "receiver_rate_limited", retry_after=retry_after)


async def _read_body(request: web.Request, cap: int, timeout: float) -> bytes:
    """Stream the body into memory, refusing it the moment it exceeds the cap."""
    body = bytearray()
    try:
        async with asyncio.timeout(timeout):
            async for chunk in request.content.iter_chunked(_CHUNK_BYTES):
                if len(body) + len(chunk) > cap:
                    raise IngestRejected(413, "payload_too_large")
                body.extend(chunk)
    except TimeoutError:
        raise IngestRejected(408, "body_timeout") from None
    except (web.RequestPayloadError, ConnectionError):
        raise IngestRejected(400, "incomplete_body") from None
    return bytes(body)


async def _admitted(request: web.Request, source: Source, token: str) -> web.Response:
    """Steps 5 to 7, for a request that holds a concurrency slot."""
    gate = request.app[GATE]
    receiver = request.app[RECEIVER]
    try:
        retry_after = await receiver.consume_quota(source)
    except IngestRejected as rejected:
        return refused(rejected.status, rejected.code, retry_after=rejected.retry_after)
    except StateError as err:
        # Fail closed: an upload that cannot be counted is not accepted.
        _LOGGER.error("quota state not written, upload refused: %s", err)
        return refused(503, "quota_state_unavailable", retry_after=_BUSY_RETRY_AFTER)
    if retry_after is not None:
        return refused(429, "source_quota_exceeded", retry_after=retry_after)

    idempotency_key = request.headers.get("Idempotency-Key")
    if idempotency_key is not None and not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
        return refused(400, "invalid_idempotency_key")
    # The listener does not decompress. A compressed body would have to be
    # inflated before the size cap could be applied to what the parser sees.
    if request.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        return refused(415, "content_encoding_not_supported")
    cap = gate.config.max_payload_bytes
    declared = request.content_length
    if declared is not None and declared > cap:
        return refused(413, "payload_too_large")

    expectation = request.headers.get("Expect")
    if expectation is not None:
        if expectation.strip().lower() != "100-continue":
            return refused(417, "expectation_failed")
        await request.writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        # As aiohttp's own handler does: the interim response is not body output.
        request.writer.output_size = 0

    try:
        payload = await _read_body(request, cap, gate.config.body_timeout)
        if not payload:
            raise IngestRejected(400, "empty_payload")
        result = await receiver.accept(
            token=token,
            source=source,
            payload=payload,
            content_type=request.headers.get("Content-Type"),
            idempotency_key=idempotency_key,
        )
    except IngestRejected as rejected:
        return refused(rejected.status, rejected.code, retry_after=rejected.retry_after)
    except Unavailable as err:
        # The index was given up while this waited for its turn.
        return because(err.refusal)
    return web.json_response(
        {
            "status": result.status,
            "upload_id": result.upload_id,
            "records": result.records,
            "skipped": result.skipped,
            "format": result.payload_format,
            "sha256": result.sha256,
        }
    )


async def handle_upload(request: web.Request) -> web.Response:
    gate = request.app[GATE]
    receiver = request.app[RECEIVER]
    authenticated = await authenticate(request)
    if isinstance(authenticated, web.Response):
        return authenticated
    source, token = authenticated

    retry_after = receiver.quota_retry_after(source)
    if retry_after is not None:
        return refused(429, "source_quota_exceeded", retry_after=retry_after)
    if (response := too_many(request)) is not None:
        return response
    # Bound the uploads held in memory. Refuse rather than queue: a queue of
    # waiting bodies is the unbounded memory this limit exists to prevent.
    if gate.in_flight >= gate.config.max_concurrent:
        return refused(503, "busy", retry_after=_BUSY_RETRY_AFTER)
    gate.in_flight += 1
    try:
        return await _admitted(request, source, token)
    finally:
        gate.in_flight -= 1


async def handle_check(request: web.Request) -> web.Response:
    """Authenticated reachability check. Spends none of the node's budget."""
    gate = request.app[GATE]
    authenticated = await authenticate(request)
    if isinstance(authenticated, web.Response):
        return authenticated
    source, _token = authenticated
    if (response := too_many(request)) is not None:
        return response
    body: dict[str, Any] = {
        "status": "ok",
        "max_payload_bytes": gate.config.max_payload_bytes,
        "quota_per_hour": source.quota_per_hour,
        # A receiver without this takes a phone's file for one record that says nothing. So the
        # app sends only to one that names the version.
        "phone_versions": [phone.VERSION],
        "lines_versions": [lines.VERSION],
    }
    return web.json_response(body)


async def _defer_expect(request: web.Request) -> None:
    """Do not answer ``Expect: 100-continue`` until the request is admitted.

    aiohttp's default sends ``100 Continue`` before the handler runs, which
    invites an unauthenticated client to transmit its whole body. The upload
    handler sends it itself, after authentication and the quota checks.
    """


async def _harden_response(request: web.Request, response: web.StreamResponse) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    # Replace aiohttp's default, which discloses the Python and aiohttp versions.
    response.headers["Server"] = "wardrive-receiver"


def build_ingest_app(receiver: Receiver, config: IngestConfig) -> web.Application:
    app = web.Application()
    app[RECEIVER] = receiver
    app[GATE] = IngestGate(config)
    app.on_response_prepare.append(_harden_response)
    app.router.add_post(INGEST_PATH, handle_upload, expect_handler=_defer_expect)
    app.router.add_get(INGEST_PATH, handle_check, allow_head=False)
    return app
