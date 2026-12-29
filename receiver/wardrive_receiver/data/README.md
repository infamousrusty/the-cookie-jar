# Lists of makers

The receiver never asks anybody who made a device, because that would tell somebody else what
was heard. It reads the files here when it starts.

| File | What | From | Terms |
| --- | --- | --- | --- |
| `ieee_oui.csv` | Address prefixes of 24, 28 and 36 bits and their holders | The IEEE Registration Authority's public listing, as Debian's package `ieee-data` 20260625 passes it on | Public domain, as that package's copyright file says |
| `bluetooth_company_ids.csv` | Company numbers in Bluetooth advertising | The Bluetooth SIG's assigned numbers, as the package `bluetooth-numbers` 1.1.2 has them | That package is under the MIT licence |
| `bluetooth_service_uuids.csv` | Names of Bluetooth services | The same package | The same |

[`scripts/update_registries.py`](../../../scripts/update_registries.py) makes them from two
downloads that are pinned to these SHA-256 digests:

- `f466a4faf4eacba71340196d1ee7063c37b8ea574d5b9b75d247b8b4b1af8a35` (`ieee-data`)
- `4fbd09be00587817eef7abe0c50c71b8842b2a9c7cb438983c156286a7b774bd` (`bluetooth-numbers`)

For newer lists, change addresses and digests in the script, run it, and change this page.

- A prefix says who the **block of addresses** belongs to. That is often the maker of the radio
  and not the brand on the device, and an address can be made up by whoever sends it. A maker is
  a hint and never proof of what a device is.
- The longest prefix that fits counts. Blocks that the IEEE only shares out to others have no
  name here.
- An address that is local, random or for a group has no maker.
- Each observation records a digest of the lists that labelled it, so it shows which lists were in
  effect. What is stored already keeps its labels.
- An administrator can add lists in the app, which count before these
  ([lookup lists](../../../docs/unified-ui.md#export-lookup-lists-and-settings)).
