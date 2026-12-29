"""What an administrator has to accept first, and who may listen to what.

Sound is given only where the band plan in use says that a band is meant for everybody.
Everything else is silent: what the plan calls private or unsettled, what it does not name,
and everything as long as there is no plan. An administrator has to accept the notice before
that, and again whenever its text says something new.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Iterable
from typing import Final, NamedTuple

import msgspec

from ..contracts import BandPlan, ContractError, Reception
from ..interface.notices import Notice, NoticeList
from ..plans import BUILT_IN
from ..store import catalogue, notices, settings
from .desk import Desk, Handler, Reply, Request, Work

LISTENING: Final = Notice(
    name="listening",
    # One more with each change of what the text says.
    version=2,
    title="Listening to radio",
    text=(
        "Once you accept this, everybody with the role operator or administrator can hear "
        "what the radios of this platform receive, in bands that the band plan in use calls "
        "meant for everyone. All others stay silent.",
        "In the United Kingdom, section 48 of the Wireless Telegraphy Act 2006 makes it an "
        "offence to use a radio without authority to learn the content, the sender or the "
        "addressee of a message that is not meant for you or for the public, and to pass on "
        "what you have learnt in that way. Broadcasting, amateur radio, citizens' band, "
        "weather and navigation signals are the usual examples of what is meant for "
        "everyone. Other countries have rules of their own.",
        "The band plan says what somebody has entered there. Whether a band is really meant "
        "for everyone is for you to check. This text is no legal advice.",
        "The platform writes down who accepts this, and who begins to listen to which radio. "
        "It does not write down to what frequency. Listening keeps nothing of what is heard. "
        "Recording does, and has a notice of its own.",
    ),
)
RECORDING: Final = Notice(
    name="recording",
    version=1,
    title="Recording radio",
    text=(
        "Once you accept this as well as the notice about listening, everybody with the role "
        "operator or administrator can record what they may listen to: as sound, or as the "
        "samples of one channel. A scan can record the signals that it finds, by itself.",
        "Unlike listening, a recording keeps what people have said. Each one is deleted after "
        "the number of days in the settings, and anybody with the role operator can fetch it "
        "until then. What happens to a file after somebody has fetched it is in their hands.",
        "In the United Kingdom, section 48 of the Wireless Telegraphy Act 2006 also forbids to "
        "disclose what a message says that was not meant for you or for the public. Copyright "
        "applies to what broadcasters send, and the UK GDPR may apply to recorded voices if "
        "you use them for more than your own household. Other countries have rules of their "
        "own. This text is no legal advice.",
        "The platform writes down who accepts this, and who begins, fetches or deletes a "
        "recording. If you withdraw it, all recordings that are being made end at once, and "
        "those that there are stay until they are too old or somebody deletes them.",
    ),
)
DECODING: Final = Notice(
    name="decoding",
    version=1,
    title="Decoding data",
    text=(
        "Once you accept this, an administrator can set up decoders. They work by themselves, "
        "day and night: they understand what sensors, aircraft, ships and radio amateurs send "
        "without encryption, and the platform stores it for as long as the settings say.",
        "Each decoder keeps only what its page lists. The name of a sensor is replaced by a "
        "code that means nothing elsewhere. The names and positions of aircraft, ships and "
        "amateur stations stay as they were sent, because they are sent out for everyone. "
        "Texts are never kept. Nothing encrypted is decoded.",
        "What a neighbour's sensor says, or where a boat with one owner lies, can be "
        "information about a person. In the United Kingdom the UK GDPR may apply if you use "
        "it for more than your own household. Section 48 of the Wireless Telegraphy Act 2006 "
        "applies to everything that is not meant for you or for the public. Other countries "
        "have rules of their own. This text is no legal advice.",
        "The platform writes down who accepts this and who sets up a decoder. If you withdraw "
        "it, all decoders stop at once, and what they have stored stays until it is too old.",
    ),
)
NOTICES: Final = {notice.name: notice for notice in (LISTENING, RECORDING, DECODING)}
#: A correction that moves a channel by less than this part of its width makes no difference.
_HARMLESS: Final = 1 / 20


class Rule(NamedTuple):
    """Who may listen to what, as it was a moment ago."""

    accepted: bool = False
    plan: BandPlan | None = None

    def check(self, low: int, high: int, corrections_ppm: Iterable[float] = ()) -> None:
        """Refuse a channel that is not, from here to there, meant for everybody.

        Whoever sets a radio says how far its crystal is off, and nobody can check that. With
        a wrong correction it hears another place than the one that is named. So the channel
        has to be meant for everybody there as well, where a radio without a fault hears it
        with each of these corrections.
        """
        if not self.accepted:
            raise ContractError("notice_needed", LISTENING.name)
        if low < 0:
            raise ContractError("out_of_range", "frequency_hz")
        if not self._is_general(low, high):
            raise ContractError("not_for_everyone")
        for ppm in corrections_ppm:
            true = 1 / (1 + ppm * 1e-6)
            if abs(true - 1) * high <= (high - low) * _HARMLESS:
                continue
            if not self._is_general(
                min(low, math.floor(low * true)), max(high, math.ceil(high * true))
            ):
                raise ContractError("not_for_everyone", "correction_ppm")

    def _is_general(self, low: int, high: int) -> bool:
        """Whether everything from here to there is meant for everybody."""
        place = low
        for entry in () if self.plan is None else self.plan.entries:
            # They are in order and do not overlap.
            if entry.low_hz <= place < entry.high_hz and entry.reception is Reception.GENERAL:
                place = entry.high_hz
        return place >= high


def read_rule(connection: sqlite3.Connection) -> Rule:
    plan_id = settings.read(connection).band_plan
    return Rule(
        accepted=is_accepted(connection, LISTENING),
        plan=BUILT_IN.get(plan_id) or catalogue.by_id(connection, BandPlan, plan_id),
    )


def is_accepted(connection: sqlite3.Connection, notice: Notice) -> bool:
    """Whether an administrator has accepted this version of it."""
    found = notices.accepted(connection, notice.name)
    return found is not None and found.version == notice.version


def need_accepted(connection: sqlite3.Connection, *some: Notice) -> None:
    """Refuse what needs these notices, unless all of them are accepted."""
    for notice in some:
        if not is_accepted(connection, notice):
            raise ContractError("notice_needed", notice.name)


def _as_it_is(connection: sqlite3.Connection, notice: Notice) -> Notice:
    found = notices.accepted(connection, notice.name)
    if found is None or found.version != notice.version:
        return notice
    return msgspec.structs.replace(notice, accepted=found)


def _named(on: Work) -> Notice:
    notice = NOTICES.get(on.request.places["notice"])
    if notice is None:
        raise ContractError("not_found")
    on.object_id = f"{notice.name},{notice.version}"
    return notice


async def read_all(desk: Desk, request: Request) -> Reply:
    def read(on: Work) -> NoticeList:
        return NoticeList(
            notices=tuple(_as_it_is(on.connection, notice) for notice in NOTICES.values())
        )

    return Reply(await desk.look(request, read))


async def accept(desk: Desk, request: Request) -> Reply:
    def work(on: Work) -> Notice:
        notice, user = _named(on), on.person.user
        if on.request.body.version != notice.version:
            # They have read another text.
            raise ContractError("changed_meanwhile")
        notices.accept(
            on.connection,
            notice.name,
            notice.version,
            on.now_us,
            user_id=user.user_id,
            user_name=user.name,
        )
        return _as_it_is(on.connection, notice)

    return Reply(await desk.act(request, work))


async def withdraw(desk: Desk, request: Request) -> Reply:
    def work(on: Work) -> None:
        if not notices.withdraw(on.connection, _named(on).name):
            raise ContractError("not_found", "it was not accepted")

    await desk.act(request, work)
    return Reply()


HANDLERS: Final[dict[str, Handler]] = {
    "notices.list": read_all,
    "notices.accept": accept,
    "notices.withdraw": withdraw,
}
