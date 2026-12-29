# The app's interface

The admin interface for the platform is a single, ingress-served web UI on the
app (add-on) that covers **both** halves of the system: Biscuit control (scan,
devices, catalogue, attacks) and wardrive data (observations, uploads, map,
export, review). It is the only page the app serves: the single-page view that
used to open first was retired in 1.0.0-alpha.8, and the address Home Assistant
opens for the app leads straight here (see
[Opening the interface](#opening-the-interface)). It also replaces, in stages,
the separate Home Assistant integration panel, so there is one navigation, one
settings area and one design system.

This page is the authoritative in-repo record of the UI's architecture and
security posture. It is implemented in `bridge/biscuit_bridge/webui_app/`.

## Architecture

- **Ingress is the trust boundary.** Home Assistant authenticates the user and
  reverse-proxies to the add-on over its ingress path; the browser only ever
  talks to HA's origin. The UI exposes no public port, which gives same-origin
  for free (no CORS, no cross-origin tokens) and makes login HA's, not ours.
- **Ingress is the only client.** Because the UI trusts ingress to have
  authenticated the user, it must not be reachable any other way. The add-on's
  container shares a network with every other add-on on the host, so the
  listener refuses every peer except the Supervisor's ingress gateway
  (`172.30.32.2`) with a 403, before any route is matched. The peer is the
  address of the TCP connection; forwarding headers are never consulted. The
  rule covers every route on the listener, the redirect from `/` included
  (`bridge/biscuit_bridge/access.py`, applied in `webui.py`).
- **One backend, two namespaces.** A single internal API serves `control/*`
  (the bridge runner) and `data/*` (the wardrive pure-logic core imported under
  `receiver/`). The frontend is one app shell that lazy-loads each domain's
  views — one router, one state layer, not two embedded apps.
- **Entities via MQTT discovery.** Read-only at-a-glance state for HA dashboards
  (connectivity, last-seen, index counts, attack-armed status) is published as
  MQTT discovery sensors. The rich operator workflows live only in the ingress
  app. HA owns the entities; the add-on owns the operator UI.

### The bearer ingest endpoint stays a separate boundary

The node upload endpoint (bearer-token ingest) is a **distinct, non-ingress
listener** with its own hardening. It is deliberately not part of the UI origin
and never shares its authentication. The UI only *shows* ingest results; it does
not host the ingest port.

The UI does administer the nodes that may upload (see
[Upload nodes](#upload-nodes)). That goes through the receiver's local
administration socket, not through the ingest listener, so the two boundaries
stay separate: a node's token is good for uploading and nothing else, and the
ingest port offers no administration.

This separation is a design decision, not an accident of layering. It supports:

- Biscuits that post-upload their captures to external sinks (WiGLE, wdgwars, a
  custom endpoint) rather than streaming live.
- Operators who run a Biscuit remotely or offline and batch-upload results to
  Home Assistant after a wardrive.

Neither path needs, or should depend on, a live ingress UI session, so the
ingest listener must stay usable on its own token with the UI absent. Any later
refactor must preserve this independent boundary.

## Security posture

The frontend is built to the project's security standard and defence-in-depth
principles. The controls below are enforced in code, not left to convention.

- **Strict Content-Security-Policy, no inline anything.** Every response from
  the UI sub-app carries a locked-down CSP with `default-src 'self'`,
  `object-src 'none'`, `base-uri 'none'` and no `unsafe-inline` / `unsafe-eval`.
  All script and style is served from this origin as separate files.
  `require-trusted-types-for 'script'` turns any future DOM-injection sink into a
  hard failure.
- **The same headers on every answer.** The CSP and security headers are set
  by the UI sub-app, whose policy depends on the map's tile server, and
  repeated by the listener on what it answers itself (the redirect from `/`,
  a 404). A policy the sub-app has set is never replaced. A fault in a handler
  is answered as a `500` that carries them too, with a code and nothing about
  the fault, which goes to the log. Only two answers go without: the `403` to a
  peer that may not connect, which is told nothing, and what the web server
  says to a request it cannot parse.
- **No outdated scripts.** Scripts and stylesheets are served with
  `Cache-Control: no-cache` and an `ETag`: a browser asks before it reuses one,
  so an update, a safety fix included, is what runs the next time the page is
  opened.
- **Safe DOM.** The frontend builds all DOM with `createElement` +
  `textContent` + `setAttribute`; it uses no HTML-string sinks, `eval`,
  `new Function` or inline handlers. A test (`test_webui_unified.py`) guards this
  at the source level.
- **Output encoding and URL schemes.** Text is set as text, never parsed as
  markup. Link and resource URLs are scheme-checked (`http(s)` / `mailto` only).
- **Admin-only, server-side.** Authorisation is enforced on the server behind
  ingress, not by hiding controls in the client. Every route but the
  Overview's and the release notes needs `system-admin` among the user's groups
  and answers 403 `admin_required` without it, and 403 `role_unknown` when a
  request came through ingress and the Supervisor does not name the groups (tests
  walk the router, so a new route cannot miss the check). The Supervisor names
  them, in `X-Remote-User-Groups`, from version 2026.10.4 on. The app asks it for
  its version (`GET /info`) and takes nobody's groups before; until then the
  Overview shows `HOST-02`, which says so. A bridge that runs
  by itself has no users: whoever its peer allow-list lets connect may use it.
  The app's panel is admin-only by default (`panel_admin`), so this is the second
  layer.
- **Ingress gateway only.** The listener refuses every peer that is not on its
  allow-list before any route runs (`bridge/biscuit_bridge/access.py`).
- **No cross-site writes.** Every request that changes state must carry the header
  `X-Cookie-Jar-Request: 1` and must not be marked cross-site by the browser
  (`Sec-Fetch-Site`). A page on another site cannot add a custom header without
  a CORS preflight, which nothing here answers, so it cannot make a signed-in
  browser send a command or mint a credential. Ingress's session cookie already
  prevents this; the check does not depend on it. Request bodies must be JSON,
  small, and hold only the expected fields.
- **Least-privilege commands.** Control actions go through the same validated
  command queue as MQTT; the UI has no privileged path.
- **No third-party calls without consent.** The map ships with tiles off: it
  draws its points on a latitude and longitude grid and fetches nothing. Only
  when the operator sets `map_tile_url` is that one origin added to
  `img-src`, so an unconsented tile fetch is impossible by default. Tiles are
  requested with no referrer.
- **Supply chain.** The frontend has no runtime dependencies and loads nothing
  from a CDN. It is near-zero-dependency vanilla web components served from the
  add-on, which keeps the CSP tight and the supply chain minimal.
- **Accessibility.** Semantic landmarks, a skip link, visible focus,
  `aria-current` on the active nav item, and support for
  `prefers-reduced-motion`, `prefers-contrast` and high-contrast themes,
  targeting WCAG 2.2 AA. A test works out the contrast of the main pairs of
  text and ground.

## Every screen

One set of pages fits a phone, a tablet, Home Assistant's panel beside its
sidebar and a large monitor
([ADR-0033](architecture/decisions/0033-one-layout-for-every-screen.md)).

- **Room.** The navigation is beside the page from a width of 62rem (992 pixels
  at the usual text size), and behind the Menu button below that. What is on a
  page asks the page, not the window, how much room there is. A table whose
  columns do not fit becomes a list of blocks with named values.
- **Text size.** Everything is measured in the reader's own text size, also the
  one set in Android or iOS, and holds at 200%. Nothing stops the page from
  being zoomed.
- **Touch.** Where the pointer is a finger, buttons, fields and links that stand
  alone are at least 44 pixels high and text is slightly larger.
- **Sharpness and colour.** The map is drawn with the screen's own pixels, at
  any density and zoom. Accents and the map's colours are richer on a screen
  that shows more colours than sRGB.

## Attack-command surface

Offensive commands remain hard to trigger. They are disabled by default and
gated by three server-side interlocks (first-run legal acceptance, the master
`attacks_enabled` switch, and an explicit per-invocation confirmation), with a
mandatory audit-log entry for every such command before it is sent. The UI only
exposes the gated controls when the server reports attacks are armed, and adds
deliberate friction on top; it never automates or trigger-fires an attack. See
[Attack-command gating](architecture/decisions/0005-attack-command-gating.md).

## Staged implementation

The UI lands as a sequence of reviewable pull requests so the security baseline
is proven before any data touches the DOM:

1. **Shell + security baseline** — ingress sub-app, strict CSP, Trusted Types,
   safe-DOM helper, navigation and routing, settings skeleton, and a live
   read-only Overview. No feature views yet. *(This stage.)*
2. **Wardrive data views** — Observations, Uploads, Map (tiles-off), Devices,
   Saved searches, Export and Review behind `data/*`.
3. **Control views** — Devices, Scan and Catalogue behind `control/*`, with the
   command allow-list. *(Devices is done and carries the whole catalogue,
   offensive commands included behind their interlocks. Live results lets the
   operator choose what to listen for and lists what is heard. The catalogue
   reference view is next.)*
4. **Attack area** — the gated section wired to the server-side interlocks and
   audit log.
5. **Accessibility and map-fallback pass**, then retire the HA integration
   panel. *(The single-page `webui.py` view is retired: 1.0.0-alpha.8.)*

A view is added to the navigation when it works. There are no placeholder
pages: a menu item never leads to a page that says it is not built yet
(`test_every_navigation_item_leads_to_a_view_that_is_built`).

### Opening the interface

Home Assistant opens the app at `/` (**Open Web UI**, or the sidebar entry, which
the app switches on by itself the first time it runs and never again:
`supervisor.offer_sidebar_entry`). The listener answers `/` with `302` and the
*relative* location `app/`, so the browser arrives at the interface with
nothing to type. Relative matters: under ingress the app is served below
`/api/hassio_ingress/<token>/`, a prefix the app is never told, and a browser
resolves a relative `Location` against the address it asked for. An absolute
`/app/` would leave the prefix and land on Home Assistant's own pages. The
same holds for a standalone bridge opened at `http://host:8099/`, and for
`…/app` typed without its closing slash. For the same reason every address
inside the shell is relative (`assets/app.js`, `api/overview`).

The redirect is temporary and `no-store`, and a peer that is not allowed to
use the interface gets its `403` before it, so the root tells a stranger
nothing.

**What opens first** is the Overview: the Biscuits this app can drive (those
Home Assistant reaches through the `the_cookie_jar` integration and its
Bluetooth proxies, and the one on this app's own Bluetooth or serial cable),
each with its link and scan state and what it has seen, and a button each to
Devices and to Live results, where a scan is one press. A Biscuit on a serial cable is listened to
only, so it has a line with its counts and no link state. Below it, this
node's own state, with the signal floor (`min_rssi`) beside the counts, since
weaker sightings are dropped before they are counted. The page
keeps itself up to date while it is open. When something is left to do before
Home Assistant can reach a Biscuit, the card says what (see
[What is left to set up](#what-is-left-to-set-up)).

### Stage 1 — what ships now

- `bridge/biscuit_bridge/webui_app/` — the UI sub-app, mounted under `/app/` of
  the existing add-on web server so its strict CSP applies only to the new
  surface.
- A single read-only `api/overview` endpoint exposing an allow-listed projection
  of the node state (no internal fields leak through the UI).
- **Set-up findings.** `api/overview` carries `setup`: a list, empty when
  nothing is wrong, of `{"code", "problem", "fix", "rechecked"}` for each
  broker setting the bridge cannot use (`preflight.py`), for Bluetooth the host
  cannot offer (`BLE-01`), for a host that does not enforce the app's AppArmor
  profile (`HOST-01`, `ha_setup.py`), for a request whose user's role is not known
  (`HOST-02`; it is about that request, so only its sender sees it), for an app that
  the Supervisor gave no way to reach it (`HOST-03`), for uploads that have no room
  (`STO-04`), data of the upload receiver that a newer release wrote (`STO-05`, one
  finding for each part) and an index that is damaged (`STO-06`, all three in
  `receiver_entities.py`), and for a part of the app that ended and
  was started again (`APP-01`, `loops.py`; it clears by itself 15 minutes after
  the last time). The Overview page
  shows them in a "Set-up needed" card between the Biscuits and the status
  tiles, announced to assistive technology (`role="alert"`, redrawn only when
  it changes), and the Broker tile reads "set-up needed". Each finding says
  which part of the app it stops, publishing to MQTT, the app's own
  Bluetooth or the upload receiver, or names the part that was started again. A Biscuit that Home
  Assistant reaches needs none of these, and when there is one the card says so.
  The one about the profile stops nothing, and the card says that instead.
  `rechecked` is true for a condition the
  bridge keeps checking by
  itself (no broker registered yet); the card then does not ask for a
  restart. The text names settings and paths only, never a secret, and is set
  as text. This is what ingress opens first (`/` leads here).
- **Connection tier.** `api/overview` carries `connection`:
  `{"profile", "tier", "shared_account"}`. The "Broker link" tile turns it
  into words ("TLS, client certificate", "TLS, verified", "inside this host,
  not encrypted, shared account") and is highlighted for the unencrypted
  tier, so the weaker tier is never left to be inferred.
- The shell: header (node name, transport and the app's version), unified
  navigation (`control/*`, `data/*`, settings), hash router and the live
  Overview.

### Live results

**Control → Live results** (`#/control/live`) lists what one Biscuit has heard
in the last half hour, a row for each access point, Bluetooth device, Wi-Fi
client and detection
([ADR-0028](architecture/decisions/0028-list-what-a-biscuit-hears-in-the-app.md)).
It works for a Biscuit behind Home Assistant, on this app's own Bluetooth and on
a serial cable. At the top are **Scan Wi-Fi**, **Scan Bluetooth**, **Scan both**
and **Stop**, and under them a picker for everything else.

**Choose what to listen for**
([ADR-0035](architecture/decisions/0035-listen-for-several-things-in-turns.md))
opens a list of topics to tick, under Wi-Fi, Bluetooth, and Wi-Fi and Bluetooth.
The operator chooses what to hear, and the app which scans that takes.

- **It says what the choice comes to before it starts**: that one scan hears all
  of it, or how many scans take turns, in which order, and how long a round takes.
  A topic whose scan can list more than was asked for says so: with Flock cameras,
  Meta glasses or Axon cameras, that is every network and Bluetooth device.
- **It says that the Bluetooth scans also send something**: they ask the devices
  nearby for their name, as a phone does.
- **Time for each turn** is 15 or 30 seconds, or 1, 2 or 5 minutes; 1 minute
  unless changed. It is asked only when there are turns.
- **A line says whose turn it is**, for how long still, and what comes next. The
  turns run in the app and go on when the page is closed.
- **Any other command ends them.** That is Stop, another scan, a command sent
  under Devices, or a capture that starts a scan; a refused command does not. A button
  or an automation in Home Assistant, or a command over MQTT, ends them too, by the
  same rules, and the page says so.
- **A scan that does not start does not end them.** One that the Biscuit refuses is
  passed over, and after three in a row the turns end. The page names what is not
  listened for, and why, until that scan runs. When Home Assistant or the Biscuit
  cannot be reached, the app tries the same scan again for up to half an hour, and
  the page says why it waits. On the app's own Bluetooth a lost connection ends the
  turns, at the latest when the next one is due, also when it was made again by then.
- **A restart of Home Assistant ends them**, since it no longer knows whether
  somebody stopped the Biscuit meanwhile. A restart of the app does too.
- **When they ended by themselves**, the page says why and when, for twelve hours,
  and **Listen again** starts the same choice. When that fails, it can be pressed
  again. It is not offered while Home Assistant's integration cannot do all of it.
- **Stop works while Home Assistant is starting.** A Biscuit whose scans take turns
  is listed although Home Assistant does not name it yet. So is one that the page
  had listed before, as not connected and for ten minutes: after that the page says
  what is left to set up. When Stop cannot be passed on, no further scan is started,
  and the page says that the Biscuit may still run the last one.
- **An older integration offers fewer topics.** What it cannot do is greyed out, and
  Devices says what to do. Turns also end when the Biscuit goes out of range or its
  options are saved, because such an integration then no longer knows what it was
  told.
- **Taking a Biscuit over from Biscuit Recon ends its turns.** Home Assistant gives
  it a new device id. The page recognises it by its address, stays with it, and
  **Listen again** starts the same choice.
- **A choice that was not started yet stays** when another scan is started
  meanwhile, here or elsewhere, and when another Biscuit is looked at in between.
- Commands the picker leaves out, and why, are in the
  [command catalogue](command-catalogue.md#what-live-results-offers).

The list itself:

- **From memory.** The list is held where the Biscuit is connected and is neither
  written nor published. It has room for 500 devices, and apart from them for 100
  detections, 100 devices that a search reported and 50 entries of disconnect
  frames. When one of these is full, those heard longest ago make way, and the page
  says which it was. A device is dropped half an hour after it was last heard, and
  **Clear list** drops all of them.
- **A Wi-Fi client says where it is**: its channel, and the network it was last
  heard with, by name when that network is in the list. A client right beside the
  Biscuit can read slightly above 0 dBm. One that was heard looking for networks
  has up to three of the names it asked for in the last half hour.
- **Detections** are Flock cameras, Pineapples, Pwnagotchis, Meta glasses,
  nyanBOX badges, other Biscuits and disconnect frames. Where the Biscuit says how
  one was told, so does the row. One that is only a lead, such as a Pineapple, a
  camera known by its address alone or a Biscuit that did not announce its model, is
  called "Possible". These are neither counted on the Overview nor published.
- **Some searches report an ordinary Bluetooth device**: those for AirTags,
  SmartTags, Flipper Zeros, card skimmers, Axon cameras and Meshtastic radios. Its
  row says which scan found it, and it is listed under Detections as well as under
  Bluetooth. It is counted and published like any other Bluetooth device. Firmware
  that does not know one of these searches reports every Bluetooth device instead.
  The one for Axon cameras can report every device anyway, so only those that the
  Biscuit gives the type `AXON` are named as found by it. Find My trackers and
  iBeacons are listed under Bluetooth only.
- **Disconnect frames** are pointed out when more than ten came from one sender
  within a minute, which can be an attack, with how long ago that was.
- **Frame counts** stand above the list, as the Biscuit last reported them.
- **The privacy options hold**, those of whatever holds the connection. Bluetooth
  devices and Wi-Fi clients are listed under the identifier `mac_mode` gives them,
  and `min_rssi` leaves out here what it leaves out elsewhere. For a Biscuit
  behind Home Assistant both are options of its integration entry; for one on
  this app's own Bluetooth or cable they are the app's, and `drop_randomised`
  counts there too. It does not apply to detections, but it does to trackers and
  iBeacons, which often use a random address: leave it off to search for those. An access point is listed with its
  BSSID, and so is a suspected Pineapple.
- **It says what went wrong.** A scan is sent and answered later. When the
  Biscuit then reports an error, or the app's own Bluetooth failed, the reason
  stands under the buttons until the next command. Of several commands to one
  Biscuit, only the last is spoken of. The page stays with a Biscuit that it could
  not stop, also when Home Assistant does not list it any more, until the operator
  does something else. When Home Assistant does not answer, the list stays, marked
  as possibly out of date, and grows old as it would otherwise.
- **It keeps still when you need it to.** Rows change in place every two seconds.
  **Pause** freezes them, and they do not move while text in the list is
  selected. The page asks for nothing while its tab is in the background.
- `#/control/live?device=` names the Biscuit: `local`, or `ha:` and its Home
  Assistant device id.

| Route | Answer |
| --- | --- |
| `GET api/control/devices/local/heard`, `GET api/control/devices/ha/{device_id}/heard` | `{"items", "total", "full", "keep_seconds", "frames", "connected", "scan_state", "scan_known", "problem", "rota"}`: 300 entries at most, newest first, being every detection and the devices heard most recently. `full` names the places that had to make room: `devices`, `found`, `searched`, `disconnects`. `scan_known` is false when the Biscuit has not been told anything over the present link, or rejected it. An item is `{"ref", "kind", "what", "id", "name", "detail", "network", "asks", "found_by", "burst", "burst_age", "channel", "band", "rssi", "best", "seen", "first_age", "last_age"}`, its ages in seconds; `kind` is `ap`, `bt`, `sta` or `find`, and `what` says which detection. `found_by` is the topic whose scan reported a Bluetooth device, or empty, and `burst` the most disconnect frames from that sender within a minute when there were more than ten, else 0, `burst_age` seconds ago. `problem` is the last error reported, or empty. 503 `integration_outdated` when Home Assistant's integration is too old for this app, `app_outdated` when it is the app that is too old; an error about Home Assistant carries `rota` as well, since the turns are the app's own |
| `POST …/heard/clear` | `{"cleared": true}` |
| `GET api/control/scans/plan?listen=networks,flipper` | `{"turns": [["networks"], ["flipper"]]}`, the topics of each scan it would take; starts nothing. 400 `bad_request` for a topic that is not known |
| `POST api/control/devices/local/scan`, `POST api/control/devices/ha/{device_id}/scan` | Body `{"listen": ["networks", "flipper"], "seconds": 60}`, `seconds` being a whole number from 15 to 300. 201 `{"rota"}` once the first scan has started; otherwise the error, as for a command. Turns that ran before it are over, unless the checks refused it. An error carries `rota` too |
| `POST api/control/devices/ha/{device_id}/command` | As under Devices. An error carries `rota` too: null when the turns ended although the command did not arrive |
| `GET api/control/devices` | Also carries `topics`: all of them as `{"id", "radio", "title", "hint"}`, and for each Biscuit the ids it can be asked for. `homeassistant.taking_turns` is `[{"device_id", "name", "address"}]`: the Biscuits whose scans take turns and that Home Assistant does not list at the moment |

`frames` is null, or `{"beacons", "probes", "deauths", "data", "eapol",
"weakest", "strongest", "age"}`. `rota` is null when nothing was chosen, or:

| Field | Meaning |
| --- | --- |
| `chosen` | The topics that were ticked |
| `turns` | The topics of each scan, in the order they are run |
| `now` | Which of `turns` it is, from 0; null after one was refused, until the next has started |
| `next` | Which one comes after it |
| `seconds` | The time for each turn |
| `left` | Seconds left of this one; null when one scan hears everything |
| `waiting` | Empty, or the code of why `next` could not be started, while the app tries it again |
| `refused` | `[{"turn", "why"}]`: the scans that were refused when they were last tried |
| `ended` | Empty, or why the turns ended by themselves: `taken_over`, `restarted` when Home Assistant does not know (any more) what the Biscuit was told, `not_taken` when the Biscuit rejected the scans, or the code of the error. It is kept for twelve hours |
| `ended_age` | Seconds since then, or null |

All of these routes are for administrators only.

### What's new

**System → What's new** (`#/system/changes`) shows the release notes of the
running version, expanded and marked "running", and the earlier releases
folded below it ([ADR-0017](architecture/decisions/0017-show-one-changelog-on-the-update-screens-and-in-the-app.md)).

- **Source.** The repository's `CHANGELOG.md`, the file release-please writes.
  The image build stages a copy beside the bridge package
  (`scripts/stage_addon.sh`); the Supervisor's app page and update dialog read
  the same file through the link `addon/CHANGELOG.md`.
- **`GET api/changes`** answers `{"version", "available", "releases"}`; each
  release is `{"version", "note", "url", "installed", "sections"}` and each
  entry a `scope` and a list of text and link `parts`. The file is read once,
  at most 1 MiB; without it (a source checkout, for instance) `available` is
  false and the view says so.
- **No markup.** The server reduces the Markdown to data and the page sets
  every part as text. A link is kept only as a plain `https://github.com/`
  address and opens in a new tab with `noopener noreferrer`; any other target
  is shown as its label alone.

### Capture

**System → Capture** (`#/system/capture`) records a short sample of what a
Biscuit sends, for writing or checking a decoder
([ADR-0027](architecture/decisions/0027-capture-a-biscuits-raw-lines-from-the-app.md)).
It needs the app option `capture_enabled`, which is off by default, and a
Biscuit that Home Assistant is connected to.

1. Choose the Biscuit, a scan to run meanwhile (or none) and a length of up to
   2 minutes. The app starts the scan and stops it at the end, also when the
   browser is closed first. A capture holds up to 5,000 lines and 512 KiB, which
   is two minutes of a busy Bluetooth scan. One that reaches the limit ends
   there, and both the page and the file say so. A scan that the app started is
   stopped first and the recording goes on for 5 seconds, so the file shows the
   stop, what the Biscuit answered and whether it went quiet.
2. Look the lines over. Each is shown exactly as it would be saved: addresses
   and names are replaced by stand-ins that stay the same within the capture,
   and every word the protocol does not define is masked. A line that was not
   fully recognised is marked and starts unticked.
3. Download the ticked lines as text, or discard the capture. It is forgotten
   after 15 minutes either way.

| Route | Answer |
| --- | --- |
| `GET api/capture` | `{"enabled": false}`, or the state, the counts and the time left |
| `POST api/capture/start` | `{"device_id", "seconds", "scan"}`, `scan` being `scan_all`, `sniffbt_all` or left out; 409 `already_running` here, `capture_busy` in Home Assistant |
| `POST api/capture/stop`, `POST api/capture/clear` | The state afterwards |
| `GET api/capture/lines` | The redacted lines, each with why it is marked |
| `POST api/capture/download` | `{"include": [0, 2]}`, the numbers of the lines to save; a text attachment |
| `GET api/debug-log` | Whether the [debug log](architecture/decisions/0084-a-debug-log-for-a-limited-time.md) is on, how long it still is, and how much it holds |
| `POST api/debug-log/on` | `{"minutes": 30}`, 1 to 60; the state afterwards |
| `POST api/debug-log/off` | The state afterwards |
| `POST api/debug-log/download` | A text attachment; 409 `debug_log_empty` when there is nothing |

All of them are for administrators only. Start, stop, discard and download are
logged with the user's id and never with content. The app's server starts the
scan and stops it when the capture ends, also when the page has been closed. The
answer to `stop` comes when the capture can be reviewed: some seconds later when
a scan was running. `ending` in the state is true meanwhile.

### Arriving now

**Wardrive data → Arriving now** (`#/data/live`) shows what
[senders of live data](ingest/live-data.md) hear while they hear it.

- **Who sends**, and when each was last heard from.
- **A map** with the way of each sender as a line, its letter where it is now, and
  a dot for each device where it was heard best. Aircraft and ships are where they
  say they are, or not on the map. The map keeps everyone in view, follows one
  sender, or stays where it was moved to. A network whose name ends in `_nomap` or
  has `_optout` in it is in the list and never on the map.
- **What was heard last**, by kind, by sender, by name or address, and in the order
  of time, signal, number, name or address.

The page asks every three seconds for what is new and can be paused. The receiver
holds the last 5,000 devices for six hours in memory; every five minutes the same
records become an upload and are then under Observations, Device profiles and on the
other map. Deleting an upload clears this page of its sender at once.

### Findings

**Wardrive data → Findings** (`#/data/findings`) lists what stands out in the uploads, the
latest first. [What the app looks for](findings.md) has the rules. The page of one finding has
what was seen and by whom, why it counts, what else it could be and what the evidence cannot
tell. Severity, confidence, evidence, possible harm, how often and heard by how many stay
values of their own. An administrator gives it a status and writes notes; both are in the
audit log, without the text of the note.

### Upload nodes

The first `data/*` view, brought forward because the receiver is unusable in
the add-on without it: a Home Assistant user has no shell from which to run
the receiver's command line.

- **What it does.** Lists the registered nodes and the receiver's state;
  registers a node; rotates a node's token; disables, enables or revokes a
  node; sets its hourly quota.
- **How it reaches the receiver.** The bridge is configured with the path of
  the receiver's administration socket (`[receiver] admin_socket`) and calls it
  through one module, `bridge/biscuit_bridge/receiver_admin.py`. Without that
  setting the view says the receiver is not enabled and every write answers
  404.
- **Not a proxy.** The browser cannot name a path on the socket. Six fixed
  operations exist (the five here and the diagnostics download below); a node id must be sixteen hexadecimal digits before it is
  put into a URL; names and quotas are checked before anything is sent; the
  retention and any later administration call are not reachable from here
  until a view is written for them.
- **What comes back.** The receiver's answers are reduced to known fields of
  known types (status counters, and each node's id, name, state and quota).
  Its error codes are compared with a known list, never echoed. An answer that
  is too large, not JSON, a redirect, or a token that does not look like one is
  reported as an outage.
- **The token.** Shown once, in the answer to the request that created or
  rotated it, with `Cache-Control: no-store`. It is held in one form field
  until the operator dismisses it, is never written to the log, and cannot be
  read back: a lost token is replaced by rotating it.
- **This app's own devices** (`GET` and `POST api/receiver/own`, `{"key", "on"}`): which of
  its Biscuits, boards and radios are kept in the archive, with a switch each
  ([ADR-0093](architecture/decisions/0093-what-the-apps-own-devices-hear-can-be-kept.md)).
  The body names one of the devices that the app has listed, and nothing else.
- **Destructive actions ask twice.** Rotating (the old token stops working at
  once) and revoking need a second press.
- **Support diagnostics.** A button downloads the receiver's support
  diagnostics (`receiver/README.md`) as `cookie-jar-receiver-diagnostics.json`:
  settings, versions, counts and sizes, with the app's version, its broker
  connection (`connection`: profile, tier, shared account; never the broker's
  address or a credential) and how it reached the Supervisor last (`supervisor`:
  `socket`, `tcp` or nothing) added, and nothing from an upload, a node or the
  host. The route is
  `POST api/receiver/diagnostics`, a POST on purpose: each document writes a
  row in the receiver's audit trail, so the write guard applies and another
  site cannot cause one. The bridge reduces the receiver's answer with its own
  list of sections, fields and kinds (`receiver_diagnostics.py`); a value of
  the wrong kind becomes `null`, never text. The answer is `no-store` and is
  offered as a file, never rendered in the page.

### What is left to set up

The app installs its own integration into Home Assistant
([ADR-0034](architecture/decisions/0034-one-product-the-app-installs-its-integration.md)).
What remains is shown as one step at a time: under **Devices** with the button for
it, on the Overview and under **Live results** in words.
`GET api/control/devices` carries it as `homeassistant.setup`:
`{"step", "loaded", "installer", "reason", "fits", "changed"}`.

| `step` | Meaning | What the page offers |
| --- | --- | --- |
| `restart` | The integration, or a newer one, is in place and Home Assistant has not loaded it, or still runs a changed copy of it | **Restart Home Assistant**, on a second press |
| `unload` | The app has taken the integration away (option `remove`) and Home Assistant still runs it | **Restart Home Assistant**, on a second press |
| `add` | It is loaded and no Biscuit has been added | **Add your Biscuit**: Home Assistant's own dialog |
| `idle` | A Biscuit has been added, and Home Assistant is not running it: still starting, disabled, or its set-up failed | **Show it in Home Assistant**: the integration's page there |
| `renew` | A Biscuit is still set up in Biscuit Recon, the integration's earlier name | **Take over your Biscuit**: the same dialog |
| `differs` | Home Assistant runs another version, and this app does not look after the copy | Words only: which of the two to update, and whether they work together |
| `absent` | It is not there, and the option `integration` is not `install` | Words only |
| `failed` | It could not be installed; `reason` is the installer's code | Words only |
| `ready` | Nothing is left to do | Nothing |

- **How the app knows.** The installer leaves its outcome in
  `/run/the-cookie-jar/integration.json`. Which version is loaded comes from Home
  Assistant itself (`manifest/get`), which reads an integration once, at its
  start. Both are reduced to known values before they reach the page.
- **Whether two versions work together** is `fits`: `yes`, `older` (the integration
  is too old for this app; `error` is `integration_outdated`), `behind` (this app is
  too old for it; `error` is `app_outdated`), `newer`, or empty when it was not
  asked. With `older` and `behind` the app does not use it. See
  [the architecture](architecture.md#route-2-one-product-in-two-halves-no-host-adapter-required).
- **A copy that somebody had changed** and the app has replaced or taken away is
  named in `changed`, as a path in Home Assistant's configuration folder. That ends
  with the first restart of the app after Home Assistant has taken a notification
  about it.
- **The restart** is `POST api/control/homeassistant/restart` with
  `{"confirm": "restart"}`, for administrators only, and logged. Home Assistant
  checks its configuration first and refuses if that has an error
  (`restart_refused`). The page then says that Home Assistant is restarting and
  carries on by itself when it is back. In between it cannot be reached at all,
  because Home Assistant passes its requests on.
- **The dialogs** are Home Assistant's. The link opens in the page around the
  app's frame, so what is typed there never passes through the app.
- **A Biscuit in both** (taken over, and then added to the old integration again)
  is asked about under `renew` too: the dialog offers to remove it from the old
  one, and changes nothing in The Cookie Jar.
- **While several are taken over**, one by one, the app shows and drives those in
  the old integration as well.
- **Without opening the app**, one notification in Home Assistant says that a
  restart is due. The next one replaces it.

### Devices

The first `control/*` view. It lists every Biscuit the app can drive, on two
paths, and runs the **full catalogue** on either, the same a Biscuit is driven
through the integration ([ADR-0016](architecture/decisions/0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)):
everyday scans as one-tap buttons, a category-grouped picker with an arguments
field for any command that needs one, and — behind the attack master switch —
an offensive section. Each command is named by what it does, then by its
catalogue key, and the line under the picker says whether the chosen one
transmits, whether it can capture credential material and what arguments it
takes.

- **This app's Bluetooth.** The Biscuits the bridge's own discovery finds, the
  one it is connected to, its scan state and counts. Connect, disconnect, a
  search and every catalogue `run` go through the runner's queue and planner,
  like every other command; the route runs only `run`, `connect`, `disconnect`,
  `release` and `discover`, and connects only to an address the bridge has found
  or is going back to. While a lost link is being restored, or a released
  Biscuit is pending, the card says so and offers to stop that. When a link comes back by
  itself, the card shows what the Biscuit says about itself in its Status characteristic. The
  bridge searches by itself every `ble_discover_interval` seconds; **Search
  now** (`discover`, on a Bluetooth bridge only) asks for a search at once. A
  search runs beside the queue, one at a time and shared by whoever asks for
  one meanwhile, so that a Stop never waits for it. A
  `run` is pre-checked by
  the planner with this bridge's own attack switch and terms state, so a
  refusal is reported at once instead of vanishing into the queue; the runner
  re-plans and is the authority. What goes wrong after a command was queued (a
  connect that timed out, an error the Biscuit sent back, a search on a host
  without a Bluetooth adapter) is in the answer's `problem`: a short code the
  view puts into words, or what the Biscuit said, with addresses replaced. It is taken back when a later search or connect works.
- **Live without getting in the way.** The view asks for the state of both
  paths every five seconds. A Biscuit's figures (link, scan, counts, signal)
  are redrawn in place; its controls are not touched, so a command that has
  been chosen, arguments that have been typed and keyboard focus all stay
  where they are. The controls are rebuilt only when what they depend on
  changes (a Biscuit appears or goes, connects or disconnects, or its attack
  switch flips), never while the operator is typing, choosing or has an attack
  armed. A rebuild puts back the chosen commands and typed arguments, and focus
  on the same control, or on the card's title when that control no longer
  exists. A button that is working is marked busy
  (`aria-disabled`) instead of disabled, because a disabled button gives up
  focus. If a refresh fails, the view says once that what it shows may be out
  of date, and takes that back when a refresh works again.
- **Through Home Assistant.** The Biscuits the `the_cookie_jar` integration is
  connected to through Home Assistant's Bluetooth proxies. The bridge reaches
  them through WebSocket commands the integration registers, over the
  Supervisor's proxy to Core (`homeassistant_api: true`): through the socket the
  Supervisor puts into the app's container, or over the host's internal network with
  the token it issues to it ([security](security.md)). All of them
  require a Home Assistant administrator. Two serve this view, `the_cookie_jar/devices`
  and `the_cookie_jar/command`; those under `the_cookie_jar/observations` serve Live
  results and those under `the_cookie_jar/capture` the capture tool.
- **One gate, in the integration.** `the_cookie_jar/command` names a catalogue
  key and routes it through the integration's own `async_run_command` — the
  same path the `the_cookie_jar.run_command` action uses. An offensive command
  runs only with the first-run terms accepted, the `attacks_enabled` master
  switch on, and a `confirm` that echoes the key; every attempt is audited, there
  or, when it does not get that far, by the app
  ([ADR-0005](architecture/decisions/0005-attack-command-gating.md),
  [ADR-0015](architecture/decisions/0015-passive-scan-buttons-on-the-biscuit-recon-device.md)).
  The app is a second **admin** surface, not a weaker path: it removes no gate.
  The view mirrors the gate — it shows the offensive
  controls only for a Biscuit whose switch is on, and asks for a two-step
  confirmation that names the attack and the Biscuit, sends the echo, serves one
  run and is taken back when another attack is chosen — but the authority is the
  gated path, which checks all three interlocks again. Attacks are still refused over MQTT
  (owner decision 3); this is the WebSocket interface, not MQTT.
- **What cannot be undone asks first.** Four commands change a Biscuit for good:
  `fw_updateall`, `bond_clearall`, `portal_clearcreds` and `portal_delete` (the
  field `permanent` in the catalogue says in words what each one does). They take
  the same two presses, and both routes refuse one without a `confirm` that
  echoes its key, with 400 `confirmation_required`.
  A command for this app's own Bluetooth also carries the `address` of the
  Biscuit it is meant for, and is refused with `other_biscuit` when another one
  is connected by the time it would be sent. This is the app's own rule:
  the action `the_cookie_jar.run_command` does not ask, because what an
  automation sends was written down beforehand.
- **A question has no time limit.** It stays until it is answered with a second
  press, or taken back: by Escape, by moving the focus away, by leaving the page,
  or by another choice. It is also said in a live region for a screen reader. The
  second half of a double click is no answer.
- **What this view gets.** Each Biscuit's device id, name, address, firmware,
  link health, proxy name (without its hardware address), scan state, counts
  and whether its attack master switch is on. Nothing it observed is sent, but
  `problem` can be its own words about what went wrong, with addresses replaced.
  The bridge reduces the answer again to known fields of known types,
  maps Home Assistant's errors to a fixed list and never echoes them; a
  refusal carries only the shared core's own token.
- **One connection.** The bridge holds one WebSocket connection to Core,
  opened on first use and reopened after a failure. Requests run side by side on
  it, so that a Biscuit that is hard to reach does not hold up a Stop for another;
  commands to one Biscuit go one after another, except a Stop, which waits for nothing
  ([ADR-0038](architecture/decisions/0038-the-integration-keeps-the-link.md)). The view
  refreshes every five seconds while it is open, and stops when the operator leaves it.
- **Outside Home Assistant** (no Supervisor), the second path says so
  and every command to it answers 404.

### Other boards

Boards with firmware of their own are on the same page, under **Other boards**
([ADR-0070](architecture/decisions/0070-boards-that-say-who-they-are-and-what-they-hear.md)).
The app only has them listen.

- **Adding one.** **Look for boards** lists the serial ports that the app was given and what
  Home Assistant's Bluetooth hears, and opens nothing. What cannot be used is listed with
  the reason. **Ask who it is** sends one place the question that each known firmware
  answers. Then the board gets a name. Renaming, switching off and removing are beside it.
- **Listening.** Each board has a page of live results like a Biscuit's. **All boards
  together** has one list for all, and a form that says which board would listen for what
  before anything starts.
- **Routes**, all under `/api/control/`: `boards` with `/look`, `/ask`, `/plan`, and for one
  board `/name`, `/enabled` and `/remove`; `devices/board/<id>` and `devices/boards` with
  `/heard`, `/heard/clear`, `/scan` and `/command`, whose only command is a stop. They are
  for administrators only, and a request names what to listen for, never a command of the
  firmware.
- **Kept**: the list of boards with their names and places, in `/data/devices.json`. What
  they heard is in memory only, like that of a Biscuit.

### Data views

While the receiver is off, every page under **Wardrive data** shows one
explanation of what these pages hold (files that wardrive nodes upload, not
live scans), that scanning does not need them, and how to turn the receiver on.

Stage 2, first part: the wardrive data that the receiver holds, read and
reviewed from the app. The receiver serves it on its administration socket
under `/v1/data/*` (`receiver/README.md`); the bridge calls it through
`receiver_admin.py` and reduces every answer with `receiver_data.py`.

| View | What it does |
| --- | --- |
| Dashboard (`#/data/dashboard`) | Totals, how much of the storage limit is used, counts by radio, detection, upload format and review state, each linking into Observations; index health (`PRAGMA quick_check` and the schema version) and a confirmed Re-index; **Make the index anew** where the index is damaged or the check finds something wrong |
| Observations (`#/data/observations`) | Search and filters (radio, detection, review state, signal range, dates, upload, with GPS only), kept in the address so a view can be bookmarked; inspect one record with its original row fields; set its review state, note and map exclusion |
| Device profiles (`#/data/devices`) | Each address seen, with what it is taken for and how sure that is, first and last seen, count, average signal and uploads; a profile with who heard it and its latest 250 sightings. In order of time, name, address, maker, brand and model, kind, technology, how often or how strong, and filtered by maker. A filter for each of the [ten kinds](architecture/decisions/0094-one-record-for-each-device-and-ten-kinds.md) here, in Observations and on the map |
| Findings (`#/data/findings`) | [What stands out](findings.md), with reasons, a status and notes; the detection modules and how each does |
| Uploads (`#/data/uploads`) | Each accepted upload with its node, format, size, hash and record count; its observations; the original file; delete |
| Audit log (`#/data/audit`) | The receiver's audit trail, newest first |

- **Who did it.** Each review, download, delete and re-index is written to the
  receiver's audit trail with the Home Assistant user id that ingress
  supplied (`X-Remote-User-Id`, sent on as `X-Cookie-Jar-Actor`).
- **Original files.** `POST api/data/uploads/<id>/original` (a POST, so the
  write guard applies). The receiver writes the audit row first and refuses
  the download if it cannot. The bridge streams the file in 64 KiB chunks
  with `application/octet-stream`, `Content-Disposition: attachment`,
  `no-store`, a `sandbox` CSP and the receiver's SHA-256 in
  `X-Upload-Sha256`; it stops at 256 MiB whatever the receiver declared. The
  file name is built by the bridge from the upload id and a known extension.
- **Delete.** The request must repeat the upload id as `confirm`, and the
  button asks twice. The receiver removes the archive first, then the index
  rows and records the hash and record count; if the archive cannot be
  removed, nothing is deleted.
- **An index that is damaged.** The Dashboard then says so in place of the numbers, says
  what may be lost, and has **Make the index anew**, which asks twice (`POST
  api/data/rebuild`). It shows how far that is, and at the end what was taken over from the
  old index and what was not. That stays on the Dashboard until somebody hides it. The page can
  be left meanwhile. Until it is done, the other
  views say why they are empty
  ([what it does](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#making-the-index-anew)).
- **Not a proxy.** Every filter is checked and rebuilt in the bridge (known
  keys only, each once; numbers in range; dates as ISO 8601; labels from a
  fixed character set) and checked again by the receiver. Page sizes are at
  most 100. Answers are cut to known fields; a text value is capped at 4096
  characters and a number must be finite. Error codes are compared with a
  known list, never echoed.
- **Bigger answers.** Data calls may return up to 2 MiB (the other admin
  calls stay at 256 KiB).

### Radio

The group **Radio** is there where the app can be given a USB stick. **Set up** lists the
sticks and switches the radio on and off, which starts the app again
(`GET api/radio`, `POST api/radio/use`, `POST api/radio/off`). With the radio on, the
group also has the pages of the [software radio](sdr/README.md#the-console): Receivers,
Scanner, Activity, Bookmarks, Band plans and Hardware.

These pages are the platform's own modules (`sdr/console/`), which the app serves and loads
when one of them is opened. They talk to `api/radio/v1/…`, which the app passes on to the
radio, and to one WebSocket. All of it is for administrators only. A page of the radio cannot
bring down the rest of the interface: if it cannot be loaded, it says so in its own place.
[The radio in the app](sdr/IN_THE_APP.md) has the rest.

### Map and saved searches

Stage 2, second part.

- **Map (`#/data/map`).** Every positioned observation that matches the
  filters, however many there are
  ([ADR-0029](architecture/decisions/0029-show-everything-recorded-on-the-map.md)).
  The page (`static/mapview.js`) asks for the area in view: the receiver
  answers with the single observations if there are at most 2,000, and with
  counts by area if there are more. `static/map.js` draws them on one
  `<canvas>`: no library, no inline styles, no HTML. A line under the map says
  how many of how many are in view: "about" where a count stands for an area
  that is only partly in view, and "loading" until the receiver has answered. A
  heatmap is the other way to show them.
- **Drives.** One upload is one line, with its own colour and letter and its
  length: the ten newest with something in view, or the one that was chosen. The
  line stops at a pause of 30 minutes and at a jump in position, so it never
  runs where nobody drove. An upload that stays within about 100 m has no line.
  The filters choose which drives are shown; a drive is always drawn whole.
- **Moving about.** Drag, pinch, double-tap or double-click, or the wheel (one
  zoom level for each notch). Keyboard: arrow keys move, + and − zoom, 0 fits.
  Choosing a count zooms into it. Choosing a dot opens the observation beside
  the map, or under it where there is no room, with its review form; saving it
  updates the map. The 20 largest places in view and the drives are also listed
  as tables, with the same actions, so nothing depends on seeing the canvas. The
  place, the zoom and the choices are kept while the page is open, in its memory
  and never in the address, which the browser would keep in its history.
  Observations and uploads link to the map, and the map to the list, with the
  same filters.
- **What is not on it.** Observations marked "Leave off the map", positions of
  exactly 0, 0 (a receiver without a fix), and networks whose name asks not to
  be mapped (ending in `_nomap`, or with `_optout` in it), with every other
  record of the same address. The receiver leaves these out; the last are left
  out of share-safe exports and first-seen events too. The page says that a
  position is where the receiver was, not where the
  device is.
- **Dates.** A day in the filters is a day where the browser is, on the map and
  in the observations view. The address holds its first and last second in UTC,
  as the receiver stores times.
- **Tiles are off unless configured.** A tile request tells the tile server
  which area is being looked at, so by default the map draws a plain
  latitude / longitude grid with a scale bar and the browser fetches nothing.
  The app options `map_tile_url` (a template with `{z}`, `{x}` and `{y}`, and
  optionally `{r}`, which becomes `@2x` on a high-density screen) and
  `map_tile_attribution` name a server, whose credit is shown on the map; the
  bridge checks the template
  (`bridge/biscuit_bridge/map_tiles.py`: `https`, or `http` to a private or
  loopback IP address only; each placeholder once and only in the path or
  query; no credentials or fragment) and adds its origin, and only its
  origin, to `img-src`. A template that fails is not used, and the map says
  why instead of the app stopping. Tiles are requested with no referrer, so
  the tile server does not learn the Home Assistant address either. The
  public `tile.openstreetmap.org` service is not a fit: its tile usage policy
  requires a `Referer`, which this app does not send, and it refuses
  requests without one.
- **Saved searches.** The filters of the observations view or the map, kept
  under a name (at most 50, names unique ignoring case) by the receiver in
  `saved_searches.json` beside its token registry, owner-only and written
  atomically. A saved search holds filters, never results. Filters are
  checked as a live request when one is saved and again when the file is
  read, so a hand-edited entry is skipped rather than run; a file that cannot
  be read is reported, never replaced.

### Export, lookup lists and Settings

Stage 2, third part.

- **Export (`#/data/export`).** The observations that match the filters (the
  "Export these…" link on the observations view and the map carries them
  over), as CSV, JSON, GeoJSON, KML or WiGLE's CSV, newest first, at most 10,000 rows;
  below the choice stands what each of them holds. The view says how many match, and after
  the export how many of those are in the file, whatever kept the others out. A CSV or JSON file can be uploaded again
  ([what is in a file](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#exports),
  [ADR-0044](architecture/decisions/0044-an-export-says-what-it-is-and-can-be-read-again.md)). Free-text
  search, here and in the views, finds exactly what was typed: `%` and `_` are
  not wildcards. The
  receiver builds the file and the bridge streams it to the browser with a
  64 MiB ceiling, as a download only (`Content-Disposition: attachment`,
  `nosniff`, a `sandbox` CSP).
- **Two privacy profiles.** *Share-safe* is the default: device addresses, names,
  mobile cell identities, what devices say of themselves and what your own classification
  rules say become `REDACTED`; altitude, the
  numbers of the index and what people wrote or set are dropped; networks whose name asks not
  to be mapped are left out with every record of their address; positions keep 0, 1 or 2
  decimal places (2 ≈ 1 km), and times the hour. The rows are in the order of what they say
  then. A cell identity is hidden because public lists turn it back into a place. The view
  says plainly that this
  reduces, but does not remove, the risk of identifying someone. *Evidence*
  carries the data as captured, for an investigation or a lawful request;
  it is named twice (the profile and a separate acknowledgement the button
  waits for) and the request must carry `confirm: "evidence"`. WiGLE's CSV is evidence
  only: choosing it switches share-safe off, and the page says that The Cookie Jar sends
  nothing to WiGLE. With the next format the choice is share-safe again.
- **Every export is audited, and fails closed.** The audit entry
  (`data_exported` or `evidence_exported`) records the format, profile,
  rows, matches, size, the file's SHA-256, the filters and the account that
  asked. Of a searched text it has a keyed digest, not the text
  ([ADR-0043](architecture/decisions/0043-what-people-wrote-lies-beside-the-upload.md)).
  If the entry cannot be written, no file is returned. The SHA-256 is
  shown to the user, so a file handed on can be matched to its entry.
- **Spreadsheet formula guard.** What a spreadsheet would run in a CSV cell gets a `'` before
  it: `=`, `+`, `-`, `@` (and their full-width forms), a tab, a carriage return or a line
  feed, at the beginning of the cell or behind a semicolon, a tab or a line break in it, where
  another separator than the comma begins a cell. The receiver takes it off when it reads the
  file again. WiGLE's CSV has no such mark, so those names are not in it. KML text has characters XML does not allow replaced and
  is escaped; a placemark is named after the network or address, never
  "REDACTED".
- **Lookup lists (Settings).** The built-in vendor prefixes, Bluetooth
  company identifiers, Bluetooth service UUIDs and detection rules are
  listed; an administrator can add a list of one of those kinds. The built-in
  ones name the holders of some 57,000 address prefixes, 3,400 Bluetooth companies
  and 780 services ([where they are from](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/wardrive_receiver/data/README.md)).
  A detection rule may carry `brand` and `model`, which Device profiles, Arriving now and the
  search then show for what it matches, and which go when the list is removed. An added
  list is fetched once by the receiver, only from `raw.githubusercontent.com`,
  `gist.githubusercontent.com` or `github.com` over HTTPS, with no
  redirects, a 4 MiB limit counted after decompression, a 30 second timeout
  and no proxy from the environment, and it is used **only if the file's
  SHA-256 is exactly the one given**: there is no unpinned path from the UI.
  The digest is checked before the file is parsed, then the entries are
  validated as the built-in lists are. Lists are kept in `lookup_lists.json`
  (owner-only, written atomically, at most 16) and applied under the
  receiver's accept lock, so an upload is labelled with one set or the
  other, never a mix. Nothing refreshes by itself: moving to a newer version
  means giving that version's SHA-256. Removing one needs a confirmation.
  Each change is audited (`lookup_list_added`, `lookup_list_updated` with
  the previous SHA-256, `lookup_list_removed`).
- **Detection signatures.** The classification rules in the order they are
  tried (added lists first, then the built-in ones), each with its match,
  category, confidence and where it came from; the fingerprint of the lookup
  data in use; and the history of lookup data sets that labelled at least
  one observation. Every observation records which set labelled it.
- **Settings (`#/settings`).** The app options that shape these views
  (`map_tile_url`, `receiver_retention_days`) shown read-only, because they
  are set in the app's Configuration tab and a change restarts the app; the
  export privacy rules; lookup lists; detection signatures.

Not in this part: first-seen device events published to Home Assistant
(opt-in, off by default) touch the bridge's MQTT publisher and the app
options, so they follow as their own pull request.
