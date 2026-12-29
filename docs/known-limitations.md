# Known limitations

What The Cookie Jar does not do, or not yet, so that nobody has to find out by
trying. What is planned is on the [roadmap](ROADMAP.md). A weakness in its
security is not collected here: what is accepted, and why, is in the
[threat model](security.md#4-residual-risks-mitigations), and what you find is
reported [in private](https://github.com/infamousrusty/the-cookie-jar/blob/main/SECURITY.md).

## The release itself

- **It is an alpha.** Options, entities and topics can still change. The
  [release notes](https://github.com/infamousrusty/the-cookie-jar/blob/main/CHANGELOG.md)
  say when they do, and the app asks for a manual update then.
- **No automatic test uses a real Biscuit.** The tests run against a simulated
  one. What only a device can show is on
  [a list that a person goes through](testing-hardware.md).
- **It speaks English only.**
- **Home Assistant shows the whole changelog** in its update dialog, not the
  part about the new release
  ([ADR-0017](architecture/decisions/0017-show-one-changelog-on-the-update-screens-and-in-the-app.md)).

## Where it runs

- **The app needs Home Assistant with apps**, on a 64-bit Arm or Intel and AMD
  processor. Without apps, in a container, there is only the integration: the
  Biscuit's device, entities and actions, without the interface, the uploads and
  the map ([quick start](quickstart.md#home-assistant-without-apps-container)).
- **Home Assistant 2026.3 or later**, and no more than nine releases behind the
  current one.
- **The Supervisor 2026.10.4 or later.** With an older one everything but the
  Overview and What's new stays closed
  ([`HOST-02`](https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md)).
- **The interface was tried in Chromium only**, from the width of a phone to that of a
  wide desktop. Firefox, Safari and Home Assistant's phone apps were not tried.
- **Nothing calls you when the app stops.** Switch on **Watchdog** on the app's page:
  Home Assistant then starts it again.

## The Biscuit

- **One connection at a time.** While Home Assistant or the app holds a Biscuit,
  its phone app cannot connect, and the other way round
  ([release it for ten minutes](quickstart.md)).
- **The app's own Bluetooth serves one Biscuit.** Several at once go through
  Home Assistant, each in range of a Bluetooth proxy that has a free connection.
- **One scan at a time.** Where one scan does not hear everything that you chose,
  the scans take turns, and what is only in the air during another one's turn is
  missed ([ADR-0035](architecture/decisions/0035-listen-for-several-things-in-turns.md)).
- **No positions over Bluetooth.** A Biscuit does not send where it is. Live
  results therefore have no place, and the map shows only what came in as a file.
- **Some records have not been seen from a device yet**: Find My, Meta, nyanBOX,
  Biscuit and iBeacon are read as the firmware writes them
  ([protocol](biscuit-ble-protocol.md#read-from-the-firmware-not-seen-from-a-device-yet)).
- **Not everything that a Biscuit can do**: the 802.15.4 scan, Foxhunt and its
  position log have no documented command, and its firmware is updated with its
  own app.
- **Sent is not done.** The app and the record of commands say that a command was
  given to the Biscuit. Whether it carried it out is only known where it answers.

## Live results

- **They are in memory only**: the last half hour, gone with a restart of the app.
  With the upload receiver on, what a device hears can be kept as well: an administrator
  switches that on for each under **Upload nodes**. It is then under **Data** and in
  exports, without a position, because these devices do not know where they are.
- **Turns end** when Home Assistant restarts, and when the app does.
- **There is room for 500 devices.** Where there are more, those heard longest ago
  make way, and the page says so ([live results](unified-ui.md#live-results)).

## Other boards

- **None has been tried yet.** Boards with GhostESP, Evil-M5 or an 802.15.4 sniffer
  [can be added](devices/commands.md#from-a-plugged-in-board-to-a-device-in-the-app), and
  what is known of them comes from the source of their firmware.
- **They only listen.** Their attacks are not in the app.
- **ESP32 Marauder and Bruce** are recognised and cannot be added: the app cannot read
  what they find.
- **They have no entities of their own** in Home Assistant. What they hear is kept only where
  that is switched on under **Upload nodes**. A board that is kept there can be one of the
  receiver's senders in Home Assistant (`receiver_home_assistant_details`), with counts only.
- **A board and a Biscuit do not share the work** in one step. Start each on its own page.
- **A board on a cable has to be there when the app starts**, or Home Assistant does not
  start the app. Take it off the list `board_ports` before you unplug it for good.

## Software radio and the gateway

- **Neither has been tried on real hardware yet**: not a real RTL-SDR stick, not a real
  board at a gateway, and not a gateway outside a virtual machine.
- **They only listen**, as [the pages on software radio](sdr/README.md) and
  [the gateway](gateway/README.md) say.
- **A backup that is put back lets no gateway in by itself.** Each waits until an
  administrator says yes to it again.

## Other ways to run it

These are in the repository and are not supported yet: nobody has reported that one of
them works from beginning to end.

- **The bridge on a machine of its own**, as a service or in a container.
- **A board with ESPHome that listens by itself** (`esphome/cookie-jar-node.yaml`). Its
  configuration is checked with every change. It has not been reported from a board. The
  Bluetooth proxy beside it is an ordinary ESPHome proxy.
- **A broker with certificates of your own** needs steps on a command line
  ([guide](https://github.com/infamousrusty/the-cookie-jar/blob/main/homeassistant/mosquitto/README.md)).
  Scanning needs no broker.

## Uploads, the map and exports

The receiver for uploads is off unless you switch it on.

- **A program that cannot be told which certificate to trust** cannot send to the receiver,
  which makes its own. Add its files in the app under **Uploads**.
- **One file after the other.** A large file makes the next one wait.
- **A maker is a hint.** The lists that come with it name more than 57,000 address prefixes
  and 3,400 Bluetooth companies. A prefix often belongs to the maker of the radio inside, and
  addresses can be made up. Most phones change theirs all the time and then have no maker.
- **Brand and model come from lists of your own.** No public list says them for an address
  ([lookup lists](unified-ui.md#export-lookup-lists-and-settings)).
- **A finding is a lead, not proof.** Addresses and names can be copied, and a list of
  networks does not have who sent them. The rules were tried with made-up data only: how often
  they are right in a real street is not measured yet ([what is looked for](findings.md)).
- **Findings come after the upload.** Live data becomes an upload every five minutes.
- **Deleting by age needs the receiver to run.** While it is off, everything
  stays. You can delete a whole upload, but not one address out of it.
- **The index file does not get smaller** when uploads are deleted. The space is used
  again.
- **A position is where the receiver was**, not where the device is.
- **The map has no streets** until you name a tile server, which then learns which
  area you look at.
- **A share-safe export is still personal data.** It hides addresses, names and
  exact places, and somebody who knows the area may recognise what is left
  ([exports](unified-ui.md#export-lookup-lists-and-settings)).

More about sizes and memory is in the
[receiver's own list](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#known-limits).

## MQTT

- **MQTT chooses which Biscuit is connected, starts scans and stops them.** What transmits, captures,
  changes the Biscuit or attacks is refused there, whatever login is used
  ([ADR-0036](architecture/decisions/0036-decide-by-class-who-may-use-a-command.md)).
- **The Mosquitto app does not separate its logins.** Every login can read and
  write every topic. A broker with an access list of its own does better
  ([threat model](security.md#the-homeassistant-connection-profile)).
- **Observations do not wait long for the broker.** While it is away they are lost,
  and while it does not read, at most 256 messages wait
  ([topics](mqtt-topics.md)).
