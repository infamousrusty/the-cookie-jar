---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0065. Deliver the platform as signed images, with HTTPS and backups that need nobody else

## Context and problem statement

So far the platform is built from a checkout, and answers to the machine itself only. Whoever has a
radio near the antenna and a desk elsewhere needs a way across the network, and passwords go that
way. At home there is seldom a public name, and often no internet. How do other machines reach the
platform, how does a new version get to it, and how does somebody get everything back after a disk
has failed?

## Decision drivers

- No password may cross a network without encryption, not even by mistake.
- It has to work without the internet, without a public name and without an account elsewhere.
- What is published has to be what was tested, and anybody has to be able to check that.
- A known fault must not have to wait for somebody else's image.
- What is under the GPL in the images goes along with its source.
- Nothing may break other programs on the same machine, such as Home Assistant.

## Considered options

For the certificate:

1. **A script on the machine makes one, from an authority that exists for this one certificate and
   whose key is deleted at once. Or it takes one that somebody has.**
2. Caddy's own authority, which signs new certificates by itself.
3. A certificate from Let's Encrypt.
4. A certificate that signs itself.

For the web server:

1. **Caddy, built here from its Go modules, alone in an image that has nothing else.**
2. The official image of Caddy.

For images:

1. **Five images with each release of this repository, on GHCR, tested before they are pushed, and
   signed without a key.**
2. No images: everybody builds.
3. Releases of the platform of their own, with their own versions.

For backups:

1. **A command on the machine that writes one whole database to its output.**
2. An operation of the interface.

## Decision outcome

Chosen option: the first of each list.

- **The authority can do nothing but this.** With option 2 its key lies on the machine for ten
  years, and whoever takes it can be any web site for every device that trusts it. Here the
  authority may vouch for one name only (`nameConstraints`, for names and for addresses), and
  nobody has its key any more.
  Browsers have to trust one file once; after 825 days it takes a new one. Option 3 needs a public
  name, so it is there as "take one that you have". With option 4 a warning is clicked away, and
  the next one as well.
- **A second port with TLS 1.3, and the first one as it was.** No port without encryption leads
  anywhere from another machine, not even with a redirect, so nothing is sent there by mistake.
- **No `Strict-Transport-Security`.** The rule counts for all ports of a name. Home Assistant is
  at `http://NAME:8123` in most homes, and would be unreachable.
- **Caddy from its sources.** On the day of this decision the newest official image had several
  serious faults that were corrected in Go, in two of its modules and in Alpine Linux. A build of
  its own takes the corrections at once, leaves out the parts that nobody here uses, and has no
  shell and no other program beside it. The modules are fixed by hash.
- **What is tested is what is pushed, by somebody else.** Each architecture is built on a machine
  of its own kind. The images are exported and their digests noted, and only then the tests are
  installed and run, with some hundred packages of other people. That job cannot write to the
  registry. Another one can, without any code of the repository. It pushes exactly what has
  these digests, gives both builds one
  name and signs the index with the identity of the workflow
  ([much as for the app](0012-publish-signed-add-on-images-to-ghcr-from-the-release-workflow.md)).
- **The version of the repository.** The platform shares files with the app and is tested with
  it. Two versions in one repository would need two branches of releases for one person. The
  exception that kept `sdr/` out of the release notes ends with this.
- **Every image says where its sources are**: for Debian the exact versions at
  `snapshot.debian.org`, for Go the exact modules with their hashes and licences, and for what is
  under the GPL and built here the archives themselves.
- **A backup needs the machine.** Over the interface, one stolen session of an administrator would
  be enough to take everything along. The command writes to a pipe, so the file can go to another
  machine without ever lying on this one.
- **Each service says whether it still answers**, at a socket without a file inside its own
  container. Docker shows it, and does not start a service again for it: what hangs is a fault
  that somebody should see.

### Consequences

- Good: it works in a house without the internet, and nothing has to be renewed for two years.
- Good: a stolen certificate is of no use for another name.
- Good: whoever trusts nobody can build the same images from the same commit.
- Bad / trade-off: each device has to be told once to trust the authority. On a telephone that
  is several steps.
- Bad / trade-off: after 825 days the certificate ends without anybody being told. Machines that
  have joined need a new text then.
- Bad / trade-off: a typed name without `https://` goes to port 80 first, where nobody answers,
  and somebody in between could.
- Bad / trade-off: faults in Caddy are ours to follow. Dependabot proposes its updates, and
  Trivy stops a build with a serious one.
- Security impact: for the first time a port of the platform is open to a network. It is off
  until a script was run as root, takes one name and TLS 1.3 only, and the guide says not to
  open it to the internet.

## More information

- [Run it with Docker](../../sdr/DOCKER_DEPLOYMENT.md)
- [Security and privacy](../../sdr/SECURITY.md#3-threats)
- [Publishing of images](../../security/image-publishing.md#images-of-the-radio-platform)
- [ADR-0057](0057-build-the-radio-libraries-and-keep-them-apart.md), about what is built from
  commits and why
