"""People who have signed in to Home Assistant.

The app says who they are, and nobody has a password here. Behind that everything is as it is
elsewhere: they have an account, and a sign-in that ``api`` keeps for them, so a radio is
reserved by somebody, the audit log names somebody, and a right can end.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from typing import Final

from ..contracts import ContractError, IdKind, new_id
from ..interface import Role
from ..store import accounts as store
from . import access
from .accounts import MOST_SIGN_INS, add_user, identified, me, who_i_am
from .desk import Desk, Handler, Reply, Request, Work

#: Matches no password, so there is no way in with one either.
_NO_PASSWORD: Final = ""  # nosec B105 - the absence of one
_LONGEST_NAME: Final = 30
_SOMEBODY: Final = "home-assistant"


def account_name(name: str) -> str:
    """A name from Home Assistant as one that an account can have."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    letters = re.sub(r"[^a-z0-9]+", "-", plain)[:_LONGEST_NAME].strip("-")
    return letters if len(letters) > 1 else _SOMEBODY


def _free_name(connection: sqlite3.Connection, name: str, user_id: str | None) -> str:
    """This name, or with a number behind it if somebody else has it."""
    wanted, number = name, 1
    while True:
        holder = store.by_name(connection, wanted)
        if holder is None or holder.user.user_id == user_id:
            return wanted
        number += 1
        wanted = f"{name}-{number}"


async def enter(desk: Desk, request: Request) -> Reply:
    """Somebody comes in. The first time they get an account."""
    person = request.body
    secret = access.new_secret(access.SIGN_IN_PREFIX)

    def come_in(on: Work) -> access.Principal:
        user_id = store.user_of_person(on.connection, person.person_id)
        name = _free_name(on.connection, account_name(person.name), user_id)
        if user_id is None:
            # Home Assistant shows the app to administrators only.
            user_id = add_user(on, name, Role.ADMINISTRATOR, _NO_PASSWORD).user_id
            store.add_person(on.connection, person.person_id, user_id)
        else:
            store.set_name(on.connection, user_id, name)
        store.add_sign_in(
            on.connection,
            new_id(IdKind.SIGN_IN),
            user_id,
            access.digest(secret),
            now_us=on.now_us,
            expires_us=on.now_us + access.LONGEST_SIGN_IN_US,
            most=MOST_SIGN_INS,
            proved=False,
        )
        on.actor = on.object_id = user_id
        try:
            return identified(on, secret)
        except ContractError:
            # Shut out, on a platform that had passwords in between.
            raise ContractError("not_allowed") from None

    return Reply(me(await desk.act(request, come_in)), secret=secret)


async def confirm(desk: Desk, request: Request) -> Reply:
    """What the password is elsewhere: somebody sits there, and means it."""

    def renew(on: Work) -> access.Principal:
        store.prove_sign_in(on.connection, on.person.sign_in_id or "", on.now_us)
        return identified(on, request.secret)

    return Reply(me(await desk.act(request, renew)))


HANDLERS: Final[dict[str, Handler]] = {
    "house.enter": enter,
    "account.confirm": confirm,
    "account.read": who_i_am,
}
