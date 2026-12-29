# Gateway for remote devices

!!! info "Status: works in tests, not tried on real hardware"
    The image was tested in a virtual machine with simulated boards and a simulated
    radio stick only, never on a real PC. Serial boards and RTL-SDR sticks of a gateway can
    be used in the app. Other receivers cannot.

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

- For the gateway, an x86-64 PC with UEFI, 2 GB of memory, and inside it Ethernet and a disk
  of 8 GB or more. It uses neither disks nor network adapters on USB, so it cannot run from a
  stick. A virtual machine with UEFI does as well, where the host has the devices.
- The Cookie Jar in Home Assistant, in the same version as the gateway.
- An SSH key. `ssh-keygen -t ed25519` makes one, and its public half is in the file that ends
  in `.pub`.
- A fixed address for the gateway in your router's DHCP settings.

## 1. Get it

On a Linux computer, on the live Linux of the PC or on the Proxmox host. `VERSION` is the one
that the app shows on its page Overview:

```bash
VERSION=1.0.0-alpha.11
FROM="https://github.com/infamousrusty/the-cookie-jar/releases/download/v$VERSION"
curl --fail --location --remote-name-all "$FROM/cookie-jar-gateway_$VERSION.tar" "$FROM/SHA256SUMS"
sha256sum --check --ignore-missing SHA256SUMS
tar --extract --file "cookie-jar-gateway_$VERSION.tar"
cd cookie-jar-gateway
cp setup.example.toml setup.toml
```

