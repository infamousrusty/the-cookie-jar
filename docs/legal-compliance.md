# Lawful use, data protection & compliance

This system observes nearby wireless devices. Read this before deploying it.
Nothing here is legal advice; it is the engineering-and-compliance framing the
design assumes, for a UK context.

## 1. The data is personal data

A device MAC address, combined with RSSI and (via a node's GPS) location and
time, can single out and track an individual's device. Under the **UK GDPR** and
the **Data Protection Act 2018**, that makes it **personal data**, and
systematic observation of people's devices can amount to monitoring. A
pseudonymised (hashed) identifier is still personal data — pseudonymisation
reduces risk but does not take the data outside the regime.

You are the **controller** for whatever you collect. That carries obligations:
a lawful basis, purpose limitation, data minimisation, storage limitation,
security, and (often) transparency and a DPIA.

## 2. Authorised scope only

Deploy only where you have a lawful basis and authority:

- **Your own estate / assets** — surveying your own premises, tracking your own
  tagged equipment, home automation and presence on your own property.
- **A documented security engagement** — with written authorisation and a
  defined scope from the asset owner (standard penetration-testing ground
  rules).
- **Research you are permitted to run** — on your own equipment / in a lab, or
  with the relevant permissions.

Do **not** use it to track or profile people who have not consented and whom you
have no lawful basis to monitor, to follow individuals, or to capture the
**content** of third parties' communications. Intercepting the content of
communications without lawful authority engages the **Investigatory Powers Act
2016**; unauthorised access to systems engages the **Computer Misuse Act 1990**.
"Capture" features must be confined to your own traffic or an authorised,
scoped engagement.

## 3. Data-protection controls built into this project

| Principle | How the project supports it |
|---|---|
| **Data minimisation** | MAC handling modes — `raw` / `hashed` / `truncated` (`bridge/biscuit_bridge/identity.py`); RSSI floor to drop far-field noise; option to drop randomised MACs; GPS can be disabled per node. |
| **Storage limitation** | `recorder.purge_keep_days` + a nightly `recorder.purge_entities` automation; observation topics excluded from long-term statistics. |
| **Security** | TLS, per-node credentials and ACLs, non-root runtime — see `security.md`. |
| **Pseudonymisation** | Keyed BLAKE2b hashing; rotate the key to break linkability across periods. |
| **Purpose limitation** | Topic/entity schema surfaces only observation metadata, not payload content. |

Default posture out of the box: `mac_mode = hashed`, `min_rssi = -95`,
`purge_keep_days = 7`. Tighten these to your actual purpose and retention need.

## 4. Before you deploy — checklist

- [ ] Documented **purpose** and **lawful basis** for what you collect.
- [ ] Deployment is within an **authorised scope** (your estate / written
      engagement / permitted research).
- [ ] **DPIA** considered — monitoring of this kind usually warrants one;
      consult the ICO's guidance on DPIAs and on surveillance/BWV-style
      processing.
- [ ] **Minimisation** set: choose the weakest identifier that meets the purpose
      (prefer `truncated`/`hashed` over `raw`); disable GPS where not needed.
- [ ] **Retention** set to the minimum necessary; purge verified.
- [ ] **Transparency** addressed where people could be observed (signage /
      notice), unless an exemption applies.
- [ ] **Access** to the data restricted; security checklist in `security.md`
      completed.
- [ ] Vendor firmware treated as **untrusted** — never executed or flashed from
      this tooling.

## 5. References (verify current versions)

- ICO — Guide to the UK GDPR; Data protection impact assessments.
- NCSC — device and network security guidance.
- Data Protection Act 2018; UK GDPR; Investigatory Powers Act 2016; Computer
  Misuse Act 1990.

If a deployment could affect other people, get the data-protection position
signed off before switching nodes on, not after.
