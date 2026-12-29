# The Cookie Jar gateway

A small Debian for one machine with one job: to hold radios and serial devices that
are not plugged into the Home Assistant host. Home Assistant and The Cookie Jar stay
where they are. The app controls; this machine only brings devices in.

It starts, keeps itself up to date, guards its USB sockets, decides what a serial board may
be sent, works out what a radio stick receives, and brings both to the app. How to set it up
and what it has been tried on: [the documentation](../docs/gateway/README.md).

| Folder or file | What it holds |
| --- | --- |
| `package/root/` | The Debian package `cookie-jar-gateway-os`: the settings of the machine |
| `package/serial/` | The Debian package `cookie-jar-gateway-serial`: ser2net and the guard in front of it |
| `package/link/` | The Debian package `cookie-jar-gateway-link`: joins the app and holds the connection to it. The radio platform's `sdr/cookie_jar_sdr` goes into it |
| `package/radio/` | The Debian package `cookie-jar-gateway-radio`: opens RTL-SDR sticks and works out what they receive. The programs are the radio platform's, from the package above |
| `native/` | Fetches the source of librtlsdr, the one library that is built here |
| `image/` | The disk image: Debian 13, these packages, and what is tied to the disk, built with mkosi |
| `tests/unit/` | Tests of the set-up file, the USB rules and the guard, without a machine |
| `tests/image/` | The image in a virtual machine: scanned, updated, broken, repaired, with simulated boards and a simulated radio stick |
| `setup.example.toml` | Who may sign in, and from where |
| `write-image.sh` | Writes the image to a disk, with your set-up file |
| `pack.sh` | Packs what was built into the one file that a release has |

## Build

[mkosi](https://github.com/systemd/mkosi) 27.1 is needed, from its repository, and
`debian-archive-keyring`. It fetches everything else, for x86-64 only:

```bash
cd gateway/image
mkosi build
```

The result is in `mkosi.output/`: the image, its checksum, a manifest that names every
package with its version, and the four Debian packages. They have the version of The Cookie
Jar, which its release stamps into `image/mkosi.conf`. `gateway/pack.sh .` packs them like a
release does.

## Test

```bash
python -m pytest --config-file=/dev/null gateway/tests/unit
sudo gateway/tests/image/run.sh gateway/image/mkosi.output/cookie-jar-gateway_*.raw.zst
```

The first one needs `aiohttp` 3.11.16, the version of Debian 13. The second one needs the
programs named at its beginning. It starts the image with Secure Boot on, in a network of its
own.
