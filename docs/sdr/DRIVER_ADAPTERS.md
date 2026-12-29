# Drivers

!!! info "Status: tested with sticks that do not exist"
    The drivers run with the real libraries, on top of a stand-in for the USB stick.
    No real stick has been opened yet. That is what
    [`sdrctl probe`](#5-test-a-radio-of-yours) is for.

A driver makes one kind of radio look like every other. The rest of the platform
does not know which one is behind it.

## 1. The drivers

| Name | Radios | Library | Which agent |
| --- | --- | --- | --- |
| `rtlsdr` | Sticks with an RTL2832U, such as the NESDR SMArt v4 | librtlsdr | `agent` |
| `soapy` | The same sticks, SoapyRemote servers, and the ESP32-S31 with the streaming firmware | SoapySDR with its modules for these | `agent`, `agent-net` |
| `espsdr` | ESP32 boards with the ordinary firmware of ESP-SDR, at a serial port | none | `agent` |
| `rtltcp` | A stick on another machine behind the program `rtl_tcp` | none | `agent-net` |
| `simulated` | None: signals that are described in a file, for tests | none | not in the image of the agent |

`rtlsdr` is the best choice for a stick. It is the only one that says whether the tuner
holds the frequency, and it can give a stick its exact gain. Everything about ESP32 boards
is under [ESP32 boards as receivers](ESP32_INTEGRATION.md).

Other radios that SoapySDR has a module for are possible, but no such module is in
the image, and none is tested.

## 2. What a driver does

| Operation | `rtlsdr` | `soapy` | `rtltcp` |
| --- | --- | --- | --- |
| Discover | Reads what Linux says about USB. No stick is opened or disturbed | Sticks in the same way. Servers that are listed are asked | The listed addresses count as radios. Nobody is called |
| Identify | Socket, serial number and the name that is written in the stick | The same; for others what the server says | The address; the tuner when it is opened |
| Connect, disconnect | yes | yes | yes, one client at a time |
| Tell capabilities | From the tuner that was read | As the radio says | From the tuner that the server names |
| Start, stop | yes | yes | It delivers from the call to the end of the call |
| Set the frequency | yes, 1 Hz steps | yes | yes, without an answer |
| Set the sample rate | yes | yes | yes, without an answer |
| Set the gain | The steps of the tuner, or automatic | With an R820T or R828D the steps that a whole number of dB reaches. With another tuner automatic only | The steps of the tuner, without an answer |
| Set the correction | Whole ppm | Whole ppm, where offered | Whole ppm, without an answer |
| Receive samples | 8-bit pairs | As the radio offers: 8 or 16 bits, or floating point | 8-bit pairs |
| Report status | Tuner lock; overload; lost samples by the clock | Overload, lost samples | Overload, lost samples |
| Handle errors | A code from the [list](DATA_SCHEMAS.md#6-error-codes) and one line for the log | the same | the same |
| Recover | The agent opens the radio again, whatever driver it has | the same | the same |

No driver has a function to transmit, and a test looks for one
([ADR-0053](../architecture/decisions/0053-receive-only-by-construction.md)). A stick's
bias tee and its direct sampling are not offered, because no stick says whether it has
them. So a stick that is sold with a range from 100 kHz, by direct sampling, begins here where
its tuner does.

What is *without an answer* is taken as done. If the server has not done it, nobody
knows.

`espsdr` does the same with what a board has. It finds the ports that `SDR_SERIAL` lists, and
opens none to look. It tells its capabilities from what the board says when it is opened. It
gives bursts, spectra or a narrow stream, sets frequency, rate and gain between two of them,
and has no correction. Damaged and missing frames are counted as lost samples, and one that does not answer any
more is reported as lost.

## 3. Choosing a driver

`SDR_DRIVERS` names those that an agent uses, the first choice first. A stick that more
than one of them finds is one radio. Until somebody has decided anything about it, it
has the first of them. An administrator can change that with
`PATCH /devices/{device_id}`; it holds from the next time the radio is opened. A choice
stays, also when for a moment another driver sees the stick first.

`GET /drivers` says which drivers each machine has and what is wrong with them:

| Code | What it means here |
| --- | --- |
| `driver_missing` | The library is not on this machine. The others go on |
| `driver_failed` | The search has crashed or hangs. It is started again |
| `wrong_setting` | `SDR_SOAPY` or `SDR_RTLTCP` is not understood |
| `no_answer` | A server that is listed does not answer. Administrators read which one |

## 4. What the libraries do not say

These are the places where a driver does more than pass a call on. Each has a test.

- **librtlsdr** knows a stick by its number in a list, and that changes when something
  is plugged in. The number is looked up right before, and afterwards it is compared
  which stick was opened.
- It can report success and give no stick, if the television driver of Linux does not
  let go. That is found out, and reported as `held_by_system`.
- It reports success also when the tuner does not hold the frequency, and writes a
  line instead. The driver reads that line.
- No library reports samples that were lost in the USB. The agent compares what
  came with the clock.
- **SoapySDR** opens every stick when it looks for sticks, and its module for
  SoapyRemote calls every server in the network. So neither is used to look for radios.
- It does the same for a moment whenever it opens one stick. So while `soapy` is among
  the drivers, the agent opens one stick after the other. A stick that is open already
  goes on without a gap.
- With every new frequency it sets the correction to 0, unless it is told not to. It is.
- Its module for sticks rounds a gain down to whole decibels. So only steps are
  offered that can be reached. For the other tuners it sets a value that is not the one
  it names, so for those no gain is offered.
- Its client waits half a minute, or for ever, for a server that takes the call and
  says nothing. So every such question has a thread of its own and one second.
- A server decides what it says of itself, and it writes into our log as well. So one
  entry in `SDR_SOAPY` gives 8 radios at most, and 20 lines in ten seconds are kept.
- Two sticks with the same serial number cannot be told apart by it. The second one is
  refused as `radio_busy`. `rtlsdr` can open both.
- Its module for the **ESP32-S31** calls a name in the network that anybody can answer to if it
  is told neither a USB board nor an address. So one of them has to be in `SDR_SOAPY`. It counts
  itself what was lost, and that number is taken in place of the clock.
- **rtl_tcp** answers nobody while it has a client, and needs five seconds after one. If
  this side is slow, it keeps the samples, so they arrive late and are not lost.

What a library or a server says goes to the log and nowhere else, because it can name
an address or a serial number that not everybody may see. A person reads our words.

Each search and each open radio runs in a process of its own with 512 MiB at most. What
crashes or hangs there takes one radio along, or one search, and nothing else.

## 5. Test a radio of yours

A radio counts as supported when somebody has run this with it. Stop using the radio
first; the probe opens it itself.

```bash
cd sdr
docker compose exec agent sdrctl probe
```

It takes a little more than ten minutes. It asks you to pull the radio out and to put it
back, unless you add `--keep-plugged-in`. It checks:

1. whether the stick is found and named, and what the tuner is;
2. ten minutes of samples: how many are missing, and how far the clock is off;
3. that it plays again within ten seconds after it was plugged in again;
4. how long a change of frequency takes until the samples are those of the new one.

Nobody can pull a radio out that is behind a server, so that step is left out there.

The report has no serial number, no address and no frequency that was heard, so it
can be passed on. Its last line belongs into the table in
[HARDWARE_SUPPORT.md](HARDWARE_SUPPORT.md#4-runs-on-real-hardware).

| Option | Meaning | Without it |
| --- | --- | --- |
| `--driver` | One of those in `SDR_DRIVERS` | the first |
| `--place` | Which radio, if there are several | the only one |
| `--minutes` | How long to listen | 10 |
| `--frequency` | In hertz | 100000000; with `espsdr` 2440000000 |
| `--rate` | Samples a second | 2400000; with `espsdr` 40000000 |
| `--delivery` | `stream`, `burst` or `spectrum`, for a radio that has several | `stream`; with `espsdr` `burst` |
| `--size` | Points of a spectrum, needed with `spectrum` | |

## 6. Where the libraries come from

`sdr/native/build.sh` builds libusb, librtlsdr, SoapySDR and its three modules from the
commits in `sdr/native/sources.txt`, because the packages of distributions are older.
librtlsdr before 2.0.3 can hang when a USB transfer fails, and SoapyRemote before 0.5.4
does not check the lengths in what a server sends. The reasons are in
[ADR-0057](../architecture/decisions/0057-build-the-radio-libraries-and-keep-them-apart.md).

librtlsdr is under the GPL, version 2 or later. Whoever passes the image of the agent on
passes a program on that contains it, and then the GPL, version 3, holds for the whole of
it. For that the sources of all of them are in the image, in `/opt/sdr/share/sources`. No
image is published yet.

## 7. Add a driver

1. A module in `sdr/cookie_jar_sdr/drivers/` with `create(environment)`, which returns a
   `Driver`. `base.py` says what each method has to do, and that the text of an error is
   ours and never that of a library.
2. A line in `DRIVERS` and in `TITLES` in `registry.py`, and here.
3. A way to reach a simulated radio through it in `sdr/tests/rigs.py`. The common tests in
   `test_drivers.py` then ask it the same questions as every other.
4. Tests for what its library does not say.

A driver raises `RadioError` with a code from the list. `find` must not open, reset or
disturb a radio, because somebody may be using it. No driver may offer what the radio has
not said, or guess.
