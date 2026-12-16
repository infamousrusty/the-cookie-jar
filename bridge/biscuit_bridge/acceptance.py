"""File-backed, append-only, tamper-evident ledger of terms acceptances.

This is the bridge's I/O wrapper around the pure-logic acceptance format in
``legal.py``. The ledger is a JSON-lines file; each line is a hash-chained
entry (see ``legal.chain_entry``), so truncation, reordering, or editing a past
line is detectable with ``legal.verify_chain``.

"Permanent / immutable" here means **append-only and tamper-evident**: once a
record is written and the next one links to its hash, altering it breaks the
chain. True write-once-read-many (WORM) storage — e.g. shipping the ledger to an
append-only log service or read-only medium — is a deployment concern and is
recommended for high-assurance use; it is called out in the docs.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from . import legal
from .legal import AcceptanceRecord

log = logging.getLogger("biscuit_bridge.acceptance")


class AcceptanceError(RuntimeError):
    """Raised when the ledger is unreadable or its integrity check fails."""


class AcceptanceLedger:
    """Append-only ledger of first-run terms acceptances at ``path``."""

    def __init__(self, path: str) -> None:
        self.path = Path(path)

    # -- reading ---------------------------------------------------------

    def entries(self) -> list[dict]:
        """Return all ledger entries (oldest first); [] if the file is absent."""
        if not self.path.is_file():
            return []
        out: list[dict] = []
        lineno = 0
        try:
            with open(self.path, encoding="utf-8") as fh:
                for lineno, line in enumerate(fh, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise AcceptanceError(
                            f"ledger {self.path} line {lineno} is not valid JSON"
                        ) from exc
                    if not isinstance(entry, dict):
                        raise AcceptanceError(
                            f"ledger {self.path} line {lineno} is not a JSON object"
                        )
                    out.append(entry)
        except UnicodeDecodeError as exc:
            raise AcceptanceError(
                f"ledger {self.path} is not UTF-8 text after line {lineno}"
            ) from exc
        return out

    def verify(self) -> bool:
        """True if the on-disk ledger is an intact hash chain.

        A ledger that cannot be read at all is not intact.
        """
        try:
            return legal.verify_chain(self.entries())
        except (AcceptanceError, OSError) as exc:
            log.error("acceptance ledger %s cannot be read: %s", self.path, exc)
            return False

    def is_accepted(self, device_id: str, region: str, *, version: int | None = None) -> bool:
        """Whether a valid, current acceptance exists for device+region.

        The chain is verified first: a broken ledger is treated as *not*
        accepted (fail closed), and the breach is logged. So is one that cannot
        be read: this is asked on every attack command and for every status
        report, and neither may fail because a file on disk is damaged.
        """
        try:
            entries = self.entries()
        except (AcceptanceError, OSError) as exc:
            log.error(
                "acceptance ledger %s cannot be read (%s); treating as not accepted",
                self.path,
                exc,
            )
            return False
        if not legal.verify_chain(entries):
            log.error(
                "acceptance ledger %s failed integrity check; treating as not accepted", self.path
            )
            return False
        return legal.is_accepted(entries, device_id, region, version=version)

    # -- writing ---------------------------------------------------------

    def record(self, acceptance: AcceptanceRecord) -> dict:
        """Append an acceptance, linking it to the current chain head.

        Returns the written entry. Fails closed if the existing ledger is
        already broken, so a corrupt ledger is never silently extended.
        """
        entries = self.entries()
        if entries and not legal.verify_chain(entries):
            raise AcceptanceError(f"refusing to append: ledger {self.path} failed integrity check")
        entry = legal.chain_entry(acceptance, legal.last_hash(entries))
        line = json.dumps(entry, sort_keys=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Append-only open; flush+fsync so the record is durable before we act.
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        log.warning("ACCEPTANCE %s", line)
        return entry
