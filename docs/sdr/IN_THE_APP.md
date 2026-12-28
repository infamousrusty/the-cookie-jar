# The radio in the app

!!! warning "Status: no real stick has been tried yet"
    The Radio section works in the app's image with a stand-in for the USB stick.
    [Section 7](#7-the-first-run-with-a-real-stick) is
    the list for the first run with a real one.

The Cookie Jar app can receive with an RTL-SDR stick in the machine that runs Home
Assistant, and with radios on [other machines](#3-radios-on-other-machines). It is off until
you choose a stick or open the way for a machine, and it only receives. The reasons for
building it this way are in
[ADR-0060](../architecture/decisions/0060-put-the-radio-into-the-app-with-one-usb-stick.md) and
[ADR-0061](../architecture/decisions/0061-let-other-machines-into-the-app-through-a-gate.md).

## 1. Switch it on

1. Plug the stick into the machine. If Home Assistant runs in a virtual machine, pass
   the stick through to it in the settings of the virtual machine.
2. Open The Cookie Jar and go to **Radio → Set up**. Choose the stick with **Use this
   stick**, and press again. The app starts again, which takes about half a minute; its
   own Bluetooth link to a Biscuit drops for that time.
3. Go to **Radio → Hardware** and put the radio into service.
4. Go to **Radio → Receivers**, open the console of the radio and press *Start*.

To listen, an administrator first chooses a plan under **Band plans** and accepts the
notice there ([why](../architecture/decisions/0058-let-people-hear-and-keep-only-what-is-meant-for-everyone.md)).
The plan for the [United Kingdom](BAND_PLANS.md) comes with the app.

[Decoders](DECODER_PLUGINS.md), for weather sensors, aircraft, ships and more, are set up under
**Radio → Decoders**, after a notice of their own.

[The overview](README.md#the-console) describes the pages. In the app they have no page
for accounts, and no sign-in.

## 2. The stick

| | |
| --- | --- |
| Which | One with an RTL2832U chip, such as the NESDR SMArt v4 ([hardware](HARDWARE_SUPPORT.md)) |
| How many | One. The option `radio_stick` names the one USB device that the app may open |
| In another socket | Choose it again. The stick is known by its socket |
| Pulled out while the app runs | The radio waits for it. After a minute the app gives it up. When it is back, **Set up** says so, and the app has to start again to use it |
| Pulled out while the app is stopped | **Home Assistant does not start the app.** Put the stick back into its socket, or clear `radio_stick` in the app's Configuration tab |

The last row is a rule of Home Assistant for every device in an app's options. To make it
rare, the app takes a missing stick out of the option when it stops, and remembers it.

Linux has a television driver that takes such sticks for itself. The kernel settings of Home
Assistant OS for virtual machines leave it out; those for other machines were not looked at.
Where the driver has the stick, the radio says that something else uses it.

## 3. Radios on other machines

A small computer near the antenna can bring its radios into the app. It calls the app, and
needs no open port itself.

1. **In the app**, go to **Radio → Set up** and press **Open the port**, then again. The app
   starts again. It takes port 8444 of the machine that runs Home Assistant, or the one that
   you choose. No stick is needed there for this.
2. **On the other machine**, with Docker on a Debian system and this repository:

    ```bash
    sudo sdr/host/install.sh
    docker compose -f sdr/compose.node.yaml build
    docker compose -f sdr/compose.node.yaml run --rm uplink sdrctl join
    ```

3. It asks for a text. Make it in the app under **Radio → Hardware**, **Add a machine**.
   Look at the address there: it has to be the one by which that machine reaches Home
   Assistant. The text works once and for a quarter of an hour. It holds a secret, so do not
   send it by e-mail.
4. In the app, the machine *asks to join*. Compare its name and press **Let it in**. Then,
   on the other machine: `docker compose -f sdr/compose.node.yaml up --detach`.

The spectra and the sound of the radio cross the network, encrypted, and its samples do
not. If the line breaks, the machine calls again by itself.

| What you see | What it means |
| --- | --- |
| *Something else on this machine uses that port* | Choose another number. A port below 1024 cannot be chosen |
| *Home Assistant gives the app no port for them* | The option `radio_machines` is on without a port. Set the port in the app's Configuration tab under Network |
| `sdrctl join` ends with code 75 | The app is not reachable at that address, or busy. The text is still good |
| `no connection to the platform: not_signed_in` in the log of `uplink` | The machine was shut out, or removed from the list. [To come back](API_REFERENCE.md#5-machines-with-radios) it joins again |

**Close the port** ends all of it at once. Machines that have joined stay in the list, and
come back when it is open again.

## 4. Who may use it

Administrators of Home Assistant, like the rest of the app's control pages. Home Assistant
says who they are, and nobody has a password here. The audit log of the radio has their
name in Home Assistant. Actions that count for everybody, such as accepting the notice, ask
once more.

Tokens for programs are not offered in the app, and neither are the numbers for Prometheus and
the topics for a broker, which are for programs.

## 5. What it takes

Measured on x86-64 with a stand-in that makes the samples, one radio in use and one page
open: the whole app takes about 235 MB of memory and 40 % of one processor core, some of
that for making the samples. The decoders add about 130 MB, also while they wait; the option
`radio_decoders` switches them off. **It is not measured on a Raspberry Pi.** With the radio off,
none of its processes run.

If the machine runs out of memory, the radio's processes are ended before Home Assistant
and the rest of the app.

## 6. Settings, backups and faults

- Settings, bookmarks, plans and scan profiles are in Home Assistant's backups of the app.
  What scans have heard is not, and recordings are not: they would outlast their time there.
  The list of them comes back, and says that they are deleted. The certificate of the port for other machines is in them too,
  with its key: so a restored app is known to its machines. After a restore they wait until
  an administrator lets them in again, and the notice about listening has to be accepted again.
- The app notices a restore by a file that is in no backup (`this-copy`). It cannot notice that
  a snapshot of the whole virtual machine was put back: then look at **Machines** yourself, and
  shut out again whoever was shut out since.
- A backup is made while the radio runs. Before it, the app writes one whole copy of the
  settings. If the restored settings are damaged, that copy takes their place at the next
  start. The damaged file stays beside it as `replaced-….db`.
- A process of the radio that ends is started again. After five times in a minute it
  stays stopped, the log says so, and the rest of the app goes on.

| What you see | What it means |
| --- | --- |
| No **Radio** group in the menu | The app runs without the Supervisor, so it cannot be given a stick |
| *The radio is on and waits for its stick* | It is not in the socket where it was chosen |
| *The radio is not answering* | One of its processes is starting, or stopped. The app's Log tab says which; its lines begin with `radio.sh:` or `cookie_jar_sdr` |
| The app does not start, and Home Assistant names a missing device | See section 2 |

## 7. The first run with a real stick

A radio counts as supported when its row in
[Hardware support](HARDWARE_SUPPORT.md#4-runs-on-real-hardware) is filled in. In the app:

1. Set up lists the stick with its name, and the radio appears under Hardware.
2. The spectrum moves, and a strong station stands where its frequency is.
3. Ten minutes at 2.4 million samples a second: how many samples were lost, and how much
   processor time the app takes (Home Assistant shows it on the app's page).
4. An FM station can be heard without gaps.
5. A scan over the FM band finds the stations that you know.
6. Pull the stick out for ten seconds and put it back: the radio goes on. Then for two
   minutes: Set up says what to do.
7. Restart the machine: the radio is there again.
8. Make a backup of the app while the radio runs.

Note the machine, the version of Home Assistant, the stick and its tuner, and what the
app's log says. Read what you copy from the log before you publish it.

## 8. How it is built

| | On a machine of its own | In the app |
| --- | --- | --- |
| Started by | Docker Compose, a container for each process | the app's own supervisor (s6), all in one container |
| Processes | all but `gate` | `controller`, `api`, `scanner`, `dsp`, `agent`, five `decoder-…`, and `gate` if the port is open |
| Kept apart by | containers | users, four AppArmor profiles, a seccomp filter |
| In front | `web` | the app, on a Unix socket that lets in root only |
| Who is asking | an account with a password | Home Assistant |
| Sticks | every stick of the group `sdr-usb` | the one in `radio_stick` |

- **The code is the same.** `SDR_SIGN_IN=home-assistant` switches the sign-in, and
  `SDR_USB_PLACE` names the stick.
- **The way in.** The app's interface takes requests at `app/api/radio/v1/…`, checks that
  an administrator asks, and passes them on. A path may have letters, digits, `-`, `_` and
  `/` only. Of the browser's headers only two go on, and the names of people come from the
  Supervisor alone. The stream needs a ticket, which works once, for one person, for half
  a minute.
- **Other machines** get through `gate` alone, which has the port and offers three paths: to
  join, for messages, and for spectra and sound. The app's certificate vouches for itself, and
  a machine takes the one from its text and no other.
- **The pages** are those of the platform's console, shown inside the app and served by it.
- **The walls** are listed in [Security](SECURITY.md#6-inside-the-app).
