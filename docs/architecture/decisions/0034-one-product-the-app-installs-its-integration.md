---
status: accepted
date: 2026-12-25
deciders: infamousrusty
---

# 0034. One product: the app installs its Home Assistant integration

## Context and problem statement

The Cookie Jar has two halves: an app (add-on) with the interface, the MQTT
bridge and the upload receiver, and an integration inside Home Assistant, which
holds the Bluetooth link through Home Assistant's proxies
([ADR-0004](0004-proxy-node-custom-integration.md),
[ADR-0011](0011-integration-as-proxy-transport.md),
[ADR-0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)).
The second half was called Biscuit Recon, had to be found and installed on its
own, and read as another project that this one was put on top of.

The owner decided (2026-12-25) that Biscuit Recon is no product of its own, that
its functions belong to The Cookie Jar by name, and that nobody should have to
install software twice: "the app installation handles everything", with the
hardening kept up as it grows.

The halves cannot become one program. Home Assistant gives an app no way to
connect through its Bluetooth proxies: its WebSocket API reports what they hear
and nothing more, and a proxy serves one program at a time, so an app that spoke
to it directly would cut Home Assistant off.

## Decision drivers

- Installing the app is the only installation. What is left to a person is what
  only they can decide: when Home Assistant restarts, and which Biscuit is
  theirs.
- Home Assistant's configuration folder also holds passwords (`secrets.yaml`)
  and sign-in tokens (`.storage`), and the Supervisor maps it whole or not at
  all.
- Entity ids, history and options survive the change of name.
- A copy that somebody installed another way is theirs.

## Considered options

1. **The app copies its integration into Home Assistant**, by a program confined
   to that one folder.
2. **Guide the person through the Marketplace** (HACS before Home Assistant
   2026.11), with links and checks in the app.
3. **Have the Marketplace install it**, asked by the app over the WebSocket API.
4. **A second, tiny installer app** that alone holds the folder.
5. **The other way round: the integration installs the app**, through the
   Supervisor, as some of Home Assistant's own integrations do. It would be
   installed from the Marketplace.

## Decision outcome

Chosen option: 1.

**The name.** The integration is The Cookie Jar, domain `the_cookie_jar`, the
same as the app's slug. Home Assistant cannot change the domain of a set-up
entry, so when a Biscuit that is still in Biscuit Recon is added, by discovery
or from the list, its config flow offers to take it over. The old entry is
removed, which frees the Biscuit's one connection, and the new one is made from
its data and options. The entities are kept by Home Assistant's own record of
deleted ones, which `legacy.py` makes available under the new name; the
device's name, area and labels are carried over. A take-over that a power cut
stopped halfway is finished at the next start. This app speaks to an
integration under either name. An earlier one does not know the new name, so the
app is updated first.
What stays as it was, because it is stored or subscribed to: the audit log and
the acceptance record (`biscuit-*` files) and the MQTT topics.

**The installer.** `addon/install_integration.py` runs before the bridge at
every start. It compares the image's copy with the one in Home Assistant by
SHA-256, and when they differ it writes the new one to a folder of its own
(`.the_cookie_jar`), checks it, moves the old one out and the new one in. If the
power goes between those two moves, the next start puts the old one back first.
It leaves a note in the folder, with the digest of every file, and changes only a
copy that has it. If the files are no longer the ones in the note, somebody has
changed them: the app's own are put back, because a half-changed copy is of no
known version, and the changed copy is kept in `.the_cookie_jar` and reported.
The option `integration` is `install`, `leave` or `remove`. An app that could not
install it starts all the same and says why.

**The confinement.** The folder is mapped for writing, and the app has an
AppArmor profile (`addon/apparmor.txt`), which was on the
[roadmap](../../ROADMAP.md). It denies the folder to every process in the
container, root included. One child profile, entered only by running the
installer and with a cleaned environment, may write to `custom_components`, to
the integration's own folder and to `.the_cookie_jar`. No process may write to the
installer, to the files it installs or to where it records the outcome. So by way
of these files a taken-over bridge, interface or receiver can at most have the
image's own integration installed again, or taken away. Of the host's system bus,
which the app has for the host's Bluetooth adapter, the profile allows Bluetooth
only. The upload receiver, which reads files from the network, has a child
profile as well, with its own files, the certificates and internet sockets, and is
started without the Supervisor's token in its environment. What the profiles cannot
close is in [the security model](../../security.md).

The profile says which of the kernel's checks it is written for, AppArmor 3.0's
(`abi <abi/3.0>`). Without that line a profile loads all the same, and its rules
about network sockets have no effect. With it, the host needs AppArmor 3.0 or newer,
which Home Assistant OS and Debian since version 12 have.

