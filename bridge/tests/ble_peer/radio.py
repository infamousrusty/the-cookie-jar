"""This host's Bluetooth, on the virtual radio.

The bridge is given bleak's own ``BleakClient`` and ``BleakScanner``. Only the
part of bleak below them, which talks to BlueZ, is replaced here. How BlueZ
behaves is therefore not tested.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.client import BaseBleakClient
from bleak.backends.scanner import AdvertisementData, BaseBleakScanner
from bleak.backends.service import BleakGATTService, BleakGATTServiceCollection
from bleak.exc import BleakDeviceNotFoundError, BleakError
from bumble.core import AdvertisingData, BaseBumbleError
from bumble.device import Advertisement, Connection, Device, Peer
from bumble.gatt import Characteristic
from bumble.link import LocalLink

from .biscuit import LARGEST_MTU, MTU_HEADER, device

HOST_ADDRESS = "F0:F1:F2:F3:F4:FE"
NOT_CONNECTED = "Not connected"


class Radio:
    """A virtual radio with this host on it; ``client`` and ``scanner`` stand in for bleak's."""

    def __init__(self) -> None:
        self.link = LocalLink()
        self.host: Device = device("host", HOST_ADDRESS, self.link)
        self.mtu = LARGEST_MTU

    async def start(self) -> None:
        await self.host.power_on()

    def client(self, address: str, **options: Any) -> BleakClient:
        return BleakClient(address, backend=self._bound(_Client), **options)

    @property
    def scanner(self) -> type[BleakScanner]:
        backend = self._bound(_Scanner)

        class Scanner(BleakScanner):
            def __init__(self, *args: Any, **options: Any) -> None:
                super().__init__(*args, backend=backend, **options)

        return Scanner

    def _bound(self, backend: type) -> type:
        return type(backend.__name__, (backend,), {"radio": self})


class _Scanner(BaseBleakScanner):
    radio: Radio

    def __init__(self, detection_callback, service_uuids, _mode="active", **_options) -> None:
        super().__init__(detection_callback, service_uuids)

    def set_scanning_filter(self, **_options) -> None:
        raise NotImplementedError

    async def start(self) -> None:
        self.seen_devices = {}
        self.radio.host.on("advertisement", self._on_advertisement)
        await self.radio.host.start_scanning(active=True)

    async def stop(self) -> None:
        await self.radio.host.stop_scanning()
        self.radio.host.remove_listener("advertisement", self._on_advertisement)

    def _on_advertisement(self, advertisement: Advertisement) -> None:
        services = advertisement.data.get(
            AdvertisingData.COMPLETE_LIST_OF_128_BIT_SERVICE_CLASS_UUIDS
        )
        data = AdvertisementData(
            local_name=advertisement.data.get(AdvertisingData.COMPLETE_LOCAL_NAME),
            manufacturer_data={},
            service_data={},
            service_uuids=[str(uuid.UUID(bytes=bytes(s)[::-1])) for s in services or []],
            tx_power=None,
            rssi=advertisement.rssi,
            platform_data=(),
        )
        address = advertisement.address.to_string(False)
        found = self.create_or_update_device(address, data.local_name, None, data)
        self.call_detection_callbacks(found, data)


