"""Hash and check passwords, away from everything that must not wait.

scrypt from OpenSSL with the parameters that OWASP gives for 32 MiB of memory
(N = 2^15, r = 8, p = 3). Two run at the same time at most, so a flood of sign-ins
takes 64 MiB and not the machine.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Final

from ..contracts import ContractError

#: For a password that is the only proof (NIST SP 800-63B-4, section 3.1.1.2).
SHORTEST: Final = 15
_FEWEST_DIFFERENT: Final = 6
_LOG_N, _R, _P = 15, 8, 3
_SALT_BYTES: Final = 16
_HASH_BYTES: Final = 32
_AT_ONCE: Final = 2
_WAITING: Final = 16
#: Of these places, as many as strangers can take. The others are for whoever is
#: signed in and has to give the password again.
_STRANGERS: Final = 8
#: What people type when they are asked for something long.
_ROWS: Final = (
    "abcdefghijklmnopqrstuvwxyz",
    "1234567890",
    "qwertyuiopasdfghjklzxcvbnm",
    "1qaz2wsx3edc4rfv5tgb6yhn7ujm",
)


def _derive(password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        # The same characters can be typed in more than one way.
        unicodedata.normalize("NFKC", password).encode("utf-8", "surrogatepass"),
        salt=salt,
        n=1 << log_n,
        r=r,
        p=p,
        maxmem=(128 * r << log_n) + (1 << 20),
        dklen=_HASH_BYTES,
    )


def _hash(password: str) -> str:
    salt = secrets.token_bytes(_SALT_BYTES)
    parts = [base64.b64encode(raw).decode() for raw in (salt, _derive(password, salt, *_NOW))]
    return "$".join(["scrypt", *map(str, _NOW), *parts])


_NOW: Final = (_LOG_N, _R, _P)


def _matches(password: str, stored: str) -> bool:
    _, log_n, r, p, salt, wanted = stored.split("$")
    found = _derive(password, base64.b64decode(salt), int(log_n), int(r), int(p))
    return hmac.compare_digest(found, base64.b64decode(wanted))


def refuse_weak(password: str, name: str) -> None:
    """Refuse a password that is short or that anybody would try first."""
    if len(password) < SHORTEST:
        raise ContractError("weak_password", f"shorter than {SHORTEST} characters")
    plain = unicodedata.normalize("NFKC", password).casefold()
    if len(set(plain)) < _FEWEST_DIFFERENT:
        raise ContractError("weak_password", "too few different characters")
    # Without spaces and marks, which change nothing about how easy it is.
    letters = "".join(char for char in plain if char.isalnum() or not char.isascii())
    rest = letters.replace(name, "")
    for word in ("cookiejar", "password", "admin", "radio"):
        rest = rest.replace(word, "")
    if rest != letters and len(set(rest)) < _FEWEST_DIFFERENT:
        raise ContractError("weak_password", "made of the name or of common words")
    for row in _ROWS:
        ring = row * (len(letters) // len(row) + 2)
        if letters and (letters in ring or letters in ring[::-1]):
            raise ContractError("weak_password", "a row of keys")


class Passwords:
    """Two threads that hash, and a short queue in front of them."""

    def __init__(self) -> None:
        self._threads = ThreadPoolExecutor(max_workers=_AT_ONCE, thread_name_prefix="password")
        self._running = 0
        #: Checked when there is no such account, so that takes as long.
        self._nobody = _hash(secrets.token_urlsafe())

    def close(self) -> None:
        self._threads.shutdown(wait=True)

    async def hash(self, password: str) -> str:
        return await self._run(_hash, password)

    async def matches(self, password: str, stored: str | None, *, stranger: bool = False) -> bool:
        """Whether this is the password. Without an account it never is."""
        room = _STRANGERS if stranger else _WAITING
        same = await self._run(_matches, password, stored or self._nobody, room=room)
        return same and stored is not None

    @staticmethod
    def outdated(stored: str) -> bool:
        """Whether the hash was made with other parameters than today's."""
        return stored.split("$")[1:4] != [str(number) for number in _NOW]

    async def _run[T](self, work: Callable[..., T], *args: str, room: int = _WAITING) -> T:
        if self._running >= _AT_ONCE + room:
            raise ContractError("too_many_attempts", "too many sign-ins at once", wait_s=5)
        self._running += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(self._threads, work, *args)
        finally:
            self._running -= 1
