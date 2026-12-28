// SDR console: what all pages have in common while somebody is there. That is the connection,
// the radios that this tab controls, the sound, and who it is.
//
// The console of the platform (sdr.js) and the app of Home Assistant each make one for the
// person who is there, and give it to the pages.

"use strict";

import { button, h, once, setText } from "./ui.js";
import { activity } from "./activity.js";
import { bands } from "./bands.js";
import { bookmarks } from "./bookmarks.js";
import { hardware } from "./hardware.js";
import { live } from "./live.js";
import { streamAddress } from "./place.js";
import { decoders } from "./decoders.js";
import { Controls } from "./radio.js";
import { receivers } from "./receivers.js";
import { recordings } from "./recordings.js";
import { scanner } from "./scanner.js";
import { Refused, ask } from "./server.js";
import { Sound } from "./sound.js";
import { Stream } from "./stream.js";

export const PAGES = [
  { route: "receivers", label: "Receivers", view: receivers },
  { route: "scanner", label: "Scanner", view: scanner },
  { route: "activity", label: "Activity", view: activity },
  { route: "decoders", label: "Decoders", view: decoders },
  { route: "recordings", label: "Recordings", view: recordings },
  { route: "bookmarks", label: "Bookmarks", view: bookmarks },
  { route: "bands", label: "Band plans", view: bands },
  { route: "hardware", label: "Hardware", view: hardware },
];

/**
 * The page at this address, which is what follows after `place.pages`, or `null`. `route` is
 * the address again without what is wrong in it, and `name` the page's. `view(root, desk)`
 * draws it, and gives a function that leaves it.
 */
export function pageAt(address) {
  const [name = "", id = "", more = ""] = address.split("/");
  if (name === "console" && /^d_[0-9A-Z]{26}$/.test(id)) {
    // A bookmark, or a frequency in hertz.
    const wanted = /^(b_[0-9A-Z]{26}|\d{1,12})$/.test(more) ? more : "";
    return { route: "console/" + id + "/" + wanted, name, label: "Console", view: (root, desk) => live(root, desk, id, wanted) };
  }
  if (name === "activity" && /^j_[0-9A-Z]{26}$/.test(id)) {
    return { route: "activity/" + id, name, label: "Activity", view: (root, desk) => activity(root, desk, id) };
  }
  if (name === "recordings" && /^r_[0-9A-Z]{26}$/.test(id)) {
    return { route: "recordings/" + id, name, label: "Recordings", view: (root, desk) => recordings(root, desk, id) };
  }
  const page = PAGES.find((one) => one.route === name);
  return page ? { ...page, name } : null;
}

export class Desk {
  /**
   * `me` is the person as `GET /me` has them, and `bar` where the bar of the sound goes.
   * `line(up, code)` hears of the connection, `out()` that the sign-in has ended, and
   * `confirm(desk)` asks for whatever a powerful action needs besides: see `askFirst`.
   */
  constructor(me, bar, { line = () => {}, out = () => {}, confirm, connect }) {
    this.me = me;
    this.told = { line, out, confirm };
    this.over = false;
    this.names = new Map();
    this.stream = new Stream(streamAddress(), () => this.stillSignedIn(), connect);
    // Pages take these out of the desk and use them by themselves.
    for (const name of ["ask", "prove", "node", "control", "setNodes"]) this[name] = this[name].bind(this);
    this.controls = new Controls({ read: (id) => this.stream.radios.get(id), me: () => this.me, ask: this.ask });
    /** What is heard, whatever page is open. */
    this.sound = new Sound(this, bar);
    const { on } = this.stream;
    on.line = (code) => {
      line(this.stream.up, code);
      this.sound.follow();
    };
    on.sound = (frame) => this.sound.heard(frame);
    on.silent = (message) => this.sound.told(message);
    on.unheard = (message) => this.sound.refused(message);
    on.out = () => this.leave();
    // A browser lets a page behind others run its timers once a minute only. What comes over
    // the line wakes it all the same.
    on.beat = () => {
      this.controls.keep();
      this.sound.follow();
    };
    this.clock = setInterval(() => this.controls.keep(), 2000);
    // Whoever comes back to this page can be somebody else by now.
    this.returned = () => this.stillSignedIn().then((still) => still || this.leave());
    window.addEventListener("focus", this.returned);
  }

