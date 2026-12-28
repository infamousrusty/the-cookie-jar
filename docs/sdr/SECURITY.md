# Security and privacy

!!! info "Status: design"
    These are the rules that the programs are built to. What is in force already
    is marked *now*.

## 1. Receive-only

- *Now*: no record, capability or operation can ask a radio to transmit, and a test
  searches the code for transmit functions
  ([ADR-0053](../architecture/decisions/0053-receive-only-by-construction.md)).
  An ESP32 can still emit while it
  [calibrates itself](HARDWARE_SUPPORT.md#3-esp32-boards-with-esp-sdr).
- SoapyRemote servers can transmit. The platform is only ever a client of one, and
  opens receive streams only.

## 2. Boundaries

1. The process that holds the devices has no network.
2. A decoder, the program most exposed to hostile signals, reaches `dsp` and nothing
   else.
3. One process opens the database.
4. Nothing on a remote node listens on the network. The node dials in.
5. A radio's own interface is never published. rtl_tcp and SoapyRemote have no
   sign-in, so they are used only as a client, and only to listed addresses.

`api` sees the passwords and the session tokens of the people who use it, so it is
trusted with their rights. Accounts, tokens, nodes and legal switches need the
password again for that reason.

## 3. Threats

| Threat | Answer | What remains |
| --- | --- | --- |
| A decoder is taken over by a radio signal | No network, no devices, no keys, limits on memory and processes | It can send false results |
| `api` is taken over | It has no database and no devices; the most powerful actions need the password again | It can act as the people signed in at that time |
| Damaged or hostile records and frames | *Now*: one strict check for every format, tested with damaged and random input | |
| Text from the air that misleads a reader | *Now*: control characters, marks that reverse text and characters that nobody can see are refused in every text field | Look-alike letters, and a few rare marks |
| A false server or a false node | The node checks the server's certificate before it sends its one-time code; an administrator accepts each node | |
| A full disk | Limits by age and size; recording stops first | |

## 4. What is off at the start

| Class | Examples | At the start |
| --- | --- | --- |
| Signal facts | frequency, level, time | on, kept 30 days |
| Listening in bands for general reception | broadcast, amateur, citizens' band | on for operators |
| Beacon data | positions of aircraft and ships, weather sensors | off |
| Identifiers of people's things | tyre sensors, key fobs | left out; a switch keeps a keyed hash only |
| Message content | speech in other bands, pagers, aircraft text messages | off, and not available in a published version before the legal review |
| Recording | audio, samples | off; deleted after 7 days |

*Now*: only a beacon can be named as it was sent; every other class is named by a
keyed hash or not at all. The fields of a result hold numbers and single words, so a
sentence fits only into a result of the class *message*. Whether a *number* identifies
somebody cannot be seen from its form. The part that reads a decoder's output has to
know, and it comes with PR09.

No message content goes to MQTT, whatever is switched on.

## 5. The law in the United Kingdom

This is not legal advice. Section 48 of the Wireless Telegraphy Act 2006 is about
using radio equipment, without lawful authority, to learn the content, the sender or
the addressee of a message that one is not meant to receive, and about disclosing it.
How it applies to aircraft, ships, sensors and pagers **is not settled here**. It
belongs to the project's [legal review](../ROADMAP.md) before the first beta, with
the data protection assessment.
