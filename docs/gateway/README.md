# Gateway for remote devices

!!! info "Status: operating system built, link to the app not yet"
    The image was tested in a virtual machine only, never on a real PC. It guards
    USB devices but does not pass them on to the app: that is the next part.

A second small PC that holds the radios and serial boards which cannot be plugged into
the Home Assistant host. Why it is a machine of its own, and why it is built this way:
[ADR-0081](../architecture/decisions/0081-a-separate-debian-gateway-for-remote-devices.md).

## Who does what

| Part | Does | Does not |
| --- | --- | --- |
| Home Assistant | Orchestrates: dashboards, automations | Talk to the gateway |
| The Cookie Jar | Controls radios and devices, holds the attack interlocks | Trust what the gateway sends |
| Gateway | Brings remote serial and USB devices in, may refuse or stop | Decide or start anything |

## What you need

- An x86-64 PC with UEFI, 2 GB of memory, and inside it Ethernet and a disk of 8 GB or
  more. It uses neither disks nor network adapters on USB, so it cannot run from a stick.
- An SSH key. `ssh-keygen -t ed25519` makes one.
- A fixed address for the PC in your router's DHCP settings.

## Set it up

1. Get the image: build it as described in
   [gateway/README.md](https://github.com/infamousrusty/the-cookie-jar/blob/main/gateway/README.md),
   or take it from the artifacts of a run of the workflow "Gateway image" on `main`.
2. Copy `gateway/setup.example.toml` to `setup.toml`. Enter your public key and the
   network of the computer that you work on.
3. Start the PC from a live Linux on a USB stick and write the image. This deletes
   everything on that disk:

    ```bash
    sudo apt install mtools zstd
    sudo bash write-image.sh cookie-jar-gateway_0.1.0.raw.zst /dev/nvme0n1 setup.toml
    ```

4. Turn Secure Boot on in the firmware's settings, take the stick out and start.
5. After a minute: `ssh gateway@<address>`.

If it does not answer, put the disk into another computer. When something in
`setup.toml` was wrong, the reason is in `cookie-jar/setup-error.txt` on the first
partition.

## Use it

| To | Do |
| --- | --- |
| See what is plugged in | `sudo cookie-jar-usb list` |
| Let the gateway use a device | `sudo cookie-jar-usb admit <number>` |
| Block it again | `sudo cookie-jar-usb forget <number>` |
| See what the firewall stopped | `sudo nft list counters`, `sudo journalctl --dmesg --grep cookie-jar-` |
| See the last updates | `sudo journalctl --unit apt-daily-upgrade` |
| Change keys or networks, or get back in | Put a new `setup.toml` into the folder `cookie-jar` on the first partition and restart. On the running gateway that is `/efi/cookie-jar/` |

The numbers in the list are new after every change, so look before the next one.

A device with a serial number of its own is admitted in every socket. One without, or
with a very short one, is admitted in the socket that it is in now.

## What protects it

| Threat | Answer |
| --- | --- |
| Somebody on the network looks for a way in | One port, only for the named networks, only with a key |
| A service is taken over and calls home | Each user reaches only what its program needs, everything else is refused and logged |
| A board or stick turns into a keyboard, disk or network adapter | Everything is blocked until admitted, and these kinds even then. An adapter that does not say what it is can be admitted, but its driver does not load |
| A board changes what it is after it was admitted | The rule names the exact list of its functions, so it is blocked again |
| A changed start program | Secure Boot. It covers the shim, the boot loader and the kernel, **not** the initramfs and the start entry |
| An update breaks the start | Three tries, then the kernel before it |
| Known faults in Debian's packages | Updates every night, restart at 04:00 |

What remains:

- Whoever has the disk in their hands can read and change it. It is not encrypted,
  because the gateway has to start by itself.
- Until the first new kernel arrives there is only one. A power cut in the few seconds
  in which its start files are written can leave nothing to start. Then write the image
  again: apart from the admitted USB devices, everything is in your `setup.toml`.
- The gateway's own package does not update itself yet, see below. Debian's packages do.

## What follows

| Part | Brings |
| --- | --- |
| Link | The gateway signs in to the app. No port opens on the gateway for it |
| Ports | ser2net behind a guard that knows what may be sent to each device |
| App | Remote devices in the device list, like those on a cable |
| Attack commands | Off on the gateway too, until its owner allows them there for a limited time |
| Software radio | Receivers on the gateway |
| Release | A signed package archive and images with a release |