**The restart** is offered, not taken: Home Assistant loads integrations when it
starts, and only the person knows when it may be away for a minute. The app
sees that one is due by asking which version is loaded, says so on its pages and
once in Home Assistant's notifications, and restarts it on a second press.
Home Assistant checks its configuration first and refuses if that has an error.

### Why not the others

- **Guiding** leaves the second installation, which is what the owner ruled out.
- **The Marketplace over the WebSocket API** needs a GitHub account connected to
  it and a warning accepted by a person, and exists from 2026.11 on. A
  Marketplace that already has the integration under its old name also refuses
  the renamed one until it has been uninstalled.
- **An installer app** is a second installation again, and one that must be kept
  updated in step.
- **The integration installs the app** needs no write access to Home Assistant's
  configuration, and so has the smaller attack surface. It starts in the
  Marketplace, with the account and the warning named above, and goes on with a
  restart before anything can be installed, a consent and a confirmation; it adds
  a repository to the app store by program; and the integration would then hold the
  right to install an app with access to the host's system bus. The owner chose the
  shorter way (2026-12-25). This one is the way to go if the profile turns out not
  to be enforced where many people run the app.
- **Mapping only our folder** is not something the Supervisor offers.
- **Restarting Home Assistant by itself** would stop automations at a moment
  nobody chose.
- **Digests fixed at build time** would sit in the same signed image as the
  files, and so prove nothing about them.

### Consequences

- Good: one installation, one update, one name. The two halves are always of the
  same release.
- Good: the profile confines the whole app, not only the installer: no process of
  the app can change a program or library of the image, load a kernel module or
  use a raw socket.
- Trade-off: the integration works in Home Assistant after a restart, and each
  release of the app needs one more, because the version is part of the
  integration. Until then the loaded one keeps working. Each half says which
  version of the commands between them it speaks, and the oldest it works with
  (`handshake.py`). A release that changes what the other half would misread
  raises the number: both then say which of them to update, instead of misreading
  each other.
- Trade-off: there is no way back but a backup from before the update, with Home
  Assistant's settings and the app in it. The
  [quick start](../../quickstart.md#coming-from-biscuit-recon) asks for one first
  and says how to go back. The Supervisor does not install such a release by
  itself if the one before it, which is the one installed, already names it in
  `breaking_versions`. So it is listed one release ahead
  ([governance](../../security/governance.md#4c-releases-that-ask-something-of-the-person-who-updates)).
- Trade-off: Home Assistant's Marketplace refuses to update an integration whose
  domain has changed. With the app that does not matter; without it, the new one
  is copied in by hand once, so that it can take the Biscuits over.
- Trade-off: automations that name a Biscuit as a device, and actions that begin
  with `biscuit_recon.`, have to be chosen again after the change of name.
- Residual risk: on a system that does not enforce AppArmor, only the app's own
  code keeps its processes out of the folder. They run as root, so someone who
  took one over could read `secrets.yaml` and `.storage`. The app says so there,
  in its log, on its Overview page and in Home Assistant's notifications. Home
  Assistant OS enforces it.
- Residual risk: the rules for the system bus are enforced by the bus, not by the
  kernel, and only where it was built with AppArmor. The bus of Home Assistant OS
  is not. There, someone who took over a process of the app may ask the host's other
  services for what the host allows its root user, and that is not held back by
  closing the folder. The access is as old as the app's own Bluetooth. Running the
  app's programs without root would end it, and is on the
  [roadmap](../../ROADMAP.md).
- Residual risk: AppArmor does not hide that a file exists, how large it is or
  when it changed. The contents stay closed.
- Residual risk: what runs in Home Assistant is what this project's release
  contains, as with any integration. The image is signed, and
  [image publishing](../../security/image-publishing.md) says how to check that.
- Unchanged: the app may call Home Assistant's API (`homeassistant_api`), as it
  has since it began to reach proxied Biscuits. That access is a Home Assistant
  administrator's, and is the larger of the two powers.

This refines [ADR-0004](0004-proxy-node-custom-integration.md) and
[ADR-0011](0011-integration-as-proxy-transport.md) and supersedes neither: the
integration is still the way through a Bluetooth proxy, and still has no interface
of its own. What changes is that it is no longer a deployment to choose beside the
app. It is part of it, under its name.

## More information

- `addon/install_integration.py`, `addon/apparmor.txt`, `addon/run.sh`
- `bridge/biscuit_bridge/ha_setup.py`, `handshake.py`, `webui_app/static/setup.js`
- `custom_components/the_cookie_jar/legacy.py`, `config_flow.py`
- `bridge/tests/test_addon_integration.py`, `test_addon_apparmor.py`,
  `tests/ha_integration/test_renamed.py`, `scripts/addon_smoke.sh` (section 5)
