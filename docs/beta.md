# The first beta

What the first beta of The Cookie Jar is for, what belongs to it, and what somebody who
tests it does. It is by invitation. It begins with the release `1.0.0-beta.1`; until that
is out, this page says what is planned.

**It is meant to find out one thing:** whether somebody other than its author can install
the app, connect a Biscuit of their own, scan with it, update, and go back.

## What belongs to it

| In the beta | Not in the beta |
| --- | --- |
| Home Assistant OS, on a 64-bit Arm or Intel and AMD host | Home Assistant in a container, and the bridge on a machine of its own |
| Installing the app, and adding a Biscuit | Building the app on the host |
| A Biscuit behind a Bluetooth proxy, or in range of the host's own Bluetooth | Other boards, the ESPHome listening node, a serial cable: see [the second stage](#the-second-stage) |
| Bluetooth and Wi-Fi scans, Stop, and **Live results** | Attacks, captures, and commands that change something on the Biscuit |
| The device and its entities in Home Assistant | The upload receiver, the map and exports |
| Updating, restoring a backup, taking over from Biscuit Recon | A broker with certificates of your own |

What is on the right may be there and may even work. Please leave it alone for the beta:
nobody is asked to test it, and a fault in it does not hold the beta up. What is known not
to work is on the page of [known limitations](known-limitations.md).

## The second stage

The Cookie Jar is meant to be more than a page for one ESP32. These parts come next, in
this order, and each is new to the app:

1. **Boards on a cable or behind Home Assistant**, beside the Biscuit: those with GhostESP
   or Evil-M5 on them, and a listener for 802.15.4, the radio of Zigbee and Thread.
2. **Software radio**: one RTL-SDR stick, to listen to inside the app.
3. **A gateway**: a small PC of its own that holds boards and radios somewhere else in the
   house.

Each comes in a later release, switched off, and listens only. You are told when a part has
run on real hardware and is ready to be tried. Nobody has to try it, and the first stage
does not wait for it. There is no date yet.

## What you need

- A Biscuit of your own, and a place where you may scan.
- The current Home Assistant, and its Supervisor in version 2026.10.4 or later.
- A Bluetooth proxy with active connections, or a Bluetooth adapter in the host
  ([quick start](quickstart.md#1-how-a-biscuit-is-reached)).
- On the app's page, **Watchdog** on and **Auto update** off, so that you choose when a new
  version arrives.
- **A backup before each update**, with Home Assistant's settings and this app in it. It is
  [the only way back](quickstart.md#going-back).

## What you do

1. Install it with the [quick start](quickstart.md). Please note where you had to guess.
2. Go through [the list for a real Biscuit](testing-hardware.md#the-list) once, for the way
   your Biscuit is reached. Use it afterwards as you like.
3. Update when there is a new version, and go through steps 3 to 6 of the list again.
4. Restore a backup once, on purpose.
5. [Report](#how-to-report) the result, also when everything worked, and what went wrong.

## What you agree to

- **You decide what is recorded, and you answer for it.** A scan hears the devices of other
  people. Use it only where you may, and read [lawful use](legal-compliance.md) first.
- **The project receives nothing by itself.** The app sends no usage data and no error
  reports. What you report is what you write.
- **No warranty.** It is free software under its
  [licence](https://github.com/infamousrusty/the-cookie-jar/blob/main/LICENSE), and a beta
  can lose data.
- **You can leave at any time**: uninstall it as the
  [app's page](https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md#the-home-assistant-integration)
  says. Nobody has to be asked.

## How to report

- **You went through the list:** [the form for its result](https://github.com/infamousrusty/the-cookie-jar/issues/new?template=test-run.yml), with all steps passed as well.
- **Something does not work:** [the form for a fault](https://github.com/infamousrusty/the-cookie-jar/issues/new?template=bug.yml).
- **You are stuck, or a page is not clear:** [the form for a question](https://github.com/infamousrusty/the-cookie-jar/issues/new?template=question.yml).
- **A weakness** that somebody could use against others: only
  [in private](https://github.com/infamousrusty/the-cookie-jar/security/advisories/new).

Issues are public. Write no addresses of devices, no names of networks, no places, tokens
or passwords into them, and attach no recording.

## When it is stopped

The beta stops at once when

- a scan or a transmission does not end with Stop, and the page does not say so;
- an attack was sent without all of its [interlocks](legal-interlock.md);
- Home Assistant's settings were lost or damaged;
- a serious weakness is found that can be reached from outside;
- two people cannot get back to a working installation.

An issue is then pinned that says which version not to install, the testers are told, and
the repair comes as a new version
([how a release is withdrawn](security/governance.md#4d-withdrawing-a-release)).

## When it has succeeded

- Three people have passed the whole list, the two ways to reach a Biscuit between them.
- More than half of the installations worked without help.
- Three people have made two updates and one restore, and lost nothing.
- No fault is open that stops the app from doing what is on the left above.
