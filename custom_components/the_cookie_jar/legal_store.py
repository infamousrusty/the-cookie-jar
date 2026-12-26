"""First-run legal interlock for the HA integration: terms text + ledger.

The acceptance *semantics* (region registry, hashing, tamper-evident chain,
``is_accepted``) live in the shared, unit-tested core (``core/legal.py``), so
this integration enforces exactly what the bridge does. This module is the thin
Home-Assistant-side glue: loading the applicable terms text for display, and a
file-backed, append-only, hash-chained ledger under the HA config directory.

The ledger is written append-only and each entry links to the previous entry's
hash, so truncation/editing/reordering is detectable. It is read fail-closed: a
broken ledger, or one that cannot be read at all, is treated as "not accepted",
and nothing is ever appended to it (``LedgerError``).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

from .const import ACCEPTANCE_LOG_FILENAME, AUDIT_LOG_FILENAME
from .core import legal
from .core.legal import AcceptanceRecord

_LOGGER = logging.getLogger(__name__)


class LedgerError(RuntimeError):
    """The ledger is not an intact, readable chain, or could not be written."""


def append_audit_line(config_dir: str, entry: dict) -> None:
    """Mirror an acceptance into the audit log (the 'record it in the log' half).

    The acceptance ledger is the permanent, immutable record; this cross-
    references it in the same audit log that offensive commands are written to,
    so a single log tells the whole story.
    """
    line = json.dumps(
        {
            "ts": entry["accepted_at"],
            "address": entry["device_id"],
            "event": "terms_accepted",
            "region": entry["region"],
            "terms_version": entry["terms_version"],
            "terms_sha256": entry["terms_sha256"],
            "accepted_by": entry["accepted_by"],
            "record_hash": entry["record_hash"],
        }
    )
    try:
        with open(Path(config_dir) / AUDIT_LOG_FILENAME, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        _LOGGER.error("audit write failed: %s", exc)
    _LOGGER.warning("AUDIT %s", line)


# Terms text is vendored alongside this integration so it is self-contained.
_TERMS_DIR = Path(__file__).resolve().parent / "legal" / "terms"


def load_terms_text(region: str) -> str:
    """Return the applicable terms text for a region (fallback if missing)."""
    variant = legal.variant_for(region)
    path = _TERMS_DIR / variant.region / f"v{variant.version}.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return f"(terms file missing: {path})"


def terms_text_matches_anchor(region: str) -> bool:
    """True if the vendored terms text matches its anchored hash in core.legal."""
    variant = legal.variant_for(region)
    return legal.text_sha256(load_terms_text(region)) == variant.sha256


class AcceptanceLedger:
    """Append-only, tamper-evident ledger stored under the HA config dir."""

    def __init__(self, config_dir: str) -> None:
        self.path = Path(config_dir) / ACCEPTANCE_LOG_FILENAME

    def entries(self) -> list[dict]:
        """Every entry, oldest first; [] if there is no ledger yet.

        Raises OSError if the file cannot be read and ValueError if a line is
        not a JSON object (that covers invalid JSON and bytes that are not
        UTF-8, which are both subclasses of ValueError).
        """
        if not self.path.is_file():
            return []
        out: list[dict] = []
        with open(self.path, encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                entry = json.loads(line)
                if not isinstance(entry, dict):
                    raise ValueError(f"line {lineno} is not a JSON object")
                out.append(entry)
        return out

    def verify(self) -> bool:
        try:
            return legal.verify_chain(self.entries())
        except (OSError, ValueError):
            return False

    def is_accepted(self, device_id: str, region: str, *, version: int | None = None) -> bool:
        try:
            entries = self.entries()
        except (OSError, ValueError) as exc:
            # The class only: it tells damage from a permission problem, and
            # no byte of the file reaches the log.
            _LOGGER.error(
                "acceptance ledger %s unreadable (%s); treating as not accepted",
                self.path,
                type(exc).__name__,
            )
            return False
        if not legal.verify_chain(entries):
            _LOGGER.error(
                "acceptance ledger %s failed integrity check; treating as not accepted", self.path
            )
            return False
        return legal.is_accepted(entries, device_id, region, version=version)

    def record(
        self,
        *,
        device_id: str,
        region: str,
        accepted_by: str,
        source: str = "ha_integration",
    ) -> dict:
        """Append an acceptance for the current terms version of ``region``.

        Returns the written ledger entry. Raises LedgerError if the existing
        ledger is broken or unreadable (a corrupt chain is never silently
        extended) or if the entry could not be written.
        """
        variant = legal.variant_for(region)
        try:
            entries = self.entries()
        except (OSError, ValueError) as exc:
            raise LedgerError(f"ledger {self.path} cannot be read ({type(exc).__name__})") from exc
        if entries and not legal.verify_chain(entries):
            raise LedgerError(f"ledger {self.path} failed integrity check")
        record = AcceptanceRecord(
            device_id=device_id,
            region=region,
            terms_version=variant.version,
            terms_sha256=variant.sha256,
            accepted_by=accepted_by,
            accepted_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
            source=source,
        )
        entry = legal.chain_entry(record, legal.last_hash(entries))
        line = json.dumps(entry, sort_keys=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            raise LedgerError(
                f"ledger {self.path} cannot be written ({type(exc).__name__})"
            ) from exc
        _LOGGER.warning("ACCEPTANCE %s", line)
        return entry
