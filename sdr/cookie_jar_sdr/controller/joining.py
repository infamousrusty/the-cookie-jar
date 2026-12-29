"""How a new machine joins: a text for one use, a key, and an administrator's yes."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Final

from ..contracts import ContractError
from ..interface import Enrolment, Joined
from ..link.joining import CODE_PREFIX, KEY_PREFIX, Invitation, as_text
from ..store import nodes
from ..store.times import MINUTE, as_time
from . import access
from .desk import Desk, Handler, Reply, Request, Work
from .registry import Registry

log = logging.getLogger(__name__)

MOST_NODES: Final = 50
_MOST_WAITING: Final = 20
_VALID_US: Final = 15 * MINUTE
#: Certificates alone. The file could hold a private key by mistake.
_CERTIFICATE: Final = re.compile(
    r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----"
)


class Joining:
    """The two handlers, and the certificate that new machines shall trust."""

    def __init__(self, authority: Path | None, registry: Registry, *, gate: bool = False) -> None:
        self._authority = authority
        #: Whether machines come in through ``gate``, which has a certificate of its own. Without
        #: one it does not run.
        self._gate = gate
        self._registry = registry

    def handlers(self) -> dict[str, Handler]:
        return {"enrolments.create": self.invite, "nodes.join": self.join}

    def _certificates(self) -> str:
        if self._authority is None:
            if self._gate:
                raise ContractError("not_offered", "machines elsewhere are not let in here")
            return ""
        try:
            found = _CERTIFICATE.findall(self._authority.read_text("utf-8"))
        except (OSError, UnicodeDecodeError):
            found = []
        if not found:
            log.error("there is no certificate in %s", self._authority)
            raise ContractError("unavailable", "the certificate of the server's authority")
        return "\n".join(found) + "\n"

    async def invite(self, desk: Desk, request: Request) -> Reply:
        code = access.new_secret(CODE_PREFIX)
        text = as_text(
            Invitation(
                url=request.body.url,
                authority=self._certificates(),
                pinned=self._gate,
                code=code,
            )
        )

        def add(on: Work) -> int:
            nodes.forget_enrolments(on.connection, on.now_us)
            if nodes.count_enrolments(on.connection) >= _MOST_WAITING:
                raise ContractError("too_many")
            expires_us = on.now_us + _VALID_US
            nodes.add_enrolment(on.connection, access.digest(code), request.body.name, expires_us)
            return expires_us

        return Reply(Enrolment(text=text, expires_at=as_time(await desk.act(request, add))))

    async def join(self, desk: Desk, request: Request) -> Reply:
        key = access.new_secret(KEY_PREFIX)

        def add(on: Work) -> nodes.NodeRow:
            name = nodes.use_enrolment(on.connection, access.digest(request.body.code), on.now_us)
            if name is None:
                raise ContractError("join_refused")
            if len(nodes.rows(on.connection)) >= MOST_NODES:
                raise ContractError("too_many")
            node = nodes.add_remote(
                on.connection,
                name,
                access.digest(key),
                software=request.body.software,
                machine=request.body.machine,
                now_us=on.now_us,
            )
            on.object_id = node.node_id
            return node

        node = await desk.act(request, add)
        self._registry.node_changed(node)
        return Reply(Joined(node_id=node.node_id, key=key))
