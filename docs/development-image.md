# Development image: radio tests between two boards

The development image turns an ESP32-C6 or ESP32-S3 into a test board. One board
sends harmless numbered Bluetooth messages, another listens, and the comparison
says how many arrived. It answers questions such as "does this board hear at
all?", "how much is lost at this distance?" and "do answers come back?".

It is for boards that are used for testing. It is not an everyday node, and it
replaces whatever is on the board.

!!! note "State"
    Bluetooth messages only, started from Home Assistant. Wi-Fi frames, 802.15.4,
    long-range Bluetooth and a page in the app are planned
    ([ADR-0080](architecture/decisions/0080-test-radios-with-a-development-image-of-our-own.md)).
    There are no ready-made files in the releases yet: build the image as below.

## What it sends, and what it cannot do

A board sends one fixed kind of message and nothing else. Nobody can give it
another content, and there is no attack command in it.

| Limit | Value |
| --- | --- |
| Transmit power | 0 dBm (1 mW), set before anything is sent. A board that does not take it does not send, and one that then does not confirm it stops at once |
| One broadcast | 60 seconds at most |
| Between two broadcasts | 5 seconds of silence at least |
| In any hour | 30 minutes on air at most |
| One listening test | 120 seconds at most |
| Kind of advertisement | Not connectable, not scannable: nothing can connect to it |

The board keeps these limits itself, whatever asks for a test. They are kept in
memory, so a restart begins a new hour. A timer apart from the main program ends
a broadcast when that program hangs. A broadcast also ends with the board's
**BOOT** button, with **Stop test** in Home Assistant, and 5 seconds after the
board loses its Wi-Fi or its last connection to Home Assistant closes. When Home
Assistant vanishes without closing the connection, as in a power cut, the board
notices too late, and the 60 seconds end the broadcast.

A board sends nothing until Home Assistant has given it an encryption key.
It has no hotspot and no web page, and it takes no updates over Wi-Fi.
Its address and its messages can be received by anybody nearby, like those of
any Bluetooth device.

## Put it on a board

You need [ESPHome](https://esphome.io) 2026.12 or newer, Home Assistant 2025.12
or newer, and a board with 4 MB of flash or more.

1. Build and flash over USB, on the port of the chip itself (often marked *USB*,
   not *UART*):

   ```bash
   cd esphome
   esphome run development-image-esp32c6.yaml   # or development-image-esp32s3.yaml
   ```

2. Open <https://web.esphome.io> in Chrome or Edge, connect to the board and
   choose **Configure Wi-Fi**.
3. In Home Assistant, under **Settings → Devices & services**, add the
   discovered **Cookie Jar test** board. Do this within 15 minutes of plugging
   the board in: after that it takes no key until it is unplugged and plugged in
   again. Until it has a key, anybody on the same network could add it first.

The colour LED and the BOOT button are those of Espressif's DevKitC-1 boards (on
version 1.1 of the S3 board the LED is on GPIO38). On another board, change `led_pin` and `button_pin` in the file.

## Run a test

Copy [`esphome/home-assistant/radio-test-script.yaml`](https://github.com/infamousrusty/the-cookie-jar/blob/main/esphome/home-assistant/radio-test-script.yaml)
into a new script in Home Assistant (**Settings → Automations & scenes →
Scripts**, then **Edit in YAML**), and run it. It asks for the sender, the
listener, the duration and the share that has to arrive.

| Result | Meaning |
| --- | --- |
| pass | At least the needed share of the messages arrived, and of the answers if you asked for them |
| fail | The listener was listening, and too few arrived |
| inconclusive | The listener was stopped early, or was not listening for more than a tenth of the sending time, so a loss says nothing |
| error | A board refused or did not answer, or the sender did not finish |

Each message is repeated about every 100 ms while its number is current, so a
single lost packet does not lose the number. Some loss is normal: the boards
share one radio between Wi-Fi and Bluetooth.

## The board's actions

Home Assistant offers them as `esphome.cookie_jar_test_<end of the address>_<name>`.

| Action | Fields | Answer |
| --- | --- | --- |
| `broadcast` | `run_id`, `seconds` (1 to 60), `interval_ms` (200 to 5000), `hear_echoes` | `accepted`, `refusal` |
| `listen` | `run_id`, `seconds` (1 to 120) | `accepted`, `refusal` |
| `echo` | `run_id`, `seconds` (1 to 120). Answers each number once, for a second | `accepted`, `refusal` |
| `report` | none | the counts of the current or the last test |
| `stop` | none | none |

`run_id` is 16 hexadecimal digits in lower case, the same for both boards, and
new for every test: a board refuses one it has seen among the last 32.

Refusals: `not_paired`, `no_link`, `busy`, `bad_run_id`, `run_id_used`,
`bad_seconds`, `bad_interval`, `pause` (wait 5 seconds), `hour_used_up`, `radio`.

## The message

Manufacturer data with the company identifier `0xFFFF`, which the Bluetooth SIG
reserves for internal tests, followed by 16 bytes:

| Bytes | Content |
| --- | --- |
| 0 to 3 | `TEST` in ASCII |
| 4 | Version, 1 |
| 5 | Kind: 1 a broadcast, 2 an answer |
| 6 to 13 | The run |
| 14 to 15 | The number from 1, high byte first |

A listener counts a message only if all of it is right and the run is its own.

## How it is built and tested

- The rules are in `esphome/components/radio_test/engine.cpp`. It does not know
  ESPHome or a chip, and `tests/firmware/radio_test/test_engine.cpp` runs it on a
  simulated radio, the limits also under random use.
- `radio_test.cpp` joins it to ESPHome, the Bluetooth stack and the API.
- `tests/ha_integration/test_radio_test_script.py` runs the script in a real Home
  Assistant core with two stand-in boards.
- The radio itself can only be tried on boards.

Our code is under Apache-2.0. A finished image contains ESPHome, so the image as a
whole is under the GNU GPL version 3: whoever passes one on has to offer its source.
