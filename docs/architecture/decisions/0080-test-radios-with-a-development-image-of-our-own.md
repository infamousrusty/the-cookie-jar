---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0080. Test radios with a development image of our own

## Context and problem statement

Whether a board, a proxy or an adapter hears what it should can today only be
judged by whatever happens to be on air. A repeatable check needs a sender that
says what it sent. A transmitter in this project also needs limits that hold when
the rest of the system is wrong.

## Decision drivers

- A result that can be compared: what was sent against what was heard.
- No new way to disturb other people's devices.
- One image for each chip, for a person who flashes a board themselves.
- Rules that can be tested without a board.

## Considered options

- Use ESPHome's own Bluetooth advertising from a YAML file only.
- A firmware of our own on ESP-IDF, with its own Wi-Fi, provisioning and API.
- An engine of our own, inside an ESPHome external component.
- Generic traffic generators and packet injection tools.

## Decision outcome

Chosen option: an engine of our own in an ESPHome component. ESPHome brings Wi-Fi
set-up over USB, the encrypted API and the link to Home Assistant. The engine
decides what may be sent, and knows neither ESPHome nor a chip, so its limits are
tested on a computer.

- **One message.** `TEST`, a run and a number. No field takes other content.
- **Limits on the board.** 0 dBm, 60 seconds, 5 seconds between broadcasts, 30
  minutes in an hour, and a timer that does not depend on the main program.
- **Not connectable.** ESPHome's own call for manufacturer data makes the board
  connectable, so the component sets up its advertisement itself.
- **Nothing before a key.** A board refuses every test until Home Assistant has set
  an encryption key, which it takes only in the first 15 minutes after power-up.
- **Not over MQTT.** Tests start through Home Assistant's encrypted connection to
  the board, never from a topic.
- **No updates over Wi-Fi** until they are signed.
- **Separate from the everyday node.** A node that people rely on has no transmitter
  for tests in it.

### Consequences

- Good: a loss is a number that can be repeated, and a listener that was not
  listening is told apart from one that heard nothing.
- Good: the engine can later serve Wi-Fi frames and 802.15.4 with the same rules.
- Bad / trade-off: the finished image is under the GPL version 3, because it
  contains ESPHome. Our source stays under Apache-2.0.
- Bad / trade-off: a restart clears the hour's account and the runs seen, because
  they are kept in memory. Whoever can restart the board repeatedly can exceed the
  hourly limit, but not the power or the length of a broadcast.
- Security impact: whoever controls Home Assistant can make a board send the test
  message within these limits. Until a board has a key, anybody on the same network
  can be the first to give it one; the 15 minutes bound that.

## More information

- [Development image](../../development-image.md)
- `esphome/components/radio_test/`, `tests/firmware/radio_test/test_engine.cpp`
- [ADR-0005](0005-attack-command-gating.md) on attack commands, which this image
  does not have
