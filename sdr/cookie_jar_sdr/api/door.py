"""How people come in: with a cookie or a token of the platform, or through the app of Home
Assistant, which has a door of its own."""

from __future__ import annotations

import asyncio
from typing import Final
from urllib.parse import unquote

import msgspec
from aiohttp import web

from ..contracts import ContractError, as_data, as_plain
from ..link import Answer, Call, CallClient, Caller
from ..link.calls import ENTER, Person

#: By these the app says who somebody is. It has asked nobody but Home Assistant, and throws
#: away what a browser puts there.
PERSON_HEADER: Final = "X-Sdr-Person"
NAME_HEADER: Final = "X-Sdr-Name"


def person_of(request: web.Request) -> Person:
    """Whoever sits in front of this request, as the app says."""
    name = unquote(request.headers.get(NAME_HEADER, ""), errors="replace")
    fields = {
        "person_id": request.headers.get(PERSON_HEADER, ""),
        # Nobody is kept out because of a letter in their name that cannot be shown.
        "name": as_plain(name, 200, instead=""),
    }
    try:
        return msgspec.convert(fields, Person)
    except msgspec.ValidationError:
        raise ContractError("not_signed_in", "the app does not say who asks") from None


class House:
    """The sign-ins of the people whom the app has let in. They are made here when somebody
    comes for the first time, and are never sent to anybody."""

    def __init__(self, client: CallClient) -> None:
        self._client = client
        self._known: dict[str, tuple[Person, str]] = {}
        self._entering = asyncio.Lock()

    async def secret_of(self, person: Person) -> str:
        """Their sign-in."""
        async with self._entering:
            known, secret = self._known.get(person.person_id, (None, ""))
            if known == person:
                return secret
            answer = await self._client.call(Call(operation=ENTER.name, body=as_data(person)))
            if answer.problem is not None:
                raise ContractError(answer.problem.code, wait_s=answer.problem.wait_s)
            if answer.secret is None:
                raise ContractError("internal_error")
            self._known[person.person_id] = person, answer.secret
            return answer.secret

    def forget(self, person: Person, secret: str) -> None:
        """This sign-in is over. Each of them ends after a while."""
        if self._known.get(person.person_id) == (person, secret):
            del self._known[person.person_id]

    async def ask(self, person: Person, call: Call) -> Answer:
        """Ask on behalf of somebody, with a new sign-in if the last one is over."""
        for _ in range(2):
            secret = await self.secret_of(person)
            answer = await self._client.call(
                msgspec.structs.replace(call, caller=Caller(secret=secret))
            )
            if answer.problem is None or answer.problem.code != "not_signed_in":
                break
            self.forget(person, secret)
        return answer
