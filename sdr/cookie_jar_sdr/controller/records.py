"""Settings, the audit log, health, and what ``sdrctl`` asks."""

from __future__ import annotations

import msgspec

from .. import __version__
from ..contracts import ContractError
from ..interface import AuditPage, Health, PlatformSettings
from ..link.calls import BackupFile, Status
from ..store import SCHEMA_VERSION, accounts, audit, settings
from .catalogue import is_plan
from .desk import Desk, Handler, Reply, Request, Work


async def health(desk: Desk, request: Request) -> Reply:
    """An answer means that the database can be read and written."""
    await desk.look(request, lambda on: None)
    await desk.database.check()
    return Reply(Health())


async def read_audit(desk: Desk, request: Request) -> Reply:
    query = request.query

    def read(on: Work) -> AuditPage:
        events = audit.page(on.connection, query.before, query.limit)
        full = len(events) == query.limit
        return AuditPage(events=tuple(events), next=events[-1].audit_id if full else None)

    return Reply(await desk.look(request, read))


async def read_settings(desk: Desk, request: Request) -> Reply:
    return Reply(await desk.look(request, lambda on: on.settings))


async def change_settings(desk: Desk, request: Request) -> Reply:
    wanted = {
        name: value
        for name, value in msgspec.structs.asdict(request.body).items()
        if value is not None
    }
    if not wanted:
        raise ContractError("bad_record", "nothing to change")

    def change(on: Work) -> PlatformSettings:
        plan_id = wanted.get("band_plan")
        if plan_id and not is_plan(on.connection, plan_id):
            raise ContractError("not_found", "no such band plan")
        if plan_id and plan_id != on.settings.band_plan:
            # The plan in use says what can be heard.
            on.need_proof()
        fresh = msgspec.structs.replace(on.settings, **wanted)
        settings.write(on.connection, fresh)
        # The log says which settings changed, not to what.
        on.object_id = ",".join(sorted(wanted))[:80]
        return fresh

    return Reply(await desk.act(request, change))


async def status(desk: Desk, request: Request) -> Reply:
    total, administrators = await desk.look(request, lambda on: accounts.count(on.connection))
    return Reply(
        Status(
            version=__version__,
            schema_version=SCHEMA_VERSION,
            accounts=total,
            administrators=administrators,
        )
    )


async def backup(desk: Desk, request: Request) -> Reply:
    path = await desk.database.backup(request.body.keep)

    def note(on: Work) -> None:
        on.object_id = path.name

    await desk.act(request, note)
    return Reply(BackupFile(path=str(path)))


HANDLERS: dict[str, Handler] = {
    "health.read": health,
    "audit.list": read_audit,
    "settings.read": read_settings,
    "settings.change": change_settings,
    "local.status": status,
    "local.backup": backup,
}
