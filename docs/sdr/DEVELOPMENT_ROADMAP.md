# Development roadmap

Each pull request can be tested alone and ends with an update of this page. Until the
platform has a version of its own (PR12), the titles begin with a type that the app's
release notes leave out, such as `docs(sdr):` or `chore(sdr):`, because each also
changes files that the two share.

## 1. State

| | |
| --- | --- |
| **Completed** | Record and frame formats, generated schemas, facts about the RTL-SDR stick and the ten ESP32 chips, decision records, tests |
| **Partly completed** | Nothing |
| **Outstanding** | Every program: drivers, signal processing, console, scanner, audio, decoders, recording, images. Every run on real hardware |

## 2. Pull requests

| | Content | State |
| --- | --- | --- |
| PR01 | Architecture, schemas and capability model | this one |
| PR02 | Accounts, database and interface; then discovery, nodes and leases, in two parts | outstanding |
| PR03 | Driver registry; RTL-SDR, SoapySDR, SoapyRemote, rtl_tcp | outstanding |
| PR04 | Samples and signal processing | outstanding |
| PR05 | Spectrum and waterfall console | outstanding |
| PR06 | Scan profiles, bookmarks and band plans | outstanding |
| PR07 | Scanner | outstanding |
| PR08 | Demodulation and audio | outstanding |
| PR13 | The radio inside The Cookie Jar app, off by default, with one USB stick and radios on other machines | outstanding |
| PR09 | Decoder framework | outstanding |
| PR10 | ESP32 boards | outstanding |
| PR11 | Recording, history and monitoring | outstanding |
| PR12 | Images, HTTPS, backup and whole-system tests | outstanding |

No image is published, and no port is open beyond the machine itself, before PR12.

## 3. When it is complete

Hardware abstraction, several radios at once, scanning, waterfall and ESP32 reception
have each been tested on their own, with at least one NESDR and one ESP32 board on
real hardware. Until then the platform is not complete, whatever the table says.
