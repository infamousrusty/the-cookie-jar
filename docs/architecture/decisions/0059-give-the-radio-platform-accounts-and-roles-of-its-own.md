---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0059. Give the radio platform accounts and roles of its own

## Context and problem statement

The app leaves sign-in to Home Assistant. The radio platform runs without it
([0050](0050-build-the-software-radio-platform-beside-the-app.md)), and what it
offers differs by person: some may look, some may tune, and few may see what
decoders write down.

## Decision drivers

- It must work without the internet and without another service.
- A stranger who can reach the page must not get in, and must not be able to lock
  the owner out.
- A stolen database must not open anything.

## Considered options

1. **Accounts with a password, three roles, and tokens for programs.**
2. Leave it to a proxy in front, or to a sign-in service (OpenID Connect).
3. One shared password.

## Decision outcome

Chosen option: 1. Option 2 needs a second service that most homes do not have, and a
header that says who somebody is must never be believed by accident. It can be added
later as another way in. Option 3 has no roles, and nobody can be shut out alone.

- **Roles**: viewer, operator, administrator. Each includes the one before. One table
  gives the least role of every operation, and the rights are read again for every
  request in the same transaction as the change.
- **Passwords** have at least 15 characters, as NIST SP 800-63B-4 asks for a password
  that is the only proof, and no rules about kinds of characters. They are kept as
  scrypt with the parameters of OWASP for 32 MiB.
- **Sign-ins and tokens** are 256 random bits. The database has their SHA-256 only. A
  sign-in is a cookie that pages cannot read (`__Host-`, `HttpOnly`, `SameSite=Strict`)
  and ends after a day without use or after 30 days. A token ends by itself after a
  year at most and never has more rights than its owner.
- **Accounts, tokens and nodes** need the password again if it was given more than
  five minutes ago. A token cannot do these things.
- **Guessing**: ten failures close the way for one address for a quarter of an hour.
  An account that many addresses fail at answers more slowly, and is never closed. An
  address is an IPv4 address or an IPv6 /64. A try that was refused before anybody
  compared the password does not count, and whoever is signed in has places of their own
  in every queue.
- The first administrator is made on the machine with `sdrctl`. There is no first
  password and no open page that waits for one.

### Consequences

- Good: works on a machine that has no other service.
- Good: `sdrctl` lets an owner in again who has lost the password.
- Bad / trade-off: there is no second factor. Passkeys would be the next step, and
  they need HTTPS and a fixed name.
- Bad / trade-off: the failures are counted in memory, so a restart forgets them.
- Security impact: `api` sees passwords and sign-ins while they are used. It cannot
  read the database.

## More information

- Amended by [0060](0060-put-the-radio-into-the-app-with-one-usb-stick.md): in the app
  Home Assistant says who somebody is, and nobody has a password
- [Who may do what](../../sdr/API_REFERENCE.md#3-operations)
- [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html), [OWASP password storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)
