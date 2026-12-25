# Meshtastic and LoRa: device design and research (DEV-06)

!!! info "Status: design, not yet implemented. Needs a contract change first"
    Facts are from the upstream protobuf definitions, firmware source and
    Python client on 24 December 2026. Nothing here has been run against hardware.

## 1. Summary

A Meshtastic radio reports the mesh around it: which nodes are heard, how
strongly, how many hops away, and what they choose to publish. That is a new
kind of data for this platform. Its interface is stable and meant for programs,
but it is **binary**, and every other board here speaks lines of text.

**Recommendation:** build it, receive only, after a transport that carries
frames exists.

## 2. Firmware and hardware

| Item | Value |
| --- | --- |
| Project | `meshtastic/firmware`, GPL-3.0; newest release seen is 2.8.3, an alpha (30 November) |
| Hardware | Many ESP32, nRF52840 and RP2040 boards with an SX126x or SX127x radio |
| Regional band | Set on the device. In the UK, `EU_868` |

## 3. The interface

- Each frame is `0x94 0xC3`, a two-byte big-endian length of at most 512, then a
  protobuf message. Anything between frames is debug text and is discarded.
- The host sends `ToRadio`; the radio sends `FromRadio`.
- Sending `want_config_id` makes the radio send its own details, settings and
  the nodes it knows, then a completion message, then packets as they are heard.
  A special value asks for the nodes only.
- An idle client is dropped after a time, so a heartbeat is needed. A heartbeat
  with nonce 1 makes the radio **transmit** its node details to the mesh. The
  adapter always uses 0.

### Licence

The protobuf definitions and the Python library are GPL-3.0, and this project
is Apache-2.0. Bundling either is not an option without a decision on the
project's licence. The adapter needs about a dozen fields from five messages,
so it gets a small decoder of its own, written from the wire format, with
strict limits on size and depth. That also avoids eight dependencies in the
image.

## 4. Capabilities and data

| Capability | Status | Behaviour |
| --- | --- | --- |
| `lora.listen` | **New**, passive | Nodes and packets as they are heard |
| `device.info` | Exists | Firmware version, hardware model, region |

Nothing is ever sent to the mesh: no text, position, trace route or
administration message. The encoder can build three messages only: the
configuration request, the heartbeat and the disconnect.

New observation kind `lora_node`: node number, names, hardware model, signal,
signal-to-noise ratio, hops, and whether it arrived through the internet
(`via_mqtt`), which must not count as heard locally.

## 5. Privacy

A mesh node is usually a person, with a name and often a position.

- Names and node numbers are hashed like any other address. The position a node
  publishes is not stored in the first version.
- **Message text is never kept.** A radio that holds a channel's key hands
  over decrypted messages. The decoder reads the port number and drops the
  content of everything but node details and telemetry.
- The configuration dump contains the channel keys and the Wi-Fi password. The
  adapter asks for nodes only, and skips configuration messages without decoding
  them.
- The capture tool must not be offered for this board: its redaction knows text
  lines and not binary frames.

Receiving a mesh one belongs to is ordinary use. Storing other people's node
details is processing of personal data and belongs in the DPIA.

## 6. The transport change

`Transport.lines()` yields text. The proposal is a second, narrow protocol,
`FrameTransport`, with `frames()` and `write_frame()`, implemented by the
existing serial transport with a different assembler. Sessions, budgets and
reconnection are reused. Encoding binary as text to fit `lines()` was rejected:
it hides the 512-byte limit and makes every error harder to find.

## 7. Identity and connection

- Identified when the first valid answer to the request arrives.
- To wake a sleeping radio, send 32 bytes of `0xC3` first, as the official
  client does.
- One client at a time: a radio in use by the Meshtastic integration cannot be
  used here. That integration may be the better choice for an operator who
  wants to send messages, and the page should say so.
- Host access: the chosen serial device, and nothing else.

## 8. Accepted when

- Damaged, truncated and oversized frames never raise and never stall the stream
  (property tests).
- A test asserts the complete list of messages the encoder can produce.
- Message text, keys and passwords appear in no event, log or error.

## 9. Open questions

| Question | For |
| --- | --- |
| Is a mesh view wanted at all, given Home Assistant's Meshtastic integration? | Owner |
| Which radio, and is it already in use? | Owner |
| Field numbers against the release in use | The build |
