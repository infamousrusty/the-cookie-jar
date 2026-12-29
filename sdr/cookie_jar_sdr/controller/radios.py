"""What people and programs ask about nodes and radios.

The rights are read from the database, in the same transaction as the line in the
audit log. What a radio does is in the :class:`Registry`, on the event loop.
"""

from __future__ import annotations

from typing import Final

import msgspec

from ..contracts import ContractError, LeasePurpose
from ..interface import DriverList, NodeList, RadioList, Role, SessionPage
from ..interface.accounts import User
from ..store import devices, nodes
from ..store.devices import DeviceRow, Service
from ..store.nodes import Admission, NodeRow
from .desk import Desk, Handler, Reply, Request, Work
from .registry import Registry


def _note(on: Work) -> None:
    """Only the line in the audit log."""
    on.object_id = on.request.places["device_id"]


class Radios:
    """The handlers that need the registry."""

    def __init__(self, registry: Registry) -> None:
        self._registry: Final = registry

    def handlers(self) -> dict[str, Handler]:
        return {
            "nodes.list": self.nodes,
            "nodes.change": self.change_node,
            "nodes.remove": self.remove_node,
            "drivers.list": self.drivers,
            "devices.list": self.radios,
            "devices.read": self.radio,
            "devices.change": self.change_radio,
            "devices.remove": self.remove_radio,
            "lease.take": self.take,
            "lease.give": self.give,
            "session.open": self.open,
            "session.close": self.close,
            "session.configure": self.configure,
            "sessions.list": self.sessions,
        }

    # --- nodes ---

    async def nodes(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        registry = self._registry
        return Reply(
            NodeList(nodes=tuple(registry.node_record(row) for row in registry.nodes.values()))
        )

    async def drivers(self, desk: Desk, request: Request) -> Reply:
        role = await desk.look(request, lambda on: on.person.role)
        details = role is Role.ADMINISTRATOR
        return Reply(DriverList(drivers=self._registry.drivers(with_detail=details)))

    async def change_node(self, desk: Desk, request: Request) -> Reply:
        node_id, wanted = request.places["node_id"], request.body
        if wanted.name is None and wanted.admitted is None:
            raise ContractError("bad_record", "nothing to change")

        def change(on: Work) -> NodeRow:
            row = _node(on, node_id)
            on.object_id = node_id
            if wanted.name is not None:
                nodes.set_name(on.connection, node_id, wanted.name)
            if wanted.admitted is not None:
                if node_id == self._registry.local_id:
                    raise ContractError("not_offered", "admitted")
                if not wanted.admitted:
                    nodes.revoke(on.connection, node_id)
                elif row.admission is Admission.REVOKED:
                    raise ContractError("not_offered", "a node that is shut out joins again")
                else:
                    nodes.admit(on.connection, node_id)
            return _node(on, node_id)

        row = await desk.act(request, change)
        self._registry.node_changed(row)
        return Reply(self._registry.node_record(row))

    async def remove_node(self, desk: Desk, request: Request) -> Reply:
        node_id = request.places["node_id"]

        def remove(on: Work) -> None:
            _node(on, node_id)
            on.object_id = node_id
            if node_id == self._registry.local_id:
                raise ContractError("not_offered", "the machine itself")
            nodes.remove(on.connection, node_id)

        await desk.act(request, remove)
        self._registry.node_removed(node_id)
        return Reply()

    # --- radios ---

    async def radios(self, desk: Desk, request: Request) -> Reply:
        role = await desk.look(request, lambda on: on.person.role)
        registry, all_of_it = self._registry, role is Role.ADMINISTRATOR
        return Reply(
            RadioList(
                radios=tuple(
                    registry.radio_record(radio, with_place=all_of_it)
                    for radio in registry.radios.values()
                )
            )
        )

    async def radio(self, desk: Desk, request: Request) -> Reply:
        role = await desk.look(request, lambda on: on.person.role)
        radio = self._registry.radio(request.places["device_id"])
        return Reply(self._registry.radio_record(radio, with_place=role is Role.ADMINISTRATOR))

    async def change_radio(self, desk: Desk, request: Request) -> Reply:
        device_id = request.places["device_id"]
        fields = {
            name: value
            for name, value in msgspec.structs.asdict(request.body).items()
            if value is not None
        }
        if not fields:
            raise ContractError("bad_record", "nothing to change")
        enabled = fields.pop("enabled", None)
        if enabled is not None:
            fields["service"] = Service.ENABLED if enabled else Service.DISABLED

        def change(on: Work) -> DeviceRow:
            row = devices.by_id(on.connection, device_id)
            if row is None:
                raise ContractError("not_found")
            on.object_id = device_id
            if fields.get("driver", row.driver) not in (row.driver, *row.found.drivers):
                raise ContractError("not_offered", "driver")
            if fields.get("driver", row.driver) != row.driver:
                # Another driver offers something else. The radio says what.
                fields["capabilities"] = None
            return devices.change(on.connection, device_id, fields) or row

        self._registry.device_changed(await desk.act(request, change))
        radio = self._registry.radio(device_id)
        return Reply(self._registry.radio_record(radio, with_place=True))

    async def remove_radio(self, desk: Desk, request: Request) -> Reply:
        device_id = request.places["device_id"]
        await desk.look(request, lambda on: None)
        if self._registry.radio(device_id).connected:
            raise ContractError("not_offered", "it is connected; take it out of service instead")

        def remove(on: Work) -> None:
            _note(on)
            devices.remove(on.connection, device_id)

        await desk.act(request, remove)
        self._registry.device_removed(device_id)
        return Reply()

    # --- using a radio ---

    async def _user(self, desk: Desk, request: Request) -> tuple[User, Role]:
        return await desk.look(request, lambda on: (on.person.user, on.person.role))

    async def take(self, desk: Desk, request: Request) -> Reply:
        user, role = await self._user(desk, request)
        device_id, take_over = request.places["device_id"], request.body.take_over
        leases = self._registry.leases
        if request.body.renew is not None:
            leases.held_by(device_id, user.user_id, request.body.renew)

        def may_take_over() -> None:
            present = leases.of(device_id)
            others = present is not None and present.holder_id != user.user_id
            if take_over and others and role is not Role.ADMINISTRATOR:
                raise ContractError("not_allowed", "take_over needs the role administrator")

        async def take() -> Reply:
            may_take_over()  # it can have changed hands while this was written down
            lease, _ = self._registry.take(
                device_id, LeasePurpose.MANUAL, user.user_id, user.name, take_over=take_over
            )
            return Reply(lease)

        may_take_over()
        _, changes = self._registry.may_take(
            device_id, LeasePurpose.MANUAL, user.user_id, take_over=take_over
        )
        if not changes:
            return await take()
        before = leases.of(device_id)

        def note(on: Work) -> None:
            _note(on)
            if before is not None and before.holder_id != user.user_id:
                on.action = "lease.take_over"

        return await desk.carry_out(request, note, take)

    async def give(self, desk: Desk, request: Request) -> Reply:
        user, _ = await self._user(desk, request)
        device_id = request.places["device_id"]
        self._registry.radio(device_id)
        self._registry.leases.held_by(device_id, user.user_id)
        await desk.carry_out(request, _note, lambda: self._registry.give(device_id, user.user_id))
        return Reply()

    async def open(self, desk: Desk, request: Request) -> Reply:
        user, _ = await self._user(desk, request)
        device_id = request.places["device_id"]
        wanted = request.body.as_configuration(device_id)
        self._registry.may_open(device_id, user.user_id, wanted)
        return Reply(
            await desk.carry_out(
                request, _note, lambda: self._registry.open(device_id, user.user_id, wanted)
            )
        )

    async def close(self, desk: Desk, request: Request) -> Reply:
        user, _ = await self._user(desk, request)
        device_id = request.places["device_id"]
        self._registry.may_close(device_id, user.user_id)
        await desk.carry_out(request, _note, lambda: self._registry.close(device_id, user.user_id))
        return Reply()

    async def configure(self, desk: Desk, request: Request) -> Reply:
        user, _ = await self._user(desk, request)
        device_id = request.places["device_id"]
        return Reply(await self._registry.configure(device_id, user.user_id, request.body))

    async def sessions(self, desk: Desk, request: Request) -> Reply:
        query = request.query

        def read(on: Work) -> SessionPage:
            found = devices.sessions(on.connection, query.before, query.device_id, query.limit)
            full = len(found) == query.limit
            return SessionPage(sessions=tuple(found), next=found[-1].session_id if full else None)

        return Reply(await desk.look(request, read))


def _node(on: Work, node_id: str) -> NodeRow:
    row = nodes.by_id(on.connection, node_id)
    if row is None:
        raise ContractError("not_found")
    return row
