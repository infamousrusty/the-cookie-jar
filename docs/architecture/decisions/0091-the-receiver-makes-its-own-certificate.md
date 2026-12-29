---
status: proposed
date: 2026-12-29
deciders: infamousrusty
---

# 0091. The receiver makes its own certificate, and nobody has to have one

## Context and problem statement

The upload receiver speaks HTTPS only. Until now it needed a certificate that the operator had
put under `/ssl`, and did not start without one. Many people use Home Assistant at home over
plain HTTP and have no certificate, nor a public name to get one for. For them the receiver
never ran, and the page showed neither the reason nor the form to register a node.

How can everybody use the receiver, without tokens and positions crossing the network for
anyone to read?

## Decision drivers

- No certificate, public name or command line may be needed.
- A token, and where somebody was, are not to be read on the way.
- A node must be able to tell this receiver from another machine that answers in its place.
- An installation that has a certificate keeps it.

## Considered options

1. **A certificate that the app makes itself, which the node is told about together with its
   token**, and a page to add files by hand for programs that cannot be told.
2. Plain HTTP on the port, as a choice.
3. Plain HTTP with a body that is encrypted and signed with the token.
4. A certificate authority for each installation, which signs the receiver's certificate.

## Decision outcome

Option 1.

- `receiver.sh` makes a key (EC P-256) and a self-signed certificate for 30 years at the first
  start, unless both files under `/ssl` are there. `receiver_certificate` is `auto`, and
  settles once: nodes know one certificate, so files that appear under `/ssl` for another
  purpose must not lock all of them out. `own` and `ssl` choose by hand.
- If the operator's files go away, the app's own certificate stands in. The nodes refuse it,
  as they should, but the app's pages stay, and say what is wrong.
- **Upload nodes** shows the certificate as a file, and the SHA-256 of it and of its public
  key. A node that trusts exactly this one needs no name to check, and no authority.
- The certificate has two names, `the-cookie-jar.internal` and `homeassistant.local`, for
  programs that insist on one.
- Key and certificate are part of the app's data. A backup brings them back, so nodes go on
  after a move to another machine. Whoever has the backup has the key, as with everything
  else in it.
- Under **Uploads**, an administrator can add a file in the browser. It takes the way that
  Home Assistant's own pages take, and is read as strictly as any other file.

Option 2 would hand the token and the positions to everybody on the same network. Option 3
is no less work for a node than TLS, and home-made. It would also not help the programs that
are left out, because they can do neither. Option 4 adds a second certificate and its renewal,
and gains nothing where a node trusts one receiver only.

### Consequences

- Good: the receiver runs as soon as it is switched on.
- Good: the check is stricter than with a public certificate, since no authority can vouch
  for somebody else.
- Bad: a node has to be given one more thing than the token. Joining with a one-time text is
  to take that over.
- Bad: for 30 years nothing replaces the certificate by itself. If the key may have been seen,
  the folder `receiver/tls` in the app's data has to be deleted and every node told anew.
- Bad: programs that trust only public certificates cannot send.
