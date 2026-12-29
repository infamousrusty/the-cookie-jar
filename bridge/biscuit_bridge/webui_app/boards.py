"""The routes of the boards (``api/control/boards`` and ``api/control/devices/board…``).

A board is found, added, named and removed here (``boards.BoardService``), and it scans and
is listened to on the same kind of address, with the same answers, as a Biscuit. So the
page has one way of talking to all of them. The list of them is in
``GET api/control/devices``, next to the Biscuits.

Administrators only, never cached, and what changes something needs the write header, as
on every control route. No request can name a port, an address or a line to send: a place
is a word from the last look, and a scan is asked for by what it should hear. Every such
scan only listens, so none is in the audit log (docs/audit-log.md).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from ..boards import TOPIC_IDS, BoardError, BoardService
from ..groups import MAX_DEVICES, Plan
from ..ha_devices import HEARD_LIMIT
from ..receiver_admin import ReceiverError

STOP = "stopscan"  # what the page sends to stop any device
TURN_SECONDS = range(15, 301)
_MAX_LISTEN_TEXT = 1024

_STATUS = {
    "bad_request": 400,
    "bad_board_name": 400,
    "board_not_found": 404,
    "place_not_found": 404,
    "boards_not_enabled": 404,
    "boards_not_saved": 500,
    "board_link_lost": 504,
}
_REFUSED = 409  # it can be done, and not now

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _answer(data: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


class BoardRoutes:
    """``not_admin`` and ``json_object`` are those of the interface's server."""

    def __init__(
        self,
        service: BoardService | None,
        *,
        not_admin: Callable[[web.Request], web.Response | None],
        json_object: Callable[[web.Request, frozenset[str]], Awaitable[dict[str, Any]]],
    ) -> None:
        self._maybe = service
        self._not_admin = not_admin
        self._json_object = json_object

    def routes(self) -> list[web.RouteDef]:
        boards, one = "/api/control/boards", "/api/control/boards/{board_id}"
        board, together = "/api/control/devices/board/{board_id}", "/api/control/devices/boards"
        return [
            web.post(boards, self._guarded(self._add)),
            web.post(boards + "/look", self._guarded(self._look)),
            web.post(boards + "/ask", self._guarded(self._ask)),
            web.get(boards + "/plan", self._guarded(self._plan)),
            web.post(one + "/name", self._guarded(self._rename)),
            web.post(one + "/enabled", self._guarded(self._switch)),
            web.post(one + "/remove", self._guarded(self._remove)),
            web.get(board + "/heard", self._guarded(self._heard)),
            web.post(board + "/heard/clear", self._guarded(self._clear)),
            web.post(board + "/scan", self._guarded(self._scan)),
            web.post(board + "/command", self._guarded(self._command)),
            web.get(together + "/heard", self._guarded(self._heard_together)),
            web.post(together + "/heard/clear", self._guarded(self._clear_together)),
            web.post(together + "/scan", self._guarded(self._scan_together)),
            web.post(together + "/command", self._guarded(self._command_together)),
        ]

    def _guarded(self, action: Handler) -> Handler:
        async def handler(request: web.Request) -> web.StreamResponse:
            if (refused := self._not_admin(request)) is not None:
                return refused
            try:
                return await action(request)
            except ReceiverError as err:
                return _answer({"error": err.code}, err.status)
            except BoardError as err:
                return _answer({"error": err.code}, _STATUS.get(err.code, _REFUSED))

        return handler

    @property
    def _service(self) -> BoardService:
        if self._maybe is None:
            raise BoardError("boards_not_enabled")
        return self._maybe

    async def _body(self, request: web.Request, *fields: str) -> dict[str, Any]:
        """All of ``fields`` and nothing else."""
        body = await self._json_object(request, frozenset(fields))
        if len(body) != len(fields):
            raise BoardError("bad_request")
        return body

    # -- the boards themselves -------------------------------------------------------

    async def _look(self, request: web.Request) -> web.Response:
        await self._body(request)
        return _answer(await self._service.look())

    async def _ask(self, request: web.Request) -> web.Response:
        body = await self._body(request, "place")
        return _answer(await self._service.ask(_text(body["place"])))

    async def _add(self, request: web.Request) -> web.Response:
        body = await self._body(request, "place", "name")
        return _answer(await self._service.add(_text(body["place"]), _text(body["name"])), 201)

    async def _rename(self, request: web.Request) -> web.Response:
        body = await self._body(request, "name")
        return _answer(
            await self._service.rename(request.match_info["board_id"], _text(body["name"]))
        )

    async def _switch(self, request: web.Request) -> web.Response:
        body = await self._body(request, "enabled")
        if not isinstance(body["enabled"], bool):
            raise BoardError("bad_request")
        return _answer(await self._service.switch(request.match_info["board_id"], body["enabled"]))

    async def _remove(self, request: web.Request) -> web.Response:
        body = await self._body(request, "confirm")
        if body["confirm"] != "remove":
            raise BoardError("bad_request")
        await self._service.remove(request.match_info["board_id"])
        return _answer({"removed": True})

    # -- one board --------------------------------------------------------------------

    async def _heard(self, request: web.Request) -> web.Response:
        return _answer(self._service.snapshot(request.match_info["board_id"], HEARD_LIMIT))

    async def _clear(self, request: web.Request) -> web.Response:
        await self._body(request)
        self._service.clear(request.match_info["board_id"])
        return _answer({"cleared": True})

    async def _scan(self, request: web.Request) -> web.Response:
        board = request.match_info["board_id"]
        body = await self._body(request, "listen", "seconds")
        listen, seconds = _topics(body["listen"]), _seconds(body["seconds"])
        await self._service.listen(board, listen, seconds)
        return _answer({"rota": self._service.doing(board)["rota"]}, 201)

    async def _command(self, request: web.Request) -> web.Response:
        """Only to stop: a board is told what to hear, never which command to run."""
        await self._only_stop(request)
        await self._service.stop(request.match_info["board_id"])
        return _answer({"sent": STOP})

    async def _only_stop(self, request: web.Request) -> None:
        body = await self._body(request, "key", "args", "confirm")
        if body != {"key": STOP, "args": "", "confirm": ""}:
            raise BoardError("bad_request")

    # -- several together ----------------------------------------------------------------

    async def _heard_together(self, _request: web.Request) -> web.Response:
        return _answer(self._service.snapshot_together(HEARD_LIMIT))

    async def _clear_together(self, request: web.Request) -> web.Response:
        await self._body(request)
        self._service.heard.clear()
        return _answer({"cleared": True})

    async def _scan_together(self, request: web.Request) -> web.Response:
        body = await self._body(request, "listen", "seconds", "boards", "everyone")
        listen, seconds = _topics(body["listen"]), _seconds(body["seconds"])
        boards, everyone = _boards(body["boards"]), body["everyone"]
        if not isinstance(everyone, bool):
            raise BoardError("bad_request")
        await self._service.listen_together(boards, listen, seconds, everyone=everyone)
        return _answer({"rota": self._service.snapshot_together(0)["rota"]}, 201)

    async def _command_together(self, request: web.Request) -> web.Response:
        await self._only_stop(request)
        await self._service.stop_together()
        return _answer({"sent": STOP})

    async def _plan(self, request: web.Request) -> web.Response:
        """Who would listen for what, and in which turns; starts nothing."""
        query = request.rel_url.query
        listen, boards = query.get("listen", ""), query.get("boards", "")
        if len(listen) > _MAX_LISTEN_TEXT or len(boards) > _MAX_LISTEN_TEXT:
            raise BoardError("bad_request")
        wanted, ids = _topics(listen.split(",")), _boards(boards.split(","))
        plan = self._service.share_out(ids, wanted, everyone=query.get("everyone") == "1")
        return _answer(self._shown(plan, wanted))

    def _shown(self, plan: Plan, wanted: frozenset[str]) -> dict[str, Any]:
        shared = [
            {
                "board_id": board,
                "name": self._service.name(board),
                "turns": [[t for t in scan.hears if t in wanted] for scan in scans],
            }
            for board, scans in plan.turns.items()
        ]
        return {"shared": shared, "unheard": list(plan.unheard)}


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise BoardError("bad_request")
    return value


def _topics(value: object) -> frozenset[str]:
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(topic, str) and topic in TOPIC_IDS for topic in value)
    ):
        raise BoardError("bad_request")
    return frozenset(value)


def _boards(value: object) -> list[str]:
    if (
        not isinstance(value, list)
        or not 0 < len(value) <= MAX_DEVICES
        or not all(isinstance(board, str) for board in value)
    ):
        raise BoardError("bad_request")
    return value


def _seconds(value: object) -> int:
    if type(value) is not int or value not in TURN_SECONDS:
        raise BoardError("bad_request")
    return value
