"""Headless CLI to record the first-run terms acceptance for the bridge/add-on.

The Home Assistant custom integration captures acceptance interactively in its
config flow. For the standalone bridge / add-on (headless), an operator records
acceptance here. It writes **both** required records:

  * the permanent, immutable per-device record in the acceptance ledger
    (``legal.acceptance_log``, a tamper-evident hash chain); and
  * a line in the audit log (``attacks.audit_log``), for cross-reference.

Usage (run inside the add-on/bridge environment, which has the config loaded):

    python -m biscuit_bridge.accept_terms --show            # print the terms
    python -m biscuit_bridge.accept_terms --accept \\
        --by "Jane Smith (authorised operator)"             # record acceptance
    python -m biscuit_bridge.accept_terms --status          # show current state

By default the region, node id and ledger path come from the loaded config
(``--config`` / env), matching what the runner enforces.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import legal
from .acceptance import AcceptanceLedger
from .config import load as load_config
from .legal import AcceptanceRecord


def _terms_path(variant: legal.TermsVariant) -> Path:
    # Repo layout: bridge/biscuit_bridge/accept_terms.py -> repo root is parents[2].
    # In a packaged add-on the terms are shipped alongside; allow an override via
    # BISCUIT_TERMS_DIR for that case.
    import os

    override = os.environ.get("BISCUIT_TERMS_DIR")
    if override:
        return Path(override) / variant.region / f"v{variant.version}.md"
    return Path(__file__).resolve().parents[2] / variant.relpath


def _load_terms_text(variant: legal.TermsVariant) -> str:
    return _terms_path(variant).read_text(encoding="utf-8")


def _audit_line(cfg, record_entry: dict) -> None:
    """Mirror the acceptance into the audit log for cross-reference."""
    import json

    line = json.dumps(
        {
            "ts": record_entry["accepted_at"],
            "node": cfg.node.node_id,
            "event": "terms_accepted",
            "region": record_entry["region"],
            "terms_version": record_entry["terms_version"],
            "terms_sha256": record_entry["terms_sha256"],
            "accepted_by": record_entry["accepted_by"],
            "record_hash": record_entry["record_hash"],
        }
    )
    try:
        path = Path(cfg.attacks.audit_log)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        print(f"warning: could not write audit log: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Record first-run terms acceptance.")
    ap.add_argument("--config", help="path to the bridge TOML config")
    ap.add_argument("--show", action="store_true", help="print the applicable terms and exit")
    ap.add_argument("--status", action="store_true", help="print acceptance status and exit")
    ap.add_argument("--accept", action="store_true", help="record acceptance")
    ap.add_argument("--by", default="", help="who is accepting (name/role)")
    ap.add_argument("--region", help="override region (code/country/locale)")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    region = legal.normalise_region(args.region) if args.region else cfg.legal.region
    variant = legal.variant_for(region)
    ledger = AcceptanceLedger(cfg.legal.acceptance_log)
    device_id = cfg.node.node_id

    if args.show:
        print(_load_terms_text(variant))
        return 0

    if args.status:
        accepted = ledger.is_accepted(device_id, region)
        print(f"node:    {device_id}")
        print(f"region:  {region} ({legal.REGIONS.get(region, '?')})")
        print(f"terms:   v{variant.version} ({variant.relpath})")
        print(f"ledger:  {cfg.legal.acceptance_log} (intact={ledger.verify()})")
        print(f"status:  {'ACCEPTED' if accepted else 'NOT ACCEPTED'}")
        return 0 if accepted else 2

    if not args.accept:
        ap.error("nothing to do: pass --show, --status, or --accept")

    if not args.by.strip():
        ap.error('--accept requires --by "<name/role of the person accepting>"')

    # Bind the acceptance to the exact text the operator can read.
    text = _load_terms_text(variant)
    actual_hash = legal.text_sha256(text)
    if actual_hash != variant.sha256:
        print(
            f"error: terms file {variant.relpath} does not match its anchored "
            f"hash in legal.py; refusing to record acceptance against unverified "
            f"text.\n  anchor: {variant.sha256}\n  file:   {actual_hash}",
            file=sys.stderr,
        )
        return 1

    print(text)
    print("-" * 72)
    reply = input(
        f"Type ACCEPT to record acceptance of the above terms "
        f"(v{variant.version}, {region}) for node '{device_id}': "
    ).strip()
    if reply != "ACCEPT":
        print("not recorded.")
        return 1

    record = AcceptanceRecord(
        device_id=device_id,
        region=region,
        terms_version=variant.version,
        terms_sha256=variant.sha256,
        accepted_by=args.by.strip(),
        accepted_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
        source="bridge_cli",
    )
    entry = ledger.record(record)
    _audit_line(cfg, entry)
    print(f"recorded. record_hash={entry['record_hash']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
