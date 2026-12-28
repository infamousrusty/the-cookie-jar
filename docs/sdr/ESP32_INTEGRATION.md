# ESP32 boards as receivers

!!! info "Status: tested with boards that do not exist"
    The driver talks to stand-ins that were written after the published protocol. No real
    board has been connected to it yet. [`sdrctl probe`](#6-test-a-board-of-yours) is for that.

An ESP32 has a radio for Wi-Fi and Bluetooth. With the firmware
[ESP-SDR](https://github.com/ESPARGOS/esp-sdr) (GPL-3.0-or-later, by the makers of
ESPARGOS) it gives out what that radio hears. **It is no general receiver.** It hears round
the bands of its own chip, mostly 1.85 to 2.85 GHz, and only the ESP32-C5 hears 5 GHz too.

Two programs have to be told apart. They speak different languages, and a board has one of
them at a time.

| | Ordinary firmware | Streaming firmware |
| --- | --- | --- |
| Boards | All ten families: ESP32, C2, C3, C5, C6, C61, H2, S2, S3, S31 | ESP32-S31 only |
| Connection | A serial port, by a chip on the board or by the USB of the ESP32 itself | USB of its own kind at high speed, or Ethernet |
| Driver | `espsdr` | `soapy`, with the module SoapyESPSDR |
| What comes | Bursts, or spectra that the chip has worked out. The S3 also streams a narrow band | Samples without a break, 4 to 40 million in a second |
| State | Protocol version 6 | **Experimental**, as its authors say |

## 1. What a board can be used for

| Way of delivery | Boards | Good for | Not for |
| --- | --- | --- | --- |
| `burst`: up to 16,380 samples in one go | all | The spectrum over up to 80 MHz, scanning, the level of a signal | Anything that needs all of the time: sound, decoders, short signals between two bursts |
| `spectrum`: the chip works spectra out | all | The same with less traffic, and more of them in a second | Samples: there are none |
| `stream`: 15,625 to 250,000 samples in a second | ESP32-S3 with its own USB | A narrow band without a break | Anything wider than 250 kHz |
| `stream`: 4 to 40 million in a second | ESP32-S31 with the streaming firmware | A wide band without a break | Slow computers and slow networks |

The console says for each radio which ways it has, and what each of them leaves out. With
bursts and most spectra **nothing is heard between two of them**. A scan counts how much of
the time it has really listened, and shows it as the share heard. Nothing here says that a
band was watched when it was only visited.

The chips, their ranges and their rates are in
[Hardware support](HARDWARE_SUPPORT.md#3-esp32-boards-with-esp-sdr).

## 2. Set up a board with the ordinary firmware

1. Put ESP-SDR on it from the page of its authors,
   [espargos.net/espsdr/app/flash.html](https://espargos.net/espsdr/app/flash.html), or build
   it. This platform hands out no firmware, and changes none.
2. Find the name of the port that stays the same, and its group:
   `ls -l /dev/serial/by-id/` and `stat -Lc %g /dev/serial/by-id/usb-…`
3. Write both into `sdr/.env`:

    ```bash
    SDR_SERIAL_DEVICE=/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_…
    SDR_SERIAL_GROUP=20
    ```

4. Start the platform with one more file:

    ```bash
    docker compose -f sdr/compose.yaml -f sdr/compose.serial.yaml up --detach
    ```

   For a machine that has joined a platform elsewhere it is `compose.node.yaml` and
   `compose.serial.yaml`.
5. The board is under **Hardware**. An administrator takes it in like any other radio.

The agent gets this one port and no other. Docker looks for it when the container starts. If
the board was pulled out, start the agent again: `docker compose restart agent`.

Several boards need a service `agent` that has several ports: write them under `devices`, and
their names into `SDR_SERIAL` with semicolons between them.

**Opening a port starts many boards again.** That is how they are wired. The driver waits for
the board, and does not take the text of its start for an answer.

A port that is listed is opened when somebody uses the radio, and not before. Never list the
port of something that is no board with ESP-SDR.

## 3. Set up an ESP32-S31 with the streaming firmware

It is off until somebody lists it, because it is experimental on both ends.

**By USB**, the way that is meant for this platform. Run `sudo sdr/host/install.sh` again, so
that the board belongs to the group of the sticks, and write to `sdr/.env`:

```bash
SDR_USB_SOAPY=driver=espsdr,usb=1
```

With several boards, `usb_serial=…` in place of `usb=1` says which one. It needs high speed
(USB 2) all the way, and has up to 20 million samples in a second.

**By Ethernet**, for `agent-net`, or for an agent that runs without a container:

```bash
SDR_SOAPY=driver=espsdr,host=192.0.2.7
```

Read this first:

- **Anybody in its network can use it.** Its control page has no sign-in and no encryption, and
  whoever starts it last gets the samples. Give it a network of its own.
- It sends its samples by UDP to a port that is chosen anew each time. The network that Docker
  makes for `agent-net` does not let them in. There the service needs the network of the machine
  (`network_mode: host`), and that takes away what keeps it apart from the rest. The file of the
  platform does not do that. Use USB if you can.
- 40 million samples in a second are nearly 700 Mbit/s, and need a buffer of 32 MB in the kernel
  (`net.core.rmem_max`).

What gets lost on the way is counted by the numbers in its packets, and not estimated.

At 4 and 8 million samples in a second the chip simply leaves samples out, without a filter.
Signals from beside the band then appear inside it. The middle of the band has a peak that
does not come from outside.

## 4. What is behind the numbers

- **Gain** is a step in a table of the chip, and no number of decibels. Levels are in dBFS and
  compare signals with each other on one board with one setting. They are not calibrated.
- **Frequency.** Whole megahertz, or whole kilohertz on the S3. The platform chooses the nearest
  middle that keeps your signal in the band and shows where it really is.
- **Which frequencies.** The firmware takes 100 to 6000 MHz from everybody. The platform offers
  what its authors have tried with one board of each chip, and marks the rest as not verified.
- **The time** of a burst is that of its arrival less how long it takes to come. By a serial line
  that is some milliseconds off.
- **The H2, the S2 at 16 and 40 MS/s and the S31 at 4, 8 and 10 MS/s** fold signals from outside
  the band into it. Whether the C5 and the C61 do that at 4, 8 and 10 MS/s nobody has measured.
- **Far outside of its bands** a board takes any frequency from 100 to 6000 MHz, and that does not
  mean that it hears something there. The console says so, and a scan counts such a place as not
  heard.
- **A filter that is narrower than the sample rate** makes the edges of the spectrum quiet. They
  are no measure for the noise, so it is measured between them, and only that part is scanned.

## 5. What it does not do

- **It does not transmit.** The protocol has no such command, and the driver has a list of the
  words that it can send. The authors of the firmware write that the chip may still transmit for
  a moment when it calibrates itself, at the start and in the background. No software here can
  prevent that.
- **No Wi-Fi, no Bluetooth, no Zigbee.** It says that something is on the air and how strong it
  is, and reads nothing of it.
- **No network bridge.** The bridge of a third party that puts a board into a network says
  another sample rate than the board has. So it is not offered. Put the board to a small
  computer and let that join the platform (`compose.node.yaml`).
- **Not in The Cookie Jar app yet.** The app opens one stick, and no serial port for a radio.
- **No change of the firmware** from here.

## 6. Test a board of yours

```bash
docker compose -f sdr/compose.yaml -f sdr/compose.serial.yaml exec agent \
  sdrctl probe --driver espsdr --keep-plugged-in
```

It begins at 2440 MHz with 40 MS/s and bursts, or with the highest rate of a chip that has no
40 MS/s. `--delivery stream` tries the narrow stream of the S3, and `--delivery spectrum --size
1024` the spectra of the chip. The report says how
many samples came, how many were damaged or left out, and how long a change of frequency takes.
Its last line belongs into the table in
[Hardware support](HARDWARE_SUPPORT.md#4-runs-on-real-hardware).

## 7. How the driver works

`sdr/cookie_jar_sdr/drivers/espsdr/` is written after the description of the protocol, and holds
no code of ESP-SDR, which is under another licence. Why it is done this way is in
[ADR-0063](../architecture/decisions/0063-speak-to-esp32-boards-by-their-published-protocol.md).

| Part | What it does |
| --- | --- |
| `line.py` | The serial port: opens it alone, sets it raw, reads lines and frames of known length, with a limit for each |
| `words.py` | The words that it can send, and how the answers are read. Everything a board says is checked |
| `capture.py` | Bursts and frames into samples and spectra of the platform, with their scale, their order and their time |
| `radio.py` | The radio itself: settings, the endless series of bursts or frames, what was lost |

A board that says something wrong, stops, starts again or sends damaged frames is told apart
from one that is gone. Each of these has a test with the simulated board in
`sdr/tests/espboard.py`. The streaming S31 has one of its own (`s31board.py`), and there the
real SoapySDR and the real module are in between.
