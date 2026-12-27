# EMQX broker setup (TLS, per-node credentials, authorisation rules)

For a host that runs [EMQX](https://github.com/hassio-addons/app-emqx) instead
of Mosquitto. The posture is the one in
[`../mosquitto/README.md`](../mosquitto/README.md): **TLS only for the nodes,
no anonymous access, least privilege per account, mutual TLS preferred**. This
page gives the EMQX settings that produce it.

Every step below was run against EMQX 6.3.1, the version the Home Assistant
Community EMQX app 0.10.1 ships, started with the environment that app sets,
with this repository's bridge as the client. It was not run inside that app's
own container or on a Home Assistant host; the paths that depend on the host
(`/ssl`, the name `a0d7b954-emqx`) are taken from the app's manifest and
documentation and from the Supervisor's source.

## What EMQX does differently

| | Out of the box | Consequence |
| --- | --- | --- |
| Certificate on port 8883 | A test certificate for `localhost`, whose private key is in every EMQX download | It authenticates nothing. The Cookie Jar refuses it whichever CA file it is given, so `mqtt_ca_cert` can never point at EMQX's own `cacert.pem` |
| Accounts | Any client is accepted, with or without a username, until an authenticator exists | Section 3 is not optional |
| Topic access | The stock rules end by allowing everything that was not denied | Section 4 |
| When access is checked | When a client publishes, and when it subscribes. Not when a message is delivered to a subscription that was already allowed | Only a deny-by-default rule set keeps other accounts from reading the fleet (section 4) |
| Name other apps use | `a0d7b954-emqx` | It must be in the broker certificate and in `mqtt_host` |
| Supervisor MQTT service | Not registered. Only the Mosquitto app announces a broker to the Supervisor | Nothing is discovered: the broker options are set by hand |

## 1. Certificates

Create the fleet CA exactly as in section 1 of the
[Mosquitto guide](../mosquitto/README.md#1-generate-a-private-ca-and-certificates)
(the CA commands and the `leaf_ext` helper), then issue the broker certificate
with the names EMQX is reached by:

```bash
# Broker server cert. Every name a client connects to must be listed: other
# apps on the host use a0d7b954-emqx; add the host's LAN name, and
# IP:<address> for clients that connect by address.
openssl genrsa -out emqx-server.key 2048
openssl req -new -key emqx-server.key -subj "/CN=a0d7b954-emqx" -out emqx-server.csr
openssl x509 -req -in emqx-server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 825 -sha256 \
  -extfile <(leaf_ext serverAuth "DNS:a0d7b954-emqx,DNS:homeassistant.local") \
  -out emqx-server.crt
```

Do this on a workstation, not on the Home Assistant host, and keep `ca.key`
there. Copy three files into the host's `/ssl` share (Samba, or the SSH app):

| File in `/ssl` | What it is | Read by |
| --- | --- | --- |
| `mqtt-ca.crt` | `ca.crt`, the CA certificate | The Cookie Jar (`mqtt_ca_cert`), EMQX |
| `emqx-server.crt` | The broker certificate | EMQX |
| `emqx-server.key` | Its private key | EMQX |

The extensions the recipe adds are required: the app's TLS verification
rejects a CA without `keyUsage` and a certificate without an authority key
identifier.

## 2. The TLS listener

EMQX already listens on 8883. It only needs the certificate. In the EMQX app's
**Configuration** tab:

```yaml
env_vars:
  - name: EMQX_LISTENERS__SSL__DEFAULT__SSL_OPTIONS__CERTFILE
    value: /ssl/emqx-server.crt
  - name: EMQX_LISTENERS__SSL__DEFAULT__SSL_OPTIONS__KEYFILE
    value: /ssl/emqx-server.key
  - name: EMQX_LISTENERS__SSL__DEFAULT__SSL_OPTIONS__CACERTFILE
    value: /ssl/mqtt-ca.crt
```

Restart the EMQX app. Settings given this way take precedence over the
Dashboard's and are part of the app's configuration, so they are in its
backup. They apply to every client of port 8883: one that trusted the old test
certificate must be given `mqtt-ca.crt`.

A standalone EMQX takes the same three settings in `etc/emqx.conf`:

```hocon
listeners.ssl.default {
  bind = 8883
  ssl_options {
    certfile = "/path/to/emqx-server.crt"
    keyfile = "/path/to/emqx-server.key"
    cacertfile = "/path/to/ca.crt"
  }
}
```

Check the listener before going further, from any machine that has `ca.crt`:

```bash
openssl s_client -connect <host address>:8883 -servername a0d7b954-emqx \
  -verify_hostname a0d7b954-emqx -CAfile ca.crt </dev/null | grep -E 'subject=|Verif'
# subject=CN = a0d7b954-emqx
# Verification: OK
# Verify return code: 0 (ok)
```

### Mutual TLS (preferred for unattended nodes)

Two more entries make the listener demand a certificate signed by the fleet CA
from every client:

```yaml
  - name: EMQX_LISTENERS__SSL__DEFAULT__SSL_OPTIONS__VERIFY
    value: verify_peer
  - name: EMQX_LISTENERS__SSL__DEFAULT__SSL_OPTIONS__FAIL_IF_NO_PEER_CERT
    value: "true"
```

Issue each node its certificate with the Mosquitto guide's per-node recipe, put
`node-01.crt` and `node-01.key` in `/ssl` and set the app's `mqtt_client_cert`
and `mqtt_client_key`. The password is still checked: the certificate is a
second factor, not a replacement. Every other client of port 8883 then needs a
certificate too.

### The plain listener (optional)

EMQX also serves unencrypted MQTT on port 1883 on every interface of the host,
and Home Assistant itself usually connects there. The nodes never use it. To
stop it being reachable from the network, bind it to an address inside the
host:

```yaml
  - name: EMQX_LISTENERS__TCP__DEFAULT__BIND
    value: 127.0.0.1:1883
```

This one is a change to how the rest of the house reaches the broker, so
check what connects to 1883 before making it. Devices on the LAN lose it, and
so does every client that reaches the broker by a name other than `localhost`,
which includes other apps on the host and Home Assistant's own MQTT
integration unless its broker is set to `localhost`. Move those to 8883
first. The setting itself was checked against EMQX; its effect on a Home
Assistant host was not.

## 3. Accounts

In the EMQX Dashboard: **Access Control**, **Authentication**, **Create**,
**Password-Based**, **Built-in Database**. Keep `username` as the user ID type,
choose `bcrypt` as the password hash, and create it. Then open **Users** on its
row and add one account per client:

- `biscuit-node-01` (one per node, matching the app's `mqtt_username`), with a
  long random password, for example `openssl rand -base64 32`;
- `homeassistant`, or whatever username Home Assistant's MQTT integration
  already signs in with;
- one for every other client the broker serves.

Leave the superuser switch off: a superuser bypasses the rules in section 4.

Creating the first authenticator is the moment anonymous access ends. Clients
that connected without an account are refused from then on, on every listener,
so create their accounts in the same sitting. If an authenticator already
exists, keep its settings (changing the hash algorithm invalidates the
passwords it holds) and only add the node accounts.

Change the Dashboard's own `admin` password if it is still the default.

## 4. Authorisation rules

**Access Control**, **Authorization**, **File**, **Settings**: replace the
rules with [`acl.conf`](acl.conf) from this folder, edited for your node ids
and for the username Home Assistant uses, and save. EMQX keeps the result in
its own data directory, which the app's backup covers.

What the file does, in order:

1. Home Assistant's account reads and writes `biscuit/#` and `homeassistant/#`.
2. Each node account may publish under its own `biscuit/<node>/` subtree and
   its own discovery entries, subscribe to its own `cmd` topic, and nothing
   else at all.
3. No other account may publish anywhere under `biscuit/`. This is the rule
   that stops another client of a shared broker from sending a node a command.
4. EMQX's stock rules, then the last rule.

The last rule is a decision:

- **`{deny, all}.`** for a broker that serves only the fleet and Home
  Assistant, or once every client has rules of its own. It is the Mosquitto
  ACL's posture (anything not granted is denied), and the only one that stops
  other accounts reading the fleet: with an allow-everything tail, a wildcard
  subscription that starts above `biscuit/`, such as `+/+/#`, is allowed and
  receives the fleet's messages.
- **`{allow, {security_profile, legacy}}.`** (EMQX's stock tail, as the file
  ships) for a broker shared with clients that have no rules yet. The nodes
  are still confined and still protected from injected commands; other
  accounts can still read. Add an allow rule per client, then switch.

Under **Access Control**, **Authorization**, **Settings** (top right), confirm
that the no-match action is `deny`. It is the default from EMQX 6.0; an
installation upgraded from EMQX 5 may still say `allow`.

## 5. The Cookie Jar's options

EMQX does not register with the Supervisor, so the `homeassistant` profile
cannot find it. The `tls` profile is the one to choose.

```yaml
mqtt_connection: tls
mqtt_host: a0d7b954-emqx
mqtt_port: 8883
mqtt_username: biscuit-node-01
mqtt_password: "<the password from section 3>"
mqtt_ca_cert: /ssl/mqtt-ca.crt
# With mutual TLS only:
mqtt_client_cert: /ssl/node-01.crt
mqtt_client_key: /ssl/node-01.key
```

A bridge that is not on the same host uses the host's LAN name or address,
which must be one of the names in the broker certificate.

### Without a certificate: plain MQTT (not encrypted)

If you have not set up TLS, the app can use EMQX's plain listener instead, by
a hidden option that is off unless you set it (**Show unused optional
configuration options**):

```yaml
mqtt_connection: tls
mqtt_host: a0d7b954-emqx
mqtt_port: 1883
mqtt_username: biscuit-node-01
mqtt_password: "<the password from section 3>"
mqtt_plain_text: true
```

To EMQX on the same host the traffic stays inside the host and the app shows
the tier `local`; to a broker on another machine it shows `plain`, and the
password and every message cross your network in clear. A broker on an
internet address is refused. Over MQTT only the commands that listen and capture
nothing, and every stop, are accepted.
Binding the plain listener to `127.0.0.1` (section 2) takes this route away,
since the app reaches EMQX from its own container. The
[app's README](../../addon/README.md#plain-mqtt-to-your-own-broker-hidden-option-not-encrypted)
has the full terms.

## 6. Verify

The app's log says `connected to the MQTT broker`. Anything else names its
cause and is retried:

| Log line contains | Meaning |
| --- | --- |
| `self-signed certificate in certificate chain` | The listener still presents EMQX's test certificate: section 2 has not taken effect |
| `Missing Authority Key Identifier` | The CA file is EMQX's `cacert.pem`, or a certificate made without the recipe's extensions |
| `Hostname mismatch, certificate is not valid for '…'` | `mqtt_host` is not one of the names in the broker certificate |
| `gaierror` | `mqtt_host` does not resolve; on the same host it is `a0d7b954-emqx` |
| `ConnectionRefusedError` | Nothing listens on that port |
| `UNEXPECTED_EOF_WHILE_READING` | `mqtt_port` is the plain listener (1883), not the TLS one |
| `refused by the broker: Bad user name or password` | Wrong password for an account that exists |
| `refused by the broker: Not authorized` | No such account |
| `ended before the broker accepted the session: … certificate required` | The listener requires a client certificate and none is set |
| `ended before the broker accepted the session: … unknown ca` | The client certificate was not signed by the CA the listener trusts |

Then test the rules, which are the point of the exercise. With the node's own
credentials (add `--cert node-01.crt --key node-01.key` under mutual TLS):

```bash
# Refused: "Warning: Publish 1 failed: Not authorized."
mosquitto_pub -h <host address> -p 8883 --cafile ca.crt -V mqttv5 -q 1 \
  -u biscuit-node-01 -P '<password>' -t 'biscuit/node-02/status' -m online

# Refused: "All subscription requests were denied."
mosquitto_sub -h <host address> -p 8883 --cafile ca.crt -V mqttv5 \
  -u biscuit-node-01 -P '<password>' -t 'biscuit/node-02/#'
```

Use `-V mqttv5 -q 1` for the publish. EMQX drops a refused message without
closing the connection, and only MQTT 5 has a way to say so to the publisher.
The host address used here must be a name in the broker certificate.

## References

- EMQX: [enable TLS on a listener](https://docs.emqx.com/en/emqx/latest/network/emqx-mqtt-tls.html),
  [the authorisation file](https://docs.emqx.com/en/emqx/latest/access-control/authz/file.html).
- `etc/acl.conf`, `etc/emqx.env` and `etc/certs/README` in the EMQX 6.3.1
  release, for the rule grammar, the security profiles and the test
  certificates.
