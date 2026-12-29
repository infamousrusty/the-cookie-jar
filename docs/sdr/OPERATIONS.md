# Operations

This page is about what the platform keeps and what it tells other programs. Starting it, HTTPS,
backups, updates and what to do when something is broken are in
[Run it with Docker](DOCKER_DEPLOYMENT.md), and for the app in
[In the app](IN_THE_APP.md#6-settings-backups-and-faults).

## 1. Recordings

A recording is a channel of a radio that is open: its sound, or its samples. An operator starts
it at the console of the radio with *Record*, with `POST /recordings`, or lets a scan record the
signals that it stays with. It changes nothing at the radio and needs no reservation.

Four things have to be so, and they are asked again whenever one of them may have changed:

1. An administrator has accepted the notice about recording, and the one about listening.
2. The band plan in use says that the band is meant for everybody, over the whole width.
3. Whoever has started it is an operator still.
4. There is room.

| | |
| --- | --- |
| Sound | WAV, 16 bits: about 1.4 MB for a minute of speech, and 5.8 MB for a minute of VHF radio |
| Samples of a channel | An archive after [SigMF](https://sigmf.org), with frequency, rate and time in it. 200 kHz at most, and about 58 MB for a minute of that |
| Length | 10 minutes if nobody says anything, 6 hours at most, and 2 GiB for one file |
| At the same time | 8 |
| Kept | 7 days. `recording_days` allows 1 to 365 |
| Room for all of them | 2,000 MB. `recordings_mb` allows 10 to 10,000,000. 512 MB of the disk always stay free, and there are 5,000 files at most |

`recording_days` counts for the recordings that there are already as well. A shorter time
deletes those that are older within a minute, for good.

- **What is not heard is silence.** Lost samples, or a radio that is tuned away for a moment, do
  not make the file shorter. `lost_samples` says how much of it that is. After ten seconds
  without anything the recording ends as `partial`. If the radio was closed, the reason is
  `not_running`, if it was tuned to another place, `out_of_range`, and otherwise
  `nothing_came`.
- **A disk that holds up everything has limits.** What waits for it takes 16 MB at most for one
  recording and 64 MB for all. What comes then is silence. A file that could not be finished is
  tried again every minute and after a start, and cannot be fetched before that.
- **A break costs little.** If the platform is killed, the recording is made whole at the next
  start, as `partial`, and what came in the last quarter of a second is missing. If the power
  goes, it can be what the system had not brought to the disk yet, half a minute as a rule.
- **Who made it, and who fetched it, is in the audit log.** The list of recordings keeps a
  line about each deleted one for as long as the audit log lasts.
- An operator deletes their own recordings, an administrator every one. When the time is over,
  the file goes within a minute. It is deleted and not overwritten: on many disks, and on all
  with flash memory, overwriting would prove nothing.
- The files are not encrypted by the platform. They lie in the volume `state`, in `recordings/`,
  readable by the user of the controller alone. If the disk can be stolen, encrypt the disk.

| `reason` | Meaning |
| --- | --- |
| `nothing_came` | Nothing came from the radio for a while. Its machine may have been away |
| `other_rate` | The radio was set to another rate, and a file has only one |
| `largest_file` | The file has reached the largest size that there is |

Besides these a `reason` can be an [error code](DATA_SCHEMAS.md#6-error-codes), such as
`notice_needed` when the notice was withdrawn, or `storage_full`.

**Backups.** `sdrctl backup` holds the list of recordings and not the files. That is on purpose: a
recording that is deleted after seven days would go on in every backup. Whoever wants to
keep one fetches it.

!!! danger "After a restore, files that the backup does not know are deleted"
    The list and the files are brought together at every start. A recording that was made after
    the backup is not in its list, so its file goes: nobody could say any more when it has to be
    deleted. Fetch what you need from `recordings/` before you restore. If you copy files
    there by hand, they are deleted as well.

## 2. Numbers for Prometheus

`GET /api/v1/metrics` gives them, in the text format of
[Prometheus](https://prometheus.io/docs/instrumenting/exposition_formats/). It needs a token
of the role *viewer*, which an administrator makes with `POST /tokens`. There is no second port.

```yaml
scrape_configs:
  - job_name: cookie-jar-sdr
    metrics_path: /api/v1/metrics
    scrape_interval: 30s
    authorization:
      credentials_file: /etc/prometheus/cookie-jar-sdr.token
    static_configs:
      - targets: ["localhost:8460"]
```

They say how the platform does. What was heard, and where, is not among them.

| Name, after `cookie_jar_sdr_` | What it is |
| --- | --- |
| `info` | 1, with the version that runs |
| `node_connected` | Whether a machine with radios is connected |
| `radio_connected`, `radio_open` | Whether a radio is there, and whether it is open |
| `radio_level_dbfs`, `radio_overload` | How strong everything is that it gives, and whether that is too much |
| `radio_load` | The part of its time that the work for this radio takes. Near 1, samples are lost |
| `radio_dropped_total` | Samples thrown away since the radio was opened, because something was slow |
| `radio_missing_total` | Samples that never came, by the clock: an estimate |
| `radio_skipped_frames_total` | Spectra that could not be sent in time |
| `scans` | Scans that have not ended, by state |
| `decoder_running` | Whether a decoder is at work |
| `decoder_results_total`, `decoder_refused_total`, `decoder_lost_samples_total`, `decoder_restarts_total` | What a decoder has said, what of it was too much or damaged, what it has missed, and how often it was started again |
| `decoder_reception_messages`, `decoder_reception_positions`, `decoder_reception_senders`, `decoder_reception_too_strong`, `decoder_reception_signal_dbfs`, `decoder_reception_noise_dbfs` | [How well](DECODER_PLUGINS.md#how-well-aircraft-are-received) a decoder of aircraft receives, in the last minute |
| `recordings_running` | Recordings that have not ended |
| `recordings_bytes`, `recordings_limit_bytes`, `disk_free_bytes` | The room that they take and may take, and what is free on the disk |

Worth an alarm:

```yaml
groups:
  - name: cookie-jar-sdr
    rules:
      - alert: RadioLosesSamples
        expr: rate(cookie_jar_sdr_radio_dropped_total[5m]) > 0
        for: 10m
      - alert: RadioIsGone
        expr: cookie_jar_sdr_radio_connected == 0
        for: 5m
      - alert: RecordingsAreFull
        expr: cookie_jar_sdr_recordings_bytes / cookie_jar_sdr_recordings_limit_bytes > 0.9
      - alert: PlatformDoesNotAnswer
        expr: up{job="cookie-jar-sdr"} == 0
        for: 5m
```

`GET /health` needs no sign-in, and says only whether the platform works. For the health of the
containers there is `docker compose ps`.

## 3. Tell a broker for MQTT

A service of its own, `mqtt`, tells a broker what the platform hears, for home automation and
for programs of yours. It is not there unless you add `sdr/compose.mqtt.yaml`:

```bash
sudo install -d -o 7116 -g 7116 -m 0500 /etc/cookie-jar-sdr/mqtt
sudo install -o 7116 -g 7116 -m 0400 password ca.pem /etc/cookie-jar-sdr/mqtt/
```

Then add `compose.mqtt.yaml` to `COMPOSE_FILE` in `sdr/.env`
([how](DOCKER_DEPLOYMENT.md#1-start-it)) and run `docker compose up --build --detach` in `sdr/`.

| In `sdr/.env` | Meaning | Without it |
| --- | --- | --- |
| `SDR_MQTT_HOST` | The broker, by the name that is in its certificate | Compose says that it is missing |
| `SDR_MQTT_DIR` | A folder with `password` and, if the certificate of the broker is not from a public authority, `ca.pem` | Compose says that it is missing |
| `SDR_MQTT_USER` | The name at the broker | no name and no password |
| `SDR_MQTT_TLS` | `off` for a broker without encryption. The password then crosses the network as it is | `on` |
| `SDR_MQTT_PORT` | Its port | 8883, or 1883 without encryption |
| `SDR_MQTT_PREFIX` | How the topics begin, one to four words with a `/` between them | `cookie-jar-sdr` |

| Topic, after the prefix | What it holds | Kept by the broker |
| --- | --- | --- |
| `status` | `online` or `offline`. It says `offline` as well if the controller is away, or if this service has died | yes |
| `state` | All machines and radios as they are now, and how many scans and recordings go on. At every change | yes |
| `signals` | A signal that a scan has found, when it begins and once more when it has ended | no |
| `scans` | A scan, whenever its state changes | no |
| `recordings` | A recording, whenever its state changes. Not the recording itself | no |
| `readings` | What a weather or garden sensor has measured, and how a LoRa transmission was sent | no |

The messages are JSON, and their schema is
[mqtt-messages.v1.schema.json](schemas/mqtt-messages.v1.schema.json).

**What never goes there:** sound, samples, spectra, texts, positions, who has done what, and
anything about aircraft, ships and amateur stations. A sensor has the same code as in the
console, and not its number. Everybody who can read at the broker can read these topics, and a
list of signals can say when somebody uses their radio. So give the platform a name of its own
at the broker, and let nobody read there who may not. In Mosquitto:

```text
user sdr
topic write cookie-jar-sdr/#

user home-automation
topic read cookie-jar-sdr/#
```

- The service subscribes to nothing, and there is no command that could come from the broker.
- While the broker is away, up to 1,000 messages wait. What comes after them is lost, and the
  log says how many. The state is sent anew, so it is right again at once.
- A message can arrive twice. `event_id`, `job_id` and `recording_id` tell.

There is no entry for Home Assistant's own discovery yet, and the app does not offer this
service: the radio inside it is on its pages.
