"""The one way out: which hosts, who sees the credential, and what happens when it fails."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import Network, ok

from project_dashboard.collect.http import Fetcher, RawReply, SourceError

GITHUB = "https://api.github.com/repos/a/b"
KEY = "api.github.com/repos/a/b"


class Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 12, 28, tzinfo=UTC)
        self.slept: list[float] = []

    def now(self) -> datetime:
        return self.at

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.at += timedelta(seconds=seconds)


def fetcher(network: Network, folder: Path, clock: Clock | None = None) -> Fetcher:
    async def token() -> str:
        return "ghs_made_up_token"

    clock = clock or Clock()
    return Fetcher(network, folder / "cache", token, now=clock.now, sleep=clock.sleep)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com/x",
        "https://example.com/x",
        "https://api.github.com.example.com/x",
        "https://api.github.com:8443/x",
        "https://user@api.github.com/x",
        "file:///etc/passwd",
    ],
)
def test_only_the_named_hosts_are_asked(url: str, tmp_path: Path) -> None:
    network = Network(otherwise=ok({}))
    with pytest.raises(SourceError) as caught:
        asyncio.run(fetcher(network, tmp_path).request("GET", url))
    assert caught.value.kind == "forbidden"
    assert network.asked == []


def test_the_credential_goes_to_github_only(tmp_path: Path) -> None:
    network = Network(otherwise=ok({}))
    fetch = fetcher(network, tmp_path)
    for url in (GITHUB, "https://pypi.org/pypi/x/json", "https://api.osv.dev/v1/vulns/x"):
        asyncio.run(fetch.request("GET", url))
    sent = {url.split("/")[2]: "Authorization" in headers for _, url, headers, _ in network.asked}
    assert sent == {"api.github.com": True, "pypi.org": False, "api.osv.dev": False}


def test_a_redirect_is_not_followed(tmp_path: Path) -> None:
    network = Network({KEY: RawReply(302, {"location": "https://example.com/"}, b"")})
    with pytest.raises(SourceError) as caught:
        asyncio.run(fetcher(network, tmp_path).request("GET", GITHUB))
    assert len(network.asked) == 1
    assert "example.com" not in caught.value.detail


def test_a_next_page_elsewhere_is_refused(tmp_path: Path) -> None:
    network = Network({KEY: ok([1], link='<https://example.com/2>; rel="next"')})
    with pytest.raises(SourceError):
        asyncio.run(fetcher(network, tmp_path).github_pages("repos/a/b"))
    assert len(network.asked) == 1


def test_every_page_is_read(tmp_path: Path) -> None:
    network = Network({KEY: [ok([1, 2], link=f'<{GITHUB}?page=2>; rel="next"'), ok([3])]})
    reply = asyncio.run(fetcher(network, tmp_path).github_pages("repos/a/b"))
    assert reply.data == [1, 2, 3]


def test_neither_the_credential_nor_the_body_is_in_an_error_or_in_the_cache(
    tmp_path: Path,
) -> None:
    network = Network({KEY: RawReply(401, {}, b'{"message": "private words"}')})
    fetch = fetcher(network, tmp_path)
    with pytest.raises(SourceError) as caught:
        asyncio.run(fetch.request("GET", GITHUB))
    assert caught.value.kind == "unauthorised"
    assert "private words" not in str(caught.value) and "ghs_" not in str(caught.value)
    network.table[KEY] = ok({"fine": True})
    asyncio.run(fetch.request("GET", GITHUB))
    kept = list((tmp_path / "cache").glob("*.json"))
    assert len(kept) == 1
    assert "ghs_" not in kept[0].read_text()
    assert kept[0].stat().st_mode & 0o777 == 0o600


def test_alerts_about_secrets_are_never_written_down(tmp_path: Path) -> None:
    path = "/secret-scanning/alerts"
    network = Network({KEY + path: ok([{"secret_type": "x"}])})
    asyncio.run(fetcher(network, tmp_path).request("GET", GITHUB + path))
    assert not list(tmp_path.rglob("*.json"))


def test_an_unchanged_answer_is_taken_from_the_cache_and_is_live(tmp_path: Path) -> None:
    network = Network({KEY: [ok({"n": 1}, etag='"one"'), RawReply(304, {}, b"")]})
    clock = Clock()
    fetch = fetcher(network, tmp_path, clock)
    asyncio.run(fetch.request("GET", GITHUB))
    clock.at += timedelta(hours=1)
    reply = asyncio.run(fetch.request("GET", GITHUB))
    assert network.asked[1][2]["If-None-Match"] == '"one"'
    assert (reply.data, reply.freshness) == ({"n": 1}, "live")
    assert reply.retrieved_at == "2026-12-28T01:00:00Z"


@pytest.mark.parametrize(
    "failure", [TimeoutError(), OSError("refused"), RawReply(502, {}, b""), RawReply(200, {}, b"<")]
)
def test_an_outage_gives_the_last_answer_marked_as_cached(failure: object, tmp_path: Path) -> None:
    network = Network({KEY: ok({"n": 1})})
    clock = Clock()
    fetch = fetcher(network, tmp_path, clock)
    asyncio.run(fetch.request("GET", GITHUB))
    clock.at += timedelta(days=3)
    network.table[KEY] = failure
    reply = asyncio.run(fetch.request("GET", GITHUB))
    assert (reply.data, reply.freshness) == ({"n": 1}, "cached")
    assert reply.retrieved_at == "2026-12-28T00:00:00Z"


@pytest.mark.parametrize(("status", "kind"), [(403, "forbidden"), (404, "not_found")])
def test_a_refusal_is_not_covered_up_by_an_older_answer(
    status: int, kind: str, tmp_path: Path
) -> None:
    network = Network({KEY: ok({"n": 1})})
    fetch = fetcher(network, tmp_path)
    asyncio.run(fetch.request("GET", GITHUB))
    network.table[KEY] = RawReply(status, {}, b"{}")
    with pytest.raises(SourceError) as caught:
        asyncio.run(fetch.request("GET", GITHUB))
    assert caught.value.kind == kind


def test_a_short_limit_is_waited_out(tmp_path: Path) -> None:
    network = Network({KEY: [RawReply(429, {"retry-after": "7"}, b""), ok({"n": 1})]})
    clock = Clock()
    reply = asyncio.run(fetcher(network, tmp_path, clock).request("GET", GITHUB))
    assert reply.data == {"n": 1}
    assert clock.slept == [7.0]


def test_a_long_limit_ends_the_questions_to_that_host(tmp_path: Path) -> None:
    clock = Clock()
    reset = str(int(clock.at.timestamp()) + 1800)
    limited = RawReply(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}, b"")
    network = Network(otherwise=limited)
    fetch = fetcher(network, tmp_path, clock)
    for _ in range(3):
        with pytest.raises(SourceError) as caught:
            asyncio.run(fetch.request("GET", GITHUB))
        assert caught.value.kind == "rate_limited"
    assert len(network.asked) == 1
    clock.at += timedelta(seconds=1801)
    network.otherwise = ok({"n": 2})
    assert asyncio.run(fetch.request("GET", GITHUB)).data == {"n": 2}


def test_a_damaged_cache_file_is_ignored(tmp_path: Path) -> None:
    network = Network({KEY: ok({"n": 1})})
    fetch = fetcher(network, tmp_path)
    asyncio.run(fetch.request("GET", GITHUB))
    slot = next((tmp_path / "cache").glob("*.json"))
    for damage in ("{", "[]", json.dumps({"data": 1}), json.dumps({"retrieved_at": 5, "data": 1})):
        slot.write_text(damage)
        assert asyncio.run(fetch.request("GET", GITHUB)).data == {"n": 1}
