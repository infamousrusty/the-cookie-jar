# The first beta

What the first beta of The Cookie Jar is for, what belongs to it, and what somebody who
tests it does. It is by invitation. It begins with the release `1.0.0-beta.1`; until that
is out, this page says what is planned.

**It is meant to find out two things:** whether somebody other than its author can install
the app, connect a device of their own, use it, update, and go back; and whether each part
does on real hardware what it does in the tests.

## What belongs to it

Everything is in the one app. Each part but the first is off until you switch it on, and
you test the parts that you have the hardware for.

| Part | What you need for it | Seen on real hardware |
| --- | --- | --- |
| **A Biscuit**: scans, Stop, live results, its entities in Home Assistant | A Biscuit behind a Bluetooth proxy, or in range of the host's own Bluetooth | Through a proxy, yes |
| **Boards**: GhostESP, Evil-M5, a listener for 802.15.4, the radio of Zigbee and Thread | A board on a cable, or behind Home Assistant | Not yet |
| **Wardrives**: files after a drive, live data during it, the map and exports | Something that sends a file, or a script; a file can also be chosen in the browser | Not yet |
| **Software radio**: listen to one RTL-SDR stick inside the app | An RTL-SDR stick | Not yet |
| **A gateway**: boards and sticks somewhere else in the house | A small PC or a virtual machine | Not yet |

A part that has not been seen on real hardware has passed its tests against simulated
devices only. Expect faults there, and please report them. A fault in one part does not stop
the others.

**Not in the beta:** attacks, captures and commands that change something on a device; Home
Assistant in a container and the bridge on a machine of its own; a broker with certificates
of your own. They may be there and may even work. What is known not to work is on the page of
[known limitations](known-limitations.md).

## What you need

- A device of your own from the table above, and a place where you may scan.
- The current Home Assistant, and its Supervisor in version 2026.10.4 or later.
- A Bluetooth proxy with active connections, or a Bluetooth adapter in the host
  ([quick start](quickstart.md#1-how-a-biscuit-is-reached)).
- On the app's page, **Watchdog** on and **Auto update** off, so that you choose when a new
  version arrives.
- **A backup before each update**, with Home Assistant's settings and this app in it. It is
  [the only way back](quickstart.md#going-back).

## What you do

1. Install it with the [quick start](quickstart.md). Please note where you had to guess.
2. With a Biscuit, go through [the list for it](testing-hardware.md#the-list) once, for the
   way yours is reached. For any other part, switch it on and follow its page:
   [boards](devices/commands.md#from-a-plugged-in-board-to-a-device-in-the-app), the
   [receiver](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md),
   [software radio](sdr/README.md), the [gateway](gateway/README.md). Use it afterwards as
   you like.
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
- Each other part has been used by somebody on real hardware, and the page says so.
- More than half of the installations worked without help.
- Three people have made two updates and one restore, and lost nothing.
- No fault is open that stops a part in the table above from doing what it is there for.
