# Security and privacy

!!! info "Status: partly in force"
    These are the rules that the programs are built to. What is in force already
    is marked *now*.

## 1. Receive-only

- *Now*: no record, capability or operation can ask a radio to transmit, and a test
  searches the code for transmit functions
  ([ADR-0053](../architecture/decisions/0053-receive-only-by-construction.md)).
  An ESP32 can still emit while it
  [calibrates itself](HARDWARE_SUPPORT.md#3-esp32-boards-with-esp-sdr).
- SoapyRemote servers can transmit. The platform is only ever a client of one, and
  opens receive streams only.

## 2. Boundaries

1. The process that holds the devices has no network. *Now*: in its container there is
   none, and the kernel lets it open USB devices only, of which it may use those of one
   group.
2. A decoder, the program most exposed to hostile signals, reaches `dsp` and nothing
   else. *Now*: each kind has a container and a user of its own, and the program in it gets
   samples on its input and is read line by line.
3. One process opens the database. *Now*: it has no port, holds a lock, and only the
   user of `api` can reach it, by the word of the kernel.
4. Nothing on a remote node listens on the network. *Now*: the node dials in.
5. A radio's own interface is never published. rtl_tcp and SoapyRemote have no
   sign-in, so they are used only as a client, and only to listed addresses. *Now*: the
   program keeps to the list. Its container could reach more, because Docker has no such
   list; a firewall on the machine can narrow it.

`api` sees the passwords and the session tokens of the people who use it, so it is
trusted with their rights. Accounts, tokens, nodes and legal switches need the
password again for that reason. *Now*: this holds for accounts, tokens, nodes, the
notices about listening and decoding, the choice of a band plan and every change of the one in use.

## 3. Threats

| Threat | Answer | What remains |
| --- | --- | --- |
| A decoder is taken over by a radio signal | *Now*: no network, no devices, no keys, limits on memory, processes, files and results in a second. Built from fixed commits, without the parts for radios and connections as far as they can be left out. What it says is checked against a list of fields and values, once beside it and once more in the controller | It can send false results of its own kind |
| `api` is taken over | It has no database and no devices; the most powerful actions need the password again | It can act as the people signed in at that time |
| Damaged or hostile records and frames | *Now*: one strict check for every format, tested with damaged and random input | |
| A damaged or hostile USB stick, ESP32 board, SoapyRemote or rtl_tcp server | *Now*: the libraries run in processes of their own, with a limit on memory, in a container without rights. What they say is checked and shortened; their messages go to the log only, and a server gets a limited part of the log and of the list of radios. A board at a serial port is read by code of our own with a limit for every line and frame, and is sent nothing but the words of a list. The agent has that one port. The libraries are built from fixed commits with the usual protections of the compiler | A library that is taken over can use the other sticks, and in `agent-net` the network |
| A library or a base image that was exchanged | *Now*: images by digest, Python packages and Go modules by hash, C libraries by commit | A mistake that is in the original |
| A known fault in what the images are made of | *Now*: Trivy looks through each image before it is published, and through the lists of what is in them with every pull request and once a week. A serious fault that has a correction stops both. The web server is built here, so its corrections do not wait for others | An image that is in use already does not change. Only an update brings the correction |
| An image that somebody else has published under this name | *Now*: the workflow signs each image without a key that could be stolen. The job that may write to the registry runs none of the tests and none of what they bring along, and pushes only what has the digest that was noted before the tests. [The command to check it](DOCKER_DEPLOYMENT.md#7-images-that-are-published) accepts this workflow on `main` alone. Docker does not check it by itself | Whoever does not run the command. Whoever can change `main` |
| Somebody in the network who reads along or stands between | *Now*: no port for other machines without TLS 1.3. The certificate is for one name. The authority that `certificate.sh` makes is limited to this name, and to no address, or the other way round, and its key is deleted before the script ends. A page that came without encryption is another site to the platform, also under the same name | Whoever clicks a warning away. A name that a browser is told without `https://` is asked for at port 80 first, and somebody in between can answer there. The platform does not send `Strict-Transport-Security`, because that would close Home Assistant at another port of the same name |
| The key of the certificate is stolen | *Now*: `web` alone can read it. It is made on the machine, and only the certificate is taken from a file that has both | It is good until the certificate ends, because browsers ask nobody whether one was withdrawn. Make a new one, and take the old authority out of every device |
| Text from the air that misleads a reader | *Now*: control characters, marks that reverse text and characters that nobody can see are refused in every text field | Look-alike letters, and a few rare marks |
| A false server or a false node | *Now*: the node checks the server's certificate before it sends its code, which works once and for 15 minutes; an administrator accepts each node; a node that is shut out is cut off at once | Whoever gets the text first can join, but waits for the administrator. The name in the list is the one from the invitation, so compare the name that the machine gives itself, and the address in the audit log |
| A node that is taken over | *Now*: it can speak about its own radios only, and has to slow down after 200 messages or 800 kilobytes in a second, of whatever kind, and after 32 megabytes of spectra. What it says about a failure is short and plain | It can send false results, and names of radios that do not exist |
| Somebody who looks on after losing the right | *Now*: a change of an account, a sign-in or a token is followed by a look at every open stream within a second, and there is one every ten seconds. If the database cannot be read for a minute, all streams end | |
| A scanner that is taken over | *Now*: it has no network, no database and no radio. It can tune only the radio of a scan that a person has started, only while no person has it, and only within what the radio offers. It gets no spectra of a radio that a person has. It has to slow down after 5,000 messages in a second, and is cut off if it leaves 2,000 signals of one scan open or 256 orders waiting. It can change no signal of another scan and none that is over, and what it notes cannot escape the limits by age and number | It can note signals that do not exist, or none. With enough of them it can push the older ones out of the history |
| Somebody who listens to what is not meant for them | *Now*: the controller decides and not the page, for people and programs alike. There is sound only in bands that the plan in use calls meant for everybody, over the whole width of the channel, only for operators, and only after an administrator has accepted the notice. The frequency has to be right with and without the correction that an operator gives the radio, so a wrong one opens no other band. If one of these changes, the sound ends within a second, and within two if nobody can say what has changed | An administrator can write into a plan what is not true. That needs the password, and the audit log says who changed or chose it. A radio whose crystal is off, and not corrected, hears that much beside what it says |
| A page or a machine that is made to work too much by listening | *Now*: four channels of one radio for each person and 16 for all together. Of the changes of a channel only the newest is carried out, and they take a fifth of the time at the most. Where samples are missing there is nothing to work out, so losing them never costs more than having them. A page and the platform refuse sound at a rate, or of a length, that no radio of ours gives. What makes no sense in a scan ends nothing but itself | A slow machine, or a very fast radio, can do fewer than 16. Then samples are lost for everybody who listens to that radio, and the frames say so |
| A command that comes too late | *Now*: the agent carries out only what has the numbers of the present reservation | |
| Guessing passwords | *Now*: 15 characters or more, a slow hash, ten failures for an address in a quarter of an hour, more and more time for an account | Somebody with very many addresses can go on, a few tries a second. A restart forgets the count |
| Shutting the owner out by failing in their name | *Now*: an account is never closed, and only answers more slowly | A flood from very many addresses keeps sign-in busy while it lasts. Whoever is signed in goes on working, because places are kept for them |
| A page of another site that uses the open sign-in | *Now*: the cookie stays with this site, and a request that changes something, or opens the stream, must come from a page of the console. Only the names and addresses of the machine itself are answered, so no page can point its own name here | |
| Text that becomes part of the page, such as the name of a radio | *Now*: the page is built from text and never from markup, and the browser is told to run nothing but the files of the console, to load nothing from elsewhere and to show the page in no other one | |
| A file with bookmarks that comes from somebody else | *Now*: read by the console, checked by the platform like every other request, taken as a whole or not at all. It is not even read for anybody but an operator, or an administrator for band plans, has at most 8 MiB, and is checked beside the other work, one at a time. In tables that are saved, whatever a spreadsheet would run at the beginning of a cell has a `'` before it, also after a semicolon, where many countries begin a new cell ([CWE-1236](https://cwe.mitre.org/data/definitions/1236.html)) | A name or note can still mislead a person. Whoever tells a spreadsheet to divide a table at some other sign can make it run what follows that sign |
| A stolen database or backup | *Now*: passwords as scrypt, sign-ins and tokens as SHA-256 of 256 random bits; no sign-ins in a backup, and no tokens and no accepted notices after a restore, also after one by Home Assistant | Names, roles and the log can be read. A restore brings back accounts and passwords of that time |
| Somebody who takes a backup with a stolen session | *Now*: no operation of the interface gives out a backup. It takes the right to use Docker on the machine | Whoever has that right is root there |
| Flooding with requests | *Now*: a pace for each address, 64 KiB and ten seconds for a body, more only for whoever is signed in and two at a time, two password hashes at a time, 20 refusals of strangers in the audit log in a minute. Limits for the streams, the views and the points in a second of each person, so nobody can take a radio's spectrum away from the others. No more frames than a page has drawn. A node that sends what nobody asked for is slowed down | Nothing limits the number of open connections but the memory of `web`, which Docker starts again |
| Reading the log of a service | *Now*: what the HTTP library says about a broken request is left out, because it can hold a cookie | |
| The key of a machine near the antenna is stolen | *Now*: `uplink` alone can read it. It has no radio and no samples, and what works on them has no key and no network | Whoever has it speaks for this machine until an administrator shuts it out |
| A file of a recording that a page of the console opens | *Now*: it comes as a download, with its type fixed, and with rules that let it run nothing. In the app it takes the same way, and the app sets these rules anew | |
| The service `mqtt`, or the broker, is taken over | *Now*: the service has the password of the broker and what the broker is told anyway. It subscribes to nothing, and the controller reads nothing that it says. The certificate of the broker is checked unless somebody switches encryption off | Whoever has the broker can lie to whoever reads there |
| Somebody with the right of root on the machine | None. They have the database | Everything |
| A full disk | *Now*: reading goes on, changes are refused, and `/health` says so. Limits by age and size; recordings end while 512 MB are still free, so that everything else goes on | |

## 4. What is off at the start

| Class | Examples | At the start |
| --- | --- | --- |
| Signal facts | frequency, level, time | on, kept 30 days |
| Listening in bands for general reception | broadcast, amateur, citizens' band | off until an administrator accepts the notice, then on for operators |
| Beacon data | positions of aircraft, ships and amateur stations | off until an administrator accepts the notice about decoding and sets up a decoder |
| Sensors | weather and garden sensors | the same, and a sensor is named by a keyed hash |
| Identifiers of people's things | tyre sensors, key fobs | left out: only that one was heard, and its model |
| Message content | speech in other bands, pagers, aircraft text messages | off: no program for them is in the images, and it is not available in a published version before the legal review |
| Recording | audio, samples | off until an administrator accepts a notice of its own; deleted after 7 days |
| A broker for MQTT | signals, scans, readings of sensors | not there; no content, no positions, no names |

*Now*: a scan notes frequency, width, level and time of a signal, and nothing that was in
it. Even that can say when somebody uses their radio, so it is kept for `history_days` and
overwritten within an hour after that, is in no backup, and goes with the radio when that is
forgotten. Everybody who may sign in can read it.

*Now*: nobody can hear anything until an administrator has read and accepted a notice, with
the password, and a band plan says which bands are meant for everybody. What the plan calls
private or unsettled, or does not name, is silent
([ADR-0058](../architecture/decisions/0058-let-people-hear-and-keep-only-what-is-meant-for-everyone.md)).
The plan for the United Kingdom comes with the platform, and an administrator has to choose it.
Sound is stored only by a recording: otherwise it goes to whoever listens and is gone. The audit log says who began to listen to
which radio, and not to what frequency.

*Now*: only a beacon can be named as it was sent; every other class is named by a
keyed hash or not at all. The fields of a result hold numbers and single words, so a
sentence fits only into a result of the class *message*. Whether a *number* identifies
somebody cannot be seen from its form. So each kind of decoder has a [list of
fields](DECODER_PLUGINS.md#4-what-is-kept) that it may tell, and everything else is left out.

*Now*: a recording follows the rule of listening, and the rule is asked again at every change of
a role, a notice, a plan or the correction of the radio. A file has a random name, can be read
by the controller's user alone, is fetched by operators only, and the audit log says by whom. It
is never in a backup, and one that the list does not know is deleted at the next start. The
platform does not encrypt it: its key would lie beside it
([ADR-0064](../architecture/decisions/0064-keep-recordings-as-files-and-tell-others-only-facts.md)).

*Now*: no message content goes to MQTT, whatever is switched on. The controller chooses what the
service `mqtt` hears, from a list of fields.

## 5. The law in the United Kingdom

This is not legal advice. Section 48 of the Wireless Telegraphy Act 2006 is about
using radio equipment, without lawful authority, to learn the content, the sender or
the addressee of a message that one is not meant to receive, and about disclosing it.
How it applies to aircraft, ships, sensors and pagers **is not settled here**. It
belongs to the project's [legal review](../ROADMAP.md) before the first beta, with
the data protection assessment.

## 6. Inside the app

*Now*: in [The Cookie Jar app](IN_THE_APP.md) the services share a container with the
bridge, which holds the credentials for Home Assistant and the broker. These walls stand
between them, and each holds without the others:

| Wall | What it does | Tested by |
| --- | --- | --- |
| Users | Each service has a user of its own, no right of root and no capability. `/run`, with the app's own connections in it, is closed to them. Only the controller's user can read the radio's database | the start-up test of the image |
| AppArmor | One profile for four services, and one each for `agent`, `gate` and the decoders. Unix sockets only, and for `agent` the messages of the kernel about USB, for `gate` its port. None of the app's files, options or keys, no Home Assistant folder, no other program but those of the decoders, for them alone, so no shell | rule by rule in `test_addon_apparmor.py`, and the start-up test |
| Seccomp | A service gives up every kind of socket that it does not need, before it does anything else. That holds on a system without AppArmor too | `test_confine.py` |
| Environment | Empty but for its own settings. It holds no token | the start-up test |
| USB | The Supervisor opens one device to the container, and only `agent` has the group for it | needs a real stick |

| Threat | Answer | What remains |
| --- | --- | --- |
| A hostile stick, or a signal, takes over a library in `agent` or `dsp`, or the program of a decoder | The walls above. It reaches the other services of the radio by their messages only | A fault in the kernel, which every container of the host shares |
| Somebody who is no administrator | The app refuses every route of the radio before it passes anything on | |
| A page that says it is somebody else | The names come from the Supervisor. What a browser puts into those headers is thrown away | Whoever takes over the app itself can speak for every administrator |
| A page of another site opens the stream | A ticket, which only a page of the app can ask for | |
| Another app of the host asks the radio | It has no address on the network, unless the port for other machines is open. The app's interface answers to Home Assistant alone | |
| Somebody in the network calls the port for other machines | It is closed until an administrator opens it. `gate` speaks TLS 1.3 only and offers three paths: a stranger can give a code or a key there, and nothing else. A code has 256 random bits, works once and for a quarter of an hour. 160 connections at a time, 24 of one address, ten seconds for the handshake, and a pace for each address | They can keep other machines away while they fill it. The rest of the app goes on |
| `gate` is taken over | The walls above. After its start it cannot open a connection to anybody, and the controller answers it three questions only | It sees the keys of the machines that call, and can send false results in their names, until they are shut out |
| Another machine pretends to be the app | A machine that joins takes the certificate from its text and no other, whatever name or authority a false one has | Whoever has a backup of the app has the key of the certificate. Protect backups with a password. After a theft, delete `/data/radio-gate`, start the app again and let every machine join again |
| A stick is chosen that is something else | Only devices with the numbers of an RTL-SDR stick are offered, and the app checks that again before it writes the option | A stick that lies about its numbers |

A password again is not possible here, because nobody has one. What needs it elsewhere asks
for a second press instead. That protects from a slip, and not from somebody at an unlocked
computer.
