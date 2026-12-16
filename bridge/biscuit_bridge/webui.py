"""Add-on web UI: see, select and manage Biscuit devices.

A small aiohttp app, served behind Home Assistant ingress, that lets a user
with a proxy node discover Biscuit devices in range, connect to one, and
enable/disable Wi-Fi and Bluetooth scanning. Every action goes through the same
validated command queue as MQTT (runner.submit_command), so the UI has no
privileged path.

Endpoints (all relative, so they work under the ingress path prefix):
  GET  ./            -> the single-page UI
  GET  ./api/state   -> JSON snapshot (devices, connection, scan state, counts)
  POST ./api/command -> {"command": "...", ...}  enqueues a validated command

There is no login here: Home Assistant ingress authenticates the user. So the
listener refuses any peer that is not on ``webui.allowed_peers`` (the ingress
gateway, in the add-on) before a request reaches any handler; see ``access.py``.
A request that changes state must also carry ``X-Cookie-Jar-Request: 1`` and
must not be marked cross-site by the browser, so that a page on another site
cannot make a signed-in user's browser send a command.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiohttp import web

from . import webui_app
from .access import IpNetwork, check_listener, peer_allowed
from .catalogue import CATALOGUE
from .stream import MinInterval

if TYPE_CHECKING:  # pragma: no cover - typing only
    from aiohttp.typedefs import Middleware

    from .ha_devices import HaDevices
    from .map_tiles import MapSettings
    from .receiver_admin import ReceiverAdmin

log = logging.getLogger("biscuit_bridge.webui")

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Biscuit Recon</title>
<style>
  body{font-family:system-ui,sans-serif;margin:0;background:#0f1115;color:#e6e6e6}
  header{padding:12px 16px;background:#171a21;border-bottom:1px solid #262b36}
  h1{font-size:16px;margin:0}
  main{padding:16px;max-width:760px;margin:0 auto}
  .card{background:#171a21;border:1px solid #262b36;border-radius:10px;padding:14px;margin-bottom:14px}
  .row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 0;border-bottom:1px solid #20242e}
  .row:last-child{border-bottom:0}
  button{background:#2b6cb0;color:#fff;border:0;border-radius:7px;padding:7px 12px;cursor:pointer;font-size:13px}
  button.secondary{background:#3a414f}
  button.danger{background:#9b2c2c}
  button:disabled{opacity:.4;cursor:not-allowed}
  .muted{color:#9aa4b2;font-size:12px}
  .pill{font-size:12px;padding:2px 8px;border-radius:999px;background:#20242e}
  .pill.on{background:#22543d;color:#c6f6d5}
  code{color:#9ae6b4}
</style></head>
<body>
<header><h1>Biscuit Recon &mdash; <span id="node"></span></h1></header>
<main>
  <div class="card" id="setupcard" role="alert" style="display:none;border-color:#b7791f">
    <div class="row"><strong>Set-up needed</strong></div>
    <div class="row muted">The app is running, but what is listed here stops part
      of it until it is resolved.</div>
    <div id="setup"></div>
  </div>

  <div class="card">
    <div class="row"><strong>Connection</strong>
      <span><span class="pill" id="connpill">&mdash;</span>
      <span class="pill" id="scanpill">idle</span></span></div>
    <div class="row muted" id="counts"></div>
    <div class="row muted" id="broker"></div>
    <div class="row">
      <div>
        <button onclick="cmd({command:'start_wifi_scan',mode:'ap'})" id="wap">Wi-Fi APs</button>
        <button onclick="cmd({command:'start_wifi_scan',mode:'all'})" id="wall">Wi-Fi + stations</button>
        <button onclick="cmd({command:'start_bt_scan'})" id="bt">Bluetooth</button>
        <button class="secondary" onclick="cmd({command:'stop_scan'})" id="stop">Stop</button>
      </div>
      <button class="danger" onclick="cmd({command:'disconnect'})" id="disc">Disconnect</button>
    </div>
    <div class="row muted" id="err"></div>
  </div>

  <div class="card">
    <div class="row"><strong>Devices in range</strong>
      <button class="secondary" onclick="cmd({command:'discover'})">Rescan</button></div>
    <div id="devices"></div>
  </div>

  <div class="card">
    <div class="row"><strong>Command catalogue</strong>
      <span class="muted">scanning &amp; observability</span></div>
    <div id="catalogue"></div>
  </div>

  <div class="card" id="attackcard" style="display:none;border-color:#9b2c2c">
    <div class="row"><strong style="color:#feb2b2">Attacks &mdash; authorised use only</strong>
      <span class="pill" style="background:#9b2c2c;color:#fff">gated</span></div>
    <div class="row muted">Offensive commands. Only on equipment you own or are
      explicitly authorised to test. Each fire is logged. Tick confirm, then Run.</div>
    <div id="attacks"></div>
  </div>

  <p class="muted">Observation data can be personal data. Use only within an
  authorised scope and honour your configured retention. See the project's
  compliance notes.</p>
</main>
<script>
async function cmd(body){
  await fetch('./api/command',{method:'POST',
    headers:{'Content-Type':'application/json','X-Cookie-Jar-Request':'1'},
    body:JSON.stringify(body)});
  setTimeout(refresh, 300);
}
function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}

function runEntry(key, attack){
  const argsEl = document.getElementById('args_'+key);
  const args = argsEl ? argsEl.value.trim() : '';
  const body = {command:'run', key:key};
  if(args) body.args = args;
  if(attack){
    const chk = document.getElementById('confirm_'+key);
    if(!chk || !chk.checked){ alert('Tick the confirm box for this attack first.'); return; }
    body.confirm = key;   // explicit per-invocation confirmation
  }
  cmd(body);
}
function entryRow(e){
  const argInput = e.requires_args
    ? '<input id="args_'+e.key+'" placeholder="args e.g. targets=..." style="width:150px">' : '';
  const confirm = e.attack
    ? '<label class="muted"><input type="checkbox" id="confirm_'+e.key+'"> confirm</label>' : '';
  const tags = [e.active?'active':'', e.capture?'capture':''].filter(Boolean)
    .map(t=>'<span class="pill">'+t+'</span>').join(' ');
  return '<div class="row"><span>'+esc(e.summary)+' <span class="muted">'+esc(e.command)+
    '</span> '+tags+'</span><span>'+argInput+' '+confirm+
    ' <button onclick=\\'runEntry("'+e.key+'",'+(e.attack?'true':'false')+')\\'>Run</button></span></div>';
}
// What stops the broker connection (MQTT-*) or Bluetooth (BLE-*), each with its one fix.
// Set as text, never as markup.
function showSetup(findings){
  document.getElementById('setupcard').style.display = findings.length ? '' : 'none';
  const box = document.getElementById('setup');
  box.textContent = '';
  for(const f of findings){
    const row = document.createElement('div'); row.className = 'row';
    const text = document.createElement('span');
    const code = document.createElement('span'); code.className = 'pill'; code.textContent = f.code;
    text.append(code, ' ' + f.problem + '. ' + f.fix + (f.rechecked ? '.' : ', then restart the app.'));
    row.append(text); box.append(row);
  }
}
// Whether the broker is connected and how that connection is protected.
function showBroker(s){
  const c = s.connection || {};
  const tiers = {'tls-mutual':'TLS, client certificate', 'tls':'TLS, verified',
    'local':'inside this host, not encrypted' + (c.shared_account ? ', shared account' : ''),
    'plain':'across the local network, NOT encrypted'};
  const blocked = (s.setup||[]).some(f => String(f.code).startsWith('MQTT-'));
  const state = s.mqtt_connected ? 'connected' : (blocked ? 'set-up needed' : 'not connected');
  document.getElementById('broker').textContent =
    'MQTT broker: ' + state + (tiers[c.tier] ? ' (' + tiers[c.tier] + ')' : '');
}
let CATALOGUE = [];
async function loadCatalogue(){
  try{
    CATALOGUE = await (await fetch('./api/catalogue')).json();
    const safe = CATALOGUE.filter(e=>!e.attack);
    const atk  = CATALOGUE.filter(e=>e.attack);
    const groups = {};
    safe.forEach(e=>{(groups[e.category]=groups[e.category]||[]).push(e);});
    document.getElementById('catalogue').innerHTML = Object.keys(groups).map(cat=>
      '<div class="muted" style="margin:6px 0">'+esc(cat)+'</div>'+
      groups[cat].map(entryRow).join('')).join('');
    document.getElementById('attacks').innerHTML = atk.map(entryRow).join('');
  }catch(e){}
}
async function refresh(){
  try{
    const s = await (await fetch('./api/state')).json();
    document.getElementById('node').textContent = s.name + ' ('+s.transport+')';
    const connected = !!s.connected;
    const cp = document.getElementById('connpill');
    cp.textContent = connected ? s.connected : 'not connected';
    cp.className = 'pill' + (connected?' on':'');
    const sp = document.getElementById('scanpill');
    sp.textContent = s.scan_state; sp.className='pill'+(s.scan_state!=='idle'?' on':'');
    document.getElementById('counts').innerHTML =
      'BT <code>'+s.counts.bt+'</code> &middot; AP <code>'+s.counts.ap+
      '</code> &middot; STA <code>'+s.counts.sta+'</code> &middot; RSSI floor <code>'+s.min_rssi+'</code> dBm';
    document.getElementById('err').textContent = s.last_error ? ('Last error: '+s.last_error) : '';
    showSetup(s.setup || []);
    showBroker(s);
    document.getElementById('attackcard').style.display = s.attacks_enabled ? '' : 'none';
    for(const id of ['wap','wall','bt','stop','disc']) document.getElementById(id).disabled = !connected;
    const d = document.getElementById('devices');
    if(!s.devices.length){ d.innerHTML = '<div class="row muted">No Biscuit devices found yet.</div>'; }
    else d.innerHTML = s.devices.map(dev=>{
      const isc = dev.address===s.connected;
      return '<div class="row"><span>'+esc(dev.name)+' <span class="muted">'+esc(dev.address)+
        (dev.rssi!=null?(' &middot; '+dev.rssi+' dBm'):'')+'</span></span>'+
        (isc?'<span class="pill on">connected</span>':
         '<button onclick=\\'cmd({command:"connect",address:"'+esc(dev.address)+'"})\\'>Connect</button>')+
        '</div>';
    }).join('');
  }catch(e){ /* transient */ }
}
loadCatalogue(); refresh(); setInterval(refresh, 2000);
</script>
</body></html>
"""


