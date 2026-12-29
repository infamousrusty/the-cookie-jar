#!/usr/bin/env bash
# Single source of truth for the shared core (audit, board_links, catalogue, commands,
# handshake, heard, identity, legal, onboarding, parser, pauses, scans, scan_state, sighting,
# stops, stream) is bridge/biscuit_bridge/. Pure logic, but for the one file audit.py writes. The HA
# custom integration must be self-contained, so it vendors byte-identical copies
# under custom_components/the_cookie_jar/core/. Run this after changing any core
# module; a test (bridge/tests/test_core_sync.py) fails if the copies drift.
set -euo pipefail
cd "$(dirname "$0")/.."
for f in audit.py board_links.py parser.py catalogue.py commands.py handshake.py health.py heard.py identity.py legal.py onboarding.py pauses.py scans.py scan_state.py sighting.py stops.py stream.py; do
  cp "bridge/biscuit_bridge/$f" "custom_components/the_cookie_jar/core/$f"
done
echo "core synced to custom_components/the_cookie_jar/core/"

# The first-run terms text is the single source of truth under legal/terms/.
# The HA integration must be self-contained, so it vendors byte-identical copies
# (it displays them in its config flow). test_core_sync.py guards against drift.
VENDOR_TERMS="custom_components/the_cookie_jar/legal/terms"
rm -rf "$VENDOR_TERMS"
mkdir -p "$VENDOR_TERMS"
cp -R legal/terms/. "$VENDOR_TERMS/"
echo "terms synced to $VENDOR_TERMS/"
