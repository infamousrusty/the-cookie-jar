# Firmware analysis (grounding for the HAOS build)

These are the **static analysis reports** that the HAOS-controlled fleet design
is built on. They are included here (text only) so the repo is self-contained.

- `c5_firmware_analysis.md` — ESP32-C5 ("scanner") static analysis (v1.7.0).
- `biscuit_bluetooth_haos_report.md` — WROOM BLE paths + Home Assistant receiver
  assessment (the three integration routes).
- `SHA256SUMS` — hashes of the analysed artefacts.

The raw vendor images (`*.bin`, `*.merged.bin`, `*.strings`) are **not committed**
— they are multi-megabyte binaries and are treated as untrusted data (never
executed or flashed). They live in the project's shared files, not in git.

Convention used in the reports: *Verified* = read directly from the binary;
*Inferred* = reasoned from strings/adjacency and labelled as such. The build
docs in `../../docs/` carry the same split.