# A refused peer can retry as fast as it likes; the log line cannot.
_REFUSAL_LOG_INTERVAL_SECONDS = 60.0

_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _peer(request: web.Request) -> str | None:
    """The address of the TCP connection. Never taken from request headers."""
    transport = request.transport
    peername = transport.get_extra_info("peername") if transport is not None else None
    if isinstance(peername, tuple | list) and peername and isinstance(peername[0], str):
        return peername[0]
    return None


def _peer_guard(allowed: tuple[IpNetwork, ...]) -> Middleware:
    """Middleware: answer 403 to any peer that is not on the allow-list.

    Installed on the top-level app, so it runs before every handler, the
    unified UI sub-app and its static files included.
    """
    gate = MinInterval(_REFUSAL_LOG_INTERVAL_SECONDS)

    @web.middleware
    async def guard(request: web.Request, handler: _Handler) -> web.StreamResponse:
        peer = _peer(request)
        if peer_allowed(peer, allowed):
            return await handler(request)
        refused_since = gate.suppressed
        if gate.allow(time.monotonic()):
            gate.suppressed = 0
            log.warning(
                "refused a web UI request from %s: not in webui.allowed_peers "
                "(%d more refused since the last report)",
                peer or "an unknown peer",
                refused_since,
            )
        # Nothing about the UI is disclosed to a peer that may not use it.
        raise web.HTTPForbidden(text="Forbidden\n")

    return guard


