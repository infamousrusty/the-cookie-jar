// "Capture": record a short window of what a Biscuit sends, look it over, and
// save the lines worth sharing (api/capture, ADR-0027).
//
// The server never sends a raw line: names, addresses and anything it does not
// recognise are replaced before they reach this page. A line whose format was
// not fully recognised is marked and starts unticked, so that sharing one is
// always the operator's own choice.

import { api, button, downloadFile, ERRORS, field, formatNumber, h, integrationHelp, once, render, select, stat, viewHeader } from "./ui.js";

const REFRESH_MS = 1000;
const DURATIONS = [["30", "30 seconds"], ["60", "1 minute"], ["120", "2 minutes"]];
// What to run on the Biscuit while the window is open. The server starts it and
// stops it again, so it ends with the window even if this page is closed.
const SCANS = [
  ["scan_all", "Wi-Fi networks and clients"],
  ["sniffbt_all", "Bluetooth devices"],
  ["", "Nothing, record what it is already doing"],
];
const ENDED = {
  stopped: "You stopped it.",
  time_limit: "The time was up.",
  cap_reached: "It reached the size limit, so later lines are missing.",
  interrupted: "The link to the Biscuit's lines was lost. What arrived before that is below.",
};
const CUT_SHORT = new Set(["cap_reached", "interrupted"]);
const REASONS = {
  text: "unknown text",
  number: "number of unknown meaning",
  address: "IP address",
  position: "satellite position",
  arguments: "typed arguments",
};

function card(children) {
  return h("div", { class: "card" }, children);
}

