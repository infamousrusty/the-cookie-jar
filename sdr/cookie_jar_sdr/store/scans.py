"""Scans, and what those consist of that have not ended."""

from __future__ import annotations

import sqlite3

from ..contracts import ContractError, ScanJob, decode, encode
from .times import as_us


def add(connection: sqlite3.Connection, job: ScanJob, work: str) -> None:
    connection.execute(
        "INSERT INTO scans VALUES (?, ?, NULL, ?, ?)",
        (job.job_id, job.device_id, encode(job).decode(), work),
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


def unfinished(connection: sqlite3.Connection) -> list[tuple[ScanJob, str]]:
    """The scans that have not ended, each with its work. One that this program cannot read
    is forgotten."""
    found = list[tuple[ScanJob, str]]()
    for row in connection.execute("SELECT * FROM scans WHERE ended_us IS NULL").fetchall():
        try:
            found.append((decode(ScanJob, row["record"]), row["work"]))
        except ContractError:
            connection.execute("DELETE FROM scans WHERE job_id = ?", (row["job_id"],))
    return found


def forget(connection: sqlite3.Connection, before_us: int) -> int:
    """Remove those that ended before this time."""
    return connection.execute("DELETE FROM scans WHERE ended_us < ?", (before_us,)).rowcount
