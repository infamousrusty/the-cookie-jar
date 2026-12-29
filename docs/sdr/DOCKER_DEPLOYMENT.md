# Run it with Docker

This page is for a machine of its own, without Home Assistant. For the radio inside The Cookie
Jar app, where the app does all of this, see [In the app](IN_THE_APP.md).

| What you need | |
| --- | --- |
| Machine | Linux, x86-64 or ARM64, 64 bits. The images are made for Debian 13 |
| Docker | Docker Engine 25 or newer with its Compose plugin, from [Docker's own packages](https://docs.docker.com/engine/install/debian/) |
| Rootless Docker, Podman | Not tried. The rights for a stick and the owners of the sockets are made for Docker as root |
| Disk | About 1 GB for the images, and what the [recordings](OPERATIONS.md#1-recordings) may take. If you build the images yourself, about 10 GB more, which `docker builder prune` gives back |

## 1. Start it

```bash
git clone https://github.com/infamousrusty/the-cookie-jar.git
cd the-cookie-jar
sudo sdr/host/install.sh          # rights for RTL-SDR sticks
cd sdr
docker compose up --build --detach --wait
docker compose exec controller sdrctl administrator alex
```

Then the [console](README.md#the-console) is at `http://localhost:8460` on this machine, and
`curl http://localhost:8460/api/v1/health` says whether the platform is ready. The first build
takes some minutes, because the radio libraries and the decoders are built from their sources.

`install.sh` makes a group `sdr-usb`, gives RTL-SDR sticks to it, keeps the television
driver of Linux away from them, and writes the number of the group to `sdr/.env`. If
another program on the machine uses such a stick by way of the group `plugdev`, its user
has to join `sdr-usb`. `install.sh --remove` takes everything back. A stick that is
plugged in then keeps its rights until it is pulled out. A machine without USB needs none
of this: the platform starts there as well, for radios in the network.

The commands on this page are for the folder `sdr/`, where Compose finds `.env`. This file
says which parts run. Each part beyond the first is a Compose file of its own:

| In `COMPOSE_FILE`, with colons between them | For |
| --- | --- |
| `compose.yaml` | The platform. It is what runs if the line is missing |
| `compose.https.yaml` | [Other machines](#2-reach-it-from-other-machines). `certificate.sh` adds it |
| `compose.serial.yaml` | An [ESP32 board](ESP32_INTEGRATION.md#2-set-up-a-board-with-the-ordinary-firmware) at a serial port |
| `compose.mqtt.yaml` | [A broker for MQTT](OPERATIONS.md#3-tell-a-broker-for-mqtt) |
| `compose.node.yaml` | Instead of `compose.yaml`: [a machine near the antenna](#3-a-machine-near-the-antenna) |

For example `COMPOSE_FILE=compose.yaml:compose.https.yaml:compose.mqtt.yaml`. If a command
names files with `-f`, this line does not count, and the parts that are not named stop.

## 2. Reach it from other machines

At the start the port is open to the machine itself only, because passwords would cross a
network without encryption. For a single visit a tunnel is enough:
`ssh -L 8460:localhost:8460 NAME@MACHINE`, and then `http://localhost:8460`.

For more than that it takes a certificate for the name or the IPv4 address by which the other
machines call this one:

```bash
sudo host/certificate.sh radio.home.arpa       # or 192.0.2.10
docker compose up --detach --wait
```

Then the platform is at `https://radio.home.arpa`, for this one name and with TLS 1.3 only. A
request for any other name is cut off.

**Trust it once.** The script makes an authority that signs this one certificate, deletes the
key of the authority, and prints a fingerprint. Take
`/etc/cookie-jar-sdr/tls/authority/ca.pem` to each device, compare the fingerprint, and add it
there as an authority for web sites. It is limited to this one name or address, and nobody has
its key any more, so it can vouch for nothing else. Do not click a warning away instead: it is how a false
server would look.

It ends after 825 days, the most that Apple's systems accept. Then run the script again,
restart `web` (`docker compose restart web`), and trust the new file. Machines that have joined
[need a new text](#3-a-machine-near-the-antenna) as well, because theirs has the old authority.

**A certificate that you have**, from a public authority or your own:

```bash
sudo host/certificate.sh radio.example.org fullchain.pem privkey.pem      # public
sudo host/certificate.sh radio.home.arpa certificate.pem key.pem ca.pem   # your authority
docker compose up --detach --wait && docker compose restart web
```

The first file has the certificate and after it those between it and the authority. The platform
renews nothing. Whoever renews it runs the same two lines afterwards.

| In `sdr/.env` | Meaning | Without it |
| --- | --- | --- |
| `SDR_HTTPS_PORT` | Port for other machines. Not 443 needs `:PORT` in every address | 443 |
| `SDR_HTTPS_ADDRESS` | The address of this machine at which the port is open | every address |
| `SDR_SITE`, `SDR_TLS_DIR`, `SDR_AUTHORITY` | Written by `certificate.sh` | no HTTPS |

!!! danger "A port that Docker opens passes by `ufw`"
    Docker lets traffic to its ports in before the rules of `ufw` are asked
    ([Docker's page about it](https://docs.docker.com/engine/network/packet-filtering-firewalls/#docker-and-ufw)).
    So `ufw deny 443` closes nothing here. Set `SDR_HTTPS_ADDRESS` to the address in the network
    that shall reach the platform. **Do not forward the port at your router.** The platform is
    made for your own network. From elsewhere use a VPN into it, such as WireGuard.

There is no way from HTTP to HTTPS and no `Strict-Transport-Security`: that rule would count for
every port of the name, and close Home Assistant at `http://NAME:8123` on the same machine.
`host/certificate.sh --remove` switches HTTPS off and deletes certificate and key.

## 3. A machine near the antenna

A second machine can have the radios and work their samples out, while everything else is at the
platform. The platform needs [HTTPS](#2-reach-it-from-other-machines) for it, or it is the
[radio inside the app](IN_THE_APP.md#3-radios-on-other-machines). On the second machine:

```bash
git clone https://github.com/infamousrusty/the-cookie-jar.git
cd the-cookie-jar
sudo sdr/host/install.sh
cd sdr
echo COMPOSE_FILE=compose.node.yaml >> .env
docker compose build
docker compose run --rm uplink sdrctl join
docker compose up --detach --wait
```

`join` asks for the text that the console makes under *Hardware*, *Add a machine*. It works once
and for 15 minutes, and has the authority of the certificate in it. Then an administrator lets the
machine in at the same place. No port is open on the second machine: it calls the platform, over
one connection.

Both sides should have the same version. After an update of one, update the other.

## 4. Settings

They are lines in `sdr/.env`, and count after `docker compose up --detach`.

| In `sdr/.env` | Meaning | Without it |
| --- | --- | --- |
| `COMPOSE_FILE` | [Which parts run](#1-start-it) | `compose.yaml` |
| `SDR_USB_GROUP` | Number of the group that owns the sticks. Written by `install.sh` | no stick can be opened |
| `SDR_PORT` | Port on this machine | 8460 |
| `SDR_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING` or `ERROR` | `INFO` |
| `SDR_LOG_FORMAT` | `json` for one object in each line, or `text` | `json` |
| `SDR_DRIVERS` | Drivers for sticks and boards, the first choice first | `rtlsdr,soapy`, and `espsdr` with `compose.serial.yaml` |
| `SDR_USB_SOAPY` | What `soapy` looks for besides sticks at this machine, such as `driver=espsdr,usb=1` | sticks only |
| `SDR_SERIAL_DEVICE` | With `compose.serial.yaml`: the port of an [ESP32 board](ESP32_INTEGRATION.md), such as `/dev/serial/by-id/…` | Compose says that it is missing |
| `SDR_SERIAL_GROUP` | Number of the group that this port belongs to | 20, which is `dialout` in Debian |
| `COMPOSE_PROFILES` | `network` starts `agent-net`, for radios in the network | it does not start |
| `SDR_AGENTS` | `agent,agent-net` if both run | `agent` |
| `SDR_NET_DRIVERS` | Drivers for radios in the network | `rtltcp,soapy` |
| `SDR_RTLTCP`, `SDR_SOAPY` | [Their addresses](API_REFERENCE.md#11-try-it-without-docker-and-without-a-radio) | none |
| `SDR_IMAGES`, `SDR_VERSION`, `SDR_PULL` | [Images that are published](#7-images-that-are-published) | images that are built here |

Those of HTTPS are [above](#2-reach-it-from-other-machines), and those of the broker under
[Operations](OPERATIONS.md#3-tell-a-broker-for-mqtt).

## 5. Look after it

**Is it well?** `docker compose ps` shows for each container whether its program still answers.
Docker asks once a minute. A program that ends is started again by Docker; one that hangs is
shown as `unhealthy` and stays, so that somebody can look at it.
`GET /api/v1/health` says it for the platform as a whole, and
[numbers for Prometheus](OPERATIONS.md#2-numbers-for-prometheus) say it for a graph.

**What does it say?** `docker compose logs --follow --since 1h agent`. The lines are JSON. Docker
keeps 30 MB for each container. Who did what is not there but in the audit log, in the console.

**What may it take?** Each container has a limit, and Docker ends the program that goes beyond:

| Container | Memory | Processes and threads |
| --- | --- | --- |
| `agent`, `agent-net` | 768 MB | 256 |
| `controller`, `api`, `scanner`, `dsp`, `web`, `uplink`, `mqtt` | 256 MB | 64 |
| `decoder-rtl433`, `decoder-adsb`, `decoder-ais`, `decoder-aprs` | 512 MB | 128 |
| `decoder-lora` | 1 GB | 64 |

They take that much only if something goes wrong. What signal processing takes of the processor is
in [Signal processing](DSP_PIPELINE.md#8-what-it-takes).

**Remove it.** `docker compose down` removes the containers and keeps the data.
`docker compose down --volumes` deletes **accounts, settings, recordings and the backups on this
machine** as well. Then `sudo host/certificate.sh --remove` and `sudo host/install.sh --remove`.

## 6. Backups, updates and the way back

### Make a backup

Accounts, settings, bookmarks, plans, scan profiles and the lists are in one database, in the
volume `state`. A copy of the volume while the platform runs can be a broken one. This makes a whole
one, while everything goes on:

```bash
(umask 077 && docker compose exec -T controller sdrctl backup - > sdr-$(date +%F).db)
```

If the command fails, the file is worth nothing, and nothing is left at the platform either. A backup has no sign-ins, and passwords only as
[scrypt](SECURITY.md#3-threats), but it has names, the audit log and what was heard. So keep it like
a file with passwords, encrypted, and **on another machine**. Recordings are not in it
([why](OPERATIONS.md#1-recordings)).

For every night, as `/etc/cron.daily/cookie-jar-sdr` with `chmod 755`, with your own folders:

```bash
#!/bin/bash
set -euo pipefail
umask 077
cd /opt/the-cookie-jar/sdr
to=/var/backups/cookie-jar-sdr
mkdir -p "$to"
new=$(mktemp "$to/unfinished.XXXXXX")
trap 'rm -f "$new"' EXIT
docker compose exec -T controller sdrctl backup - > "$new"
mv "$new" "$to/sdr-$(date +%F).db"
find "$to" -name 'sdr-*.db' -mtime +30 -delete
```

There is no backup by way of the network: a page or a stolen session could take everything with
it at once.

### Put it back, also on another machine

Set the new machine up as [above](#1-start-it), without the account. Then:

```bash
docker compose stop controller
docker compose run --rm -T controller sdrctl restore - < sdr-2026-12-28.db
docker compose up --detach --wait
```

What was there before stays beside it, as `replaced-….db`. Then
[look at what a restore changes](API_REFERENCE.md#10-on-the-machine-itself): everybody signs in
again, programs need new tokens, other machines wait to be let in, the notices have to be accepted
again, and whoever was shut out since the backup is in again. A radio is known by its serial number,
so the same stick has its name and settings at the new machine. The certificate is not in the
backup: run [`certificate.sh`](#2-reach-it-from-other-machines) there.

Try it once, before you need it.

### Update

```bash
(umask 077 && docker compose exec -T controller sdrctl backup - > before-update.db)
git pull --ff-only
docker compose up --build --detach --wait
```

With published images, set the new `SDR_VERSION` in place of the build, and check out the tag of the
same release (`git fetch --tags && git checkout v…`), because the Compose files belong to it. Radios
that play are closed for some seconds, and scans go on afterwards. If the new version changes the database, the controller
writes a backup first, on its own, in the folder `backups` of the volume.

### Go back

An older version does not open a database that a newer one has changed: the controller says so and
ends. So the way back is the older version **and** the backup from before:

```bash
git checkout v…                       # the version that ran before
docker compose stop
docker compose build                  # or SDR_VERSION, with published images
docker compose run --rm -T controller sdrctl restore - < before-update.db
docker compose up --detach --wait
```

What was changed in between is gone.

### When something is broken

| What you see | What to do |
| --- | --- |
| `controller` ends again and again, and speaks of a damaged database | `docker compose stop controller`, then put a backup back. `docker compose run --rm controller ls /var/lib/sdr/backups` shows those that the platform has written itself; `sdrctl restore /var/lib/sdr/backups/NAME` takes one |
| Nobody has the password of an administrator any more | `docker compose exec controller sdrctl administrator NAME` gives a new one |
| A stick is not there | `ls -ln /dev/bus/usb/*/*` must show the group from `SDR_USB_GROUP`. Otherwise run `install.sh` again. Then `docker compose exec agent sdrctl probe` |
| `unhealthy` | `docker compose logs NAME`, then `docker compose restart NAME` |
| The disk is full | Reading goes on and changes are refused. Delete recordings in the console, or lower [their limit](OPERATIONS.md#1-recordings) |
| `web` does not start after `certificate.sh` | Its log names the file. Run the script again: it writes only files that belong together |

## 7. Images that are published

!!! warning "None yet"
    The images are published with a release of this repository once its owner has switched that on
    (the repository variable `PUBLISH_SDR_IMAGES`). Until then, build them as above.

Five images, each for x86-64 and ARM64, with the version of the release and no `latest`:

| Image | In it | Licence of the whole |
| --- | --- | --- |
| `ghcr.io/infamousrusty/cookie-jar-sdr` | `controller`, `api`, `scanner`, `dsp`, `uplink` | Apache-2.0, on Debian |
| `…-agent` | The radio libraries | GPL-3.0 |
| `…-decoders` | The decoders | GPL-3.0 |
| `…-mqtt` | What tells a broker | Apache-2.0, on Debian; paho-mqtt under the EDL-1.0 |
| `…-web` | The web server, Caddy, and nothing else | Apache-2.0, with modules under other free licences |

Every one has a list of its exact sources in `/opt/sdr/share/sources`. What is under the GPL there
and is not from Debian lies beside the list as an archive.

To use them, check out the release and write to `sdr/.env`:

```bash
SDR_IMAGES=ghcr.io/infamousrusty/
SDR_VERSION=1.2.3
SDR_PULL=missing
```

Then `docker compose up --detach --wait`, without `--build`.

**Verify them first**, with [Cosign](https://docs.sigstore.dev/cosign/system_config/installation/)
3 or newer. The signature says that the workflow of this repository has built the image, from
`main`:

```bash
version=1.2.3
for image in cookie-jar-sdr{,-agent,-decoders,-mqtt,-web}; do
  cosign verify "ghcr.io/infamousrusty/$image:$version" \
    --certificate-identity https://github.com/infamousrusty/the-cookie-jar/.github/workflows/sdr-images.yml@refs/heads/main \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com > /dev/null || break
done
```

Before an image is published it is built twice, once on each kind of processor. There it goes
through [all tests in containers](TESTING.md#1-what-is-tested-now), and a scan for known faults.
SBOM and provenance are in the index
(`docker buildx imagetools inspect IMAGE --format '{{ json .SBOM }}'`).
