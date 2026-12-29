"""Scans, and what those consist of that have not ended."""

from __future__ import annotations

import sqlite3
from typing import NamedTuple

from ..contracts import ContractError, ScanJob, decode, encode
from .times import as_us


class Unfinished(NamedTuple):
    """A scan that has not ended."""

    job: ScanJob
    #: What the scanner is told of it.
    work: str
    #: Who has started it.
    user_id: str | None


def add(connection: sqlite3.Connection, job: ScanJob, work: str, user_id: str) -> None:
    connection.execute(
        "INSERT INTO scans (job_id, device_id, record, work, user_id) VALUES (?, ?, ?, ?, ?)",
        (job.job_id, job.device_id, encode(job).decode(), work, user_id),
    )


def save(connection: sqlite3.Connection, job: ScanJob) -> None:
    """Store how a scan is. Of one that has ended nothing else is kept."""
    connection.execute(
        "UPDATE scans SET ended_us = :ended, record = :record, "
        "work = CASE WHEN :ended IS NULL THEN work END WHERE job_id = :job",
        {
            "job": job.job_id,
            "ended": None if job.ended_at is None else as_us(job.ended_at),
            "record": encode(job).decode(),
        },
    )


def save_work(connection: sqlite3.Connection, job_id: str, work: str) -> None:
    """Something is locked out since the scan has begun."""
    connection.execute(
        "UPDATE scans SET work = ? WHERE job_id = ? AND ended_us IS NULL", (work, job_id)
    )


def by_id(connection: sqlite3.Connection, job_id: str) -> ScanJob | None:
    row = connection.execute("SELECT record FROM scans WHERE job_id = ?", (job_id,)).fetchone()
    return None if row is None else decode(ScanJob, row["record"])


def page(
    connection: sqlite3.Connection, before: str | None, device_id: str | None, limit: int
) -> list[ScanJob]:
    """Scans before this one, the newest first."""
    found = connection.execute(
        "SELECT record FROM scans WHERE (:before IS NULL OR job_id < :before) "
        "AND (:device IS NULL OR device_id = :device) ORDER BY job_id DESC LIMIT :most",
        {"before": before, "device": device_id, "most": limit},
    )
    return [decode(ScanJob, row["record"]) for row in found]


def unfinished(connection: sqlite3.Connection) -> list[Unfinished]:
    """The scans that have not ended. One that this program cannot read
    is forgotten."""
    found = list[Unfinished]()
    for row in connection.execute("SELECT * FROM scans WHERE ended_us IS NULL").fetchall():
        try:
            job = decode(ScanJob, row["record"])
            found.append(Unfinished(job, row["work"], row["user_id"]))
        except ContractError:
            connection.execute("DELETE FROM scans WHERE job_id = ?", (row["job_id"],))
    return found


def forget(connection: sqlite3.Connection, before_us: int) -> int:
    """Remove those that ended before this time."""
    return connection.execute("DELETE FROM scans WHERE ended_us < ?", (before_us,)).rowcount
