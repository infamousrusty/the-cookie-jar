---
status: accepted
date: 2026-12-15
deciders: infamousrusty
---

# 0014. Tiered broker connection for a standard install

## Context and problem statement

The app connects to its MQTT broker over TLS only, and its default options
name `core-mosquitto:8883` with a CA certificate at `/ssl/mqtt-ca.crt`. The
first install from the app store on a real Home Assistant (`1.0.0-alpha.3`)
stopped at start because that file did not exist. The message has since been
made clear, but a clear refusal is still a refusal: on a standard Home
Assistant OS install the default cannot work, for reasons the user did not
cause and cannot fix without building a private CA.

The project's three standing requirements (best practice, industry standard,
defence in depth) gain a fourth: **general public accessible**. A typical
user, with the stock Mosquitto app and nothing else, must be able to get
running with next to no set-up, and the result must still be honest about its
security: nothing weakened silently, and anything weaker than the TLS design
named, visible and recorded.

### What a standard install provides (verified against upstream source)

1. **The stock Mosquitto app has no TLS listener.** Port 1883 is always
   opened. Port 8883 exists only when the `certfile` and `keyfile` it is
   configured with are present in `/ssl`
   ([configuration template][mosq-conf], [init script][mosq-init]). A fresh
   install has neither. The plain listener is also published on the host by
   default ([manifest][mosq-manifest]), so it is reachable from the local
   network, not only by other apps.
2. **A certificate that is there does not match the name apps use.** The
   defaults are `fullchain.pem` and `privkey.pem`, the files a Let's Encrypt
   set-up writes for the host's public name. Another app reaches the broker as
   `core-mosquitto`, which that certificate does not carry, so hostname
   verification fails.
3. **The broker announces itself to the Supervisor** as its host name, port
   1883, `ssl: false`, with the account `addons` and a random 64-character
   password. Home Assistant Core is given the same address with the account
   `homeassistant` ([announcement script][mosq-discovery]). Home Assistant
   Core therefore already reads and writes every topic over plain MQTT on the
   internal network, whatever this app does on its own leg.
4. **Those two accounts are unrestricted, and every Home Assistant user can
   log in to the broker.** There is no access control list unless the
   operator adds one, and the app's documentation says the two system
   accounts must keep read and write access to all topics
   ([Mosquitto app documentation][mosq-docs]).
5. **The Supervisor's Services API is the documented way for an app to find
   the broker** "without the user needing to add any configuration"
   ([developer documentation][ha-services]). It needs no Supervisor API role.
   Zigbee2MQTT's app uses it exactly this way ([entry point][z2m-entry]).
6. **The service entry names the app that registered it, and the first app to
   register wins** ([MQTT service module][sup-mqtt]). Any installed app whose
   manifest says `mqtt:provide` can register when no other has.
7. **Every app shares one internal network, `172.30.32.0/23`.** The
   Supervisor's own source notes that the `NET_RAW` capability "allows ARP and
   MAC spoofing on the shared internal network". It is dropped for apps on new
   installations only; existing installations keep it
   ([container set-up][sup-netraw], [feature flags][sup-flags]).
8. **Changing another app's options needs the `manager` role**, which lowers
   this app's security rating by one ([role patterns][sup-roles],
   [rating][sup-rating]).
9. **Not every broker app registers with the Supervisor.** The community EMQX
   app declares no service and runs on the host network
   ([manifest][emqx-manifest]). The Supervisor gives a host-network app the
   internal network's gateway address ([container set-up][sup-hostnet]), which
   is the host itself.

One finding in this repository belongs here too: the bridge's own
configuration file accepts `tls = false` for any broker host, with no warning
and nothing shown anywhere. The add-on launcher always writes `tls = true`, so
only a standalone bridge is affected, but it is an unrecorded plain-text
switch and it contradicts `docs/security.md`.

## Decision drivers

- A standard install must reach a working state without certificates.
- Secure by default and fail closed: an install that cannot connect safely
  does not connect, and says exactly what is missing.
- Nothing weaker than verified TLS may be reachable by accident, by upgrade,
  or for a broker on another machine.
- A weaker tier is chosen by the operator, shown wherever the connection is
  shown, and recorded as a residual risk with a review trigger.
- No new privilege for the app, and one source of truth for its settings.

## Considered options

- **A. TLS only, with better messages and documentation.** What ships today.
- **B. The app creates its own CA and gives the broker a certificate.**
- **C. The app runs its own broker.**
- **D. A free `tls: false` option.**
- **E. Supervisor service discovery on the internal network as a named tier,
  with a guided first run.**

