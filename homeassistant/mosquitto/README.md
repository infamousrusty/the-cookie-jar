# Mosquitto broker setup (TLS, per-node credentials, ACLs)

The broker is the trust boundary between Home Assistant and the field nodes.
Nodes are unattended and may sit on untrusted network segments, so the design
is **TLS-only, no anonymous access, least-privilege ACLs, mutual TLS preferred**.

Do **not** rely on the Biscuit ESP-NOW mesh's hard-coded key (`BiscuitNode2026`,
inferred) as a trust boundary — it is shared across the whole ecosystem. All
node↔HA traffic uses this broker instead.

## 1. Generate a private CA and certificates

Use a dedicated CA for the fleet (not a public one). Example with `openssl`:

```bash
# CA
openssl genrsa -out ca.key 4096
openssl req -x509 -new -nodes -key ca.key -sha256 -days 3650 \
  -subj "/CN=biscuit-fleet-ca" -out ca.crt

# Broker server cert (CN/SAN must match how clients address the broker)
openssl genrsa -out server.key 2048
openssl req -new -key server.key -subj "/CN=homeassistant.local" -out server.csr
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 825 -sha256 -extfile <(printf "subjectAltName=DNS:homeassistant.local") \
  -out server.crt

# Per-node client cert (repeat per node, with a unique CN = node id)
openssl genrsa -out node-01.key 2048
openssl req -new -key node-01.key -subj "/CN=biscuit-node-01" -out node-01.csr
openssl x509 -req -in node-01.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 825 -sha256 -out node-01.crt
```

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
- Home Assistant OS Mosquitto add-on: put the certs under `/ssl`, set the
  add-on's `certfile`/`keyfile`/`cafile` options, enable `require_certificate`,
  and add the ACL via the add-on's `customize` option pointing at `acl.conf`.

## 4. Verify

```bash
# should SUCCEED with the right cert, FAIL without it
mosquitto_sub -h homeassistant.local -p 8883 \
  --cafile ca.crt --cert node-01.crt --key node-01.key \
  -t 'biscuit/node-01/#' -v
```

A node authenticating as `node-01` must be refused if it tries to publish to
`biscuit/node-02/#` — test this; it is the point of the ACL.