class _Client(BaseBleakClient):
    radio: Radio

    def __init__(self, address_or_ble_device, **options) -> None:
        super().__init__(address_or_ble_device, **options)
        self._connection: Connection | None = None
        self._peer: Peer | None = None

    @property
    def mtu_size(self) -> int:
        return self._live().att_mtu

    @property
    def is_connected(self) -> bool:
        return self._connection is not None

    async def connect(self, **_options) -> bool:
        host = self.radio.host
        if not await self._in_range():
            raise BleakDeviceNotFoundError(self.address, f"{self.address} was not found.")
        async with asyncio.timeout(self._timeout):
            connection = await host.connect(self.address)
        connection.on("disconnection", self._on_disconnection)
        self._connection = connection
        self._peer = Peer(connection)
        await self._peer.request_mtu(self.radio.mtu)
        await self._peer.discover_all()
        self.services = _services(self._peer)
        return True

    async def _in_range(self) -> bool:
        """Like BlueZ, which connects only to a device that it has seen."""
        found = await self.radio.scanner.discover(timeout=0.1)
        return self.address.upper() in {d.address.upper() for d in found}

    def _on_disconnection(self, _reason) -> None:
        self._connection = None
        self._peer = None
        if self._disconnected_callback is not None:
            self._disconnected_callback()

    async def disconnect(self) -> bool:
        if self._connection is not None:
            await self._connection.disconnect()
        return True

    async def pair(self, *_args, **_options) -> bool:
        raise NotImplementedError

    async def unpair(self) -> bool:
        raise NotImplementedError

    async def get_services(self, **_options) -> BleakGATTServiceCollection:
        assert self.services is not None
        return self.services

    async def read_gatt_char(self, char_specifier, **_options) -> bytearray:
        return bytearray(await self._do(self._remote(char_specifier).read_value()))

    async def write_gatt_char(self, characteristic, data, response) -> None:
        connection = self._live()
        if not response and len(data) > connection.att_mtu - MTU_HEADER:
            raise BleakError("Failed to initiate write")  # as BlueZ words it
        await self._do(characteristic.obj.write_value(bytes(data), with_response=response))

    async def start_notify(self, characteristic, callback: Callable, **_options) -> None:
        self._live()
        await self._do(characteristic.obj.subscribe(lambda value: callback(bytearray(value))))

    async def stop_notify(self, char_specifier) -> None:
        remote = self._remote(char_specifier)
        await self._do(remote.unsubscribe())

    async def read_gatt_descriptor(self, handle, **_options) -> bytearray:
        raise NotImplementedError

    async def write_gatt_descriptor(self, handle, data) -> None:
        raise NotImplementedError

    def _live(self) -> Connection:
        if self._connection is None:
            raise BleakError(NOT_CONNECTED)
        return self._connection

    def _remote(self, char_specifier):
        self._live()
        if isinstance(char_specifier, BleakGATTCharacteristic):
            return char_specifier.obj
        assert self.services is not None
        found = self.services.get_characteristic(char_specifier)
        if found is None:
            raise BleakError(f"Characteristic {char_specifier} was not found!")
        return found.obj

    async def _do(self, operation):
        """Carry out one operation; a link that ends meanwhile is bleak's error, not bumble's."""
        connection = self._live()
        ended: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def on_end(_reason) -> None:
            if not ended.done():
                ended.set_result(None)

        connection.on("disconnection", on_end)
        work = asyncio.ensure_future(operation)
        try:
            await asyncio.wait({work, ended}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done() or work.cancelled():
                raise BleakError(NOT_CONNECTED)
            return work.result()
        except BaseBumbleError as exc:
            raise BleakError(str(exc)) from exc
        finally:
            work.cancel()
            ended.cancel()
            connection.remove_listener("disconnection", on_end)


def _services(peer: Peer) -> BleakGATTServiceCollection:
    found = BleakGATTServiceCollection()
    for remote in peer.services:
        service = _Service(remote)
        found.add_service(service)
        for characteristic in remote.characteristics:
            found.add_characteristic(_Characteristic(characteristic, service, peer.connection))
    return found


def _text(value) -> str:
    return str(uuid.UUID(bytes=value.to_bytes(force_128=True)[::-1]))


class _Service(BleakGATTService):
    def __init__(self, obj) -> None:
        super().__init__(obj)
        self._characteristics: list[BleakGATTCharacteristic] = []

    @property
    def handle(self) -> int:
        return self.obj.handle

    @property
    def uuid(self) -> str:
        return _text(self.obj.uuid)

    @property
    def characteristics(self) -> list[BleakGATTCharacteristic]:
        return self._characteristics

    def add_characteristic(self, characteristic: BleakGATTCharacteristic) -> None:
        self._characteristics.append(characteristic)


class _Characteristic(BleakGATTCharacteristic):
    def __init__(self, obj, service: _Service, connection: Connection) -> None:
        super().__init__(obj, lambda: connection.att_mtu - MTU_HEADER)
        self._service = service

    @property
    def service_uuid(self) -> str:
        return self._service.uuid

    @property
    def service_handle(self) -> int:
        return self._service.handle

    @property
    def handle(self) -> int:
        return self.obj.handle

    @property
    def uuid(self) -> str:
        return _text(self.obj.uuid)

    @property
    def properties(self) -> list[str]:
        names = {
            Characteristic.Properties.READ: "read",
            Characteristic.Properties.WRITE: "write",
            Characteristic.Properties.WRITE_WITHOUT_RESPONSE: "write-without-response",
            Characteristic.Properties.NOTIFY: "notify",
        }
        return [name for flag, name in names.items() if flag in self.obj.properties]

    @property
    def descriptors(self) -> list:
        return []

    def get_descriptor(self, _specifier) -> None:
        return None

    def add_descriptor(self, descriptor) -> None:
        raise NotImplementedError
