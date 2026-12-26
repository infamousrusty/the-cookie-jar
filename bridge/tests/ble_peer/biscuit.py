"""A simulated Biscuit: answers, stays silent, drops the link, changes its address."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence

from bumble.controller import Controller
from bumble.core import UUID, AdvertisingData
from bumble.device import Device
from bumble.gatt import Characteristic, CharacteristicValue, Service
from bumble.hci import Address
from bumble.host import Host
from bumble.link import LocalLink

# Written out, not imported from the bridge: a wrong value there has to fail a test.
SERVICE = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
COMMAND = "beb5483e-36e1-4688-b7f5-ea07361b26a8"
RESPONSE = "beb5483e-36e1-4688-b7f5-ea07361b26a9"
STATUS = "beb5483e-36e1-4688-b7f5-ea07361b26aa"
SETTINGS = "beb5483e-36e1-4688-b7f5-ea07361b26ab"

ADDRESS = "F0:F1:F2:F3:F4:01"
LARGEST_MTU = 517
MTU_HEADER = 3
ADVERTISING_INTERVAL_MS = 20.0


def device(name: str, address: str, link: LocalLink) -> Device:
    """A Bluetooth device on the virtual radio."""
    controller = Controller(name, link=link)
    host = Host()
    host.controller = controller
    controller.host = host
    return Device(name=name, address=Address(address), host=host)


class SimulatedBiscuit:
    """One Biscuit on a virtual radio.

    ``answers`` maps the start of a command to the lines it brings. ``silent``
    keeps the link but answers nothing, a read neither. What the other side wrote is kept per
    characteristic, so that a write to the wrong one is seen.
    """

    def __init__(
        self,
        link: LocalLink,
        address: str = ADDRESS,
        *,
        name: str = "Biscuit",
        mtu: int = LARGEST_MTU,
        advertised: str = SERVICE,
    ) -> None:
        self._link = link
        self._name = name
        self._mtu = mtu
        self._advertised = advertised
        self.address = address
        self.answers: dict[str, Sequence[str]] = {}
        self.silent = False
        self.notification_bytes: int | None = None  # None: as much as the link takes
        self.written: dict[str, list[bytes]] = {COMMAND: [], SETTINGS: []}
        self._device: Device | None = None
        self._response: Characteristic | None = None

    # -- being there -----------------------------------------------------------

    async def appear(self) -> None:
        """Switch on: advertise, and take one connection at a time."""
        self._device = found = device(self._name, self.address, self._link)
        found.gatt_server.max_mtu = self._mtu
        properties = Characteristic.Properties
        writeable = properties.WRITE | properties.WRITE_WITHOUT_RESPONSE
        self._response = Characteristic(
            UUID(RESPONSE), properties.NOTIFY, Characteristic.READABLE, b""
        )
        found.add_service(
            Service(
                UUID(SERVICE),
                [
                    Characteristic(
                        UUID(COMMAND),
                        writeable,
                        Characteristic.WRITEABLE,
                        CharacteristicValue(write=self._on_command),
                    ),
                    self._response,
                    Characteristic(
                        UUID(STATUS),
                        properties.READ,
                        Characteristic.READABLE,
                        CharacteristicValue(read=self._on_status),
                    ),
                    Characteristic(
                        UUID(SETTINGS),
                        properties.READ | writeable,
                        Characteristic.READABLE | Characteristic.WRITEABLE,
                        CharacteristicValue(
                            read=lambda _connection: b"{}",
                            write=lambda _connection, value: self.written[SETTINGS].append(
                                bytes(value)
                            ),
                        ),
                    ),
                ],
            )
        )
        await found.power_on()
        # The service fills most of the 31 bytes, so the name is in the scan response.
        await found.start_advertising(
            auto_restart=True,
            advertising_data=bytes(
                AdvertisingData(
                    [
                        (AdvertisingData.FLAGS, b"\x06"),
                        (
                            AdvertisingData.COMPLETE_LIST_OF_128_BIT_SERVICE_CLASS_UUIDS,
                            bytes(UUID(self._advertised)),
                        ),
                    ]
                )
            ),
            scan_response_data=bytes(
                AdvertisingData([(AdvertisingData.COMPLETE_LOCAL_NAME, self._name.encode())])
            ),
            advertising_interval_min=ADVERTISING_INTERVAL_MS,
            advertising_interval_max=ADVERTISING_INTERVAL_MS,
        )

    async def vanish(self) -> None:
        """Switch off, or walk out of range: the link ends and nothing advertises."""
        if self._device is None:
            return
        gone, self._device = self._device, None
        gone.auto_restart_advertising = False
        await gone.stop_advertising()
        await self._disconnect(gone)
        self._link.remove_controller(gone.host.controller)
        await gone.power_off()

    async def move_to(self, address: str) -> None:
        """Come back under another address, as after a change of the board."""
        await self.vanish()
        self.address = address
        await self.appear()

    # -- the link ----------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._device is not None and bool(self._device.connections)

    async def drop_link(self) -> None:
        """End the connection and go on advertising."""
        assert self._device is not None
        await self._disconnect(self._device)

    @staticmethod
    async def _disconnect(device: Device) -> None:
        for connection in list(device.connections.values()):
            await connection.disconnect()

    # -- the protocol ------------------------------------------------------------

    @property
    def commands(self) -> list[str]:
        """What was written to the command characteristic, in order."""
        return [value.decode() for value in self.written[COMMAND]]

    async def say(self, *lines: str) -> None:
        """Send lines to whoever has subscribed; nothing when nobody has."""
        await self.send("".join(f"{line}\n" for line in lines).encode())

    async def send(self, data: bytes) -> None:
        """Send bytes as they are, in notifications as long as the link or a test allows."""
        assert self._device is not None
        for connection in list(self._device.connections.values()):
            size = self.notification_bytes or connection.att_mtu - MTU_HEADER
            for start in range(0, len(data), size):
                await self._device.notify_subscribers(self._response, data[start : start + size])

    async def _on_status(self, _connection) -> bytes:
        while self.silent:
            await asyncio.sleep(0.01)
        return b'{"status":"idle"}'

    async def _on_command(self, _connection, value: bytes) -> None:
        command = bytes(value)
        self.written[COMMAND].append(command)
        if self.silent:
            return
        for start, lines in self.answers.items():
            if command.startswith(start.encode()):
                await self.say(*lines)


def documented_answers() -> Mapping[str, Sequence[str]]:
    """A Biscuit that carries out the everyday scans.

    The records are made up, in the documented layouts; no recording is used.
    """
    return {
        "CMD:sniffbt:": [
            "RSP:sniffbt:OK",
            "DATA:BT:Lamp,02:00:00:00:00:01,-61,BLE",
            "DATA:BT:,02:00:00:00:00:02,-74,BLE",
        ],
        "CMD:scanall:": [
            "RSP:scanall:OK",
            "DATA:AP:Example, with a comma,02:00:00:00:01:01,6,-48,[WPA2_PSK]",
            "DATA:STA:02:00:00:00:02:01,02:00:00:00:01:01,6,-55",
        ],
        "CMD:stopscan:": ["RSP:stopscan:OK"],
    }
