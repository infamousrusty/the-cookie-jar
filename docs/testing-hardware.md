# Testing with a real Biscuit

The automated tests replace the radio and the Biscuit with stand-ins
([testing](testing.md)). This page is the part they cannot do: a short list to go
through by hand, and the record of what was seen on a device.

It is needed for a release that changes how the app or the integration talks to
a Biscuit, or what they read from one. Other releases can skip it.

Steps 1 to 8 take about 45 minutes, ten of them waiting in step 7. Step 9 runs for two
hours by itself.

## Before you start

- Use only Biscuits, networks and places that are yours or that you may test
  ([lawful use](legal-compliance.md)). The list contains no attack command, and
  no scan below sends more than the scan requests of a Bluetooth search.
- Disconnect the phone app from the Biscuit. A Biscuit takes one Bluetooth
  connection at a time.
- Note these for the record: the app's version (**System → What's new**), Home
  Assistant's version, the board, and the Biscuit's firmware version.
- Note the route, and do the list once for each route you have:

| Route | What it means |
|---|---|
| Proxy | Home Assistant reaches the Biscuit through an ESPHome Bluetooth proxy |
| Home Assistant's adapter | Home Assistant reaches it with the host's own Bluetooth |
| The app's adapter | The app connects to it by itself with the host's own Bluetooth. If the Biscuit is set up in Home Assistant, first switch off **Stay connected to the Biscuit** in its options there, which also ends that connection. Switch it on again afterwards |

A route without the hardware for it is recorded as "not tested". Leaving it out
would look like a pass.

## The list

| | Do this | It passes when |
|---|---|---|
| 1. Claim | Add the Biscuit as a new device ([how](onboarding.md)). With one that is already set up, write "kept" and go on: do not remove it for this | Its firmware version is accepted and its device page appears |
| 2. Connect | Through Home Assistant: restart Home Assistant, which connects by itself. The app's adapter: restart the app, then press **Connect** under **Control → Devices** | **Devices** shows it as connected within a minute after the restart or the press |
| 3. Wi-Fi scan | Press **Scan Wi-Fi** in **Control → Live results** | Networks and clients appear within a minute. Your own network has the right name, channel and security |
| 4. Bluetooth scan | Press **Scan Bluetooth** | A device of yours that announces itself appears, and its signal gets stronger when you bring it closer |
| 5. Stop | Press **Stop**, wait ten seconds, then watch the list for a minute | No entry is added or renewed in that minute, and the page no longer says that it is scanning |
| 6. Lost link | Start a scan. Take the Biscuit's power away for a minute, then give it back | The page stops saying that the Biscuit is connected, and step 3 works again afterwards. The Biscuit is connected again within a minute without a press, and no scan starts by itself. Note how long the page took to show the loss, and how long the link took to come back |
| 7. Phone app | Only through Home Assistant: press **Release for 10 minutes** on the Biscuit's device page, and connect the phone app at once. Disconnect it after a minute | The phone app connects and stays connected. **Devices** shows the Biscuit as pending, and as connected again within a minute after the phone app has let go of it, at the latest after the ten |
| 8. Attacks stay locked | Only where `attacks_enabled` is off, which it is unless you changed it: open the Biscuit under **Devices** | The page offers no attack command. Do not switch it on for this step |
| 9. Two hours | Press **Scan Wi-Fi** and leave it for two hours, then press **Stop** | Entries still arrive at the end, Stop works as in step 5, and **Overview** shows no new finding |
| 10. Letting go | Start a scan. Through Home Assistant: change the Biscuit's options and save them. The app's adapter: press **Disconnect** under **Control → Devices**. Then look at the Biscuit's own screen or, once the connection is gone, at its phone app | The Biscuit is idle, and neither the page nor the log says that a scan may still be running |

If a step fails, note what the page said, word for word but without names and
addresses, and go on with the next one.

### When a release reads new kinds of records

Record a sample too: switch on the app option `capture_enabled`, open **System →
Capture**, and record one minute of the scan in question. The capture replaces
names, addresses and positions. Look the lines over before you download them, keep
the file to yourself or send it privately, and never attach it to an issue or a
pull request. Switch the option off afterwards.

## Record

One line for each release and route. It holds no address, no network name, no
serial number and no place. ✅ passed, ❌ failed (say how below the table), "kept"
for step 1, "not in it yet" for what the release cannot do, and "not tested" for
everything else.

| Release | Date | Route | Board, firmware | 1 Claim | 2 Connect | 3 Wi-Fi | 4 Bluetooth | 5 Stop | 6 Lost link | 7 Phone app | 8 Locked | 9 Two hours | 10 Letting go |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1.0.0-alpha.2 | 2026-12-15 | Proxy | XIAO ESP32-C5, v1.7.52 | ✅ by address | ✅ held for five minutes | not tested | not tested | not tested | not tested | not in it yet | not tested | not tested | not in it yet |
| 1.0.0-alpha.8 | 2026-12-25 | Home Assistant | XIAO ESP32-C5, v1.7.52 | kept | ✅ | ❌ two faults | not tested | not tested | not tested | not in it yet | not tested | not tested | not in it yet |
| 1.0.0-alpha.9 | 2026-12-26 to 2026-12-28 | Home Assistant, and once a proxy | XIAO ESP32-C5, v1.7.52 | kept | ✅ in use for hours | lists fill, own network not compared | lists fill, signal not compared | idle after Stop, minute not timed | not tested | not in it yet | not tested | about five hours, **Overview** not noted | not in it yet |
| 1.0.0-alpha.10 | 2026-12-28 | Proxy | XIAO ESP32-C5, firmware not recorded | kept | ✅ | lists fill, own network not compared | not tested | quiet for the 5 seconds that were recorded, minute not timed | not tested | not in it yet | not tested | not tested | not in it yet |

- **1.0.0-alpha.8, step 3:** networks and clients arrived. A client had no channel
  and no network, and a signal above 0 dBm was taken for no signal. Both are
  corrected in 1.0.0-alpha.9.
- **1.0.0-alpha.9 and 1.0.0-alpha.10:** everyday use and captures, not a run of this list from top to bottom.
  A step that has words in place of ✅ was seen to work, but not everything that the list
  asks for was written down. The length of the long run is worked out from the counters.

To report a run without a pull request, use
[the form for it](https://github.com/infamousrusty/the-cookie-jar/issues/new?template=test-run.yml),
or copy this into a comment on the release's pull request:

```text
Release:            Home Assistant:
Route:              Board, firmware:
1 Claim:            5 Stop:
2 Connect:          6 Lost link (seconds until shown, and until back):
3 Wi-Fi:            7 Phone app:
4 Bluetooth:        8 Locked:
10 Letting go:      9 Two hours:
What the page said where it failed:
```

## Questions only a device can answer

The list does not cover these. Whoever finds an answer adds it to the page named
here.

- Whether a scan or an attack ends by itself when the connection does. Step 10 shows only
  that the app has stopped it ([ADR-0047](architecture/decisions/0047-stop-what-was-started-before-letting-go.md)).
- Which Bluetooth field holds the serial number, on a Biscuit that has one
  ([onboarding](onboarding.md)).
- Whether the records read from the firmware look like that on a device
  ([protocol](biscuit-ble-protocol.md#read-from-the-firmware-not-seen-from-a-device-yet)).
- Whether a command longer than one Bluetooth write arrives whole. Only attack
  commands with a long list of targets are that long, so this is not part of a
  release check. The app's half can be tested with a simulated Biscuit.