## Decision outcome

Chosen option: **E**, because it is the only one that works on a standard
install without adding privilege or hiding the trade-off. The two points
that needed the owner were decided on 2026-12-15 (see "Owner decisions").

Why the others fall:

- **A** leaves the standard install broken. It also buys less than it
  appears to: with the stock broker on the same host, Home Assistant Core
  carries the same topics in plain text over the same network (fact 3), so
  encrypting this app's leg alone protects nothing end to end.
- **B** needs write access to the shared `/ssl` store (today mapped read-only)
  and the `manager` role to rewrite the Mosquitto app's options and restart it
  (fact 8). It would either overwrite `fullchain.pem`, which Home Assistant's
  own HTTPS may be using, or repoint another app's settings without its
  operator asking. The plain listener stays open regardless (fact 1). More
  privilege, side effects on another app, no gain in confidentiality.
  Self-managed certificates do fit this app's *own* listener, the upload
  receiver, and that is a separate roadmap item.
- **C** cannot serve Home Assistant, which has one MQTT broker, without
  bridging two brokers.
- **D** permits plain text to any host, including one on another machine.

### Connection profiles

One option, `mqtt_connection`, selects the profile. Nothing else can turn
verification or encryption off. (Amended 2026-12-16, owner decision 4: one
hidden switch turns encryption off for the operator's own broker on this host
or the local network. Verification still cannot be turned off.)

