"""A person in front of a radio, for the tests that go through the whole platform."""

from __future__ import annotations

import contextlib

from bench import Machine, platform, until

RATE = 1_000_000
SETTINGS = {"centre_hz": 100_000_000, "sample_rate_sps": RATE}


class Desk:
    """One person in front of one radio."""

    def __init__(self, p, cookie, device_id):
        self.p, self.cookie, self.places = p, cookie, {"device_id": device_id}

    def of(self, cookie):
        return Desk(self.p, cookie, self.places["device_id"])

    async def ask(self, name, body=None):
        return await self.p.ask(name, body, cookie=self.cookie, places=self.places)

    async def look(self):
        return (await self.ask("devices.read")).data

    async def session(self):
        return (await self.look())["session"]

    async def take(self, **body):
        return await self.ask("lease.take", body)

    async def open(self, **settings):
        """Reserve and open it. The session."""
        taken = await self.take()
        assert taken.status == 200, taken.data
        opened = await self.ask("session.open", {**SETTINGS, **settings})
        assert opened.status == 200, opened.data
        return opened.data

    async def until(self, state, error=None, patience_s=10.0):
        """Wait until the session is like this."""

        async def there():
            session = await self.session()
            return session if (session["state"], session["error"]) == (state, error) else None

        return await until(there, patience_s)

    async def change(self, **settings):
        seen = (await self.session())["configuration"]
        numbers = {"run": seen["run"], "revision": seen["revision"]}
        return await self.ask("session.configure", {**numbers, **settings})


@contextlib.asynccontextmanager
async def one_radio(**description):
    """A platform with an administrator, a machine, and one radio in service."""
    async with platform() as p, Machine(p.paths) as machine:
        admin = await p.administrator()
        machine.plug(**description)

        async def found():
            return (await p.ask("devices.list", cookie=admin)).data["radios"]

        radio = (await until(found))[0]
        desk = Desk(p, admin, radio["device"]["device_id"])
        assert (await desk.ask("devices.change", {"enabled": True})).status == 200
        yield p, machine, desk
