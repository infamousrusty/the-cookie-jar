"""Where the GitHub credential comes from. It stays in memory and in no message.

A GitHub App is preferred: its token is asked for with read permissions for one
repository and ends by itself after an hour, whatever the App was granted.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess  # nosec B404 - openssl only, fixed arguments, no shell
from collections.abc import Callable
from datetime import datetime

from .. import clock
from ..settings import GitHubSettings, SettingsError, read_secret
from .http import GITHUB, Authorise, SourceError, Transport, anonymous

READ_ONLY = dict.fromkeys(
    (
        "actions",
        "checks",
        "contents",
        "issues",
        "metadata",
        "pull_requests",
    ),
    "read",
)
# Asked for when the App has them; the dashboard says "no access" without.
OPTIONAL = dict.fromkeys(
    (
        "administration",
        "secret_scanning_alerts",
        "security_events",
        "vulnerability_alerts",
    ),
    "read",
)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _sign(message: bytes, key_file: str) -> bytes:
    openssl = shutil.which("openssl")
    if not openssl:
        raise SettingsError("github: signing for a GitHub App needs openssl")
    done = subprocess.run(  # nosec B603 - absolute path, fixed arguments, no shell
        [openssl, "dgst", "-sha256", "-sign", key_file],
        input=message,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if done.returncode:
        raise SettingsError("github.private_key_file: openssl cannot sign with this key")
    return done.stdout


class AppToken:
    """Installation tokens of a GitHub App, renewed five minutes before they end."""

    def __init__(
        self,
        settings: GitHubSettings,
        repository: str,
        transport: Transport,
        now: Callable[[], datetime] = clock.now,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._transport = transport
        self._now = now
        self._current = ""
        self._ends = 0.0
        self._lock = asyncio.Lock()

    async def __call__(self) -> str:
        async with self._lock:
            if self._now().timestamp() > self._ends - 300:
                await self._renew()
            return self._current

    async def _renew(self) -> None:
        moment = int(self._now().timestamp())
        claims = {"iat": moment - 60, "exp": moment + 540, "iss": str(self._settings.app_id)}
        head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        message = f"{head}.{_b64(json.dumps(claims).encode())}"
        signature = await asyncio.to_thread(
            _sign, message.encode(), self._settings.private_key_file
        )
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {message}.{_b64(signature)}",
            "User-Agent": "cookie-jar-project-dashboard",
        }
        url = f"https://{GITHUB}/app/installations/{self._settings.installation_id}/access_tokens"
        name = self._repository.split("/")[1]
        for permissions in ({**READ_ONLY, **OPTIONAL}, READ_ONLY):
            body = json.dumps({"repositories": [name], "permissions": permissions}).encode()
            reply = await self._transport.send("POST", url, headers, body)
            if reply.status == 422:  # a permission the App was not granted
                continue
            if reply.status != 201:
                break
            data = json.loads(reply.body)
            ends = clock.parse(str(data.get("expires_at", "")))
            if isinstance(data.get("token"), str) and ends:
                self._current, self._ends = data["token"], ends.timestamp()
                return
        raise SourceError("unauthorised", "GitHub refused the App's credentials")


def authorise_with(settings: GitHubSettings, repository: str, transport: Transport) -> Authorise:
    if settings.app_id:
        return AppToken(settings, repository, transport)
    token = (
        read_secret(settings.token_file, "github.token_file")
        if settings.token_file
        else os.environ.get("DASHBOARD_GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    )
    if not token:
        return anonymous

    async def fixed() -> str:
        return token

    return fixed
