# Testing

```bash
pip install -r requirements-dev.txt -r bridge/requirements.txt -r sdr/requirements.txt
sdr/native/build.sh ~/radio-libraries
SDR_TEST_NATIVE=~/radio-libraries pytest sdr/tests --numprocesses auto --dist loadgroup --cov=cookie_jar_sdr --cov-fail-under=95
python scripts/export_sdr_schemas.py --check
docker buildx bake --file sdr/docker/bake.hcl --load
SDR_TEST_NATIVE=~/radio-libraries SDR_TEST_IMAGES=1 pytest sdr/tests/test_images.py sdr/tests/test_operator.py
```

The bridge's requirements are there for one test, which compares the formats that
the two share. `build.sh` says at its top what it needs. Without `SDR_TEST_NATIVE` the
tests of the drivers are left out, and the coverage is too low then. The console is tested
with Node 22 and with Chrome or Chromium, which `SDR_BROWSER` can name; without them these
tests are left out, but never on GitHub.

## 1. What is tested now

| Area | How |
| --- | --- |
| Records | Each is written and read back. Every field of every record is damaged with values of other kinds, and the class and the published JSON Schema must both refuse |
| Refusals | A refusal has a stable code and never repeats what was sent |
| Capabilities | Every setting outside a radio is refused; a record cannot contradict itself |
| Known radios | A valid record for each chip on each connection; their figures against a table copied from the sources; what no chip may claim |
| Frames | Read back as written; a reader that knows only the published layout finds every value; cut, damaged and random bytes |
| Ids and codes | Sorting, a clock that jumps back, codes that only grow in number |
| Boundaries | Imports by part, no transmit function, formats shared with the app |
| Rights | Every operation against every role and nobody, and every operation that is closed to tokens against a token. A role that is taken away counts for the next request, and for one that is under way |
| Sign-in | The cookie, the limits, a flood while others work, equal answers for known and unknown names, a password that changes while it is compared, sign-ins and tokens that run out |
| Requests from other sites | The headers by which a browser says where a request came from, also where they contradict each other, and names that do not belong to the machine |
| Broken requests | Half a body, headers that are too long or damaged: closed in time, and nothing of them in the log |
| Audit log | One line for each change and none without it; no password or typed name in it; a flood does not fill it |
| Database | A process killed while it writes or migrates, a newer, a foreign and a damaged file, a full disk, a clock that is wrong, a restore that stops at each step, a backup of the whole folder that something else has put back |
| Sockets | A user that is not expected, for which the test becomes another user when it runs as root; a file or a second process in the place of the socket |
| Programs | All of them as processes, from the first start to a restored backup; an agent that is killed while a radio is open |
| Reservations | Two people and one radio, a takeover, a late order, a holder who is gone, a clock that jumps, a database from the past |
| Radios | A simulated radio that is found, tuned, pulled out, busy, slow, silent, that loses samples, refuses a frequency, crashes or hangs, while another one plays on; a new start of each program; a full disk |
| Machines | Joining over HTTPS with an authority of one's own, a false server, a used and an old code, a machine that is shut out, a slow line and a broken one, a machine that sends nonsense, too much, or reports about the radios of another |
| Drivers | The same questions to a radio reached in five ways: found, opened, tuned, gain in steps, correction, nothing old after a change, a reader that is slow. Behind the ways are the real librtlsdr, SoapySDR, SoapyRemote and rtl_tcp, and under them a stand-in for libusb that works out frequency, gain and rate from what is written into the registers |
| Sticks with a fault | No permission, held by the television driver, deaf, silent, crashing, hanging, no lock, two with one serial number, pulled out and put back |
| ESP32 boards | Boards that do not exist, of all ten chips, at a pseudo-terminal: bursts, spectra and the narrow stream with a signal whose place and level are known; one that starts anew, is deaf, busy, another chip, damages, loses or leaves out frames, or is pulled out; the whole platform and a scan with it, also in Chromium |
| The streaming ESP32-S31 | A board that does not exist, behind the real SoapySDR and the real module: frequency, level, gain, what is lost to the sample, damaged packets, another firmware |
| Hostile servers | rtl_tcp and SoapyRemote servers that are silent, slow, end too early, or talk nonsense |
| Signal processing | Made signals, compared with what was put in: each sample format, the level and place of a carrier with each window and size, the noise floor however much is averaged, bursts, strong signals beside weak ones, a filter at its edges, holes of every length |
| From the radio to the page | A simulated signal through all programs: its frequency and level in the frame, a change of frequency without one line that mixes both, a page that is slow or asks for too much beside one that does not, a machine that sends more than was asked for, a database that hangs, a program that stops or starts again, a machine behind HTTPS |
| Sound | Each mode with a tone that is known: how loud, how clear of noise and distortion, how late, and what is beside it that must not be heard; weak and strong stations, something loud after something quiet and the other way round, noise without a station; holes of every length in every mode, also beside a station that is a thousand times stronger; the squelch at its edges; rates of the radio that are no round number; somebody who turns the knob all the time while others listen |
| Who may hear what | Nobody without the notice, a plan, the role or a band that is meant for everyone, at the edge of a band as well, near 0 Hz, and with a wrong correction of the radio; the end of the sound when one of them changes; that no machine is asked for what may not be heard; two people and two channels of one radio, one who is slow, one who is gone |
| Sound in the console | What a sound card gets, recorded in Chromium and compared with the tone that was sent, without a jump between two pieces, with one that is fast, slow or late, and without a crack where it begins and ends; the bar and its reasons, also when the radio or its machine is gone; what a screen reader is told and what not; that the bar covers nothing that has the focus; a refusal that comes late; volume, a browser that holds the sound back, a page without a secure connection, listening along with a scan |
| Who may see the stream | Nobody without a sign-in, no page of another site; the end of the stream with the sign-in, the password, the account or the token; the place of a radio for administrators only; a node that sends frames of somebody else's radio |
| The probe | A whole run on a simulated stick, and what makes it fail |
| Containers | The files: rights, networks, devices, users, fixed versions. Started: every container healthy, an account made, a stick opened, the agent started again, new containers with the old data. The images: the lists of their sources, and that the web server is alone in its own |
| The operator's day | All [fourteen tasks](#what-an-operator-can-do) of the specification, one after the other, in containers, over HTTPS and in Chromium: a stick, a board and a streaming board that do not exist, a scan, sound, recordings, a decoder, a broker, Prometheus. Then a backup by the command of the documents, and the same platform at another place from nothing but this backup |
| HTTPS | `certificate.sh` with names, addresses and files of others: what it makes is checked by OpenSSL. With its key, which a test keeps, the authority still cannot sign for another name or address. Files that do not belong together, that have expired or have a password are refused, and what was there stays |
| Publishing | The lines of the workflow that push the images and give them a name, with stand-ins for the registry: a second run, a name that is taken, an archive that was changed, a registry that does not answer. The rest of the workflow, and the signature, run on GitHub alone |
| Whether a program answers | One that is stopped without having ended is found; the log for programs has one object in each line |
| Bookmarks, plans and profiles | Everything that one platform gives is taken by another one and is the same there; files by hand, with a mistake in each place; two people who change one record; limits, sizes, and what needs what |
| The band plan of the United Kingdom | Every line against Ofcom's table: its limits, its service, and whether what is called `general` is meant for everybody; the page about it against the file |
| The console, in parts | Its files as they are, in Node: reading and writing frequencies, scales, which point is in which column, lines of the waterfall by their time and what is painted of them, frames that the platform has made, the connection when it breaks, what is reserved, renewed and changed, damaged notes in the browser |
| The console, whole | Chromium in front of the real services with a simulated radio: tuning by click, number, step, key and finger; that a signal is drawn where it is, also after zooming and moving; channel, gain, correction and rate; two people, or two tabs, and one radio; a radio that goes on behind another page; somebody else who signs in meanwhile; a new load; a break; a radio that is overloaded, loses samples or is pulled out; everything by keyboard alone, from where the focus is; every page at five widths, with the longest names. No page may cause a complaint of the browser |
| The scanner in the console | Chromium again: a profile with everything that it can have, made, changed by two people at once, copied and removed; a scan started, paused, sent on, stopped; a signal locked out for the scan and for the profile; a person at the radio before the scan; signals that come in while somebody is at a button of the list, or while an answer is under way; a page that misses many; midnight; what a viewer does not see |
| The scanner, alone | A band whose signals are known, and a clock that jumps, so hours pass in a second: what is found and what is not, noise that rises, signals that fill the band, what a radio makes itself, remote controls, stations side by side, channels that overlap, the edges of a range and of a tuning, how long it stays, priority, how much of all there was it has heard, a pause and a stop at every moment, a radio that is lost, a clock that somebody sets |
| The scanner, whole | All programs with a simulated radio: frequency, begin and end of a signal in the history; a person who takes the radio, and a scan that takes it from nobody; a second radio that plays on; the scanner, the controller or the radio gone and back; a scanner that hangs, asks for what is not its business, says far too much or changes what others have heard; a pause and a stop that nobody can lose; a full disk; a power cut |
| Decoders, their words | Lines that the real programs have printed, and damaged, endless and lying ones; what no list has goes no further; values that cannot be |
| Decoders, the real programs | rtl_433, readsb, AIS-catcher and multimon-ng, built from their commits, with made signals of each kind, and with noise. Left out where they are not built ([how](DECODER_PLUGINS.md#7-try-it-with-the-real-programs)) |
| Decoders, their life | A program that ends, hangs, is slow, floods, eats memory or is missing; restarts and their end; samples that are lost; what is left of it afterwards |
| Decoders and radios | A person, a scan and several decoders with one radio, in every order; the notice given and withdrawn; a machine that goes and comes back; the limits |
| The LoRa detector | Made transmissions of every width and speed, clear and at the limit, off their frequency, two at once; noise, and signals of the other kinds |
| Recordings | Sound and samples compared with the signal that was sent, also by a reader that knows only the format; everybody and everything that may not record; rights, notices and plans that change in the middle; silence, holes, another rate, a radio that is gone; a full disk, a broken one, a crash, a restored backup, files that nobody knows; the end of their time |
| Recordings in the console | Chromium: the notice, the button, playing, fetching a part, deleting, the limits, a scan that records, at three widths, and through the app |
| Numbers for Prometheus | Their form, line by line; what they say of an open radio; who gets them |
| A broker for MQTT | Mosquitto, with and without encryption: what is told and what must not be, a broker that is away for long, a wrong password and a wrong certificate, a service that is stopped or killed. Left out where Mosquitto is not installed, but never on GitHub |
| Decoders in the console | Every state, reason and unit has words; Chromium: set up, change, stop, what is heard, at three widths |
| The history | Every way to ask for signals; age, number and radios that are gone, and that nothing of them is left in any file; a file that is damaged, foreign or from a newer version |
| The simulated radio | Frequency, level, noise and crystal error of its signals, measured |
| In the app, the platform's half | People that somebody else has signed in: their names, a right that ends, two at the same time, and that there is no other way in; the sockets that a service gives up, on the kernel the test runs on; one stick among several |
| In the app, the app's half | Who gets through, what of a request goes on and what comes back, tickets, a radio that does not answer; choosing a stick, one that goes and comes back, and a Supervisor that refuses, is slow or is not there; Chromium in front of both halves |
| In the app, other machines | The gate and the uplink as programs, with a radio at the far end: joining, a yes, spectrum and sound, a machine that is shut out, the gate gone and back; serial messages of a gateway, passed on byte for byte, and refused while nothing takes them; a false certificate; strangers, too many of them, and slow ones; what the gate offers and what the controller answers it; opening and closing the port in Chromium, and a port that something else has |
| In the app, its image | Every service with its user, its profile and its environment; what the profiles refuse; another container that joins; the backup, and that machines wait again after one is put back; a service that is killed. On GitHub without a stick |
| Pages | The tables of chips, frame fields, operations and error codes say what the code says |

### What an operator can do

The specification of the platform names fourteen things, and `test_operator.py` does each of them:
connect a NESDR SMArt v4; find and register ESP32 boards; see what each can do; open a receiver in
a browser; watch spectrum and waterfall; tune and change settings; make bookmarks and band plans;
run a scanner; notice activity; look at the history; run a decoder; record what may be recorded; use
several receivers independently; and tell other systems by the interface and by MQTT.

The images of a pull request are built and tested like this on x86-64 and on ARM64, and scanned
by Trivy. A release builds them again from the released commit, with the same tests, and only
then another job pushes exactly these.

The tests of accounts and requests run the real services over real sockets. Only the
cost of the password hash is lowered for them; one file runs with the real cost.

Two things about the console are done by hand, because CI has no time or no judgement
for them: the spectrum and the waterfall for ten minutes, with a look at the memory of the
page, and a look at every page on a wide screen and on a phone. The run of ten minutes on
27 December 2026 showed 25.8 pictures a second to its end, and between 2.8 and 3.4 MB in
use.

Recorded samples were also read and checked once, on 28 December 2026, by the package `sigmf`
1.16.1 of the people who made the format.

## 2. What follows

- **Without hardware**: the simulated radio makes signals with known content, so what
  is made of them is compared with the truth and not with an earlier result.
- **With real hardware**: one run for each radio, recorded in
  [HARDWARE_SUPPORT.md](HARDWARE_SUPPORT.md#4-runs-on-real-hardware).

The load on the processor is measured by a job of its own, on x86-64 and on ARM64, with
`python -m cookie_jar_sdr.dsp.measure`
([the figures](DSP_PIPELINE.md#8-what-it-takes)).

A test that uses a stand-in never counts as a test of the real thing.
