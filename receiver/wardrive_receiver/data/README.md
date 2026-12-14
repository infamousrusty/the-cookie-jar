# Offline registry data

The integration never performs vendor or Bluetooth assigned-number lookups over the
network. It reads the CSV files in this directory at startup and optionally overlays
files from `/config/biscuit_wardrive_receiver/registry/`.

The packaged CSVs are **seed entries**, not a complete registry snapshot. They include
two globally administered prefixes (`64FA2B` and `A42249`, both allocated to Sagemcom
Broadband SAS) plus a small set of Bluetooth Company IDs and adopted service UUIDs, which
is what the tests need to be deterministic. No capture data is bundled: test fixtures use
these prefixes with made-up device halves, never an address observed in the field.

To refresh full datasets in a controlled environment, run:

```bash
python -m pip install PyYAML
python custom_components/biscuit_wardrive_receiver/scripts/update_registries.py
```

The updater uses the official [IEEE Registration Authority](https://standards-oui.ieee.org/)
MA-L (`oui.csv`), MA-M (`mam.csv`) and MA-S (`oui36.csv`) CSV endpoints and the
[Bluetooth SIG Assigned Numbers](https://www.bluetooth.com/specifications/assigned-numbers/)
public YAML files (`company_identifiers.yaml` and `service_uuids.yaml`). Review provenance,
download timestamps and license/redistribution terms before bundling those datasets in
public releases. The updater is a maintenance-time tool; do not run it automatically
inside Home Assistant. It writes temporary files and atomically replaces successful
CSV outputs.

For Home Assistant runtime overrides, copy `ieee_oui.csv`, `bluetooth_company_ids.csv`,
`bluetooth_service_uuids.csv` and optionally `classification_rules.json` into:

`/config/biscuit_wardrive_receiver/registry/`

Restart the integration to load the updated offline registry. Unknown vendor/company/
UUID entries remain unknown; local or multicast MAC addresses are not assigned an OUI
vendor because those addresses do not support reliable globally administered OUI
attribution.