  /** Begin. The names of the machines are there afterwards. */
  async start() {
    try {
      this.setNodes((await this.ask("GET", "/nodes")).nodes);
    } catch {
      // The names are missing then, and nothing else.
    }
    if (!this.over) this.stream.start();
  }

  /** Nobody is there any more. What is left of a page does nothing after this. */
  end() {
    if (this.over) return;
    this.over = true;
    clearInterval(this.clock);
    window.removeEventListener("focus", this.returned);
    this.dialog?.close();
    this.stream.stop();
    this.controls.end();
    this.sound.end();
  }

  /** The sign-in has ended, and not because somebody here wanted it. */
  leave() {
    if (this.over) return;
    this.end();
    this.told.out();
  }

  /** Whether the person of this page is still signed in. In doubt they are. */
  async stillSignedIn() {
    let now;
    try {
      now = await ask("GET", "/me");
    } catch (refusal) {
      return refusal.code !== "not_signed_in";
    }
    // Somebody has signed in as another person in another tab, or got another role. What is
    // on this page is not theirs.
    if (!this.over && (now.user.user_id !== this.me.user.user_id || now.role !== this.me.role)) location.reload();
    return true;
  }

  /** What this tab does with a radio. */
  control(id) {
    return this.controls.of(id);
  }

  /** The name of a machine. */
  node(id) {
    return this.names.get(id) || "";
  }

  setNodes(list) {
    this.names = new Map(list.map((node) => [node.node_id, node.name]));
  }

  /** Every request of a page goes through here, so that the end of a sign-in is noticed at once.
   * What is left of a page after that does nothing more: in another tab somebody else may have
   * signed in, and it would be done in their name. */
  async ask(method, path, body, patience) {
    if (this.over) throw new Refused("not_signed_in");
    try {
      const answer = await ask(method, path, body, patience);
      if (this.over) throw new Refused("not_signed_in");
      return answer;
    } catch (refusal) {
      if (refusal.code === "not_signed_in") this.leave();
      throw refusal;
    }
  }

  /** Do something that has to be confirmed, and ask for that only if it does. */
  async prove(work) {
    try {
      return await work();
    } catch (refusal) {
      if (refusal.code !== "password_needed") throw refusal;
    }
    await this.told.confirm(this);
    return work();
  }
}

/**
 * Ask somebody before a powerful action. `send` says it to the platform, and gives the person
 * as they are then. Ends once that has worked, and throws if somebody thinks better of it.
 */
export function askFirst(desk, { title, text, fields = [], send, failed = () => {} }) {
  return new Promise((resolve, reject) => {
    const trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
    const ok = button("Go on", () => once(ok, go));
    const dialog = h("dialog", { class: "card proof sdr", attrs: { "aria-labelledby": "proof-title" } }, [
      h("h2", { class: "card-title", id: "proof-title", text: title }),
      h("p", { class: "muted", text }),
      ...fields,
      trouble,
      h("div", { class: "row" }, [ok, button("Cancel", () => dialog.close(), "secondary")]),
    ]);
    let done = false;
    const go = async () => {
      try {
        const known = await send();
        if (desk.over) return;
        desk.me = known;
        done = true;
        dialog.close();
      } catch (refusal) {
        setText(trouble, refusal.message);
        failed();
      }
    };
    dialog.addEventListener("keydown", (event) => event.key === "Enter" && event.target.matches("input") && once(ok, go));
    dialog.addEventListener("close", () => {
      desk.dialog = null;
      dialog.remove();
      if (done) resolve();
      else reject(new Refused("password_needed"));
    });
    desk.dialog = dialog;
    document.body.append(dialog);
    dialog.showModal();
  });
}
