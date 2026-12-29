"""``write-image.sh``: what it refuses. That it writes, the machine of the other tests shows."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from vm import WRITER, loop_device, run

BEFORE = b"what the owner had on this disk"


@pytest.fixture
def folder(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    image: Path = request.config.getoption("--image").resolve()
    (sums,) = image.parent.glob("*.SHA256SUMS")
    for file in (image, sums):
        shutil.copy(file, tmp_path)
    (tmp_path / "setup.toml").write_text('ssh_keys = ["ssh-ed25519 AAAA"]\n')
    return tmp_path


@pytest.fixture
def disk(tmp_path: Path) -> Iterator[str]:
    file = tmp_path / "disk"
    file.write_bytes(BEFORE)
    run("truncate", "--size", "64M", file)
    with loop_device(file) as device:
        yield device
    assert file.read_bytes()[: len(BEFORE)] == BEFORE


def refused(folder: Path, disk: str, answer: str) -> str:
    (image,) = folder.glob("*.raw.zst")
    done = subprocess.run(
        [str(WRITER), str(image), disk, str(folder / "setup.toml")],
        input=answer + "\n",
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 1
    assert "Done" not in done.stdout
    return done.stderr


@pytest.mark.parametrize("answer", ["", "y", "yes", "/dev/loop"])
def test_without_the_name_of_the_disk(folder: Path, disk: str, answer: str) -> None:
    assert "nothing was written" in refused(folder, disk, answer)


def test_a_damaged_image(folder: Path, disk: str) -> None:
    (image,) = folder.glob("*.raw.zst")
    with image.open("r+b") as file:
        file.seek(1_000_000)
        file.write(b"damaged")
    assert "the image is damaged" in refused(folder, disk, disk)


def test_an_image_without_its_checksum(folder: Path, disk: str) -> None:
    for sums in folder.glob("*.SHA256SUMS"):
        sums.write_text("")
    assert "the image is damaged, or not the one" in refused(folder, disk, disk)


def test_a_private_key(folder: Path, disk: str) -> None:
    (folder / "setup.toml").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n")
    assert "private key" in refused(folder, disk, disk)


def test_the_example_as_it_is(folder: Path, disk: str) -> None:
    shutil.copy(WRITER.with_name("setup.example.toml"), folder / "setup.toml")
    assert "key of the example" in refused(folder, disk, disk)


def test_a_file_that_is_no_disk(folder: Path, disk: str) -> None:
    assert "not a whole disk" in refused(folder, str(folder / "setup.toml"), disk)


def test_a_file_for_a_virtual_machine_replaces_none(folder: Path, disk: str) -> None:
    file = folder / "gateway.qcow2"
    file.write_bytes(BEFORE)
    assert "exists already" in refused(folder, str(file), "")
    assert file.read_bytes() == BEFORE


def test_a_disk_in_use(folder: Path, tmp_path: Path) -> None:
    file, mounted = tmp_path / "used", tmp_path / "mounted"
    run("truncate", "--size", "64M", file)
    run("mkfs.ext4", "-q", file)
    mounted.mkdir()
    with loop_device(file) as device:
        run("mount", device, mounted)
        try:
            (mounted / "note").write_text("still here")
            assert "in use" in refused(folder, device, device)
            assert (mounted / "note").read_text() == "still here"
        finally:
            run("umount", mounted)
