# The Cookie Jar gateway

A small Debian for one machine with one job: to hold radios and serial devices that
are not plugged into the Home Assistant host. Home Assistant and The Cookie Jar stay
where they are. The app controls; this machine only brings devices in.

**So far: the operating system and the serial devices.** It starts, keeps itself up to
date, guards its USB sockets and decides what a serial board may be sent, but it does not
talk to the app yet. That follows in the order given in
[the documentation](../docs/gateway/README.md).

| Folder or file | What it holds |
| --- | --- |
| `package/root/` | The Debian package `cookie-jar-gateway-os`: the settings of the machine |
| `package/serial/` | The Debian package `cookie-jar-gateway-serial`: ser2net and the guard in front of it |
| `image/` | The disk image: Debian 13, these packages, and what is tied to the disk, built with mkosi |
| `tests/unit/` | Tests of the set-up file, the USB rules and the guard, without a machine |
| `tests/image/` | The image in a virtual machine: scanned, updated, broken, repaired |
| `setup.example.toml` | Who may sign in, and from where |
| `write-image.sh` | Writes the image to a disk, with your set-up file |

## Build

[mkosi](https://github.com/systemd/mkosi) 27.1 is needed, from its repository, and
`debian-archive-keyring`. It fetches everything else, for x86-64 only:

```bash
cd gateway/image
mkosi build
```

The result is in `mkosi.output/`: the image, its checksum, a manifest that names every
package with its version, and the two Debian packages.

## Test

```bash
python -m pytest --config-file=/dev/null gateway/tests/unit
sudo gateway/tests/image/run.sh gateway/image/mkosi.output/cookie-jar-gateway_*.raw.zst
```

The first one needs `aiohttp` 3.11.16, the version of Debian 13. The second one needs the programs named at its beginning. It starts the image with
Secure Boot on, in a network of its own.
