# Mosquitto broker setup (TLS, per-node credentials, ACLs)

The broker is the trust boundary between Home Assistant and the field nodes.
Nodes are unattended and may sit on untrusted network segments, so the design
is **TLS-only, no anonymous access, least-privilege ACLs, mutual TLS preferred**.

Do **not** rely on the Biscuit ESP-NOW mesh's hard-coded key (a fixed
key in the firmware, inferred) as a trust boundary — it is shared across the
whole ecosystem. All node↔HA traffic uses this broker instead.

## 1. Generate a private CA and certificates

Use a dedicated CA for the fleet (not a public one). Example with `openssl`:

```bash
# CA
openssl genrsa -out ca.key 4096
openssl req -x509 -new -nodes -key ca.key -sha256 -days 3650 \
  -subj "/CN=biscuit-fleet-ca" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" -out ca.crt

# Extensions shared by every leaf certificate
leaf_ext() { # EXTENDED_KEY_USAGE [SUBJECT_ALT_NAME]
  echo "basicConstraints=critical,CA:FALSE"
  echo "keyUsage=critical,digitalSignature,keyEncipherment"
  echo "extendedKeyUsage=$1"
  echo "subjectKeyIdentifier=hash"
  echo "authorityKeyIdentifier=keyid"
  if [ -n "${2:-}" ]; then echo "subjectAltName=$2"; fi
}

# Broker server cert (the SAN must match how clients address the broker;
# the Mosquitto app is `core-mosquitto` to other apps on the same host)
openssl genrsa -out server.key 2048
openssl req -new -key server.key -subj "/CN=homeassistant.local" -out server.csr
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 825 -sha256 \
  -extfile <(leaf_ext serverAuth "DNS:homeassistant.local,DNS:core-mosquitto") \
  -out server.crt

# Per-node client cert (repeat per node, with a unique CN = node id)
openssl genrsa -out node-01.key 2048
openssl req -new -key node-01.key -subj "/CN=biscuit-node-01" -out node-01.csr
openssl x509 -req -in node-01.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 825 -sha256 -extfile <(leaf_ext clientAuth) -out node-01.crt
```

The extensions are not optional. The add-on runs Python 3.13, whose default TLS
verification is strict about RFC 5280: it rejects a CA certificate without
`keyUsage` ("CA cert does not include key usage extension") and a leaf without
an authority key identifier. A bare `openssl req -x509` CA fails that check.
CI generates its test PKI with this recipe and connects the add-on to a broker
running `mosquitto.conf` and `acl.conf` from this folder
(`scripts/addon_smoke.sh`).

Keep `ca.key` offline. Distribute `ca.crt` to every node (to verify the broker)
and each node its own `node-XX.{crt,key}`. Rotate node certs on a schedule and
revoke lost ones.

## 2. Passwords (if not using mutual TLS alone)

```bash
mosquitto_passwd -c passwd homeassistant      # prompts for password
mosquitto_passwd    passwd biscuit-node-01
mosquitto_passwd    passwd biscuit-node-02
```

## 3. Apply config

- Standalone Mosquitto: mount `mosquitto.conf`, `acl.conf`, `passwd` and the
  `certs/` directory as shown by the paths in `mosquitto.conf`.
- Home Assistant OS Mosquitto app: put the certs under `/ssl`, set the
  app's `certfile`/`keyfile`/`cafile` options and enable
  `require_certificate`. **The app does not apply an access list.** It checks
  logins with `mosquitto-go-auth`, whose HTTP backend answers every login as
  a superuser, and Mosquitto asks that plugin before any `acl_file`. An
  `acl.conf` added through the `customize` option, as the app's own
  documentation describes, is read and has no effect: every login can read
  and write every topic. This was measured on the app's own image (7.1.3) in
  `scripts/addon_smoke.sh`, section 7. On this broker `acl.conf` below does
  not hold, and the TLS listener (8883) sits beside the plain one (1883),
  which stays open to every Home Assistant login and to the Supervisor's
  shared `addons` account. Clearing the host ports for 1883 and 1884 in the
  app's **Network** settings keeps devices on the local network off them;
  apps on the host still reach them. For per-client topic restrictions, run
  a broker that enforces them (this folder's `mosquitto.conf` and `acl.conf`
  on a standalone Mosquitto, or EMQX with its authorization rules, see
  `../emqx/`).
- The Cookie Jar app: set `mqtt_connection` to `tls`, with the node's account
  in `mqtt_username` and `mqtt_password` and the CA certificate at
  `/ssl/mqtt-ca.crt`. (`homeassistant`, the other profile, is for a Mosquitto
  app left as installed and uses none of this: see `addon/README.md`.)

## 4. Verify

```bash
# should SUCCEED with the right cert, FAIL without it
mosquitto_sub -h homeassistant.local -p 8883 \
  --cafile ca.crt --cert node-01.crt --key node-01.key \
  -t 'biscuit/node-01/#' -v
```

A node authenticating as `node-01` must be refused if it tries to publish to
`biscuit/node-02/#` — test this; it is the point of the ACL. On the Home
Assistant Mosquitto app this test fails (see section 3): the app applies no
access list.