def build_app(
    runner,
    allowed_peers: tuple[IpNetwork, ...] = (),
    receiver_admin: ReceiverAdmin | None = None,
    ha_devices: HaDevices | None = None,
    *,
    map_settings: MapSettings | None = None,
) -> web.Application:
    @web.middleware
    async def writes(request: web.Request, handler: _Handler) -> web.StreamResponse:
        # The unified UI sub-app applies this check itself, inside its security
        # headers, so that its refusals carry them too.
        if request.match_info.apps[-1] is not app:
            return await handler(request)
        return await webui_app.same_origin_writes(request, handler)

    # Order matters: a peer that may not use the UI learns nothing from it, not
    # even why a write was refused.
    app = web.Application(middlewares=[_peer_guard(allowed_peers), writes])

    async def index(_req):
        return web.Response(text=_PAGE, content_type="text/html")

    async def state(_req):
        return web.json_response(runner.state_snapshot())

    async def catalogue(_req):
        return web.json_response(
            [
                {
                    "key": s.key,
                    "command": s.command,
                    "category": s.category,
                    "summary": s.summary,
                    "requires_args": s.requires_args,
                    "attack": s.attack,
                    "audit": s.audit,
                    "active": s.active,
                    "capture": s.capture,
                }
                for s in CATALOGUE
            ]
        )

    async def command(req):
        try:
            body = await req.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad_json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "bad_body"}, status=400)
        await runner.submit_command(body)
        return web.json_response({"queued": True})

    app.add_routes(
        [
            web.get("/", index),
            web.get("/api/state", state),
            web.get("/api/catalogue", catalogue),
            web.post("/api/command", command),
        ]
    )

    # The unified admin UI is mounted as an isolated sub-app under /app/ so its
    # strict Content-Security-Policy applies only to it, leaving this legacy
    # index (which still uses inline handlers) untouched until it is retired.
    app.add_subapp(
        "/app/",
        webui_app.build_shell_app(runner, receiver_admin, ha_devices, map_settings=map_settings),
    )
    return app


async def start(
    runner,
    host: str,
    port: int,
    allowed_peers: tuple[IpNetwork, ...] = (),
    receiver_admin: ReceiverAdmin | None = None,
    ha_devices: HaDevices | None = None,
    *,
    map_settings: MapSettings | None = None,
) -> web.AppRunner:
    # The configuration loader has checked this already; a listener is too
    # easy to start from other code to rely on that alone.
    check_listener(host, allowed_peers)
    app = build_app(runner, allowed_peers, receiver_admin, ha_devices, map_settings=map_settings)
    # No per-request access log. Every legitimate request comes from the one
    # gateway address, so the log would identify nobody, and it would let a
    # refused peer write a line per request, which the guard's own report is
    # rate-limited to avoid.
    aiorunner = web.AppRunner(app, access_log=None)
    await aiorunner.setup()
    site = web.TCPSite(aiorunner, host, port)
    await site.start()
    log.info(
        "web UI on %s:%s (%s)",
        host,
        port,
        "peers allowed: " + ", ".join(str(network) for network in allowed_peers)
        if allowed_peers
        else "loopback only",
    )
    return aiorunner
