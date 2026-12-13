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
"""

from __future__ import annotations

import logging

from aiohttp import web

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
  <div class="card">
    <div class="row"><strong>Connection</strong>
      <span><span class="pill" id="connpill">&mdash;</span>
      <span class="pill" id="scanpill">idle</span></span></div>
    <div class="row muted" id="counts"></div>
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
  <p class="muted">Observation data can be personal data. Use only within an
  authorised scope and honour your configured retention. See the project's
  compliance notes.</p>
</main>
<script>
async function cmd(body){
  await fetch('./api/command',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body)});
  setTimeout(refresh, 300);
}
function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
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
refresh(); setInterval(refresh, 2000);
</script>
</body></html>
"""


def build_app(runner) -> web.Application:
    app = web.Application()

    async def index(_req):
        return web.Response(text=_PAGE, content_type="text/html")

    async def state(_req):
        return web.json_response(runner.state_snapshot())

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
            web.post("/api/command", command),
        ]
    )
    return app


async def start(runner, host: str, port: int) -> web.AppRunner:
    app = build_app(runner)
    aiorunner = web.AppRunner(app)
    await aiorunner.setup()
    site = web.TCPSite(aiorunner, host, port)
    await site.start()
    log.info("web UI on %s:%s", host, port)
    return aiorunner
