#!/usr/bin/env python3
"""Have a released receiver write a data folder, and keep it for the tests as text.

    python3 scripts/released_data.py v1.0.0-alpha.9

The receiver of that tag is taken out of git, takes three made-up uploads, has notes written
on them and exports some, and is stopped. ``receiver/tests/fixtures/released/<version>.json``
gets its archive and its index, the latter as the statements that make it again. The tests
start this release with each of them (``receiver/tests/test_released_data.py``).

Run it for the last release before a change to ``receiver/wardrive_receiver/schema.py`` that
makes a new version, if the index of that release differs from those that are there. A file
that is there is never made again: it is what that release wrote.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "receiver/tests/fixtures/released"

# One record names nobody, so there is no address in the index either.
CSV = (
    b"WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
    b"MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
    b"02:00:00:00:00:01,Example one,WIFI,2026-10-12 00:01:00,54.5,-31.1,-58,8\n"
    b",,,2026-10-12 00:01:01,,,-60,8\n"
    b"02:00:00:00:00:02,Example two,BLE,2026-10-12 00:01:02,54.5001,-31.1001,-70,8\n"
)
JSON = json.dumps(
    {
        "networks": [
            {"bssid": "02:00:00:00:00:03", "ssid": "Example three", "rssi": -50},
            {"bssid": "02:00:00:00:00:04", "ssid": "Example four_nomap", "rssi": -51},
        ]
    }
).encode()
OTHER = CSV.replace(b"02:00:00:00:00", b"02:00:00:00:01").replace(b"Example", b"Deleted")
SEARCHED = "02:00:00:00:00:01"


async def _write(folder: Path) -> None:
    """In the released receiver's own process: everything it does here goes into its files."""
    from aiohttp.test_utils import TestClient, TestServer

    from wardrive_receiver.service.ingest import INGEST_PATH, build_ingest_app
    from wardrive_receiver.service.receiver import Receiver
    from wardrive_receiver.service.settings import (
        AdminConfig,
        IngestConfig,
        ServiceConfig,
        StorageConfig,
    )

    config = ServiceConfig(
        ingest=IngestConfig(port=0, require_https=False),
        storage=StorageConfig(data_dir=folder),
        admin=AdminConfig(socket=folder.parent / "admin.sock"),
    )
    receiver = Receiver(config)
    await receiver.start()
    _, token = await receiver.add_source("Example node")
    async with TestClient(TestServer(build_ingest_app(receiver, config.ingest))) as client:
        for key, kind, payload in (
            ("one", "text/csv", CSV),
            ("two", "application/json", JSON),
            ("three", "text/csv", OTHER),
        ):
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": kind,
                "Idempotency-Key": key,
            }
            async with client.post(INGEST_PATH, data=payload, headers=headers) as answer:
                if answer.status != 200:
                    raise SystemExit(f"upload {key}: {answer.status} {await answer.text()}")

    with closing(sqlite3.connect(folder / "wardrive.sqlite3")) as db:
        numbers = dict(db.execute("SELECT mac,id FROM observations WHERE mac IS NOT NULL"))
        deleted = db.execute(
            "SELECT upload_id FROM observations WHERE ssid='Deleted one'"
        ).fetchone()[0]
    for mac, note, state, is_off_map in (
        ("02:00:00:00:00:02", "Seen again: a café", "interesting", False),
        ("02:00:00:00:00:03", "", "new", True),
        ("02:00:00:00:00:04", "Asks to be left out", "reviewed", False),
        ("02:00:00:00:01:01", "Goes with its upload", "ignored", False),
    ):
        written = {"note": note, "review_status": state, "map_excluded": is_off_map}
        if hasattr(receiver, "annotate"):
            await receiver.annotate(numbers[mac], **written)
        else:
            receiver.database.update_observation_sync(numbers[mac], **written)
    if hasattr(receiver, "export"):  # from alpha.7
        await receiver.export(
            fmt="csv",
            profile="evidence",
            precision=2,
            filters={"query": SEARCHED},
            described={"query": SEARCHED},
        )
        await receiver.delete_upload(deleted)
    await receiver.stop()


def _read(folder: Path) -> dict[str, object]:
    archive = folder / "archive"
    with closing(sqlite3.connect(folder / "wardrive.sqlite3")) as db:
        index = list(db.iterdump())
    return {
        "archive": {
            path.relative_to(archive).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(archive.rglob("*"))
            if path.is_file()
        },
        "index": index,
    }


def main() -> None:
    if len(sys.argv) != 2 or not re.fullmatch(r"v\d[\w.-]*", sys.argv[1]):
        raise SystemExit(__doc__)
    tag = sys.argv[1]
    target = FIXTURES / f"{tag.removeprefix('v')}.json"
    if target.exists():
        raise SystemExit(f"{target} is there already: it is what that release wrote")
    source = subprocess.run(
        ["git", "archive", "--format=tar", tag, "receiver/wardrive_receiver"],
        cwd=REPO,
        check=True,
        capture_output=True,
    ).stdout
    with tempfile.TemporaryDirectory(prefix="released-") as scratch:
        # nosemgrep - from this repository's own history, and with a filter
        with tarfile.open(fileobj=io.BytesIO(source)) as released:
            released.extractall(scratch, filter="data")
        folder = Path(scratch) / "data"
        environment = {**os.environ, "PYTHONPATH": f"{scratch}/receiver"}
        subprocess.run(
            [sys.executable, __file__, "--write", str(folder)], env=environment, check=True
        )
        said = json.dumps(_read(folder), indent=1, ensure_ascii=False)
    target.write_text(said + "\n", encoding="utf-8")
    print(f"{target.relative_to(REPO)}: {len(said)} characters")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--write"]:
        asyncio.run(_write(Path(sys.argv[2])))
    else:
        main()
