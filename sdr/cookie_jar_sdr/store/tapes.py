"""The files of recordings: sound as WAV, samples as a SigMF archive.

A file is written from its beginning to its end, and what stands before the samples has the same
length whatever comes later. So a recording that a power cut has broken off is made whole
afterwards in the same way as any other one: see :func:`seal`.

SigMF is described at https://sigmf.org. An archive is a tar file with the samples and a
description of them.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import struct
import tarfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO, Final, NamedTuple

from ..contracts import IdKind, Recording, RecordingKind, ids

#: A WAV file cannot say that it is longer than this, and nobody wants to fetch a longer one.
LARGEST: Final = 2 * 1024**3
#: Room for what is written behind the samples when a recording ends.
ENDING: Final = 256 * 1024
SUFFIXES: Final = {RecordingKind.AUDIO: ".wav", RecordingKind.IQ: ".sigmf"}

_RIFF: Final = struct.Struct("<4sI4s4sIHHIIHH4sI")
_TAR: Final = tarfile.BLOCKSIZE
_BLOCK: Final = 1024 * 1024
_ID: Final = re.compile(ids.pattern(IdKind.RECORDING))
#: Holes that are named one by one.
MOST_HOLES: Final = 1_000


class Hole(NamedTuple):
    """Where nobody has heard anything, in samples of the file."""

    first: int
    length: int


class Sealed(NamedTuple):
    """A file that is finished."""

    size: int
    sha256: str
    #: Samples in it.
    samples: int


def _head(kind: RecordingKind) -> int:
    """So long is what comes before the samples."""
    return _RIFF.size if kind is RecordingKind.AUDIO else _TAR


def _sample(kind: RecordingKind) -> int:
    """Bytes of a sample: one number, or I and Q."""
    return 2 if kind is RecordingKind.AUDIO else 4


class Tapes:
    """The folder of the recordings. Everything here can take a while."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def prepare(self) -> None:
        """Make the folder, for this user alone."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.folder.chmod(0o700)

    def path(self, recording: Recording) -> Path:
        # An id has no other characters than letters, digits and one line.
        return self.folder / (recording.recording_id + SUFFIXES[recording.kind])

    def begin(self, recording: Recording) -> Tape:
        return Tape(self.path(recording), recording.kind)

    def files(self) -> Iterator[tuple[str, Path, int]]:
        """The files that belong to recordings: the id, the file, and its size."""
        for path in self.folder.iterdir():
            if _ID.match(path.stem) and path.suffix in SUFFIXES.values() and path.is_file():
                yield path.stem, path, path.stat().st_size

    def room(self) -> int:
        """Bytes that the disk still has for us."""
        found = os.statvfs(self.folder)
        return found.f_bavail * found.f_frsize

    def remove(self, recording: Recording) -> None:
        """Delete the file, if there is one."""
        with contextlib.suppress(FileNotFoundError):
            self.path(recording).unlink()
        _sync(self.folder)


class Tape:
    """A file that is being written."""

    def __init__(self, path: Path, kind: RecordingKind) -> None:
        self._path = path
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        self._file: IO[bytes] = os.fdopen(os.open(path, flags, 0o600), "wb", buffering=0)
        try:
            self._file.write(bytes(_head(kind)))
        except BaseException:
            self._file.close()
            path.unlink()
            raise

    def write(self, pieces: Iterable[bytes]) -> None:
        """Write all of this, or raise an :class:`OSError`."""
        for piece in pieces:
            rest = memoryview(piece)
            while rest:
                rest = rest[self._file.write(rest) or 0 :]

    def close(self) -> None:
        self._file.close()


def size_of(path: Path) -> int:
    """Bytes of a file, whatever is in it. 0 if nobody can say."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def seal(path: Path, recording: Recording, holes: Iterable[Hole] = ()) -> Sealed | None:
    """Write what a reader must know into a file whose samples are all there, and work out its
    checksum. Gives nothing and removes the file if it has no samples."""
    kind, rate = recording.kind, recording.sample_rate_sps
    head, each = _head(kind), _sample(kind)
    with path.open("r+b") as file:
        samples = max(0, file.seek(0, io.SEEK_END) - head) // each
        if rate is None or not samples:
            path.unlink()
            return None
        file.truncate(head + samples * each)
        file.seek(0)
        if kind is RecordingKind.AUDIO:
            file.write(_wav_head(samples, rate))
        else:
            name = recording.recording_id
            file.write(_tar_head(f"{name}/{name}.sigmf-data", samples * each))
            file.seek(0, io.SEEK_END)
            told = json.dumps(_described(recording, rate, holes), indent=1).encode()
            file.write(_filled(samples * each))
            file.write(_tar_head(f"{name}/{name}.sigmf-meta", len(told)))
            file.write(told + _filled(len(told)) + bytes(2 * _TAR))
        file.flush()
        os.fsync(file.fileno())
        file.seek(0)
        checksum = hashlib.sha256()
        while block := file.read(_BLOCK):
            checksum.update(block)
        size = file.tell()
    _sync(path.parent)
    return Sealed(size, checksum.hexdigest(), samples)


def _sync(folder: Path) -> None:
    """That a file is there, or is gone, outlasts a power cut."""
    number = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(number)
    finally:
        os.close(number)


def _wav_head(samples: int, rate: int) -> bytes:
    size = samples * 2
    fmt = (16, 1, 1, rate, rate * 2, 2, 16)
    return _RIFF.pack(b"RIFF", _RIFF.size - 8 + size, b"WAVE", b"fmt ", *fmt, b"data", size)


def _tar_head(name: str, size: int) -> bytes:
    member = tarfile.TarInfo(name)
    member.size, member.mode = size, 0o644
    return member.tobuf(tarfile.USTAR_FORMAT)


def _filled(size: int) -> bytes:
    """What is missing to a whole block."""
    return bytes(-size % _TAR)


def _described(recording: Recording, rate: int, holes: Iterable[Hole]) -> dict[str, object]:
    """The samples in the words of SigMF."""
    where = recording.frequency_hz
    return {
        "global": {
            "core:version": "1.2.0",
            "core:datatype": "ci16_le",
            "core:sample_rate": rate,
            "core:recorder": "The Cookie Jar",
            "core:description": f"One channel, {recording.bandwidth_hz} Hz wide. "
            "Full scale is that of the converter of the radio.",
        },
        "captures": [
            {
                "core:sample_start": 0,
                "core:frequency": where,
                "core:datetime": f"{recording.started_at:%Y-%m-%dT%H:%M:%S.%fZ}",
            }
        ],
        "annotations": [
            {
                "core:sample_start": hole.first,
                "core:sample_count": hole.length,
                "core:label": "nothing heard",
            }
            for hole in holes
        ],
    }
