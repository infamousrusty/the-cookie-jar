#!/usr/bin/env python3
"""Compute / verify the SHA-256 anchors for the terms-of-use files.

Each published terms file (legal/terms/<region>/v<N>.md) is anchored by a hash
in bridge/biscuit_bridge/legal.py so that an acceptance is provably tied to the
exact text shown. Run this after editing terms:

    python scripts/terms_hash.py            # print the current file hashes
    python scripts/terms_hash.py --check    # fail if files != legal.py anchors

Pure stdlib; run with -I for isolation when handling untrusted trees.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "bridge"))

from biscuit_bridge import legal  # noqa: E402


def file_hash(relpath: str) -> str:
    text = (REPO / relpath).read_text(encoding="utf-8")
    return legal.text_sha256(text)


def main(argv: list[str]) -> int:
    check = "--check" in argv[1:]
    ok = True
    for region, variant in legal.TERMS.items():
        actual = file_hash(variant.relpath)
        matches = actual == variant.sha256
        if check:
            status = "OK" if matches else "MISMATCH"
            print(f"[{status}] {region} v{variant.version} {variant.relpath}")
            if not matches:
                print(f"    legal.py: {variant.sha256}")
                print(f"    file:     {actual}")
                ok = False
        else:
            print(f"{region:14} v{variant.version}  {actual}  {variant.relpath}")
    if check and not ok:
        print(
            "\nAnchors are stale. Update TERMS in bridge/biscuit_bridge/legal.py "
            "and re-run scripts/sync_core.sh.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