export async function captureView(main) {
  const body = h("div", {}, [card([h("p", { class: "placeholder", text: "Loading…" })])]);
  const note = h("p", { class: "form-message", attrs: { role: "status", "aria-live": "polite" } });
  render(main, [
    ...viewHeader("Capture", "Record a short sample of what a Biscuit sends, to share for decoder development. Names, addresses and positions are replaced before anything is shown here. Nothing is written to disk."),
    note,
    body,
  ]);
  const here = () => body.isConnected;
  const say = (text) => { note.textContent = text || ""; };

  async function show() {
    const r = await api("GET", "api/capture");
    if (!here()) return;
    if (!r.ok) render(body, card([h("p", { class: "notice", text: r.error })]));
    else if (!r.data.enabled) showDisabled();
    else if (r.data.state === "ready") await showReady(r.data);
    else if (r.data.state === "idle") await showStart(r.data);
    else showRunning(r.data);
  }

  function showDisabled() {
    render(body, card([
      h("p", { class: "notice", text: ERRORS.capture_disabled }),
      h("p", { class: "muted", text: "To use it, turn on \"Allow capturing a Biscuit's lines\" in the app's Configuration tab in Home Assistant and restart the app. Turn it off again when you are done." }),
    ]));
  }

  async function showStart(limits) {
    const r = await api("GET", "api/control/devices");
    if (!here()) return;
    const remote = r.ok ? r.data.homeassistant : null;
    if (!remote || !remote.enabled || !remote.reachable || !remote.devices.length) {
      const problem = !r.ok ? r.error
        : !remote.enabled ? ERRORS.ha_not_enabled
          : !remote.reachable ? ERRORS[remote.error] || ERRORS.ha_unavailable
            : "Home Assistant has no Biscuit set up.";
      const help = r.ok && (remote.error === "integration_missing" || (remote.reachable && !remote.devices.length));
      render(body, card([
        h("p", { class: "notice", text: problem }),
        help ? h("p", { class: "muted", text: integrationHelp(r.data.version) }) : null,
        h("div", { class: "row" }, [button("Try again", show, "secondary")]),
      ]));
      return;
    }
    const device = select(remote.devices.map((d) => [d.device_id, d.name + (d.connected ? "" : " (not connected)")]), remote.devices[0].device_id);
    const scan = select(SCANS, SCANS[0][0]);
    const seconds = select(DURATIONS.filter(([value]) => Number(value) <= limits.max_seconds), "60");
    const start = button("Start capture", () => once(start, async () => {
      say("");
      const begun = await api("POST", "api/capture/start", { device_id: device.value, seconds: Number(seconds.value), scan: scan.value });
      if (begun.ok) await show();
      else say(begun.code === "integration_missing" ? begun.error + " " + integrationHelp(r.data.version) : begun.error);
    }));
    render(body, card([
      h("div", { class: "filters" }, [
        field("Biscuit", device),
        field("Scan to run", scan),
        field("Stop after", seconds),
        h("div", { class: "row" }, [start]),
      ]),
    ]));
  }

  function showRunning(first) {
    const figures = h("div", { class: "stat-grid" });
    const draw = (s) => render(figures, [
      stat("Recording", s.state === "starting" ? "starting" : s.ending ? "the end" : formatNumber(s.seconds_left) + " s left", "ok"),
      stat("Lines", formatNumber(s.lines)),
      stat("Not fully recognised", formatNumber(s.flagged)),
    ]);
    const stop = button("Stop now", () => once(stop, async () => {
      const r = await api("POST", "api/capture/stop");
      if (!r.ok) say(r.error); // else the next refresh shows the result
    }));
    draw(first);
    render(body, card([figures, h("div", { class: "row" }, [stop])]));
    const tick = async () => {
      if (!figures.isConnected) return;
      const r = await api("GET", "api/capture");
      if (r.ok && r.data.state !== "running" && r.data.state !== "starting") {
        if (here()) await show();
        return;
      }
      if (r.ok) draw(r.data);
      else say(r.error);
      setTimeout(tick, REFRESH_MS);
    };
    setTimeout(tick, REFRESH_MS);
  }

  async function showReady(status) {
    const r = await api("GET", "api/capture/lines");
    if (!here()) return;
    if (!r.ok) {
      say(r.error);
      if (r.code === "not_ready") await showStart(status);
      return;
    }
    const lines = r.data.lines;
    const boxes = lines.map((line, index) => {
      const box = h("input", { attrs: { type: "checkbox", "aria-label": "Include line " + (index + 1) } });
      box.checked = line.reasons.length === 0;
      box.addEventListener("change", count);
      return box;
    });
    const save = button("", async () => {
      say("");
      const include = boxes.flatMap((box, index) => (box.checked ? [index] : []));
      const saved = await downloadFile("api/capture/download", "cookie-jar-capture.txt", { include });
      say(saved.ok ? "Saved as " + saved.name + "." : saved.error);
    });
    function count() {
      const chosen = boxes.filter((box) => box.checked).length;
      save.textContent = "Download " + formatNumber(chosen) + (chosen === 1 ? " line" : " lines");
      save.disabled = chosen === 0;
    }
    const choose = (wanted) => () => {
      boxes.forEach((box, index) => { box.checked = wanted(lines[index]); });
      count();
    };
    const discard = button("Discard", async () => {
      const cleared = await api("POST", "api/capture/clear");
      say(cleared.ok ? "" : cleared.error);
      await show();
    }, "danger");
    count();
    render(body, [
      card([
        h("h2", { class: "card-title", text: "Look it over, then download" }),
        CUT_SHORT.has(status.ended) ? h("p", { class: "notice", text: ENDED[status.ended] }) : null,
        h("p", { text: (CUT_SHORT.has(status.ended) ? "" : (ENDED[status.ended] || "") + " ") + formatNumber(lines.length) + " lines, " + formatNumber(status.flagged) + " not fully recognised. The capture is forgotten in " + formatNumber(Math.ceil(status.expires_in / 60)) + " minutes." }),
        status.released ? null : h("p", { class: "notice", text: "Home Assistant did not confirm the end of this capture. If a scan was started with it, stop it under Devices." }),
        h("p", { class: "muted", text: "Unrecognised words show as X, x and 0: only their shape is left. Marked lines start unticked. Include them if that shape gives nothing away." }),
        h("div", { class: "actions" }, [
          save,
          button("Recognised lines only", choose((line) => line.reasons.length === 0), "secondary"),
          button("All lines", choose(() => true), "secondary"),
          button("No lines", choose(() => false), "secondary"),
          discard,
        ]),
      ]),
      lines.length === 0
        ? card([h("p", { class: "placeholder", text: "The Biscuit sent nothing while this was recording. Check that it is connected and that a scan was running." })])
        : h("ol", { class: "card capture-lines", attrs: { "aria-label": "Captured lines" } }, lines.map((line, index) =>
          h("li", {}, [h("label", { class: "capture-line" }, [
            boxes[index],
            h("span", { class: "muted mono", text: (line.ms / 1000).toFixed(1) + " s" }),
            h("span", { class: "mono capture-text", text: (line.dir === "tx" ? "sent: " : "") + line.text }),
            ...line.reasons.map((reason) => h("span", { class: "pill warn", text: REASONS[reason] || "check" })),
          ])]))),
    ]);
  }

  await show();
}