| | `homeassistant` | `homeassistant` with own account | `tls` | `tls` with client certificate |
| --- | --- | --- | --- | --- |
| Set-up | none | a broker login and an ACL | CA certificate, broker account | full PKI |
| Broker address | from the Supervisor | from the Supervisor | operator's | operator's |
| Transport | as announced; plain MQTT inside the host | same | TLS 1.2 or later, verified | TLS 1.2 or later, verified |
| Broker identity | service registry, provider allow-list, internal address | same | X.509 chain and host name | X.509 chain and host name |
| App identity | the Supervisor's service account | its own account | its own account | certificate and account |
| Topic access | everything (stock broker) | its own subtree (operator's ACL) | its own subtree | its own subtree |
| Broker on another machine | refused | refused | yes | yes |

The `tls` profile is today's behaviour, unchanged, and remains the only one
for a broker that is not the host's own. One addition makes it usable with a
publicly signed broker certificate: an empty `mqtt_ca_cert` means the system
trust store. Verification is never optional.

Remote nodes are not part of this decision. ESPHome nodes keep the encrypted
native API, and the upload receiver stays HTTPS only.

### Rules for the `homeassistant` profile

1. **Plain text is derived, never configured.** The address, port and
   transport come from the Supervisor's service entry. `mqtt_host` and
   `mqtt_port` are ignored in this profile, so plain text cannot be pointed at
   another host. If the entry says `ssl: true`, the connection is TLS with
   verification.
2. **The provider is allow-listed.** The entry must have been registered by
   the official Mosquitto app (`core_mosquitto`). Any other provider is
   refused by name, with a message saying which option
   (`mqtt_service_provider`) accepts it (fact 6).
3. **The address must be inside the host.** The bridge resolves the announced
   host, requires every address to be in `172.30.32.0/23`, and connects to the
   address it checked. Otherwise no credential is sent. This runs on every
   connection attempt, not once at start. The check confines this app's
   connection to the host. It says nothing about who else can reach the
   broker: a host-network provider has the gateway address, which passes
   (fact 9), and the stock broker's plain listener is published to the local
   network (fact 1).
4. **The service password is handled like the node password is today:** in
   the bridge's environment only, never written to `/data`, never logged.
5. **An upgrade never changes an install's tier.** The option's default is
   `ask`: the app starts, connects to nothing, and explains the choice (see
   "Guided first run"). An install already configured for TLS keeps its
   settings and is told to select `tls`; it is not moved to plain text.
6. **The tier is visible wherever the connection is.** A warning in the log
   at every start, a line on the Overview page, a diagnostic entity
   (`tls-mutual`, `tls`, `local`), and the diagnostics download.
7. **Offensive commands are not accepted over MQTT under the shared
   account.** With the stock broker any Home Assistant user or app can publish
   to this node's command topic (fact 4), so the confirmation token in a
   command proves nothing about who sent it. In this profile with the service
   account, attack-class commands are refused when they arrive over MQTT and
   remain available from the app's own interface, which ingress
   authenticates. Scanning commands are unaffected. With its own account
   and an ACL, or in the `tls` profile, behaviour is as today.
8. **The manifest asks for `mqtt:want`, not `mqtt:need`.** A node whose broker
   is elsewhere does not need the host to provide one. The Supervisor enforces
   neither, so this changes what the manifest says, not what happens at start.

The standalone bridge follows the same rule: `tls = false` is accepted only
for a loopback broker, and is refused otherwise.

### Guided first run

The app must be able to say what is wrong in its own interface, which it
cannot do if it has exited.

- **Degrade, do not die.** A broker configuration that cannot be used stops
  the broker connection, not the app. The interface, Bluetooth control and
  the log stay up. Refusals that make the app unsafe to run at all (an
  unusable hash key, a malformed option) still stop it.
- **One list of findings, three places.** The launcher and the bridge produce
  the same coded findings (for example `MQTT-01` no broker is announced by
  the Supervisor, `MQTT-02` no connection profile has been chosen, `MQTT-03`
  the CA certificate is missing), each with what was checked and the one
  action that fixes it. They appear in the log, on a "Set-up" card at the top
  of the Overview page, and in the overview API.
- **Choosing is one step.** First in the Configuration tab. Then, as a second
  stage, from the Set-up card itself: the bridge sets its own option through
  the Supervisor's `/addons/self/options`, which an app may call without an
  API role, and restarts. The option stays the single source of truth.

### Residual risks to record with the implementation

These go into `docs/security.md` section 4 when the profile ships, each with
the review trigger "re-assess when the Mosquitto app offers TLS on the
internal network, or at each minor release".

| Risk | Why it exists | What limits it |
| --- | --- | --- |
| Traffic between the app and the broker is readable and alterable by another app on the host that can spoof ARP | Plain MQTT on the shared network (facts 1, 7) | New installations drop `NET_RAW`; the same exposure already exists on Home Assistant Core's own broker connection; this app's connection does not leave the host |
| The app holds an account that can read and write every topic on the broker | The Supervisor's service account is shared and unrestricted (fact 4) | Own account and ACL (second column); the bridge parses untrusted radio input defensively; an AppArmor profile for the app |
| Any broker client can read observations and send this node commands, including a device on the local network that holds any Home Assistant user's credentials | No ACL on a stock broker, and its plain listener is published on the host (facts 1, 4) | Addresses are hashed by default; attack-class commands refused over MQTT (rule 7); the command allow-list; the own-account recipe also says how to take the broker's plain ports off the host, which the Mosquitto app supports |
| A rogue app registers as the MQTT service | First registration wins (fact 6) | Provider allow-list and internal-address check (rules 2, 3) |

### What can and cannot be claimed

The `homeassistant` profile is to specification (it is the mechanism Home
Assistant documents) and is the common practice among Home Assistant apps. It
is **not** defence in depth at the transport layer, and no wording should
suggest it is: it trusts the host's internal network, which NIST SP 800-207
("all communication is secured regardless of network location") and the
NCSC's zero trust principles ("don't trust any network, including your own")
both advise against. What it offers instead is the platform's own baseline, structural
limits on where plain text can occur, compensating controls above the
transport, and a recorded exception. The `tls` profiles remain the ones that
meet all three original requirements without qualification.

### Owner decisions

1. **What a fresh install does: decided on 2026-12-15, `ask`.** One explicit
   choice, never a silent tier (rule 5). The alternatives put to the owner
   were to default to `homeassistant` (works with no step at all, shown but
   not chosen) or to `tls` (today's behaviour, the local tier by opt-in only).
2. **Rule 7: decided on 2026-12-15, refuse.** Attack-class commands are
   refused over MQTT under the shared account and stay available from the
   app's own interface. The alternative put to the owner was to allow them
   and record the risk.
3. **Rule 7 on every profile: decided on 2026-12-15, refuse everywhere.**
   Put to the owner once the Mosquitto app was found to apply no access list
   (see "As implemented"). The alternatives were to keep `tls` as it was and
   record the risk, or to refuse unless an operator whose broker enforces an
   access list opts in with a new option.
4. **Plain MQTT to the operator's own broker: decided on 2026-12-16, this
   host and the local network only.** Raised by the owner after running
   alpha.5 with the EMQX app, which does not register with the Supervisor and
   so had no set-up-free route ("locking a person to TLS or the built-in
   broker is a touch barbaric"). A hidden option, off unless set, connects
   without TLS to the broker the operator names. The owner chose to confine
   it to addresses on this host or a local network; the alternative put to
   the owner was any broker, anywhere, with the warning as the only
   safeguard. This adopts option D in part: a broker on an address routed on
   the internet stays refused.

### Consequences

- Good: a standard install works after one choice, with no certificates.
- Good: plain text is confined to the host by construction, not by
  documentation, and the standalone bridge's unrecorded switch is closed.
- Good: no new privilege. The app still maps `/ssl` read-only and holds no
  Supervisor role.
- Bad / trade-off: an install whose broker app does not register with the
  Supervisor (fact 9) gets no set-up-free tier. Its only profile was `tls`;
  since owner decision 4 it can also use plain MQTT by an explicit, hidden
  opt-in, on this host or the local network only.
- Bad / trade-off: two profiles to test and document. CI needs a second smoke
  test laid out like a stock install (a broker with one plain listener and the
  two system accounts, and a stand-in for the Supervisor's service endpoint).
- Bad / trade-off: the bridge gains a dependency on the Supervisor's service
  API and on the internal network's address range, both of which are
  Supervisor constants rather than documented guarantees. A change there
  makes the profile refuse to connect, which is the safe direction.
- Security impact: a recorded reduction in transport security for installs
  that choose the local profile, offset as set out above; no change for
  installs on the `tls` profiles.

### As implemented

Where the implementation is more specific than the text above:

- **Rule 4.** The bridge reads the service entry itself, before each connection
  attempt: since alpha.11 over the socket that the Supervisor gives every app, and
  with the app's token over the network where there is no socket. The service
  password is therefore held in the bridge's memory only: it is not placed in
  the environment either. The launcher takes no part.
- **Rule 5.** `ask` with a usable CA certificate at `mqtt_ca_cert` is an
  install that had already chosen TLS before the option existed. It connects
  with verified TLS and logs that `mqtt_connection` should be set to `tls`.
  `ask` without one connects to nothing (`MQTT-02`). Neither case can reach
  plain MQTT.
- **Rule 6.** The log, the Overview page, a retained topic and a diagnostic
  entity carry the tier. Since alpha.6 the support diagnostics download does
  too (`connection`: profile, tier and whether the account is shared; never
  the broker's address or a credential).
- **Rule 8.** Declaring an MQTT service role is also what makes the entry
  readable: the Supervisor refuses `GET /services/mqtt` to an app whose
  manifest names no `mqtt` role. `mqtt:want` is the weakest that works.
- **Findings.** Beside `MQTT-01` and `MQTT-02`: `MQTT-09` (plain MQTT to a
  broker not on this host or the local network), `MQTT-10` (the entry
  could not be read), `MQTT-11` (the provider is not the accepted one) and
  `MQTT-12` (plain MQTT switched on together with `homeassistant`).
- **Plain MQTT (owner decision 4, 2026-12-16).** The app's hidden boolean
  `mqtt_plain_text` (schema-only, no default, so it is listed under "Show
  unused optional configuration options") renders the standalone bridge's
  `mqtt.tls = false`. It applies under `tls` (and under `ask`, as an explicit
  choice); under `homeassistant` it is `MQTT-12`, so neither broker is picked
  for the operator. Every address the broker's name resolves to must be in
  loopback, the host's internal network, RFC 1918, `169.254.0.0/16`,
  `fc00::/7` or `fe80::/10`, checked again before every attempt and pinned
  for the connection, as rule 3 does. The RFC 6598 shared space
  (`100.64.0.0/10`) is not a local network and is refused. Tier `local` when
  every address is on this host, `plain` otherwise, logged as a warning at
  every start and shown wherever the tier is. Attack-class commands stay
  refused over MQTT (rule 7). The residual risk is the one option D named:
  the broker password and all traffic are readable and alterable by anything
  on that network. It is recorded in `docs/security.md`.
- **A broker announced with TLS** is verified against the operator's CA
  certificate when one is in place and against the system trust store
  otherwise, and is still confined to the host's internal network.
- **Rule 7 covers every profile, not only the shared account** (2026-12-15,
  PR 79; owner decision 3 below). The second column of the profile table
  assumed a login of the app's own with an operator's ACL keeps other
  clients to their own topics. On the Mosquitto app that is false. It checks
  logins with `mosquitto-go-auth` (backends `files,http`), and its HTTP
  backend answers `/superuser` and `/acl` with 200 for every login
  ([mosq-nginx]). Mosquitto 2.1 runs ACL callbacks in registration order, the
  plugin registers before the `acl_file` callback, and go-auth never defers,
  so an `acl_file` added through `customize` ([mosq-docs]) is never
  consulted. Every login can read and write every topic. Measured on the
  app's image 7.1.3 in `scripts/addon_smoke.sh` section 7, which fails if a
  later image starts applying the list. A login of the app's own therefore
  does not make a command's sender known. The same broker's TLS listener
  applies the same (no) access list, and the bridge cannot tell from a
  connection what any broker enforces, so attack-class commands over MQTT
  are refused on every profile; the app's own interface keeps them. The second column's "Topic access"
  is "everything" on this broker, and the own-login recipe planned for the
  compensating controls is dropped. Taking the plain ports off the local
  network (the app's Network settings) is still documented.

## More information

- [ADR-0005](0005-attack-command-gating.md) (attack gating, which rule 7
  extends) and [ADR-0006](0006-unified-add-on-platform.md).
- `docs/security.md` (trust boundaries), `homeassistant/mosquitto/README.md`
  (the TLS reference set-up), `docs/ROADMAP.md` ("General public accessible").
- Upstream sources are cited at fixed commits, read on 2026-12-15.

[mosq-conf]: https://github.com/home-assistant/app-mosquitto/blob/0e0f1b9b2b89ff531a709210c5a80cbed321f341/mosquitto/rootfs/usr/share/tempio/mosquitto.gtpl#L60-L78
[mosq-init]: https://github.com/home-assistant/app-mosquitto/blob/0e0f1b9b2b89ff531a709210c5a80cbed321f341/mosquitto/rootfs/etc/cont-init.d/mosquitto.sh#L65-L79
[mosq-discovery]: https://github.com/home-assistant/app-mosquitto/blob/0e0f1b9b2b89ff531a709210c5a80cbed321f341/mosquitto/rootfs/etc/services.d/mosquitto/discovery#L20-L45
[mosq-manifest]: https://github.com/home-assistant/app-mosquitto/blob/0e0f1b9b2b89ff531a709210c5a80cbed321f341/mosquitto/config.yaml#L27-L31
[emqx-manifest]: https://github.com/hassio-addons/app-emqx/blob/2fe826ecb01078e40c05983adc41ea3e7325754e/emqx/config.yaml
[sup-hostnet]: https://github.com/home-assistant/supervisor/blob/0f9cb81295e3dd4d8aa25a1345e8a0b5176508ac/supervisor/docker/app.py#L190-L194
[mosq-docs]: https://github.com/home-assistant/app-mosquitto/blob/0e0f1b9b2b89ff531a709210c5a80cbed321f341/mosquitto/DOCS.md
[mosq-nginx]: https://github.com/home-assistant/app-mosquitto/blob/0e0f1b9b2b89ff531a709210c5a80cbed321f341/mosquitto/rootfs/usr/share/tempio/nginx.gtpl
[ha-services]: https://github.com/home-assistant/developers.home-assistant/blob/50b518898989b67bb76b69827f227aa6f0acd32a/docs/apps/communication.md#services-api
[z2m-entry]: https://github.com/zigbee2mqtt/hassio-zigbee2mqtt/blob/60086166cc5b2c4ea1308f536c8fc5f845d0c228/common/rootfs/docker-entrypoint.sh#L92-L99
[sup-mqtt]: https://github.com/home-assistant/supervisor/blob/0f9cb81295e3dd4d8aa25a1345e8a0b5176508ac/supervisor/services/modules/mqtt.py#L71-L85
[sup-netraw]: https://github.com/home-assistant/supervisor/blob/0f9cb81295e3dd4d8aa25a1345e8a0b5176508ac/supervisor/docker/app.py#L410-L415
[sup-flags]: https://github.com/home-assistant/supervisor/blob/0f9cb81295e3dd4d8aa25a1345e8a0b5176508ac/supervisor/config.py#L73-L77
[sup-roles]: https://github.com/home-assistant/supervisor/blob/0f9cb81295e3dd4d8aa25a1345e8a0b5176508ac/supervisor/api/middleware/security.py#L142-L146
[sup-rating]: https://github.com/home-assistant/supervisor/blob/0f9cb81295e3dd4d8aa25a1345e8a0b5176508ac/supervisor/apps/utils.py#L75-L79
