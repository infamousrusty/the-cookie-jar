"""The image as a virtual machine, with the disks and network cards that Proxmox and others offer.

This file comes first, because there is room for one machine at a time.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from vm import Machine


@pytest.fixture(scope="module")
def guest(
    request: pytest.FixtureRequest, network: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Machine]:
    image = request.config.getoption("--image").resolve()
    guest = Machine(image, tmp_path_factory.mktemp("guest"), virtual=True)
    yield guest
    guest.cut_power()


@pytest.mark.parametrize(
    ("drive", "card"),
    [
        ("scsi-hd,bus=scsi.0", "virtio-net-pci"),  # what Proxmox suggests
        ("virtio-blk-pci", "vmxnet3"),
        ("ide-hd,bus=ide.0", "e1000"),
    ],
)
def test_it_starts_with(guest: Machine, drive: str, card: str) -> None:
    guest.drive, guest.card = drive, card
    guest.start()
    guest.wait_for_ssh()
    assert guest.root("hostname") == "gateway-under-test\n"
    assert guest.root("systemctl --failed --plain --no-legend") == ""
    assert "SecureBoot enabled" in guest.root("mokutil --sb-state")
    size = int(guest.root("df --block-size=1M --output=size / | tail -1"))
    assert size > 6000, "the disk is used whole"
    guest.shut_down()
