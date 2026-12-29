# Device lines: JSON by schema version

A small JSON format, one object a line, that any firmware or script can print. The receiver
reads it as a file and as [live data](live-data.md); it means the same either way.

!!! info "Status"
    Read by the receiver as described here. The [gateway firmware](bluetooth-gateway.md) that
    is to print it, and its use on a cable, are designs.

## 1. An example

```json
{"schema":"cookiejar.lines","v":1,"t":"hello","fw":"gateway","ver":"0.1.0","board":"esp32c6"}
{"t":"wifi","ms":15230,"mac":"02:00:00:00:00:01","ssid_hex":"6578616d706c65","rssi":-61,"ch":36,"auth":"WPA2_PSK"}
{"t":"ble","ms":15310,"mac":"02:00:00:00:00:02","name_hex":"","rssi":-78,"addr_type":"random"}
{"t":"status","ms":60000,"dropped":0}
```

## 2. The format

The first line is `hello`. It names the schema and its version, and may say what sends:
`fw`, `ver`, `board`, and with `ts` when the count of `ms` began.
A device without a clock that [sends while it listens](live-data.md) says there with `ms` how far
its count is, and the receiver works out the rest.

Each line after it is something that was heard:

| `t` | What | Needs | May have |
| --- | --- | --- | --- |
| `wifi` | A Wi-Fi network | `mac` | `ssid_hex`, `ch`, `auth` |
| `ble` | A Bluetooth device | `mac` or `id` | `name_hex`, `addr_type`, `classic`, `company`, `uuids` (with commas, 16 at most), `data_hex` (what follows the company's number in the maker's data), `found` |
| `zigbee` | A device or network of 802.15.4: Zigbee, Thread | `mac` (eight bytes) or `id` | `net`, `ch`, `encrypted` |
| `find` | What a scan was looking for | `mac`, `id` or `name_hex` | `radio` (`wifi`, `ble`), `ch`, `found`, `how` |
| `sensor` | A sensor on 433 or 868 MHz | `model` | `id`, `ch`, `khz`, `dbfs`, `readings`: up to 16 numbers with their names |
| `aircraft` | An aircraft (ADS-B) | `id`, six hexadecimal digits | the fields below |
| `ship` | A ship (AIS) | `id`, nine digits | the fields below |
| `station` | An amateur radio station (APRS) | `id`, its call sign | the fields below |

The last three can have `name_hex`, `dbfs`, `khz`, `alt_ft`, `knots`, `track`, `squawk`, and
`at_lat` and `at_lon`: **where it says it is**, which is not where it was heard.

Every kind can have:

| Field | |
| --- | --- |
| `ts` | When, in milliseconds since 1970, for a sender with a clock |
| `ms` | Or milliseconds since its start |
| `rssi` | The signal in dBm, a whole number |
| `n` | How often it was heard, if the line stands for more than one time |
| `lat`, `lon`, `acc` | Where the **sender** was, and to how many metres that is right. No position without `acc` |

`status` and `error` are what a device says of itself. They are not stored.

Rules:

- **Names are the hexadecimal digits of their bytes.** So a name taken from the air cannot
  end the line or imitate another field.
- `found` is a category of the index, such as `AIRTAG` or `FLOCK_CAMERA`: capital letters,
  digits and `_`.
- A sender gives addresses as it heard them, and does not hash them on its own: its hashes
  would match nothing else.
- At most 1,024 bytes a line. No name twice in an object.
- A field that is not listed is left out. A field with something else in it than it may have
  takes its line with it, and no other. `skipped` counts those lines, and those of a kind that
  is not known.

## 3. Versions

- Within a version, changes only add. Unknown fields are ignored, unknown line
  types are counted and dropped
  ([ADR-0024](../architecture/decisions/0024-contract-versioning.md)).
- An unknown schema or version is **refused with a clear message**. Nothing is
  guessed.
- Version 2 would get its own decoder beside version 1.

## 4. Other people's JSON

Some tools print JSON of their own. Each gets a named decoder in the same table:

| Schema | Source | Status |
| --- | --- | --- |
| `cookiejar.lines` 1 | Own scripts and boards, the app itself | This page |
| `biscuit-observations` 1 | Biscuit export | Exists in the receiver |
| `evil-m5.wifi` | Evil-M5 console | [DEV-04](../devices/evil-m5.md) |
| `readsb.aircraft`, `rtl_433` | SDR decoders | [SDR](sdr.md) |

When a format does not name itself, the operator chooses it. The app does not
recognise a format by its shape on a live link. The receiver's existing upload
route does accept plain lists of records, and that stays as it is.

Decoders are part of the repository, reviewed and tested. The app does not load
decoders or mappings from elsewhere at run time.
