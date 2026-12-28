# Changelog

## [1.0.0-alpha.11](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.10...v1.0.0-alpha.11) (2026-12-28)


### Features

* **app:** ask before a command changes a Biscuit for good, and need a named role behind ingress ([#143](https://github.com/infamousrusty/the-cookie-jar/issues/143)) ([4fd155c](https://github.com/infamousrusty/the-cookie-jar/commit/4fd155c514baa83cd7d5e99ea633cf33ccb06465))
* **bridge:** notice a lost Bluetooth link and restore it ([f88a08e](https://github.com/infamousrusty/the-cookie-jar/commit/f88a08e9e7c060c5a9274e2afddd99055af46ab0))
* stop what was started before letting go of a Biscuit ([#148](https://github.com/infamousrusty/the-cookie-jar/issues/148)) ([bfd1629](https://github.com/infamousrusty/the-cookie-jar/commit/bfd162911010eca1bbe105e9bb39fd496aa0120f))
* **the_cookie_jar:** connect to a Biscuit by itself, and again when the link is lost ([#147](https://github.com/infamousrusty/the-cookie-jar/issues/147)) ([ab29dd0](https://github.com/infamousrusty/the-cookie-jar/commit/ab29dd05205a3b0371e3a3503c38ab87cf6a8a2d))


### Bug Fixes

* **ha:** call this host's own Bluetooth adapter "local", not a proxy ([f88a08e](https://github.com/infamousrusty/the-cookie-jar/commit/f88a08e9e7c060c5a9274e2afddd99055af46ab0))

## [1.0.0-alpha.10](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.9...v1.0.0-alpha.10) (2026-12-28)


### ⚠ BREAKING CHANGES

* "Last BT observation" and "Last Wi-Fi AP" show when something was last heard, not what. Over MQTT they are new entities, and are off until you switch them on.
* The weakest signal that counts (`min_rssi`) holds for Wi-Fi networks too, and `biscuit/<node_id>/telemetry` has its documented fields only.
* Over MQTT only commands that listen, and stops, are taken; use the action `the_cookie_jar.run_command` for the others. That action needs an administrator for everything but scans that only listen and stops, and for the captures `sniff_pmkid`, `sniff_pmkid_channels` and `packetmonitor` too. The audit log has a new format.
* Before you update, switch off Auto update on the app's page and make a backup with Home Assistant's settings and this app in it: it is the only way back. The integration Biscuit Recon is now The Cookie Jar, and the app installs it. For that the app has write access to Home Assistant's configuration folder from this release on. The Supervisor gives an app the whole folder or none of it, so the app's AppArmor profile closes it to everything but the app's installer, which reaches the integration's own folder, `.the_cookie_jar` and `custom_components` and cannot read `secrets.yaml`. Home Assistant OS enforces the profile; on a system that does not, the app says so (`HOST-01`). After the update, restart Home Assistant and take your Biscuits over under Devices. Change your automations: actions are called `the_cookie_jar.*` instead of `biscuit_recon.*`, and a Biscuit's device is a new one. The quick start, under Coming from Biscuit Recon, has every step.
* **app:** `sniff_pmkid_d` and `sniff_pmkid_dl` send deauthentication frames and are attacks now. An automation that uses one needs attacks enabled, the terms accepted and `confirm` with the command's key; over MQTT they are refused. The integration's `last_error` attribute and the bridge's state over MQTT carry a fixed code instead of the Biscuit's own words.

### Features

* **app:** choose what a Biscuit listens for, one scan or several in turns ([#121](https://github.com/infamousrusty/the-cookie-jar/issues/121)) ([e103445](https://github.com/infamousrusty/the-cookie-jar/commit/e10344544815957d12369665a3da7463e189369e))
* **app:** record how a Biscuit stops at the end of a capture ([#127](https://github.com/infamousrusty/the-cookie-jar/issues/127)) ([bfc7a2c](https://github.com/infamousrusty/the-cookie-jar/commit/bfc7a2c2945cbb45549d098578ee35f45a3f4dcc))
* decide by class who may use a command, and log who asked ([a7cc52a](https://github.com/infamousrusty/the-cookie-jar/commit/a7cc52aa0be8be996d9ccee514404cf3b1ec5836))
* decide in one place what may leave of what a scan hears ([4ce3a1d](https://github.com/infamousrusty/the-cookie-jar/commit/4ce3a1db8cf90798795e976ca4000dbbb9d2cc62))
* keep what a scan heard out of Home Assistant's history ([92fcba0](https://github.com/infamousrusty/the-cookie-jar/commit/92fcba0937643a6816b657e1eb0c917c4965188d))
* One product: the app installs The Cookie Jar's integration ([#119](https://github.com/infamousrusty/the-cookie-jar/issues/119)) ([f700249](https://github.com/infamousrusty/the-cookie-jar/commit/f7002495a2f8a5fca55d1dbdfa12d8f6a8d15762))
* **receiver:** open sockets to the network only, once the receiver has started ([#132](https://github.com/infamousrusty/the-cookie-jar/issues/132)) ([7526b0e](https://github.com/infamousrusty/the-cookie-jar/commit/7526b0e7f18242e3b9b36f80af93d50c270a5675))


### Bug Fixes

* record a whole Bluetooth capture, and read names with commas ([#124](https://github.com/infamousrusty/the-cookie-jar/issues/124)) ([de39091](https://github.com/infamousrusty/the-cookie-jar/commit/de390918c4d6baa823190d3c0b36ce879f6fdbbf))

## [1.0.0-alpha.9](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.8...v1.0.0-alpha.9) (2026-12-26)


### ⚠ BREAKING CHANGES

* **bridge:** a command published with the retain flag is not carried out when the bridge connects. An automation that publishes commands has to do so without the flag.
* `biscuit/<node_id>/observation/sta` no longer carries `mac` and `fields`. Use `id`, `bssid`, `channel`, `band` and `rssi` instead.

### Features

* **app:** fit every screen, sharp and at the reader's own text size ([#116](https://github.com/infamousrusty/the-cookie-jar/issues/116)) ([5723a8e](https://github.com/infamousrusty/the-cookie-jar/commit/5723a8eb832352cb5592d49f77211b1cf89070a4))


### Bug Fixes

* **bridge:** take commands from MQTT only as small JSON objects, and keep the command loop running ([#120](https://github.com/infamousrusty/the-cookie-jar/issues/120)) ([4501e82](https://github.com/infamousrusty/the-cookie-jar/commit/4501e82501a9d7eabed9076fd78027cf433c6f80))
* read Wi-Fi clients in full and publish them under their pseudonym ([#118](https://github.com/infamousrusty/the-cookie-jar/issues/118)) ([50d7a37](https://github.com/infamousrusty/the-cookie-jar/commit/50d7a37ad2d4c198813ba645efb3121148fe1208))

## [1.0.0-alpha.8](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.7...v1.0.0-alpha.8) (2026-12-25)


### Features

* **adapters:** ESP32 Marauder adapter, command side (DEV-01) ([#108](https://github.com/infamousrusty/the-cookie-jar/issues/108)) ([e8af36a](https://github.com/infamousrusty/the-cookie-jar/commit/e8af36aac97b01bc962693a71ff2dccddb798c35))
* **app:** list what a connected Biscuit hears, and add the app to the sidebar ([#111](https://github.com/infamousrusty/the-cookie-jar/issues/111)) ([fa5e6e4](https://github.com/infamousrusty/the-cookie-jar/commit/fa5e6e4a5dab58b317165ecf0a12169c2fe8e69e))
* **app:** open the interface at the app's address and retire the legacy page ([#109](https://github.com/infamousrusty/the-cookie-jar/issues/109)) ([d2e0f5a](https://github.com/infamousrusty/the-cookie-jar/commit/d2e0f5a085551ebfe1fb9399782578f9c796e2c4))
* **app:** record a Biscuit's lines, redacted, for decoder development ([#110](https://github.com/infamousrusty/the-cookie-jar/issues/110)) ([2bc9cb9](https://github.com/infamousrusty/the-cookie-jar/commit/2bc9cb9bcd6a431521131aa9b60c5ffc418cae3b))
* **app:** show everything recorded on the map ([#113](https://github.com/infamousrusty/the-cookie-jar/issues/113)) ([9658294](https://github.com/infamousrusty/the-cookie-jar/commit/96582943a810ac68780a38b0f51148db12e2bcdc))
* **platform:** Biscuit reference adapter (DEV-00) ([#106](https://github.com/infamousrusty/the-cookie-jar/issues/106)) ([876b725](https://github.com/infamousrusty/the-cookie-jar/commit/876b7257883255d557719db299388c7577d8d9e4))
* **platform:** capability dispatcher and per-transport routing (DEV-00) ([#104](https://github.com/infamousrusty/the-cookie-jar/issues/104)) ([39a980b](https://github.com/infamousrusty/the-cookie-jar/commit/39a980b86bcd1664c37ac2c886c86b39951cb576))
* **platform:** device registry and event bus (DEV-00) ([#101](https://github.com/infamousrusty/the-cookie-jar/issues/101)) ([955a191](https://github.com/infamousrusty/the-cookie-jar/commit/955a191800b0baf4e3f83caefc13441c8f7e470d))
* **platform:** recon platform contracts v1 (DEV-00) ([#100](https://github.com/infamousrusty/the-cookie-jar/issues/100)) ([7f05a8f](https://github.com/infamousrusty/the-cookie-jar/commit/7f05a8fad56e2fe075f0f45a858008dd3b5ab894))
* **platform:** serial transport over the Transport protocol (DEV-00) ([#105](https://github.com/infamousrusty/the-cookie-jar/issues/105)) ([d74e55c](https://github.com/infamousrusty/the-cookie-jar/commit/d74e55ca972264f73027bb89c92e6a886f2ab16b))
* **platform:** session supervisor and transport protocol (DEV-00) ([#103](https://github.com/infamousrusty/the-cookie-jar/issues/103)) ([9df5488](https://github.com/infamousrusty/the-cookie-jar/commit/9df5488951f75eb961dab9cffeb39b4d0263403c))

## [1.0.0-alpha.7](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.6...v1.0.0-alpha.7) (2026-12-23)


### Features

* **app:** drive proxied Biscuits as fully as the integration from the app ([#84](https://github.com/infamousrusty/the-cookie-jar/issues/84)) ([ff669f5](https://github.com/infamousrusty/the-cookie-jar/commit/ff669f5c11011bd6a0913ad26bfb7231543a6f0b))
* **app:** export with privacy profiles, pinned lookup lists and Settings ([#87](https://github.com/infamousrusty/the-cookie-jar/issues/87)) ([5edc0e2](https://github.com/infamousrusty/the-cookie-jar/commit/5edc0e20063fc931d68525fbb5f4a4ddb2954c14))
* **app:** offline map and saved searches in the app's data views ([#86](https://github.com/infamousrusty/the-cookie-jar/issues/86)) ([e52f1ce](https://github.com/infamousrusty/the-cookie-jar/commit/e52f1ce21605258f1062b13b2e1e2514b73ad6f7))
* **app:** show the release notes on Home Assistant's update screens and in the app ([#93](https://github.com/infamousrusty/the-cookie-jar/issues/93)) ([120e136](https://github.com/infamousrusty/the-cookie-jar/commit/120e13640839bc06e56d5df852e1334fd93fa414))
* **app:** wardrive data views in the app (dashboard, observations, devices, uploads, audit) ([#85](https://github.com/infamousrusty/the-cookie-jar/issues/85)) ([8131ff1](https://github.com/infamousrusty/the-cookie-jar/commit/8131ff114403ac57a4f3122fa9640c758ee4f046))
* **receiver:** opt-in first-seen device events in Home Assistant ([#88](https://github.com/infamousrusty/the-cookie-jar/issues/88)) ([4c32a15](https://github.com/infamousrusty/the-cookie-jar/commit/4c32a15209aefcec28b0d19bc8a7005da8f58983))

## [1.0.0-alpha.6](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.5...v1.0.0-alpha.6) (2026-12-16)


### Features

* **recon:** validated command arguments and a sniffbt type scan surface ([#82](https://github.com/infamousrusty/the-cookie-jar/issues/82)) ([926e08a](https://github.com/infamousrusty/the-cookie-jar/commit/926e08a9832944e0d5405dab5fd980ac4fd544e7))


### Bug Fixes

* **app:** plain MQTT to your own broker by a hidden opt-in, and quiet the alpha.5 log noise ([#83](https://github.com/infamousrusty/the-cookie-jar/issues/83)) ([f10b5d1](https://github.com/infamousrusty/the-cookie-jar/commit/f10b5d12f9ebcd22796193433bf91dfe57180533))
* **bridge:** refuse attack commands over MQTT on every profile, and measure the Mosquitto app's access list ([#79](https://github.com/infamousrusty/the-cookie-jar/issues/79)) ([f046082](https://github.com/infamousrusty/the-cookie-jar/commit/f046082cccaf8a45057eb14fa658f610789ead50))

## [1.0.0-alpha.5](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.4...v1.0.0-alpha.5) (2026-12-16)


### Features

* **addon:** add an icon and logo for the app and brand images for the integration ([#71](https://github.com/infamousrusty/the-cookie-jar/issues/71)) ([b563d01](https://github.com/infamousrusty/the-cookie-jar/commit/b563d01942d6cdd9567f2ff99efb639224b11d04))
* **addon:** connect to the host's own MQTT broker with one choice, and say what is missing instead of stopping ([#69](https://github.com/infamousrusty/the-cookie-jar/issues/69)) ([bd500c7](https://github.com/infamousrusty/the-cookie-jar/commit/bd500c7240cb3817591985615c782239c2e40658))
* **bridge:** publish the upload receiver's counters as Home Assistant entities ([#70](https://github.com/infamousrusty/the-cookie-jar/issues/70)) ([a1879c7](https://github.com/infamousrusty/the-cookie-jar/commit/a1879c7c92ca83da1dee8ee25661abe954b08761))
* **receiver:** find first-seen devices through an index and record which lookup data labelled each observation ([#74](https://github.com/infamousrusty/the-cookie-jar/issues/74)) ([3a54894](https://github.com/infamousrusty/the-cookie-jar/commit/3a54894fea93eb3efd36c6df20a616f4ac1baaf5))
* **receiver:** support diagnostics that hold settings and counts, never the data ([#73](https://github.com/infamousrusty/the-cookie-jar/issues/73)) ([7baa799](https://github.com/infamousrusty/the-cookie-jar/commit/7baa799114bd6f709a02d601a597d8064162b2fd))
* **recon:** add passive scan buttons to the Biscuit device and finish diagnostics redaction ([#72](https://github.com/infamousrusty/the-cookie-jar/issues/72)) ([9bd41d3](https://github.com/infamousrusty/the-cookie-jar/commit/9bd41d3667238bf9c203888df40a9ea4fa8a0c47))


### Bug Fixes

* **addon:** install the app image's Python packages from a hashed lock, from PyPI only ([#76](https://github.com/infamousrusty/the-cookie-jar/issues/76)) ([779f756](https://github.com/infamousrusty/the-cookie-jar/commit/779f7562abc1a818675100d31fd465206d176e67))
* **legal:** treat an unreadable acceptance record as "not accepted", and test the terms step end to end ([#78](https://github.com/infamousrusty/the-cookie-jar/issues/78)) ([abe838d](https://github.com/infamousrusty/the-cookie-jar/commit/abe838d07f6b814f3ab1788328ba987e56b5befe))

## [1.0.0-alpha.4](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.3...v1.0.0-alpha.4) (2026-12-15)


### Bug Fixes

* **addon:** name the option and the file when the broker certificates cannot be used ([#66](https://github.com/infamousrusty/the-cookie-jar/issues/66)) ([f7bb00f](https://github.com/infamousrusty/the-cookie-jar/commit/f7bb00f80aa524fb1b12c3c257f2cd784cc419b9))
* **bridge:** report a session the broker ends before answering, and add an EMQX broker guide ([#68](https://github.com/infamousrusty/the-cookie-jar/issues/68)) ([93dec41](https://github.com/infamousrusty/the-cookie-jar/commit/93dec41ca414b1fd95d424ee662ed3110750b145))
* **recon:** report why a Biscuit cannot be connected to ([#62](https://github.com/infamousrusty/the-cookie-jar/issues/62)) ([03fbcde](https://github.com/infamousrusty/the-cookie-jar/commit/03fbcde9d675211c2bf6e3f29584e287c77949ea))

## [1.0.0-alpha.3](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.2...v1.0.0-alpha.3) (2026-12-15)


### Features

* **addon:** install from the published image and make the repository an app repository ([#49](https://github.com/infamousrusty/the-cookie-jar/issues/49)) ([ddff783](https://github.com/infamousrusty/the-cookie-jar/commit/ddff783907474752516730259275b18116d8d34a))
* **addon:** run the upload receiver as an optional second service ([#48](https://github.com/infamousrusty/the-cookie-jar/issues/48)) ([fe6908f](https://github.com/infamousrusty/the-cookie-jar/commit/fe6908fa77dcb0176b337ab4a5e154bb7a8acc62))
* **webui:** manage upload node credentials from the admin UI ([#47](https://github.com/infamousrusty/the-cookie-jar/issues/47)) ([7815eba](https://github.com/infamousrusty/the-cookie-jar/commit/7815eba36f581e688c4aabc001a3d319bb776372))


### Bug Fixes

* **ci:** one release approval, a red Promote when nothing moved, Dependabot on dev ([#60](https://github.com/infamousrusty/the-cookie-jar/issues/60)) ([f1857a0](https://github.com/infamousrusty/the-cookie-jar/commit/f1857a0a0779298a35bbd7f7f0ffa9cd82f31f1c))
* **ci:** release-aware link check, HACS categories and code-scanning findings in tests ([#51](https://github.com/infamousrusty/the-cookie-jar/issues/51)) ([e5753db](https://github.com/infamousrusty/the-cookie-jar/commit/e5753db91c9b3fdf72c5d193aadae08d6b91e52d))
* **receiver:** use synthetic device addresses in fixtures and repair public links ([#50](https://github.com/infamousrusty/the-cookie-jar/issues/50)) ([12c13e1](https://github.com/infamousrusty/the-cookie-jar/commit/12c13e118c0ad10ba0628929047a100a9294bea9))

## [1.0.0-alpha.2](https://github.com/infamousrusty/the-cookie-jar/compare/v1.0.0-alpha.1...v1.0.0-alpha.2) (2026-12-14)


### Features

* **addon:** make the add-on buildable, startable and tested in CI ([#37](https://github.com/infamousrusty/the-cookie-jar/issues/37)) ([e341249](https://github.com/infamousrusty/the-cookie-jar/commit/e34124988dc9b65e2b5bffe77f8c56eb896969ed))
* **receiver:** bearer-token upload listener and node credential handling ([#39](https://github.com/infamousrusty/the-cookie-jar/issues/39)) ([fb9188d](https://github.com/infamousrusty/the-cookie-jar/commit/fb9188db94242ffc90054426b4db446773541fd7))
* **receiver:** import wardrive-manager HA-independent core with S1/S4/S9 hardening ([#17](https://github.com/infamousrusty/the-cookie-jar/issues/17)) ([ff2dcc6](https://github.com/infamousrusty/the-cookie-jar/commit/ff2dcc660247b4a9f38c083b328526fe5c29bcbe))
* **receiver:** retention purge on a timer and quarantine for unindexable archives ([#40](https://github.com/infamousrusty/the-cookie-jar/issues/40)) ([a35c9e5](https://github.com/infamousrusty/the-cookie-jar/commit/a35c9e500799c5be9a26f9156bd61b5f3d03bd96))
* **release:** publish signed multi-arch add-on images to GHCR, off by default ([#45](https://github.com/infamousrusty/the-cookie-jar/issues/45)) ([7717fb8](https://github.com/infamousrusty/the-cookie-jar/commit/7717fb8f7498e52d9373d9b7eba0dc0df195f0a3))
* **webui:** unified admin UI shell with strict CSP baseline (Stage 1) ([#19](https://github.com/infamousrusty/the-cookie-jar/issues/19)) ([d57aecf](https://github.com/infamousrusty/the-cookie-jar/commit/d57aecf2513b4a9e459b6346952cad0935fcda53))


### Bug Fixes

* **addon:** stop tracking the staged build context ([#44](https://github.com/infamousrusty/the-cookie-jar/issues/44)) ([6b45b55](https://github.com/infamousrusty/the-cookie-jar/commit/6b45b55a3395c9eb747442d71081a1a02077a5e1))
* **biscuit_recon:** bound the Bluetooth notify path and fix the default hashed mode ([#42](https://github.com/infamousrusty/the-cookie-jar/issues/42)) ([96fa07d](https://github.com/infamousrusty/the-cookie-jar/commit/96fa07d6395ac416f800e6c1f92b7d108fca086b))
* **bridge:** start without the MQTT broker and join it when it appears ([#41](https://github.com/infamousrusty/the-cookie-jar/issues/41)) ([2f7aaec](https://github.com/infamousrusty/the-cookie-jar/commit/2f7aaecb6bca0bc1316a86366c1ec2739a183a74))
* **ci:** keep the release PR up to date with dev ([#38](https://github.com/infamousrusty/the-cookie-jar/issues/38)) ([9bf79fe](https://github.com/infamousrusty/the-cookie-jar/commit/9bf79fec93548d96a749cd90f0f1e58c8a87e0db))
* **ci:** make the promotion PR approve-only and name the recovery path ([#32](https://github.com/infamousrusty/the-cookie-jar/issues/32)) ([a7e8561](https://github.com/infamousrusty/the-cookie-jar/commit/a7e856161717d8876e0489ea05bc5745a48cc7e5))
* **ci:** Promote green gate checks required contexts only ([#25](https://github.com/infamousrusty/the-cookie-jar/issues/25)) ([093044d](https://github.com/infamousrusty/the-cookie-jar/commit/093044d3b717e9c07d1c597c7903f2cc7659ace7))
* **ci:** Promote green-gate reads via GITHUB_TOKEN (App 403) ([#24](https://github.com/infamousrusty/the-cookie-jar/issues/24)) ([7e3969e](https://github.com/infamousrusty/the-cookie-jar/commit/7e3969e4d2a58659c529151ab34532450347e567))
* **ci:** Promote job uses no environment (run-from-main collision) ([#23](https://github.com/infamousrusty/the-cookie-jar/issues/23)) ([d29a189](https://github.com/infamousrusty/the-cookie-jar/commit/d29a18989ed28910d60e956bbbccae321802fde9))
* **ci:** verify promoted SHA via trunk checks + run CI on dev push ([#27](https://github.com/infamousrusty/the-cookie-jar/issues/27)) ([f8b74ce](https://github.com/infamousrusty/the-cookie-jar/commit/f8b74ceedca4f27b91741dfb48223b7b76c9b647))
* **docs:** give slow hosts longer and more retries in the link check ([#35](https://github.com/infamousrusty/the-cookie-jar/issues/35)) ([8bede44](https://github.com/infamousrusty/the-cookie-jar/commit/8bede44de0e00ed46b7065ec758af833b195c95a))
* **docs:** scope Lychee exclusion for the private sibling repo link ([#26](https://github.com/infamousrusty/the-cookie-jar/issues/26)) ([f93d7ef](https://github.com/infamousrusty/the-cookie-jar/commit/f93d7efa34b5914fe12d849b7ff986614d323c2b))
* **release:** hold the alpha track, stamp versions, gate the tag on CI ([#28](https://github.com/infamousrusty/the-cookie-jar/issues/28)) ([61fd6c1](https://github.com/infamousrusty/the-cookie-jar/commit/61fd6c14161c3ac8d47f3274641d3d87eb2ad603))
* **release:** open the release PR on dev and release when it reaches main ([#30](https://github.com/infamousrusty/the-cookie-jar/issues/30)) ([96c3c32](https://github.com/infamousrusty/the-cookie-jar/commit/96c3c322e39fe65d2e5d22c8ef54f469f7c2cd28))
* **webui:** accept connections from the ingress gateway only ([#46](https://github.com/infamousrusty/the-cookie-jar/issues/46)) ([02dd487](https://github.com/infamousrusty/the-cookie-jar/commit/02dd487b55dff10018b29e0d95b9a0122d3ec52f))

## [1.0.0-alpha.1](https://github.com/infamousrusty/the-cookie-jar/releases/tag/v1.0.0-alpha.1) (2026-12-13)


### Features

* BLE control + full-band observability + add-on device UI ([571c5cf](https://github.com/infamousrusty/the-cookie-jar/commit/571c5cf51676589d10d2a2eb0525b4472809e80b))
* first-run legal interlock, HA device health, roadmap & quick-start ([99474e0](https://github.com/infamousrusty/the-cookie-jar/commit/99474e0be2ba0ea9033b0e728a4f90dcc6798565))
* full documented command catalogue with gated, audited attacks ([59bf0d1](https://github.com/infamousrusty/the-cookie-jar/commit/59bf0d1cd6018795e7f5629b183e31f1cbbcf2bb))
* **ha:** add Home Assistant distribution validation (hassfest, HACS, add-on) ([c456623](https://github.com/infamousrusty/the-cookie-jar/commit/c4566237a9e1a7c83f803a7c891e1e3e4f382895))
* HAOS-controlled Biscuit recon fleet (first increment) ([d7d7947](https://github.com/infamousrusty/the-cookie-jar/commit/d7d7947c274675e3b84760cae686cde0bb6e11f6))
* **onboarding:** claim-based device add — verify serial over GATT ([c806075](https://github.com/infamousrusty/the-cookie-jar/commit/c806075680e692102069055410f80b8f338c8c1f))
* **onboarding:** firmware second factor + MAC fallback for unprovisioned units ([3f47622](https://github.com/infamousrusty/the-cookie-jar/commit/3f476222ef253e6a2b2d0280d2b47c2ff3129be2))
* proxy-node path — HA custom integration (no host Bluetooth adapter) ([660d86b](https://github.com/infamousrusty/the-cookie-jar/commit/660d86bcd409d4ba68cdf78ec2f3707555f134f2))
* **release:** add dev→staging→main release flow and governance spec ([c267884](https://github.com/infamousrusty/the-cookie-jar/commit/c267884476b04bb49601f072026ad39098dc2b75))
* **security:** Priority 2-3 — Semgrep, dependency auditing, CodeQL, fuzzing ([bc2e92d](https://github.com/infamousrusty/the-cookie-jar/commit/bc2e92d09f4ae854b39d351517669f2014486bfa))


### Miscellaneous Chores

* release as 1.0.0-alpha.1 ([#13](https://github.com/infamousrusty/the-cookie-jar/issues/13)) ([9bc65c8](https://github.com/infamousrusty/the-cookie-jar/commit/9bc65c8fcb7f2c77a1e5ee5d1374c44f6e8b7bf2))

## 0.1.1 (2026-12-13, never tagged or published)


### Features

* BLE control + full-band observability + add-on device UI ([571c5cf](https://github.com/infamousrusty/the-cookie-jar/commit/571c5cf51676589d10d2a2eb0525b4472809e80b))
* first-run legal interlock, HA device health, roadmap & quick-start ([99474e0](https://github.com/infamousrusty/the-cookie-jar/commit/99474e0be2ba0ea9033b0e728a4f90dcc6798565))
* full documented command catalogue with gated, audited attacks ([59bf0d1](https://github.com/infamousrusty/the-cookie-jar/commit/59bf0d1cd6018795e7f5629b183e31f1cbbcf2bb))
* **ha:** add Home Assistant distribution validation (hassfest, HACS, add-on) ([c456623](https://github.com/infamousrusty/the-cookie-jar/commit/c4566237a9e1a7c83f803a7c891e1e3e4f382895))
* HAOS-controlled Biscuit recon fleet (first increment) ([d7d7947](https://github.com/infamousrusty/the-cookie-jar/commit/d7d7947c274675e3b84760cae686cde0bb6e11f6))
* **onboarding:** claim-based device add — verify serial over GATT ([c806075](https://github.com/infamousrusty/the-cookie-jar/commit/c806075680e692102069055410f80b8f338c8c1f))
* **onboarding:** firmware second factor + MAC fallback for unprovisioned units ([3f47622](https://github.com/infamousrusty/the-cookie-jar/commit/3f476222ef253e6a2b2d0280d2b47c2ff3129be2))
* proxy-node path — HA custom integration (no host Bluetooth adapter) ([660d86b](https://github.com/infamousrusty/the-cookie-jar/commit/660d86bcd409d4ba68cdf78ec2f3707555f134f2))
* **release:** add dev→staging→main release flow and governance spec ([c267884](https://github.com/infamousrusty/the-cookie-jar/commit/c267884476b04bb49601f072026ad39098dc2b75))
* **security:** Priority 2-3 — Semgrep, dependency auditing, CodeQL, fuzzing ([bc2e92d](https://github.com/infamousrusty/the-cookie-jar/commit/bc2e92d09f4ae854b39d351517669f2014486bfa))
