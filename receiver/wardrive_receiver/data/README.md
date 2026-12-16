# Offline registry data

The receiver never performs vendor or Bluetooth assigned-number lookups over the
network. It reads the CSV files in this directory at start-up. The core can overlay
files from a second directory (`WardriveDatabase(registry_dir=...)`), but the receiver
service does not set one yet, so the packaged files are the only source today.

The packaged CSVs are **seed entries**, not a complete registry snapshot. They include
two globally administered prefixes (`64FA2B` and `A42249`, both allocated to Sagemcom
Broadband SAS) plus a small set of Bluetooth Company IDs and adopted service UUIDs, which
is what the tests need to be deterministic. No capture data is bundled: test fixtures use
these prefixes with made-up device halves, never an address observed in the field.

The full registries are published by the IEEE Registration Authority (MA-L `oui.csv`,
MA-M `mam.csv` and MA-S `oui36.csv`, served from the data host `standards-oui.ieee.org`)
and by the [Bluetooth SIG Assigned Numbers](https://www.bluetooth.com/specifications/assigned-numbers/)
public YAML files (`company_identifiers.yaml` and `service_uuids.yaml`).

This repository does not contain a tool that downloads them: the predecessor project's
updater script was not imported, and neither was its override directory under
`/config`. The core will only load a remote list that is pinned to its content (review
finding S8 in the [roadmap](../../../docs/ROADMAP.md)), but the receiver service has no
way to add one yet, so a fuller list has to be prepared by hand in the column layout of
the files here and committed like any other change. Whichever data is in effect, each
observation records a digest of it, so a change to these files between releases is
visible on the observations it labelled. Review provenance,
download date and licence or redistribution terms before bundling a registry extract in
a public release. Nothing fetches these lists at run time.

Unknown vendor, company and UUID entries remain unknown. Local or multicast MAC
addresses are not assigned an OUI vendor, because those addresses do not support
reliable globally administered OUI attribution.
