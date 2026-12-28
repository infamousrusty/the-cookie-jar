# Development roadmap

Each pull request can be tested alone and ends with an update of this page. Until PR12 the
titles begin with a type that the app's release notes leave out, such as `docs(sdr):` or
`chore(sdr):`. From then on the platform has the version of the repository's releases, and is in
their notes.

## 1. State

| | |
| --- | --- |
| **Completed** | Record and frame formats, generated schemas, facts about the RTL-SDR stick and the ten ESP32 chips. Accounts, roles, tokens, settings, audit log, database with migrations, backup and restore, the interface for them, `sdrctl`. Machines that join, finding, reserving, opening and tuning radios, coming back after a break, a simulated radio. Images that are built from a checkout, and a Compose file. Spectrum, noise floor, strongest signals and the state of all radios as a stream, with a view for each page; the filter that cuts a channel out of the band. The console: an overview of the receivers, spectrum and waterfall with tuning and the settings of the radio, and the administration of radios and machines. Bookmarks, band plans and scan profiles, in the console and as files, with a band plan for the United Kingdom. The scanner, with its three modes, and a history of signals. Sound in six modes, in the browser, also of what a scan stays with; the notice and the rule about what may be heard. ESP32 boards of all ten families at a serial port, by bursts, spectra and the narrow stream of the S3, in the console, the scanner and `sdrctl probe`. Recordings of sound and samples, by hand and by a scan, with their limits; numbers for Prometheus; facts for a broker for MQTT. HTTPS for other machines, with a certificate that a script makes or one of yours; checks whether each service answers; a backup that is put back on another machine; signed images for x86-64 and ARM64, whose workflow has not published any yet. Decoders for weather sensors, aircraft, ships and amateur beacons, with a list of what each may tell, a detector for LoRa transmissions, and a page for them. The same inside The Cookie Jar app for one stick, off by default, with Home Assistant's sign-in |
| **Partly completed** | Drivers for RTL-SDR sticks by USB, SoapySDR, SoapyRemote and rtl_tcp: tested with the real libraries on sticks that do not exist, and with no real one. Publishing: its parts were tried with a registry of our own, and the signing only runs on GitHub. ESP32 boards: tested with boards that do not exist, written after the published protocol. The streaming ESP32-S31 is experimental, off by default, and tested through the real SoapySDR module. The Cookie Jar app has no serial port for a board yet. Decoders: the real programs understand made signals, and have heard no real one. Signal processing: its load on ARM64 is not measured, levels are not calibrated, and nothing has heard a real signal yet. Scanner and sound: their figures come from made signals. In the app: tested in its image and under its AppArmor profile with a stand-in for the stick, on x86-64. Radios on other machines can join it: tested between containers, and with no real radio or second machine. Sound: nothing can be heard until an administrator has chosen a band plan. If the frequency of a radio is corrected, channels at the edge of a band can stay silent, because an administrator cannot store that correction with the radio yet |
| **Outstanding** | Aircraft text messages (ACARS), which wait for the legal review. The first published images. Every run on real hardware |

## 2. Pull requests

| | Content | State |
| --- | --- | --- |
| PR01 | Architecture, schemas and capability model | done |
| PR02, first part | Accounts, database and interface | done |
| PR02, second part | Discovery, nodes and leases | done |
| PR03 | Driver registry; RTL-SDR, SoapySDR, SoapyRemote, rtl_tcp; images and Compose file | done, but for every run on a real stick |
| PR04 | Samples and signal processing | done, but for the figure for ARM64, which CI has to measure |
| PR05 | Spectrum and waterfall console | done |
| PR06 | Scan profiles, bookmarks and band plans | done |
| PR07 | Scanner | done |
| PR08 | Demodulation and audio | done |
| PR13 | The radio inside The Cookie Jar app. It comes before PR09, so that what is decoded has its place from the start | done |
| PR09 | Decoder framework, four decoders of other projects, a detector for LoRa | done |
| PR10 | ESP32 boards with ESP-SDR, and the streaming ESP32-S31 through SoapyESPSDR | done, but for every run on a real board |
| PR11 | Recording, history and monitoring | done |
| PR12 | Images, HTTPS, backup and whole-system tests | this one |

No image is published before the owner of the repository switches it on
([how](../security/image-publishing.md#images-of-the-radio-platform)), and no port is open beyond
the machine itself before `certificate.sh` was run.

## 3. When it is complete

Hardware abstraction, several radios at once, scanning, waterfall and ESP32 reception
have each been tested on their own, with at least one NESDR and one ESP32 board on
real hardware. Until then the platform is not complete, whatever the table says.
