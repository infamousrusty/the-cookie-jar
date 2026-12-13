#!/usr/bin/env bash
# Single source of truth for the pure-logic core (parser, catalogue, commands,
# identity) is bridge/biscuit_bridge/. The HA custom integration must be
# self-contained, so it vendors byte-identical copies under
# custom_components/biscuit_recon/core/. Run this after changing any core module;
# a test (tests/test_core_sync.py) fails if the copies drift.
set -euo pipefail
cd "$(dirname "$0")/.."
for f in parser.py catalogue.py commands.py identity.py; do
  cp "bridge/biscuit_bridge/$f" "custom_components/biscuit_recon/core/$f"
done
echo "core synced to custom_components/biscuit_recon/core/"