It has to say `OK`. [SECURITY.md](https://github.com/infamousrusty/the-cookie-jar/blob/main/SECURITY.md)
says how to check as well who built it. A release from before this file existed has no
gateway; [gateway/README.md](https://github.com/infamousrusty/the-cookie-jar/blob/main/gateway/README.md)
says how to build one.

Open `setup.toml` in an editor. Enter your public key, and the network of the computer that
you work on.

## 2. Start it

### On a small PC

Start the PC from a live Linux on a USB stick, and write the image from there. This deletes
everything on that disk:

```bash
sudo apt install mtools zstd
lsblk
sudo bash write-image.sh cookie-jar-gateway_*.raw.zst /dev/nvme0n1 setup.toml
```

`lsblk` shows the name of the disk. Then turn Secure Boot on in the firmware's settings, take
the stick out and start.

### As a virtual machine

It needs UEFI, and a disk and network card of an ordinary kind: virtio, SATA or NVMe, and
virtio, `e1000` or `vmxnet3`. Make a disk with your set-up file in it:

```bash
sudo apt install mtools qemu-utils zstd   # on Proxmox: apt install mtools
bash write-image.sh cookie-jar-gateway_*.raw.zst gateway.qcow2 setup.toml
```

On Proxmox VE, with `900` as a free number, `local-lvm` as the storage and `vmbr0` as the
network:

```bash
qm create 900 --name cookie-jar-gateway --ostype l26 --machine q35 --bios ovmf \
  --cpu host --cores 2 --memory 2048 --tablet 0 --serial0 socket \
  --scsihw virtio-scsi-single --net0 virtio,bridge=vmbr0
qm set 900 --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=1
qm set 900 --scsi0 local-lvm:0,import-from="$PWD/gateway.qcow2",discard=on
qm set 900 --boot order=scsi0
qm start 900
```

`pre-enrolled-keys=1` is what turns Secure Boot on. Give the machine a board or a stick of
the host with `lsusb` and `qm set 900 --usb0 host=<number from lsusb>`. A board that is passed
on by its number goes to the machine wherever it is plugged in.

Do not pass on what Home Assistant's own machine uses: a USB device belongs to one of them.

## 3. Sign in

After a minute: `ssh gateway@<address>`.

If it does not answer, look at its screen. When something in `setup.toml` was wrong, the
reason is there, and in `cookie-jar/setup-error.txt` on the first partition of the disk.

## 4. Join the app

1. In the app, under Radio, Set up, Radios on other machines, open the port. The gateway
   comes in through this gate of the radio, also when it brings no radio. The app starts
   again. Then, under Radio, Hardware, Machines, add a machine. The app shows a text that
   works once.
2. On the gateway: `sudo cookie-jar-link join`, and paste the text. It is not shown.
3. Let the gateway in at the same place in the app.

The text names the app's address, so use one that the gateway can reach and that stays.
Names that end in `.local` do not work here. If joining says that the certificate is not
valid by the clock, look at `timedatectl` on the gateway: it takes its time from the network
once it can reach a time server. After a change of the address or of the
app's certificate, `sudo cookie-jar-link leave` and join again.

After Home Assistant was restored from a backup, let the gateway in once more in the app. It
does not have to join again.

## 5. Use what is plugged in

Everything on USB is blocked until you admit it: `sudo cookie-jar-usb list`, then
`sudo cookie-jar-usb admit <number>`.

### A serial board

1. In the app, under Devices, Add a board, look for boards. The board is listed with the
   name of the gateway.
2. Ask it who it is, and add it. From then on it is used like a board on a cable. Through a
   gateway the app only receives.

When the way between gateway and app breaks for less than half a minute, a scan goes on
and nothing is lost. After that the gateway tells the board to stop. The app starts the
scan again when the gateway is back.

A gateway that was removed from the app and joins again is a new machine to it. Add its
boards again then.

### An RTL-SDR stick

In the app, under Radio, Hardware, it appears by itself with the name of the gateway. From
then on it is used like a stick on the host.

The gateway works the samples out itself, so only what the app asks for goes over the
network: spectra, sound and levels.
[ADR-0085](../architecture/decisions/0085-work-out-radio-samples-on-the-gateway.md) says why.

## 6. Keep it up to date

Debian's packages, with the kernel, update themselves every night. The gateway's own four come
with a release of The Cookie Jar. After an update of the app, get the file of its version as
above, and from the folder that was unpacked:

```bash
scp -r packages gateway@<address>:
ssh -t gateway@<address> "sudo apt install ./packages/*.deb && sudo systemctl reboot"
```

The gateway stays joined and keeps what you admitted. A new image is needed only for a new
Debian, or when a gateway no longer starts. Then join again and admit the devices again.

## Commands

| To | Do |
| --- | --- |
| See what is plugged in | `sudo cookie-jar-usb list` |
| Let the gateway use a device | `sudo cookie-jar-usb admit <number>` |
| Block it again | `sudo cookie-jar-usb forget <number>` |
| See the serial devices, and what the app may send them | `sudo cookie-jar-serial list` |
| Let the app send one anything, for 15 minutes | `sudo cookie-jar-serial unlock ttyUSB0`, or with `--minutes 60` |
| Take that back, and end what is running | `sudo cookie-jar-serial lock ttyUSB0` |
| Let the app send a LoRa radio anything, for good | `sudo cookie-jar-serial trust ttyUSB0` |
| See whether the gateway has joined the app | `sudo cookie-jar-link status` |
| Get detailed messages for a while, 60 minutes at most | `sudo cookie-jar-debug on --minutes 30` |
| Write a file for finding a fault | `sudo cookie-jar-debug save`, then on your computer `scp gateway@<address>:cookie-jar-debug.txt .` |
| See what the firewall stopped | `sudo nft list counters`, `sudo journalctl --dmesg --grep cookie-jar-` |
| See the last updates | `sudo journalctl --unit apt-daily-upgrade` |
| Change keys or networks, or get back in | Put a new `setup.toml` into the folder `cookie-jar` on the first partition and restart. On the running gateway that is `/efi/cookie-jar/` |

The file of `cookie-jar-debug` says how things stand and what the gateway's own services
logged. Keys, addresses, names and serial numbers are left out. What a board says is not in
it; the app has [a debug log](../architecture/decisions/0084-a-debug-log-for-a-limited-time.md)
for that, under Settings. Switch both on, repeat what does not work, and save both.

The numbers in the list are new after every change, so look before the next one.

`trust` is not for boards with attack firmware. `unlock` comes on top of the
[interlocks in the app](../legal-interlock.md) and replaces none of them.

A device with a serial number of its own is admitted in every socket. One without, or
with a very short one, is admitted in the socket that it is in now.

## What protects it

| Threat | Answer |
| --- | --- |
| Somebody on the network looks for a way in | One port, only for the named networks, only with a key |
| A service is taken over and calls home | Each user reaches only what its program needs, everything else is refused and logged |
| A board or stick turns into a keyboard, disk or network adapter | Everything is blocked until admitted, and these kinds even then. An adapter that does not say what it is can be admitted, but its driver does not load |
| A board changes what it is after it was admitted | The rule names the exact list of its functions, so it is blocked again |
| Somebody takes over the app and attacks with a board | The gateway has its own list of what a board may be sent. Attacks are not on it until somebody unlocks that board on the gateway, for 60 minutes at most |
| An attack goes on after the unlock, a crash or a restart | The gateway writes down that it owes the board a stop, and sends it until it has gone out |
| Somebody pretends to be the app | The gateway has the app's certificate from the text, and sends the code and its key to nobody else |
| The way to the app is taken over | Its user reaches the app's address and port, and nothing else. It cannot reach the devices, or change its own key |
| A transmission attacks the program that decodes it | The program that opens the sticks has no network. The one that computes with the samples has no USB, no network and no key either |
| Somebody on the network looks for the serial devices | They are at local sockets, with no port on the network |
| A changed start program | Secure Boot. It covers the shim, the boot loader and the kernel, **not** the initramfs and the start entry |
| An update breaks the start | Three tries, then the kernel before it |
| Known faults in Debian's packages | Updates every night, restart at 04:00 |

What remains:

- The gateway can tell a board to stop, but not see whether it did. When `lock` says that
  the board takes nothing, pull it out.
- Whether `stop` and `stopscan` end every attack of every firmware has not been tried on a
  real board. Some ESP32 boards also restart when their port is opened.
- A device without a serial number is known by its USB socket. Unlock it, and whatever is
  plugged into that socket in the meantime is unlocked as well. It cannot be trusted.
- Whoever has the disk in their hands can read and change it. It is not encrypted,
  because the gateway has to start by itself.
- Until the first new kernel arrives there is only one. A power cut in the few seconds
  in which its start files are written can leave nothing to start. Then write the image
  again: apart from the admitted USB devices, everything is in your `setup.toml`.
- The gateway's own packages do not update themselves, see [above](#6-keep-it-up-to-date).

## What follows

| Part | Brings |
| --- | --- |
| Package archive | A signed archive, so that the gateway's own packages update themselves too |
