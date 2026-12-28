# Software radio platform

!!! warning "Status: not usable yet"
    This page describes what is being built. So far the repository holds the formats,
    accounts and rights, the drivers for sticks and ESP32 boards, the part that finds, reserves
    and opens radios, the one that works out their spectrum and their sound, a scanner,
    decoders, recordings, and a console for all of it, over HTTPS for other machines. It starts
    with Docker Compose, or inside The Cookie Jar app. No real radio has been tested. The [roadmap](DEVELOPMENT_ROADMAP.md) says what is done, partly done and
    outstanding.

One web console for several radio receivers: USB sticks, ESP32 boards and
receivers on the network. It shows spectrum and waterfall, plays and records audio, scans,
keeps a history of signals, and decodes some of them. It is **receive-only**.

It is a set of small services of its own in `sdr/`. There are two ways to run them:

- **Inside The Cookie Jar app**, for a stick in the machine that runs Home Assistant and for
  radios on [other machines](IN_THE_APP.md#3-radios-on-other-machines). It is off until you
  switch it on ([how](IN_THE_APP.md)).
- **With Docker Compose** on a machine of its own, without Home Assistant
  ([how](DOCKER_DEPLOYMENT.md)). The rest of this page is about that
  one; the pages of the console are the same in both.

| Page | What it says |
| --- | --- |
| [In the app](IN_THE_APP.md) | How to switch the radio on in The Cookie Jar, and what is different there |
| [Run it with Docker](DOCKER_DEPLOYMENT.md) | Start, HTTPS, settings, backups, updates and the way back, published images |
| [Architecture](ARCHITECTURE.md) | The processes, what each may do, and how data flows |
| [Hardware support](HARDWARE_SUPPORT.md) | What each radio can do, and which were tested |
| [Drivers](DRIVER_ADAPTERS.md) | How a radio is reached, and how to test yours |
| [Signal processing](DSP_PIPELINE.md) | How samples become a spectrum and sound, what the figures mean, and what it takes |
| [Scanner](SCANNER_ENGINE.md) | What a scan does, what counts as a signal, who comes first, and what it can miss |
| [Data schemas](DATA_SCHEMAS.md) | Records, stream frames, ids and error codes |
| [API reference](API_REFERENCE.md) | What a program or a page can ask for, and who may |
| [Operations](OPERATIONS.md) | Recordings and their limits, numbers for Prometheus, a broker for MQTT |
| [Security and privacy](SECURITY.md) | Threats, boundaries, and what is off at the start |
| [Testing](TESTING.md) | What is tested, and how to run it |
| [Roadmap](DEVELOPMENT_ROADMAP.md) | The pull requests, in order, with their state |

## The console

[Start the platform](DOCKER_DEPLOYMENT.md), open
`http://localhost:8460` on the same machine and sign in. The page loads nothing from
anywhere else, so it works without the internet. Safari has refused to keep a sign-in on
`http://localhost` for years ([WebKit bug 232088](https://bugs.webkit.org/show_bug.cgi?id=232088),
corrected in 2026). If yours still does, the page says so: use another browser, or
[HTTPS](DOCKER_DEPLOYMENT.md#2-reach-it-from-other-machines).

| Page | For |
| --- | --- |
| Receivers | Every radio with its state, settings, level and lost samples |
| The console of a radio | Spectrum and waterfall, tuning, and the settings of the radio |
| Scanner | Scans that go on now, earlier ones, and the profiles that say what to scan and how |
| Activity | The signals that scans have heard, as they come and from the last 30 days, or for as long as `history_days` says |
| Recordings | What was recorded: play, fetch, delete, and how long and how much is kept |
| Decoders | Programs that make sense of weather sensors, aircraft, ships and more, and what they have heard |
| Bookmarks | Frequencies to come back to, and the files for them |
| Band plans | Who uses which band, which plan is in use, and the notices about listening, recording and decoding |
| Hardware | Putting radios into service, names, drivers, what each radio can do, when it was open; the machines that radios are plugged into |
| My account | Password, signing out |

A radio has a *middle*, and hears a band round it. The *channel* is the part of the band
that you look at, and yours alone. A click, a typed frequency or a step moves the channel.
The radio itself is tuned only when the channel would leave the band, and then a quarter
of the band beside it, because many radios make a signal of their own in the middle. Only
whoever has reserved the radio can do that; everybody else can still look round in what it
hears now.

The *mode* says how a channel is received, and gives it the width that fits. A sideband
lies on one side of the frequency. A **bookmark** keeps frequency, mode, width and
squelch. *Tune* on its page, or beside the spectrum, brings all of them back, and so does
a click on its name in the spectrum. Bookmarks are for everybody who uses the platform;
*markers* stay in the browser.

The **band plan** in use is drawn below the spectrum, and the line below the frequency
says what it says about it: who the band is for, and whether everybody may listen. That is a
note from the source of the plan, and not legal advice. Administrators make plans, copy
them and choose the one in use. One comes with the platform, for the [United
Kingdom](BAND_PLANS.md), and is not in use until it is chosen.

**Listening.** *Listen* plays the channel, with its mode, width and squelch. Two things come
first, and an administrator does both under *Band plans*: a plan in which the band is meant
for everyone, and the notice about the law, which is read and accepted once for the whole
platform. Everything else stays silent, and the page says why
([the reasons](../architecture/decisions/0058-let-people-hear-and-keep-only-what-is-meant-for-everyone.md)).
Listening needs the role *operator*. It does not need the radio itself: whoever looks on
while somebody else tunes can listen to any channel in what the radio hears.

The sound goes on while you look at other pages. The bar below them says what you hear, how
strong it is and how often it was interrupted, or why there is no sound, and has the volume,
*Mute* and *Stop listening*. What was refused is asked for again every few seconds, so the
sound begins by itself once an administrator has chosen a plan or accepted the notice. A page plays one channel at a time. Some browsers hold sound back until
somebody has pressed something on the page; then the bar has a button for that. The sound
is about 0.3 seconds late.

| | |
| --- | --- |
| Tune | click, or left and right by one step, with Shift by ten |
| Zoom | turn the wheel, pinch, or `+` and `-`. `0` shows the whole band, `C` goes to the channel |
| Move | drag, or Page up and Page down |
| Width of the channel | drag its edge, or `[` and `]` |
| Listen, or stop that | `L` |
| Record, or stop that | `R` |
| Peak hold, marker, pause | `P`, `M`, space |

The keys work when the picture is chosen, by a click or with Tab. Everything in the
picture is also below it as text: the level in the channel, the noise, the five strongest
signals, lost samples and overload.

Levels are in dBFS, decibels below the most that the radio can take, and not calibrated
([what the figures mean](DSP_PIPELINE.md)). The waterfall keeps between 30 seconds and ten
minutes, in the page only: a new load begins an empty one. The channel, the look of the
picture and the markers of each radio stay in the browser, for everybody who uses the same
one.

A radio that you have started goes on while you look at another page of the console. It
ends with *Stop*, which is on its card under *Receivers* too, with signing out, and half a
minute after the tab was closed. One tab controls a radio; another one of yours looks on
until you press *Control it here* there.

**Scanning.** A *scan profile* says what a scan goes through (a search for any signal in one
range or several, a range channel by channel, or bookmarks), what counts as a signal, how
long the scan stays with one, what it comes back to again and again, and what it never looks
at. *Start* asks for the radio and its sample rate: the higher that is, the more the radio
hears at once. The scan runs in the platform and not in the page, so it goes on when you
close the browser. *Has heard* says how much of all there was the radio has listened to. If
it is less than everything, there can have been signals that nobody heard
([why, and how much](SCANNER_ENGINE.md)).

*Listen* on the card of a scan plays whatever it stays with, and is silent in between. The
squelch follows the signal by itself. In a search nobody knows the exact frequency of a
sideband, so speech there can sound too high or too low; a bookmark has it right.

While a scan stays with a signal, *Go on* sends it on, and *Lock it out* also keeps it from
coming back for as long as the scan lasts; the profile takes that over if you want it to.
Whoever presses *Start* at the console of the radio has it at once. The scan waits, and goes
on by itself when the radio is free. A scan takes no radio from a person.

*Activity* shows when and where something was heard, and how strong: no sound, and nothing
of what it was. *Tune* goes there with the radio that heard it. *Longer than* stands where
the scan came or went before the signal did.

**Recording.** *Record* beside *Listen* keeps the sound of the channel, or its samples, in a
file. It needs a notice of its own, because it keeps what people have said, and works only
where you may listen. The recording is made by the platform, so it goes on when the page is
closed, for as long as the radio is open. When you start a scan, a tick lets it record what it
stays with. *Recordings* plays them, and every file is deleted after seven days unless an
administrator says something else ([the limits](OPERATIONS.md#1-recordings)).

**Decoding.** An administrator accepts the notice about decoding, and then *New decoder*
under *Decoders* asks what to decode, with which radio and where. It works by itself from then
on, whenever nobody uses the radio, and also while somebody looks at the same band. *Heard* has
one row for each thing, with what was said last. What is kept, and what never is, is under
[Decoders](DECODER_PLUGINS.md).

**Files.** *Save everything* under *Bookmarks* writes bookmarks, scan profiles and your own
band plans to one file, which another platform takes as it is, up to 8 MB. *Save the
bookmarks as a table* is for a spreadsheet, with a row for each and these columns in any
order: `name`, `frequency_hz`, `mode` (`nfm`, `wfm`, `am`, `usb`, `lsb`, `cw`), and if you
want `bandwidth_hz`, `squelch_dbfs`, `tags`, `note` and `bookmark_id`. A `'` where a text or
a part of it after a semicolon begins with `=`, `+`, `-` or `@` keeps the spreadsheet from
running it, and is taken away again here. Save the table as “CSV UTF-8”.

*Take from a file* adds what is not here yet. What is here already stays as it is, unless
you tick that the file goes in its place. A row with a `bookmark_id` is that bookmark, and
one without it is the bookmark of the same name, frequency and mode. Nothing is removed
because the file does not have it.

Browsers put a tab that nobody has looked at for a long time to sleep, and phones do it
soon. Its radio is then closed after half a minute, and the page says so when it wakes.

## Words

A radio is called a *device* in the schemas and a *radio* in the text. A *node* is
a machine that has radios.
